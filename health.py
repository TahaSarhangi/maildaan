"""MailDaan Archive Health — read-only diagnostics over one local archive.

Archive Health is strictly diagnostic. Nothing here repairs, moves,
re-downloads, quarantines or deletes archived content, and no network
access ever happens: every check reads the account's own SQLite database
or files inside its managed ``eml``/``attachments`` directories.

The module also holds the minimal reusable file-verification primitives
(``resolve_account_relpath``, ``check_file``, ``stream_sha256``,
``compare_hash``) that Archive Health and the future Email Security
Inspector share, so both features apply exactly the same safe path
resolution and hashing rules.

Scan results are ordinary dictionaries with an explicit ``status`` for
every checked item. A status of ``verified`` always means "matches a
trusted reference that was recorded when the archive was written"; a
hash computed during the scan is never promoted to a trusted reference.
"""

import hashlib
import os
import threading
import time

import storage

# Streaming hash chunk: large enough to keep read() calls efficient, small
# enough that memory stays flat for arbitrarily large EML files.
CHUNK = 1 << 20
# Rows pulled from the database per batch during a scan: bounds memory for
# large archives while letting progress update between batches.
BATCH = 500

# Managed archive directories (relative to the account storage root). File
# verification only ever resolves paths inside these two directories.
EML_DIR = "eml"
ATTACHMENTS_DIR = "attachments"

# Files recognized as temporary or transient artifacts of the operating
# system or other applications. They are excluded from unreferenced-file
# detection and never classified as archive problems.
TEMP_SUFFIXES = (".tmp", ".temp", ".part", ".partial", ".download",
                 ".crdownload", ".bak")
TEMP_NAMES = frozenset({"thumbs.db", "desktop.ini"})


def is_temp_name(name: str) -> bool:
    """True for recognized temporary/transient file names."""
    lowered = (name or "").lower()
    if lowered in TEMP_NAMES:
        return True
    return lowered.endswith(TEMP_SUFFIXES) or lowered.startswith("~$")


def normalize_relpath(relpath):
    """Normalize one archive-relative path to platform separators.

    Returns ``None`` for anything that is not a plain relative path: empty
    input, absolute paths (both separators and UNC form) and drive-relative
    paths such as ``C:file``. Symlink traversal is handled separately by
    ``resolve_account_relpath``.
    """
    if not isinstance(relpath, str):
        return None
    text = relpath.strip()
    if not text:
        return None
    norm = os.path.normpath(text.replace("/", os.sep).replace("\\", os.sep))
    if not norm or norm == ".":
        return None
    if os.path.isabs(norm) or os.path.splitdrive(norm)[0]:
        return None
    if any(part == ".." for part in norm.split(os.sep)):
        return None
    return norm


def resolve_account_relpath(root, relpath, subdirs=(EML_DIR, ATTACHMENTS_DIR)):
    """Safely resolve one archive-relative record path to a real path.

    The record's path must stay inside the account's permitted archive
    directories. Absolute paths, ``..`` traversal and symlinks/reparse
    points that leave those directories are refused, so a crafted or
    damaged database record can never make verification read outside the
    account's own archive (and never another account's).

    Returns ``(path, subdir, error)``: exactly one of the first two or the
    third is set. ``error`` is a stable reason key ("invalid" for a
    malformed record, "outside_archive" for traversal or a symlink
    escape). This function never raises for path problems.
    """
    root_real = os.path.realpath(root)
    allowed = []
    for sub in subdirs:
        allowed.append(os.path.realpath(os.path.join(root_real, sub)))
    norm = normalize_relpath(relpath)
    if norm is None:
        # Distinguish a traversal attempt ("go up and out of the archive")
        # from a record that is merely malformed: both are refused, but the
        # caller can explain which rule the record broke.
        raw = str(relpath or "").replace("/", os.sep).replace("\\", os.sep)
        if any(part == ".." for part in raw.split(os.sep)):
            return None, None, "outside_archive"
        return None, None, "invalid"
    candidate = os.path.join(root_real, norm)
    # Resolving symlinks/reparse points before the containment check is the
    # actual protection: the target of a link, not the link's location,
    # decides whether the file is inside the archive.
    real = os.path.realpath(candidate)
    for base in allowed:
        if real == base or real.startswith(base + os.sep):
            return candidate, os.path.basename(base), None
    return None, None, "outside_archive"


def check_file(path):
    """Accessibility of one existing path: (status, detail).

    ``present`` — a readable regular file.
    ``missing`` — nothing (or a directory) exists at the path.
    ``inaccessible`` — the path exists but cannot be read (permission,
    lock, device error).
    """
    try:
        if not os.path.isfile(path):
            return "missing", ""
        if not os.access(path, os.R_OK):
            return "inaccessible", "read permission denied"
        return "present", ""
    except OSError as exc:
        return "inaccessible", str(exc)


def stream_sha256(path, cancel=None, chunk=CHUNK):
    """Streaming SHA-256 hex digest of one file, or ``None`` when cancelled.

    The file is hashed in fixed-size chunks instead of being loaded whole,
    so memory stays constant regardless of file size. Raises ``OSError``
    when the file cannot be read: the caller must classify that as
    inconclusive (the file may simply have changed while the scan ran),
    never as corruption.
    """
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            if cancel is not None and cancel.is_set():
                return None
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def compare_hash(expected, observed):
    """Compare a trusted reference hash with an observed one.

    Returns "match", "mismatch" or ``None`` when either side is missing.
    """
    if not expected or not observed:
        return None
    return "match" if str(expected).lower() == str(observed).lower() \
        else "mismatch"


def archive_disk_usage(root):
    """Actual size of the managed EML and attachment directories.

    Walks the two directories once and sums real file sizes, so the figure
    is true disk usage of stored payloads — not the logical metadata sizes
    recorded in the database, which never agree with the bytes on disk.
    Returns counts and byte totals per directory plus the number of
    recognized temporary files encountered.
    """
    usage = {"eml_files": 0, "eml_bytes": 0, "attachment_files": 0,
             "attachment_bytes": 0, "temp_files": 0}
    for sub, key_files, key_bytes in ((EML_DIR, "eml_files", "eml_bytes"),
                                      (ATTACHMENTS_DIR, "attachment_files",
                                       "attachment_bytes")):
        base = os.path.join(root, sub)
        if not os.path.isdir(base):
            continue
        for dirpath, _dirnames, filenames in os.walk(base):
            for name in filenames:
                full = os.path.join(dirpath, name)
                try:
                    if is_temp_name(name):
                        usage["temp_files"] += 1
                        continue
                    usage[key_files] += 1
                    usage[key_bytes] += os.path.getsize(full)
                except OSError:
                    # An unreadable entry still counts as a file; its size
                    # simply stays out of the total.
                    usage[key_files] += 1
    return usage


class HealthState:
    """Thread-safe snapshot of one health scan's progress."""

    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        # idle | running | completed | partial | cancelled | error
        self.status = "idle"
        self.kind = "quick"
        self.stage_key = ""
        self.processed = 0
        self.total = 0
        self.percent = 0.0
        self.account_id = ""
        self.account_email = ""
        self.started_at = 0.0
        self.elapsed_seconds = 0.0
        self.error = ""
        self.summary = None

    def begin(self, kind, account_id, account_email):
        with self.lock:
            self.running = True
            self.status = "running"
            self.kind = kind
            self.account_id = account_id
            self.account_email = account_email
            self.started_at = time.time()
            self.processed = 0
            self.total = 0
            self.percent = 0.0
            self.stage_key = "health.stageStart"
            self.error = ""
            self.summary = None

    def stage(self, key, processed=0, total=0):
        with self.lock:
            self.stage_key = key
            self.processed = int(processed)
            self.total = int(total)
            self.percent = (100.0 * processed / total) if total else 0.0

    def advance(self, processed, total=None):
        with self.lock:
            self.processed = int(processed)
            if total is not None:
                self.total = int(total)
            self.percent = (100.0 * self.processed / self.total) \
                if self.total else 0.0

    def finish(self, status, summary=None, error=""):
        with self.lock:
            self.running = False
            self.status = status
            self.summary = summary
            self.error = error
            self.elapsed_seconds = time.time() - self.started_at

    def snapshot(self) -> dict:
        with self.lock:
            elapsed = max(time.time() - self.started_at, 0.0) \
                if self.started_at else 0.0
            return {
                "running": self.running,
                "status": self.status,
                "kind": self.kind,
                "stage_key": self.stage_key,
                "processed": self.processed,
                "total": self.total,
                "percent": round(self.percent, 1),
                "account_id": self.account_id,
                "account_email": self.account_email,
                "elapsed_seconds": round(elapsed, 1),
                "error": self.error,
                "summary": self.summary,
            }


class HealthScan:
    """One user-initiated, read-only scan of one account's archive.

    Quick check:
      - SQLite quick-check of database health,
      - availability of every referenced EML and attachment file,
      - invalid or unsafe record paths,
      - incomplete (partially archived) messages,
      - unresolved synchronization failures and folder error states.

    Full check adds:
      - SQLite integrity_check and foreign-key consistency checks,
      - streaming SHA-256 of every referenced EML file compared with the
        reference hash stored when the message was archived,
      - streaming SHA-256 of locally available attachment files. No trusted
        attachment hash exists in the schema, so these are observations,
        never verified integrity results,
      - detection of unreferenced files inside the managed directories.
    """

    def __init__(self, db_path, root, account_id, account_email,
                 state: HealthState, cancel: threading.Event,
                 kind="quick", abort_check=None):
        self.db_path = db_path
        self.root = root
        self.account_id = account_id
        self.account_email = account_email
        self.state = state
        self.cancel = cancel
        self.kind = "full" if kind == "full" else "quick"
        # Called between batches; a truthy return aborts the scan (the
        # active account changed or the application locked again).
        self.abort_check = abort_check
        self.db = None
        self.findings = []
        # Compact observations for attachment files: (relpath, digest).
        # Kept apart from findings because a healthy attachment is not a
        # finding — only its hash is worth reporting.
        self.observations = []
        self.coverage = {}

    # ------------------------------------------------------------- utilities

    def _stamp(self) -> str:
        return storage.utc_now_iso()

    def _aborted(self) -> bool:
        return bool(self.cancel.is_set()) or bool(self.abort_check
                                                  and self.abort_check())

    def _finding(self, category, status, message_id=None, folder_id=None,
                 path=None, subject=None, folder=None, explanation_key="",
                 detail=None, expected_hash=None, observed_hash=None,
                 uid=None, attempts=None, last_attempt=None):
        row = {
            "category": category,
            "status": status,
            "message_id": message_id,
            "folder_id": folder_id,
            "path": path or "",
            "subject": subject or "",
            "folder": folder or "",
            "explanation_key": explanation_key,
            "detail": detail or "",
            "expected_hash": expected_hash or "",
            "observed_hash": observed_hash or "",
            "uid": uid,
            "attempts": attempts,
            "last_attempt": last_attempt or "",
            "verified_at": self._stamp(),
        }
        self.findings.append(row)
        return row

    def _message_count(self) -> int:
        with self.db._lock:
            return self.db.conn.execute(
                "SELECT COUNT(*) FROM messages").fetchone()[0]

    def _attachment_count(self) -> int:
        with self.db._lock:
            return self.db.conn.execute(
                "SELECT COUNT(*) FROM attachments").fetchone()[0]

    # ---------------------------------------------------------------- stages

    def _stage_database(self):
        """Database health: quick_check (and integrity/foreign-key checks
        for a full scan) plus orphan-record consistency checks."""
        started = time.time()
        self.state.stage("health.stageDatabase")
        result = {"quick_check": "not_run", "integrity_check": "not_run",
                  "foreign_key_check": "not_run"}
        try:
            with self.db._lock:
                rows = self.db.conn.execute("PRAGMA quick_check").fetchall()
            lines = [str(r[0]).strip() for r in rows if str(r[0]).strip()]
            result["quick_check"] = "\n".join(lines) if lines else "ok"
            if lines and lines != ["ok"]:
                self._finding("database", "error",
                              explanation_key="health.expDbQuickCheck",
                              detail=result["quick_check"][:2000])
            if self.kind == "full":
                with self.db._lock:
                    rows = self.db.conn.execute(
                        "PRAGMA integrity_check").fetchall()
                lines = [str(r[0]).strip() for r in rows if str(r[0]).strip()]
                result["integrity_check"] = "\n".join(lines) if lines else "ok"
                if lines and lines != ["ok"]:
                    self._finding("database", "error",
                                  explanation_key="health.expDbIntegrity",
                                  detail=result["integrity_check"][:2000])
                with self.db._lock:
                    fk = self.db.conn.execute(
                        "PRAGMA foreign_key_check").fetchall()
                if fk:
                    detail = "; ".join(
                        "%s row %s -> %s" % (r[0], r[1], r[2] or "?")
                        for r in fk[:50])
                    result["foreign_key_check"] = detail
                    self._finding(
                        "database", "error",
                        explanation_key="health.expDbForeignKey",
                        detail=detail[:2000])
                else:
                    result["foreign_key_check"] = "ok"
            # Orphan checks for the tables without declared foreign keys:
            # they would break the archive's own joins long before any
            # integrity pragma noticed them.
            orphans = {}
            with self.db._lock:
                checks = (
                    ("attachments", "attachments a LEFT JOIN messages m "
                     "ON m.id=a.message_id WHERE m.id IS NULL"),
                    ("recipients", "recipients r LEFT JOIN messages m "
                     "ON m.id=r.message_id WHERE m.id IS NULL"),
                    ("message_folders", "message_folders mf LEFT JOIN "
                     "messages m ON m.id=mf.message_id WHERE m.id IS NULL"),
                    ("folder_links", "message_folders mf LEFT JOIN folders f "
                     "ON f.id=mf.folder_id WHERE f.id IS NULL"),
                )
                for name, sql in checks:
                    orphans[name] = self.db.conn.execute(
                        "SELECT COUNT(*) FROM " + sql).fetchone()[0]
            orphans = {k: v for k, v in orphans.items() if v}
            if orphans:
                detail = ", ".join("%s: %d" % item for item in orphans.items())
                self._finding("database", "error",
                              explanation_key="health.expDbOrphans",
                              detail=detail[:1000])
            result["orphans"] = orphans
            self.coverage["database"] = "ok"
            self.coverage["database_summary"] = result
        except Exception as exc:
            # A failing pragma is a database problem, not a scan bug: it is
            # reported and the scan continues with file checks.
            self.coverage["database"] = "error"
            result["quick_check"] = "error"
            self._finding("database", "error",
                          explanation_key="health.expDbError",
                          detail=str(exc)[:2000])
        self.coverage["timings"]["database"] = round(time.time() - started, 3)

    def _stage_messages(self):
        """Availability of every referenced EML file and the incomplete
        (partially archived) message rows."""
        started = time.time()
        self.state.stage("health.stageMessages")
        total = self._message_count()
        counts = {"present": 0, "missing": 0, "inaccessible": 0,
                  "invalid_path": 0, "incomplete": 0}
        processed = 0
        with self.db._lock:
            cursor = self.db.conn.execute(
                "SELECT id, subject, content_hash, eml_relpath, complete "
                "FROM messages ORDER BY id")
            while True:
                if self._aborted():
                    break
                batch = cursor.fetchmany(BATCH)
                if not batch:
                    break
                for row in batch:
                    if not row["complete"]:
                        counts["incomplete"] += 1
                        self._finding(
                            "message", "incomplete", message_id=row["id"],
                            subject=row["subject"],
                            explanation_key="health.expIncompleteMessage",
                            path=row["eml_relpath"] or "")
                    resolved, _sub, err = resolve_account_relpath(
                        self.root, row["eml_relpath"], subdirs=(EML_DIR,))
                    if err:
                        counts["invalid_path"] += 1
                        self._finding(
                            "eml", "invalid_path", message_id=row["id"],
                            subject=row["subject"],
                            path=row["eml_relpath"] or "",
                            explanation_key="health.expInvalidPath",
                            detail=err)
                        continue
                    status, _detail = check_file(resolved)
                    counts[status] = counts.get(status, 0) + 1
                    if status != "present":
                        self._finding(
                            "eml", status, message_id=row["id"],
                            subject=row["subject"],
                            path=row["eml_relpath"] or "",
                            explanation_key="health.expEml" + status.title())
                processed += len(batch)
                self.state.advance(processed, total)
        self.coverage["messages"] = dict(counts)
        self.coverage["messages_total"] = total
        self.coverage["timings"]["messages"] = round(time.time() - started, 3)

    def _stage_attachments(self):
        """Availability of every attachment record's payload file.

        A record with no relpath is an intentionally undownloaded payload
        (the message was archived without attachment bytes): it is counted
        and never reported as missing or corrupt.
        """
        started = time.time()
        self.state.stage("health.stageAttachments")
        total = self._attachment_count()
        counts = {"present": 0, "missing": 0, "inaccessible": 0,
                  "invalid_path": 0, "not_downloaded": 0}
        processed = 0
        with self.db._lock:
            cursor = self.db.conn.execute(
                "SELECT a.id, a.message_id, a.filename, a.relpath, a.size, "
                "m.subject AS message_subject "
                "FROM attachments a LEFT JOIN messages m "
                "ON m.id=a.message_id ORDER BY a.id")
            while True:
                if self._aborted():
                    break
                batch = cursor.fetchmany(BATCH)
                if not batch:
                    break
                for row in batch:
                    relpath = row["relpath"] or ""
                    if not relpath:
                        counts["not_downloaded"] += 1
                        continue
                    resolved, _sub, err = resolve_account_relpath(
                        self.root, relpath, subdirs=(ATTACHMENTS_DIR,))
                    if err:
                        counts["invalid_path"] += 1
                        self._finding(
                            "attachment", "invalid_path",
                            message_id=row["message_id"],
                            subject=row["message_subject"], path=relpath,
                            explanation_key="health.expInvalidPath",
                            detail=err)
                        continue
                    status, _detail = check_file(resolved)
                    counts[status] = counts.get(status, 0) + 1
                    if status != "present":
                        self._finding(
                            "attachment", status,
                            message_id=row["message_id"],
                            subject=row["message_subject"], path=relpath,
                            detail=row["filename"] or "",
                            explanation_key="health.expAttachment" +
                                            status.title())
                processed += len(batch)
                self.state.advance(processed, total)
        self.coverage["attachments"] = dict(counts)
        self.coverage["attachments_total"] = total
        self.coverage["timings"]["attachments"] = \
            round(time.time() - started, 3)

    def _stage_sync(self):
        """Unresolved synchronization failures and folder error states.

        Historical failures (finished sync_log runs) stay history; only
        still-unresolved per-message failures and flagged folders become
        findings. Locally deleted messages (tombstones) are never counted
        as failures here.
        """
        started = time.time()
        self.state.stage("health.stageSync")
        unresolved = 0
        folder_errors = 0
        try:
            failures = self.db.health_sync_failures()
        except Exception:
            failures = []
        for row in failures:
            if not row["unresolved"]:
                # A failure record from an older UIDVALIDITY epoch: it no
                # longer identifies any message and is not a problem.
                continue
            unresolved += 1
            self._finding("sync", "unresolved", folder_id=row["folder_id"],
                          folder=row["display_name"] or row["imap_name"],
                          explanation_key="health.expSyncFailure",
                          detail=str(row["reason"] or ""),
                          uid=row["uid"],
                          attempts=row["attempts"],
                          last_attempt=row["last_attempt"] or "")
        try:
            folders = self.db.list_folders()
        except Exception:
            folders = []
        for folder in folders:
            if folder["has_error"]:
                folder_errors += 1
                self._finding("folder", "error", folder_id=folder["id"],
                              folder=folder["display_name"] or
                              folder["imap_name"],
                              explanation_key="health.expFolderError")
        self.coverage["sync_unresolved"] = unresolved
        self.coverage["folder_errors"] = folder_errors
        self.coverage["timings"]["sync"] = round(time.time() - started, 3)

    def _stage_eml_hashes(self):
        """Streaming SHA-256 of every referenced EML file, compared against
        the reference hash recorded when the message was archived.

        The stored content hash is a valid reference for the exact file the
        archiver wrote, including the partial EML of a message archived
        without attachment payloads (that file contains only the bytes that
        were hashed, never the full original MIME). A matching partial
        therefore verifies the stored representation, not the original
        message.
        """
        started = time.time()
        self.state.stage("health.stageEmlHashes")
        total = self._message_count()
        counts = {"hashed": 0, "verified": 0, "verified_partial": 0,
                  "mismatch": 0, "inconclusive": 0}
        digests = {}  # physical path -> digest: a shared file is hashed once
        processed = 0
        with self.db._lock:
            cursor = self.db.conn.execute(
                "SELECT id, subject, content_hash, eml_relpath, complete "
                "FROM messages ORDER BY id")
            while True:
                if self._aborted():
                    break
                batch = cursor.fetchmany(BATCH)
                if not batch:
                    break
                for row in batch:
                    resolved, _sub, err = resolve_account_relpath(
                        self.root, row["eml_relpath"], subdirs=(EML_DIR,))
                    if err or not resolved or not os.path.isfile(resolved):
                        # Already reported by the availability stage.
                        continue
                    digest = digests.get(resolved)
                    if digest is None:
                        try:
                            digest = stream_sha256(resolved, self.cancel)
                        except OSError:
                            counts["inconclusive"] += 1
                            self._finding(
                                "eml", "inconclusive", message_id=row["id"],
                                subject=row["subject"],
                                path=row["eml_relpath"] or "",
                                explanation_key="health.expInconclusive")
                            continue
                        if digest is None:
                            break
                        digests[resolved] = digest
                    counts["hashed"] += 1
                    outcome = compare_hash(row["content_hash"], digest)
                    if outcome == "match":
                        if row["complete"]:
                            counts["verified"] += 1
                        else:
                            counts["verified_partial"] += 1
                    elif outcome == "mismatch":
                        counts["mismatch"] += 1
                        self._finding(
                            "eml", "mismatch", message_id=row["id"],
                            subject=row["subject"],
                            path=row["eml_relpath"] or "",
                            explanation_key="health.expEmlMismatch",
                            expected_hash=row["content_hash"],
                            observed_hash=digest)
                processed += len(batch)
                self.state.advance(processed, total)
        self.coverage["eml_hashes"] = dict(counts)
        self.coverage["unique_eml_files_hashed"] = len(digests)
        self.coverage["timings"]["eml_hashes"] = \
            round(time.time() - started, 3)

    def _stage_attachment_hashes(self):
        """Streaming SHA-256 of locally available attachment files.

        No trusted attachment hash exists anywhere in the schema, and none
        is created by this scan: every digest recorded here is an
        observation of the current file contents, presented without any
        claim of historical integrity.
        """
        started = time.time()
        self.state.stage("health.stageAttachmentHashes")
        total = self._attachment_count()
        digests = {}
        counted = 0
        processed = 0
        with self.db._lock:
            cursor = self.db.conn.execute(
                "SELECT relpath FROM attachments WHERE COALESCE(relpath,'')<>'' "
                "ORDER BY relpath")
            while True:
                if self._aborted():
                    break
                batch = cursor.fetchmany(BATCH)
                if not batch:
                    break
                for row in batch:
                    relpath = row["relpath"] or ""
                    resolved, _sub, err = resolve_account_relpath(
                        self.root, relpath, subdirs=(ATTACHMENTS_DIR,))
                    if err or not resolved or not os.path.isfile(resolved):
                        continue
                    if resolved in digests:
                        continue
                    try:
                        digest = stream_sha256(resolved, self.cancel)
                    except OSError:
                        continue
                    if digest is None:
                        break
                    digests[resolved] = digest
                processed += len(batch)
                self.state.advance(processed, total)
        for resolved, digest in digests.items():
            rel = os.path.relpath(resolved, self.root).replace(os.sep, "/")
            self.observations.append((rel, digest))
            counted += 1
        self.coverage["attachment_hashes"] = {"observed": counted}
        self.coverage["unique_attachment_files_hashed"] = counted
        self.coverage["timings"]["attachment_hashes"] = \
            round(time.time() - started, 3)

    def _stage_unreferenced(self):
        """Files inside the managed directories that no record references.

        Such files are reported as unreferenced — nothing more. They are
        not classified as corrupt, malicious or safe to delete: typical
        causes are the superseded partial EML of a message whose
        attachments were downloaded later, or a payload freed by a local
        deletion that has not been swept up.
        """
        started = time.time()
        self.state.stage("health.stageUnreferenced")
        referenced = self.db.referenced_relpaths()
        counts = {"eml": 0, "attachments": 0, "temp_excluded": 0}
        for sub in (EML_DIR, ATTACHMENTS_DIR):
            base = os.path.join(self.root, sub)
            if not os.path.isdir(base):
                continue
            for dirpath, _dirnames, filenames in os.walk(base):
                for name in filenames:
                    full = os.path.join(dirpath, name)
                    rel = os.path.relpath(full, self.root).replace(os.sep, "/")
                    if is_temp_name(name):
                        counts["temp_excluded"] += 1
                        continue
                    if rel in referenced:
                        continue
                    counts[sub] += 1
                    self._finding(
                        "unreferenced", "unreferenced", path=rel,
                        explanation_key="health.expUnreferenced",
                        detail=sub if sub != ATTACHMENTS_DIR else "attachments")
        self.coverage["unreferenced"] = dict(counts)
        self.coverage["timings"]["unreferenced"] = \
            round(time.time() - started, 3)

    # ------------------------------------------------------------------- run

    def _build_summary(self, status):
        coverage = self.coverage
        messages = coverage.get("messages", {})
        attachments = coverage.get("attachments", {})
        eml_hashes = coverage.get("eml_hashes", {})
        att_hashes = coverage.get("attachment_hashes", {})
        unreferenced = coverage.get("unreferenced", {})
        return {
            "status": status,
            "kind": self.kind,
            "account_id": self.account_id,
            "account_email": self.account_email,
            "started_at": self._scan_started,
            "finished_at": self._stamp(),
            "messages_total": coverage.get("messages_total", 0),
            "messages_incomplete": messages.get("incomplete", 0),
            "eml_present": messages.get("present", 0),
            "eml_missing": messages.get("missing", 0),
            "eml_inaccessible": messages.get("inaccessible", 0),
            "eml_invalid_path": messages.get("invalid_path", 0),
            "attachment_records": coverage.get("attachments_total", 0),
            "attachments_present": attachments.get("present", 0),
            "attachments_missing": attachments.get("missing", 0),
            "attachments_inaccessible": attachments.get("inaccessible", 0),
            "attachments_invalid_path": attachments.get("invalid_path", 0),
            "attachments_not_downloaded": attachments.get("not_downloaded", 0),
            "unique_eml_files_hashed": coverage.get(
                "unique_eml_files_hashed", 0),
            "eml_hashed": eml_hashes.get("hashed", 0),
            "eml_verified": eml_hashes.get("verified", 0),
            "eml_verified_partial": eml_hashes.get("verified_partial", 0),
            "eml_mismatch": eml_hashes.get("mismatch", 0),
            "eml_hash_inconclusive": eml_hashes.get("inconclusive", 0),
            "attachment_files_observed": att_hashes.get("observed", 0),
            "unreferenced_eml": unreferenced.get("eml", 0),
            "unreferenced_attachments": unreferenced.get("attachments", 0),
            "unreferenced_temp_excluded": unreferenced.get(
                "temp_excluded", 0),
            "sync_unresolved": coverage.get("sync_unresolved", 0),
            "folder_errors": coverage.get("folder_errors", 0),
            "database_quick_check": coverage.get("database_summary", {}).get(
                "quick_check", "not_run"),
            "database_integrity_check": coverage.get("database_summary", {}).get(
                "integrity_check", "not_run"),
            "database_foreign_key_check": coverage.get(
                "database_summary", {}).get("foreign_key_check", "not_run"),
            "database_orphans": coverage.get("database_summary", {}).get(
                "orphans", {}),
            "timings": coverage.get("timings", {}),
            "findings_total": len(self.findings),
            "observations_total": len(self.observations),
        }

    def run(self) -> dict:
        """Run the scan and return its result dictionary."""
        self.coverage = {"timings": {}}
        self._scan_started = self._stamp()
        self.state.begin(self.kind, self.account_id, self.account_email)
        status = "completed"
        error = ""
        try:
            self.db = storage.ArchiveDB(self.db_path)
            self._stage_database()
            if self._aborted():
                status = "cancelled"
            else:
                self._stage_messages()
                if self._aborted():
                    status = "cancelled"
                else:
                    self._stage_attachments()
                    if self._aborted():
                        status = "cancelled"
                    else:
                        self._stage_sync()
                        if self._aborted():
                            status = "cancelled"
                        elif self.kind == "full":
                            self._stage_eml_hashes()
                            if self._aborted():
                                status = "cancelled"
                            else:
                                self._stage_attachment_hashes()
                                if self._aborted():
                                    status = "cancelled"
                                else:
                                    self._stage_unreferenced()
            if status == "completed" and self.coverage.get("database") == \
                    "error":
                # The database check failed but the file checks still ran.
                status = "partial"
        except Exception as exc:
            status = "error"
            error = str(exc)
        finally:
            if status == "error" and not error:
                error = "internal error"
            if status == "cancelled":
                # Cancellation is explicit; a partial result set may still
                # be shown, but the scan must never read as completed.
                error = "cancelled"
            if status == "error":
                self._finding("database", "error",
                              explanation_key="health.expScanError",
                              detail=error[:2000])
            summary = self._build_summary(status)
            summary["error"] = error
            self.state.finish(status, summary, error)
            if self.db is not None:
                try:
                    self.db.close()
                except Exception:
                    pass
        summary = self.state.snapshot()["summary"] or {}
        return {
            "account_id": self.account_id,
            "kind": self.kind,
            "status": summary.get("status", status),
            "started_at": summary.get("started_at", self._scan_started),
            "finished_at": summary.get("finished_at", self._stamp()),
            "summary": summary,
            "findings": self.findings,
            "observations": self.observations,
        }
