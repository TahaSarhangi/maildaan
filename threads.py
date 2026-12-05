"""MailDaan — conversation (thread) metadata for the advanced analytics.

Two responsibilities, both strictly read-only with respect to message
contents:

1.  *Linkage parsing*: the normalized forms of the recorded Message-ID,
    In-Reply-To and References headers of one message. The normalization is
    conservative and pure: <id@host> and the bare id@host map to the same
    string (angle brackets are transport syntax, not identity), and nothing
    is ever guessed. A subject line never creates a thread: two messages
    join a conversation only when both carry a recorded reference to a
    common root, and a reply pairs with a message only when its recorded
    reference resolves to that message.

2.  *Resumable extraction*: reading the header block of every archived EML
    of a large archive takes time, so the extraction runs in the background
    with live progress and cancellation. It is resumable by design: each
    processed row is marked in the database, so an interrupted or cancelled
    run picks up exactly where it stopped — messages that arrived later are
    simply part of the remaining work.

Message threading headers are recorded claims: they may be absent, mangled
by clients or forged. Every figure derived here is a statement about
recorded references, never a verified conversation identity.
"""

import os
import re
import threading
import time

# One unfolded header line: the field name (RFC 5322 'fhdr' shape) and the
# value up to the end of the physical line.
_HEADER_LINE_RE = re.compile(r"^([A-Za-z0-9-]+)[ \t]*:[ \t]*(.*)$")

# Never read more than this many bytes while looking for a header block: a
# malformed (or hostile) message without a blank line must not be slurped.
HEADER_CAP = 1 << 20

# Extraction batch size: rows read per database round trip. Large enough to
# keep the loop efficient on big archives, small enough that cancellation
# and progress stay live.
BATCH = 250


def normalize_msgid(value):
    """One Message-ID header value into its normalized form.

    ``<id@host>`` and the bare ``id@host`` normalize identically, so a
    quoting difference between a message and its reply cannot hide a real
    link. Only the first ``<...>`` token is used, so a trailing comment
    ("(added by postfix)") is dropped. Empty or unusable input normalizes
    to ``''`` (no linkage), never to a fabricated id.
    """
    text = (value or "").strip()
    if not text:
        return ""
    if "<" in text:
        _, _, rest = text.partition("<")
        token, _, _ = rest.partition(">")
    else:
        parts = text.split()
        token = parts[0] if parts else ""
    return token.strip().lower()


def normalize_ref_list(value):
    """One References header value into ordered, deduplicated normalized ids.

    References list ancestors oldest-first; the first entry is therefore
    the thread root and the last entry the message directly answered (the
    fallback parent when In-Reply-To is absent, as some clients do).
    """
    ids = []
    for token in (value or "").replace(",", " ").split():
        norm = normalize_msgid(token)
        if norm and norm not in ids:
            ids.append(norm)
    return ids


def thread_fields(headers):
    """The four normalized linkage values of one message.

    ``headers`` maps the lowercase names ``message_id``, ``in_reply_to``
    and ``references`` to their (decoded or raw) header values. The thread
    root is the first entry of References — or the In-Reply-To id when
    References is absent, which keeps Gmail-style chains intact — falling
    back to the message's own id, so an unlinked message roots its own
    (singleton) group instead of joining nothing.
    """
    own = normalize_msgid((headers or {}).get("message_id") or "")
    parent = normalize_msgid((headers or {}).get("in_reply_to") or "")
    refs = normalize_ref_list((headers or {}).get("references") or "")
    root = refs[0] if refs else (parent or own)
    return {
        "msgid_norm": own,
        "in_reply_to": parent,
        "ref_tail": refs[-1] if refs else "",
        "thread_root": root,
    }


def read_header_block(path, cap=HEADER_CAP):
    """The raw header block of one archived EML, as bytes, or None.

    Reads only up to the first blank line (capped): the thread headers live
    at the top of the file, so a huge message is never read in full. Missing
    files, permission errors and directories all yield None — the caller
    records the message as processed without linkage.
    """
    if not path:
        return None
    try:
        with open(path, "rb") as fh:
            buf = b""
            while len(buf) < cap:
                chunk = fh.read(65536)
                if not chunk:
                    break
                buf += chunk
                for sep in (b"\r\n\r\n", b"\n\n"):
                    index = buf.find(sep)
                    if index >= 0:
                        return buf[:index]
            return buf
    except OSError:
        return None


def parse_thread_headers(raw):
    """Unfold one raw header block into the linkage header values.

    Continuation lines (leading space or tab) are joined to the header they
    continue, so folded References are read as one value. On a duplicated
    header the first occurrence wins (RFC 5322 allows one of each; the
    first is the conservative choice). Returns a ``thread_fields`` dict.
    """
    text = (raw or b"").decode("latin-1", "replace")
    headers = {}
    current = None
    for line in text.split("\n"):
        line = line.rstrip("\r")
        if not line:
            continue
        if line[0] in " \t":
            if current is not None:
                headers[current] += " " + line.strip()
            continue
        match = _HEADER_LINE_RE.match(line)
        if not match:
            current = None
            continue
        name = match.group(1).lower()
        if name in headers:
            continue
        current = name
        headers[name] = match.group(2).strip()
    return thread_fields({
        "message_id": headers.get("message-id", ""),
        "in_reply_to": headers.get("in-reply-to", ""),
        "references": headers.get("references", ""),
    })


# Bounded automatic retry for thread rows whose EML payload file was not
# accessible at extraction time: the extraction re-offers such a row while
# it has fewer than this many attempts, so a file that returns (a restored
# backup, a finished download) is picked up without user action, and a file
# that never returns stops blocking the run. An explicit user re-parse
# bypasses the bound (thread_reparse resets the counter).
DEFAULT_MISSING_RETRY_LIMIT = 3


def has_usable_header_block(raw):
    """Whether a readable header block carries any parseable header.

    A file that exists and is readable but contains no header-shaped line
    is a parse failure of the message structure, not a missing file: the
    extraction records it as 'parse_error' so the lifecycle statistic can
    tell the two apart.
    """
    text = (raw or b"").decode("latin-1", "replace")
    return any(_HEADER_LINE_RE.match(line.rstrip("\r"))
               for line in text.split("\n") if line.strip())


class ThreadExtractionCancelled(Exception):
    """Raised inside an extraction when it must stop.

    Cancellation is always safe: the extraction only ever writes thread
    metadata, so stopping mid-run leaves a partially extracted archive that
    the next run completes from where it stopped.
    """


class ThreadExtractionState:
    """Thread-safe snapshot of one thread-metadata extraction's progress.

    Mirrors the inspection/health state objects so the frontend can poll
    one bounded archive-wide extraction the same way: the user sees real
    progress (how many of how many messages read) and may cancel at any
    time.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        # idle | running | completed | cancelled | error
        self.status = "idle"
        self.account_id = None
        self.percent = 0.0
        self.done = 0
        self.total = 0
        self.linked = 0        # processed messages that carry a thread root
        self.unreadable = 0    # messages whose EML file could not be read
        self.parse_error = 0   # readable files without a usable header block
        self.requeued = 0      # 'missing' rows re-offered (file returned)
        self.started_at = 0.0
        self.elapsed_seconds = 0.0
        self.error_key = ""

    def begin(self, account_id=None):
        with self.lock:
            self.running = True
            self.status = "running"
            self.account_id = account_id
            self.started_at = time.time()
            self.percent = 0.0
            self.done = 0
            self.total = 0
            self.linked = 0
            self.unreadable = 0
            self.parse_error = 0
            self.requeued = 0
            self.error_key = ""

    def progress(self, done, total):
        with self.lock:
            self.done = int(done)
            # Messages can arrive (synchronization) while the extraction is
            # running: the scope of the remaining work then grows, and the
            # percentage must never exceed 100.
            self.total = max(int(total), self.done)
            self.percent = (round(100.0 * self.done / self.total, 1)
                            if self.total else 100.0)

    def note_linked(self):
        with self.lock:
            self.linked += 1

    def note_unreadable(self):
        with self.lock:
            self.unreadable += 1

    def note_parse_error(self):
        with self.lock:
            self.parse_error += 1

    def note_requeued(self, n):
        with self.lock:
            self.requeued += int(n)

    def finish(self, status, error_key=""):
        with self.lock:
            self.running = False
            self.status = status
            self.error_key = error_key
            self.elapsed_seconds = (time.time() - self.started_at
                                    if self.started_at else 0.0)

    def snapshot(self):
        with self.lock:
            elapsed = max(time.time() - self.started_at, 0.0) \
                if self.started_at else 0.0
            return {
                "running": self.running,
                "status": self.status,
                "account_id": self.account_id,
                "percent": self.percent,
                "done": self.done,
                "total": self.total,
                "linked": self.linked,
                "unreadable": self.unreadable,
                "parse_error": self.parse_error,
                "requeued": self.requeued,
                "elapsed_seconds": round(elapsed, 1),
                "error_key": self.error_key,
            }


def requeue_recovered_files(db, archive_root, missing_retry_limit=None):
    """Bounded retry for 'missing' rows whose payload file returned.

    Each run checks every 'missing' row whose attempt budget is not yet
    spent. A row whose file is available again is re-offered to the run
    (consuming one attempt); a row whose file is *still* absent has its
    budget consumed by the check itself. Once ``missing_retry_limit``
    attempts are spent the row is left alone (its linkage stays unknown
    and it is reported as exhausted-missing instead of pending, so a
    permanently absent file cannot withhold the conversation figures
    forever; an explicit user re-parse resets the budget). Returns the
    number of rows re-offered. Called at the start of an extraction run,
    so a file that became available again (restored backup, finished
    download) is read by the very same run without user action.
    """
    ids = []
    still_missing = []
    for row in db.thread_missing_rows():
        if missing_retry_limit is not None and \
                int(row.get("thread_attempts") or 0) >= missing_retry_limit:
            continue
        path = os.path.join(archive_root, row.get("eml_relpath") or "")
        if os.path.exists(path):
            ids.append(row["id"])
        else:
            # The check itself is the row's retry: each run that finds the
            # payload still absent consumes one attempt, so a permanently
            # deleted file spends its bounded budget over runs and is then
            # reported as exhausted-missing instead of withholding the
            # conversation figures forever.
            still_missing.append(row["id"])
    if still_missing:
        db.thread_spend_attempt(still_missing)
    return db.thread_requeue(ids) if ids else 0


def extract_thread_metadata(db, archive_root, state, cancel=None,
                            progress=None, abort_check=None,
                            batch_size=BATCH, missing_retry_limit=None,
                            message_ids=None):
    """Extract the thread metadata of every archived message of one account.

    ``db`` is an open ``ArchiveDB``, ``archive_root`` the account's archive
    root, ``state`` a :class:`ThreadExtractionState` updated as the run
    advances, ``cancel`` a ``threading.Event`` and ``abort_check`` a
    callable returning a reason string (or None); setting either stops the
    extraction at the next batch boundary as cancelled. The run is
    resumable: rows are read in id order and each processed row is marked,
    so restarting continues with the first unprocessed message instead of
    redoing work.

    Every processed row records one lifecycle status: 'ok' when the header
    block was read (with or without usable linkage), 'parse_error' when the
    file exists but carries no usable header block, 'missing' when the
    payload file could not be opened — 'missing' keeps the linkage columns
    NULL, so the row stays pending for its bounded retry instead of being
    recorded as inspected. ``missing_retry_limit`` bounds that retry (the
    DEFAULT_MISSING_RETRY_LIMIT default: a permanently absent file is
    re-offered only that many times, then left to the explicit user
    re-parse). ``message_ids`` (optional) restricts the run to an explicit
    set of rows, which is how a user-requested re-parse of one view is
    served. Never raises except for unexpected errors, which the caller
    logs; cancellation is reported via the state.
    """
    try:
        if missing_retry_limit is None:
            missing_retry_limit = DEFAULT_MISSING_RETRY_LIMIT
        if message_ids is not None:
            message_ids = [int(i) for i in message_ids if i is not None]
            # An explicit user re-parse resets the attempt counter and is
            # not bound by the automatic retry limit; the rows are then
            # re-read from their stored EML paths.
            db.thread_reparse(message_ids)
            total = len(message_ids)
            pending = list(message_ids)
        else:
            # Files that returned since the last run re-enter the work set
            # (bounded by the attempt counter), then the remaining pending
            # rows are the run's scope.
            state.note_requeued(requeue_recovered_files(db, archive_root,
                                                        missing_retry_limit))
            total = db.thread_pending_count(missing_retry_limit)
            pending = None
        done = 0
        while True:
            if cancel is not None and cancel.is_set():
                raise ThreadExtractionCancelled()
            reason = abort_check() if abort_check else None
            if reason:
                raise ThreadExtractionCancelled()
            if pending is not None:
                if not pending:
                    break
                batch = db.thread_fetch_rows(pending, batch_size)
                fetched = {row["id"] for row in batch}
                if not fetched:
                    # None of the remaining ids is a readable complete row
                    # (partial or since-deleted): the run is done with them.
                    pending = []
                else:
                    pending = [i for i in pending if i not in fetched]
            else:
                batch = db.thread_fetch_rows(None, batch_size,
                                             missing_retry_limit)
                if not batch:
                    break
            updates = {}
            for row in batch:
                if cancel is not None and cancel.is_set():
                    raise ThreadExtractionCancelled()
                raw = read_header_block(os.path.join(
                    archive_root, row.get("eml_relpath") or ""))
                if raw is None:
                    # No readable EML: the linkage cannot be known. The row
                    # is marked 'missing' (still pending for its bounded
                    # retry) and counted apart for the progress panel.
                    updates[row["id"]] = (None, None, None, None, "missing")
                    state.note_unreadable()
                    continue
                if not has_usable_header_block(raw):
                    updates[row["id"]] = ("", "", "", "", "parse_error")
                    state.note_parse_error()
                    continue
                fields = parse_thread_headers(raw)
                updates[row["id"]] = (fields["msgid_norm"],
                                      fields["in_reply_to"],
                                      fields["ref_tail"],
                                      fields["thread_root"],
                                      "ok")
                if fields["thread_root"]:
                    state.note_linked()
            db.apply_thread_batch(updates)
            done += len(batch)
            state.progress(done, total)
            if progress:
                progress(done, total)
        state.finish("completed")
    except ThreadExtractionCancelled:
        state.finish("cancelled")
