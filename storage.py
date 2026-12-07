"""MailDaan local SQLite archive storage."""

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import traceback
import unicodedata
import datetime as _dt

import config
import jalali
import search

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS folders (
    id INTEGER PRIMARY KEY,
    imap_name TEXT UNIQUE NOT NULL,
    display_name TEXT NOT NULL,
    uidvalidity INTEGER NOT NULL DEFAULT 0,
    last_completed_uid INTEGER NOT NULL DEFAULT 0,
    known_count INTEGER NOT NULL DEFAULT 0,
    has_error INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    content_hash TEXT UNIQUE NOT NULL,
    message_id TEXT,
    -- Thread linkage metadata (conversation analytics): normalized forms of
    -- the recorded Message-ID / In-Reply-To / References headers. NULL until
    -- the row has been processed (by the resumable extractor of threads.py
    -- or at insert/upgrade time for newly synchronized messages); '' once
    -- processed without usable linkage; otherwise the normalized id.
    msgid_norm TEXT,
    in_reply_to TEXT,
    ref_tail TEXT,
    thread_root TEXT,
    -- Thread extraction lifecycle (conversation analytics): NULL while the
    -- message is still pending (never read); 'ok' once the EML headers were
    -- read — with or without usable linkage, which thread_root alone cannot
    -- express; 'missing' when the payload file was not accessible at read
    -- time (bounded retry when the file returns); 'parse_error' when the
    -- file was readable but carried no usable header block. thread_attempts
    -- bounds the retries of one row.
    thread_status TEXT,
    thread_attempts INTEGER NOT NULL DEFAULT 0,
    date_utc TEXT,
    date_ts INTEGER,
    sender_name TEXT,
    sender_email TEXT,
    subject TEXT,
    plain_body TEXT,
    html_body TEXT,
    search_norm TEXT,
    search_all TEXT,
    size INTEGER,
    eml_relpath TEXT,
    created_at TEXT,
    complete INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS message_folders (
    message_id INTEGER NOT NULL,
    folder_id INTEGER NOT NULL,
    uid INTEGER NOT NULL,
    PRIMARY KEY (message_id, folder_id)
);
CREATE TABLE IF NOT EXISTS recipients (
    id INTEGER PRIMARY KEY,
    message_id INTEGER NOT NULL,
    rtype TEXT NOT NULL,
    name TEXT,
    email TEXT
);
CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY,
    message_id INTEGER NOT NULL,
    filename TEXT,
    filename_safe TEXT,
    size INTEGER,
    mime_type TEXT,
    relpath TEXT
);
CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY,
    email_norm TEXT UNIQUE NOT NULL,
    display_name TEXT,
    domain TEXT,
    first_seen TEXT,
    last_seen TEXT,
    sent_count INTEGER NOT NULL DEFAULT 0,
    received_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS organizations (
    id INTEGER PRIMARY KEY,
    domain TEXT UNIQUE NOT NULL,
    first_seen TEXT,
    last_seen TEXT,
    contact_count INTEGER NOT NULL DEFAULT 0,
    message_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sync_log (
    id INTEGER PRIMARY KEY,
    started_at TEXT,
    finished_at TEXT,
    status TEXT,
    new_messages INTEGER DEFAULT 0,
    deduped INTEGER DEFAULT 0,
    errors INTEGER DEFAULT 0,
    elapsed_seconds REAL DEFAULT 0
);
-- Locally deleted messages, remembered per folder so an ordinary IMAP
-- synchronization never silently restores a message the user removed from
-- the local archive. Scoped by UIDVALIDITY: after a genuine change the
-- tombstones no longer match and every server message is eligible again.
CREATE TABLE IF NOT EXISTS deleted_uids (
    folder_id INTEGER NOT NULL,
    uid INTEGER NOT NULL,
    uidvalidity INTEGER NOT NULL,
    deleted_at TEXT,
    PRIMARY KEY (folder_id, uid)
);
-- Per-message failures of the latest run. UIDs recorded here stay eligible
-- for the next synchronization even after the folder checkpoint has moved
-- past them, so a checkpoint never falsely marks a failed item as done.
CREATE TABLE IF NOT EXISTS sync_failures (
    folder_id INTEGER NOT NULL,
    uid INTEGER NOT NULL,
    uidvalidity INTEGER NOT NULL,
    reason TEXT,
    attempts INTEGER NOT NULL DEFAULT 1,
    last_attempt TEXT,
    PRIMARY KEY (folder_id, uid)
);
CREATE INDEX IF NOT EXISTS idx_messages_date ON messages(date_ts);
CREATE INDEX IF NOT EXISTS idx_messages_sender ON messages(sender_email);
-- Thread linkage (conversation analytics): the message-id index is NOT
-- partial. A partial index (WHERE msgid_norm <> '') cannot be used for the
-- correlated anti-join of the thread coverage (which root ids are
-- archived) nor for the reply pairing, because SQLite then cannot prove
-- the correlated outer value satisfies the partial predicate and falls
-- back to one full table scan per scoped message — O(N²) on large
-- archives. A full index costs one entry per row and keeps the
-- archive-wide linkage checks index-driven.
CREATE INDEX IF NOT EXISTS idx_messages_msgid_link ON messages(msgid_norm);
CREATE INDEX IF NOT EXISTS idx_messages_thread_link ON messages(thread_root) WHERE thread_root <> '';
CREATE INDEX IF NOT EXISTS idx_messages_in_reply_to ON messages(in_reply_to) WHERE in_reply_to <> '';
CREATE INDEX IF NOT EXISTS idx_messages_ref_tail ON messages(ref_tail) WHERE ref_tail <> '';
CREATE INDEX IF NOT EXISTS idx_recipients_email ON recipients(email);
CREATE INDEX IF NOT EXISTS idx_recipients_msg ON recipients(message_id);
CREATE INDEX IF NOT EXISTS idx_msg_folders_folder ON message_folders(folder_id);
CREATE INDEX IF NOT EXISTS idx_msg_folders_msg ON message_folders(message_id);
CREATE INDEX IF NOT EXISTS idx_attachments_msg ON attachments(message_id);
CREATE INDEX IF NOT EXISTS idx_contacts_domain ON contacts(domain);

-- Local organization metadata (tags, starred flags, notes, saved searches
-- and manual collections). Purely local: nothing here is ever synchronized
-- with IMAP and every row belongs to this one account database. Rows keyed
-- by message cascade away with a permanently deleted message; deleting a
-- tag or collection removes only the associations, never a message.
CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    name_norm TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '',
    created_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tags_name ON tags(name_norm);
CREATE TABLE IF NOT EXISTS message_tags (
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (message_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_message_tags_tag ON message_tags(tag_id);
-- Star flag and private plain-text note: one lazily created row per
-- message, so the starred state survives restarts with the note.
CREATE TABLE IF NOT EXISTS message_meta (
    message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    starred INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_message_meta_starred
    ON message_meta(starred) WHERE starred=1;
CREATE TABLE IF NOT EXISTS collections (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    name_norm TEXT NOT NULL,
    created_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_collections_name ON collections(name_norm);
CREATE TABLE IF NOT EXISTS collection_messages (
    collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    added_at TEXT,
    PRIMARY KEY (collection_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_collection_messages_msg ON collection_messages(message_id);
CREATE TABLE IF NOT EXISTS saved_searches (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    name_norm TEXT NOT NULL,
    filters TEXT NOT NULL DEFAULT '{}',
    created_at TEXT,
    updated_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_saved_searches_name
    ON saved_searches(name_norm);

-- Contact & Organization Intelligence (Package 07): explicitly associated
-- organizations. Unlike the sync-derived 'organizations' table (one row per
-- observed email domain, auto-filled at synchronization time), every row
-- here exists because the user created it and explicitly associated contact
-- addresses and/or email domains with it. Nothing is ever inferred from a
-- domain: an email domain is a classification hint, never a verified legal
-- entity. Purely local: never synchronized, and scoped to this one account
-- database. ON DELETE CASCADE removes only the local associations — never an
-- archived message, a contact row or an attachment.
CREATE TABLE IF NOT EXISTS org_directory (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    name_norm TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT,
    updated_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_org_directory_name
    ON org_directory(name_norm);
CREATE TABLE IF NOT EXISTS org_directory_domains (
    org_id INTEGER NOT NULL REFERENCES org_directory(id) ON DELETE CASCADE,
    domain TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'user',
    created_at TEXT,
    PRIMARY KEY (org_id, domain)
);
CREATE INDEX IF NOT EXISTS idx_org_directory_domains ON org_directory_domains(domain);
CREATE TABLE IF NOT EXISTS org_directory_contacts (
    org_id INTEGER NOT NULL REFERENCES org_directory(id) ON DELETE CASCADE,
    email TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'user',
    created_at TEXT,
    PRIMARY KEY (org_id, email)
);
CREATE INDEX IF NOT EXISTS idx_org_directory_contacts
    ON org_directory_contacts(email);

-- Topic & Market Insights (Package 08): user-defined topics plus the
-- per-message term index every word/phrase figure reads from. Purely local:
-- never synchronized, scoped to this one account database, and built by the
-- resumable extractor of topics.py (one pass over the archived text; every
-- later figure is a SQL aggregation, so ordinary navigation never rescans a
-- message body). Term rows are additive metadata: they cascade away with a
-- permanently deleted message and are never edited by hand.
--
-- A topic is a stored definition (name, ANY/ALL matching, subject/body/both
-- source selection, included and excluded keywords and phrases). It is a
-- local research lens over the user's own archive — never a claim about a
-- market, a demand, a sentiment or an intent.
CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    name_norm TEXT NOT NULL,
    match_mode TEXT NOT NULL DEFAULT 'any',   -- 'any' (ANY) | 'all' (ALL)
    sources TEXT NOT NULL DEFAULT 'both',     -- 'subject' | 'body' | 'both'
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT,
    updated_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_topics_name ON topics(name_norm);
CREATE TABLE IF NOT EXISTS topic_keywords (
    topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    mode TEXT NOT NULL,       -- 'include' | 'exclude'
    kind TEXT NOT NULL,       -- 'word' | 'phrase'
    value TEXT NOT NULL,      -- the normalized term (tokens joined by spaces)
    value_raw TEXT NOT NULL,  -- exactly as the user typed it
    position INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (topic_id, mode, value)
);
-- One row per (message, n-gram length, source, term): n=1 single words,
-- n=2/3 two- and three-word phrases built only inside one sentence or line
-- (never across a boundary). `count` is the number of occurrences of the
-- term in that source of that message — the ranking's occurrence figure —
-- while COUNT(DISTINCT message_id) yields the unique matching messages, so
-- the two are always reported apart. `stop` is a transparent presentation
-- flag: stopwords (and one-character tokens) never alter a topic definition
-- — topic keywords match the stored terms verbatim — they only keep the
-- frequency rankings meaningful.
-- WITHOUT ROWID stores each row inside the primary-key B-tree itself instead
-- of keeping a separate rowid heap plus a duplicate primary-key index: every
-- term text is then stored three times (table key, term index, rank index)
-- rather than five, which measured ~4x smaller for the same rows. Lookups by
-- message_id (cascade deletes, partial reparse) are served by the primary
-- key's leading column, so no dedicated message_id index is needed.
CREATE TABLE IF NOT EXISTS topic_terms (
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    n INTEGER NOT NULL,
    src TEXT NOT NULL,        -- 'subject' | 'body'
    term TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 1,
    stop INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (message_id, n, src, term)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_topic_terms_rank ON topic_terms(n, src, term);
CREATE INDEX IF NOT EXISTS idx_topic_terms_term ON topic_terms(term);
"""

# FTS5 full-text index over the normalized search representation of every
# message (additive: existing 1.0/1.1.0 archives are migrated in place).
# search_fts stores its own content, so triggers keep it in sync with plain
# rowid deletes (the special 'delete' INSERT form only applies to
# contentless/external-content tables and would raise "SQL logic error").
FTS_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
    norm, tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS messages_fts_ai AFTER INSERT ON messages BEGIN
    INSERT INTO search_fts(rowid, norm) VALUES (new.id, new.search_all);
END;
CREATE TRIGGER IF NOT EXISTS messages_fts_ad AFTER DELETE ON messages BEGIN
    DELETE FROM search_fts WHERE rowid = old.id;
END;
CREATE TRIGGER IF NOT EXISTS messages_fts_au AFTER UPDATE ON messages BEGIN
    DELETE FROM search_fts WHERE rowid = old.id;
    INSERT INTO search_fts(rowid, norm) VALUES (new.id, new.search_all);
END;
"""

_PERSIAN_MAP = str.maketrans({
    "ي": "ی", "ى": "ی", "ك": "ک",
    "أ": "ا", "إ": "ا", "ؤ": "و", "ئ": "ی",
})


def normalize_text(value: str) -> str:
    """Normalize text for search (Persian variants + case folding).

    Control characters are removed because a NUL byte inside a stored value
    breaks SQLite LIKE matching for the entire string.
    """
    if not value:
        return ""
    text = value.translate(_PERSIAN_MAP).casefold()
    return _CONTROL_RE.sub("", text)


def normalize_name(value: str) -> str:
    """Normalize a user-chosen tag/collection/saved-search name.

    NFKC folds presentation forms and ligatures, the Persian map unifies
    ي/ك variants, case folding handles English, and whitespace collapse
    treats ' Work ', 'work' and 'WORK' — and their Persian counterparts —
    as the same name, so the unique index catches duplicates no matter how
    they were typed. Returns '' for an empty name.
    """
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).translate(_PERSIAN_MAP)
    return " ".join(_CONTROL_RE.sub(" ", text.casefold()).split())


# Word tokens for the topic term filters: letters and digits (Unicode —
# Persian/Arabic script included), underscore NOT a word character, exactly
# the tokenization the term index builds with (topics.py). The drill-down of
# one frequency row uses it to derive the n-gram length of the drilled term,
# so the drilled message set is exactly the set the row counted.
_TERM_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


# Restrained tag color palette (shared with the frontend). An empty or
# unknown color falls back to neutral gray; color is never the only cue —
# every tag always carries its name next to the dot.
TAG_COLORS = frozenset({
    "gray", "red", "orange", "amber", "green", "teal", "blue", "purple",
})

# Maximum length of one private note: the field is a plain-text memo, and
# the cap keeps a stray paste from writing megabytes through the bridge.
NOTE_MAX = 8000


def tag_color(value: str) -> str:
    return value if value in TAG_COLORS else "gray"


def local_time(ts):
    """The operating-system local time of one epoch second.

    This is the *single seam* through which every analytics figure converts
    UTC storage timestamps to local wall-clock time. SQLite user functions
    (an_dow / an_hour / an_day, registered by ArchiveDB) call it too, so the
    bucket keys of the SQL aggregates and the day boundaries of the scope
    always use one identical definition of local time — the one the
    operating system owns, DST included. Tests substitute a DST-observing
    zone here to verify the repeated and skipped local hours on Windows,
    where the process timezone cannot itself be switched.
    """
    return time.localtime(int(ts))


def _sql_local_dow(ts):
    """SQLite day-of-week (matches %w): 0 = Sunday … 6 = Saturday.

    NULL in, NULL out: aggregates skip undated rows, so the function must
    never raise on one.
    """
    if ts is None:
        return None
    return (local_time(ts).tm_wday + 1) % 7


def _sql_local_hour(ts):
    """SQLite hour of the local day: 0 … 23."""
    if ts is None:
        return None
    return local_time(ts).tm_hour


def _sql_local_day(ts):
    """Local day as 'YYYY-MM-DD' (matches strftime('%Y-%m-%d', 'localtime'))."""
    if ts is None:
        return None
    return time.strftime("%Y-%m-%d", local_time(ts))


def _sql_local_stamp(ts):
    """Local timestamp 'YYYY-MM-DD HH:MM:SS' (the seam of local_time)."""
    if ts is None:
        return None
    return time.strftime("%Y-%m-%d %H:%M:%S", local_time(ts))


def _sql_ext(value):
    """Lower-case extension of one filename, '' when it carries none."""
    name = os.path.basename(str(value or "").replace("\\", "/"))
    ext = os.path.splitext(name)[1]
    return ext.lstrip(".").lower() if ext else ""


def _sql_jalali_bucket(day, granularity):
    """SQLite Jalali bucket of one local 'YYYY-MM-DD': 'jYYYY', 'jYYYY-MM'
    or 'jYYYY-MM-DD' ('' for an undated/invalid row).

    Persian activity charts aggregate by the actual Jalali calendar instead
    of relabeling Gregorian buckets with Persian month names. The keys are
    zero-padded, so SQL ORDER BY stays chronological.
    """
    if not day:
        return None
    return jalali.jalali_bucket(str(day), granularity or "month")


_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def utc_now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def safe_filename(name: str, fallback: str = "file") -> str:
    """Strip characters that are invalid in Windows paths."""
    if not name:
        return fallback
    name = os.path.basename(name.replace("\\", "/"))
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name[:180] or fallback


def attachment_physical_name(index: int, content_hash: str, filename: str = "",
                             mime_type: str = "") -> str:
    """Short, unique, filesystem-safe physical name for one attachment file.

    The original readable name is kept in the archive metadata; only the
    stored payload file uses this compact deterministic name. This keeps
    every attachment path far below the Windows MAX_PATH limit even when a
    sender handed over a very long, percent-encoded or non-Latin filename,
    and prevents collisions between attachments.
    """
    ext = os.path.splitext(filename or "")[1].lstrip(".")
    if not ext and mime_type:
        ext = mime_type.split("/")[-1] or ""
    ext = re.sub(r"[^A-Za-z0-9]", "", ext)[:12].lower()
    return "%03d-%s%s" % (index, content_hash[16:28],
                          ("." + ext) if ext else "")


# ArchiveDB setup (schema, migration, index build) is serialized per database
# file: the frontend can open the same archive concurrently from parallel
# bridge calls, and SQLite refuses a journal-mode change while another
# connection is setting the database up for the first time.
_setup_locks_guard = threading.Lock()
_setup_locks = {}


def _setup_lock_for(path: str) -> threading.Lock:
    with _setup_locks_guard:
        lock = _setup_locks.get(path)
        if lock is None:
            lock = threading.Lock()
            _setup_locks[path] = lock
        return lock


class ArchiveDB:
    """Thin SQLite wrapper. One instance per thread."""

    def __init__(self, path: str = None):
        self.path = path or config.get_legacy_db_path()
        self._lock = threading.Lock()
        setup_lock = _setup_lock_for(self.path)
        with setup_lock:
            self.conn = sqlite3.connect(self.path, check_same_thread=False,
                                        timeout=30.0)
            self.conn.row_factory = sqlite3.Row
            try:
                self.conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass  # already in WAL mode, or another connection owns it
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            # Local-time conversion for the analytics aggregates: the seam
            # of storage.local_time, exposed to SQL so bucket keys, peek
            # hours and drill-down predicates share one OS-owned (DST-aware)
            # definition of local time with the Python scope windows.
            self.conn.create_function("an_dow", 1, _sql_local_dow)
            self.conn.create_function("an_hour", 1, _sql_local_hour)
            self.conn.create_function("an_day", 1, _sql_local_day)
            self.conn.create_function("an_local", 1, _sql_local_stamp)
            self.conn.create_function("an_ext", 1, _sql_ext)
            # Jalali activity buckets for the Persian interface: one shared
            # conversion (jalali.py) so SQL buckets, Excel labels and the
            # workspace charts can never disagree about a Jalali month.
            self.conn.create_function("an_jbucket", 2, _sql_jalali_bucket)
            with self._lock:
                # Additive column migration for archives created before this
                # schema revision. SCHEMA below creates the thread-linkage and
                # topic indexes (idx_messages_msgid_link and friends) on the
                # columns it declares for a NEW database, so on an archive
                # built by an earlier MailDaan those columns must be added
                # BEFORE executescript(SCHEMA) runs, or the index creation
                # fails with "no such column" and the archive cannot be
                # opened at all. Every step is a guarded ALTER TABLE ADD
                # COLUMN: nothing is ever dropped or rewritten.
                self._ensure_message_columns()
                self.conn.executescript(SCHEMA)
                self.conn.commit()
                # In-place upgrade of archives built before this fix: the
                # partial message-id linkage index degrades the correlated
                # anti-join of the thread coverage (and the reply pairing)
                # to one full table scan per scoped message, because SQLite
                # cannot use a partial index when the lookup value comes
                # from a correlated outer row. Detected by the partial
                # predicate in the recorded index SQL; once upgraded the
                # check finds nothing to do.
                partial = self.conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'index' "
                    "AND name = 'idx_messages_msgid_link' "
                    "AND sql LIKE '%WHERE%'").fetchone()
                if partial:
                    self.conn.execute("DROP INDEX idx_messages_msgid_link")
                    self.conn.execute(
                        "CREATE INDEX idx_messages_msgid_link "
                        "ON messages(msgid_norm)")
                    self.conn.commit()
            self._fts_ok = self._setup_search_index()

    def _ensure_message_columns(self):
        """Additive column migration for the messages table.

        Adds every column a newer MailDaan declares but an older archive
        lacks. Each step is a guarded ALTER TABLE ADD COLUMN; nothing is ever
        dropped or rewritten, and existing rows keep their values (the new
        columns stay NULL or take their declared DEFAULT). Called from
        __init__ BEFORE executescript(SCHEMA), because SCHEMA creates indexes
        on these columns and would fail on an archive built before they
        existed. Idempotent: on a current (or freshly created) archive every
        guard finds nothing to do.
        """
        tables = {row["name"] for row in
                  self.conn.execute(
                      "SELECT name FROM sqlite_master WHERE type='table'")}
        if "messages" not in tables:
            # Fresh database: executescript(SCHEMA) creates the messages
            # table with every current column at once. Nothing to add.
            return
        cols = {row["name"] for row in
                self.conn.execute("PRAGMA table_info(messages)")}
        if "search_all" not in cols:
            self.conn.execute(
                "ALTER TABLE messages ADD COLUMN search_all TEXT")
        if "complete" not in cols:
            self.conn.execute(
                "ALTER TABLE messages ADD COLUMN complete INTEGER NOT NULL DEFAULT 1")
        # Additive thread-linkage columns (conversation analytics):
        # NULL until processed, '' when processed without linkage.
        # Existing archives are upgraded in place; the values for
        # messages already stored are filled later by the resumable
        # extractor of threads.py (never by a full rewrite here).
        for column in ("msgid_norm", "in_reply_to", "ref_tail",
                       "thread_root", "thread_status"):
            if column not in cols:
                self.conn.execute(
                    f"ALTER TABLE messages ADD COLUMN {column} TEXT")
        if "thread_attempts" not in cols:
            self.conn.execute(
                "ALTER TABLE messages ADD COLUMN thread_attempts "
                "INTEGER NOT NULL DEFAULT 0")
        # Topic term-index lifecycle (topic insights): NULL while the
        # message is still pending (never indexed); 'ok' once both
        # the subject and the body carried text; 'subject_only' or
        # 'body_only' when exactly one source did; 'empty' when the
        # message has no textual evidence at all. Existing archives
        # are upgraded in place; their rows stay pending and the
        # resumable extractor of topics.py fills them on demand.
        if "topic_index" not in cols:
            self.conn.execute(
                "ALTER TABLE messages ADD COLUMN topic_index TEXT")

    def _setup_search_index(self) -> bool:
        """Additive 1.1.1 search migration: search_all column + FTS5 index.

        Existing archives are upgraded in place; rows missing the normalized
        search text are backfilled in batches and the FTS index is
        synchronized once. Never deletes or rewrites user message data.
        """
        with self._lock:
            try:
                self._ensure_message_columns()
                fts_ok = True
                try:
                    self.conn.executescript(FTS_SQL)
                except sqlite3.OperationalError:
                    fts_ok = False  # SQLite build without FTS5: LIKE still works
                self.conn.commit()
                if fts_ok:
                    (missing,) = self.conn.execute(
                        "SELECT COUNT(*) FROM messages WHERE search_all IS NULL"
                    ).fetchone()
                    if missing:
                        self._backfill_search_all()
                    (n_msgs,) = self.conn.execute(
                        "SELECT COUNT(*) FROM messages").fetchone()
                    (n_fts,) = self.conn.execute(
                        "SELECT COUNT(*) FROM search_fts").fetchone()
                    if n_fts != n_msgs:
                        self.conn.execute("DELETE FROM search_fts")
                        self.conn.execute(
                            "INSERT INTO search_fts(rowid, norm) "
                            "SELECT id, search_all FROM messages "
                            "WHERE search_all IS NOT NULL")
                    self.conn.commit()
                return fts_ok
            except sqlite3.OperationalError:
                return False

    def _backfill_search_all(self) -> None:
        """Recompute the normalized search text for pre-1.1.1 rows."""
        while True:
            rows = self.conn.execute(
                "SELECT id, sender_name, sender_email, subject, plain_body "
                "FROM messages WHERE search_all IS NULL ORDER BY id LIMIT 500"
            ).fetchall()
            if not rows:
                break
            ids = [row["id"] for row in rows]
            placeholders = ",".join("?" * len(ids))
            recs = self.conn.execute(
                f"SELECT message_id, name, email FROM recipients "
                f"WHERE message_id IN ({placeholders})", ids).fetchall()
            by_msg = {}
            for rec in recs:
                by_msg.setdefault(rec["message_id"], []).append(
                    {"name": rec["name"], "email": rec["email"]})
            for row in rows:
                text = search.message_search_text({
                    "sender_name": row["sender_name"],
                    "sender_email": row["sender_email"],
                    "subject": row["subject"],
                    "plain_body": row["plain_body"],
                    "recipients": by_msg.get(row["id"], []),
                })
                self.conn.execute(
                    "UPDATE messages SET search_all=? WHERE id=?",
                    (text, row["id"]))
            self.conn.commit()

    def close(self) -> None:
        try:
            self.conn.commit()
        except Exception:
            pass
        try:
            self.conn.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    # ---------------------------------------------------------------- folders

    def upsert_folder(self, imap_name: str, display_name: str, uidvalidity: int):
        with self._lock:
            row = self.conn.execute(
                "SELECT id, uidvalidity, last_completed_uid FROM folders WHERE imap_name=?",
                (imap_name,)).fetchone()
            if row:
                if row["uidvalidity"] != uidvalidity:
                    # UIDVALIDITY changed: reset checkpoint, keep archived rows.
                    self.conn.execute(
                        "UPDATE folders SET uidvalidity=?, last_completed_uid=0, has_error=0 "
                        "WHERE id=?", (uidvalidity, row["id"]))
                    # Tombstones and failure records of the old UIDVALIDITY no
                    # longer identify any message: drop them so they can never
                    # suppress or resurrect unrelated UIDs of the new epoch.
                    self.conn.execute(
                        "DELETE FROM deleted_uids WHERE folder_id=? AND uidvalidity<>?",
                        (row["id"], uidvalidity))
                    self.conn.execute(
                        "DELETE FROM sync_failures WHERE folder_id=? AND uidvalidity<>?",
                        (row["id"], uidvalidity))
                return row["id"]
            cur = self.conn.execute(
                "INSERT INTO folders (imap_name, display_name, uidvalidity) VALUES (?,?,?)",
                (imap_name, display_name, uidvalidity))
            self.conn.commit()
            return cur.lastrowid

    def get_folder_checkpoints(self):
        with self._lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT id, imap_name, display_name, uidvalidity, last_completed_uid, "
                "known_count, has_error FROM folders").fetchall()]

    def reset_folder_checkpoint(self, folder_id: int):
        with self._lock:
            self.conn.execute(
                "UPDATE folders SET last_completed_uid=0 WHERE id=?", (folder_id,))
            self.conn.commit()

    def set_folder_error(self, folder_id: int, has_error: bool):
        with self._lock:
            self.conn.execute("UPDATE folders SET has_error=? WHERE id=?",
                              (1 if has_error else 0, folder_id))
            self.conn.commit()

    # ------------------------------------------------- tombstones & failures

    def _folder_uidvalidity(self, folder_id: int) -> int:
        row = self.conn.execute(
            "SELECT uidvalidity FROM folders WHERE id=?", (folder_id,)).fetchone()
        return int(row["uidvalidity"]) if row else 0

    def mark_uid_deleted(self, folder_id: int, uid: int) -> None:
        """Remember an intentionally deleted message so a later ordinary
        synchronization does not silently download it again. The record is
        scoped to the folder's current UIDVALIDITY."""
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO deleted_uids (folder_id, uid, uidvalidity, deleted_at) "
                "SELECT ?, ?, uidvalidity, ? FROM folders WHERE id=?",
                (folder_id, uid, utc_now_iso(), folder_id))
            self.conn.commit()

    def deleted_uids_for(self, folder_id: int) -> set:
        """UIDs to skip during synchronization (intentional local deletions
        that belong to the folder's current UIDVALIDITY epoch)."""
        with self._lock:
            if self.conn.execute(
                    "SELECT 1 FROM deleted_uids WHERE folder_id=? LIMIT 1",
                    (folder_id,)).fetchone() is None:
                return set()
            uv = self._folder_uidvalidity(folder_id)
            return {r["uid"] for r in self.conn.execute(
                "SELECT uid FROM deleted_uids WHERE folder_id=? AND uidvalidity=?",
                (folder_id, uv))}

    def record_sync_failure(self, folder_id: int, uid: int, uidvalidity: int,
                            reason: str) -> None:
        """Record (or re-count) a per-message failure.

        Failed UIDs stay eligible for the next synchronization even when the
        folder checkpoint has already advanced past them; this table is the
        counterpart that keeps them visible."""
        with self._lock:
            self.conn.execute(
                "INSERT INTO sync_failures (folder_id, uid, uidvalidity, reason, "
                "  attempts, last_attempt) VALUES (?,?,?,?,1,?) "
                "ON CONFLICT(folder_id, uid) DO UPDATE SET "
                "  uidvalidity=excluded.uidvalidity, reason=excluded.reason, "
                "  attempts=attempts+1, last_attempt=excluded.last_attempt",
                (folder_id, uid, uidvalidity, reason, utc_now_iso()))
            self.conn.commit()

    def clear_sync_failure(self, folder_id: int, uid: int) -> None:
        with self._lock:
            self.conn.execute(
                "DELETE FROM sync_failures WHERE folder_id=? AND uid=?",
                (folder_id, uid))
            self.conn.commit()

    def sync_failures_for(self, folder_id: int) -> set:
        """UIDs that failed during an earlier run and must be retried
        (restricted to the folder's current UIDVALIDITY epoch)."""
        with self._lock:
            uv = self._folder_uidvalidity(folder_id)
            return {r["uid"] for r in self.conn.execute(
                "SELECT uid FROM sync_failures WHERE folder_id=? AND uidvalidity=?",
                (folder_id, uv))}

    def failed_uid_count(self) -> int:
        with self._lock:
            return self.conn.execute(
                "SELECT COUNT(*) FROM sync_failures").fetchone()[0]

    # ------------------------------------------------------ local deletion

    def delete_messages(self, message_ids, folder_id: int = None) -> dict:
        """Delete message rows from the local archive and report their files.

        Tombstones are recorded for every removed (folder, uid) membership so
        an ordinary synchronization does not restore a message the user
        deliberately deleted locally. When ``folder_id`` is given, only that
        folder's membership is removed; the message row, its EML and its
        attachments survive while another folder still references it, so a
        legitimate copy of the same email is never removed.

        Returns the EML/attachment relpaths whose payload files became
        unreferenced; the caller removes the files themselves.
        """
        if not message_ids:
            return {"messages": 0, "memberships": 0, "attachments": 0, "files": []}
        ids = [int(i) for i in message_ids if i is not None]
        placeholders = ",".join("?" * len(ids))
        with self._lock:
            links = [dict(r) for r in self.conn.execute(
                f"SELECT message_id, folder_id, uid FROM message_folders "
                f"WHERE message_id IN ({placeholders})", ids)]
            msgs = {r["id"]: dict(r) for r in self.conn.execute(
                f"SELECT id, content_hash, eml_relpath FROM messages WHERE id IN ({placeholders})",
                ids)}
            removed_links = [lk for lk in links
                             if folder_id is None or lk["folder_id"] == int(folder_id)]
            for lk in removed_links:
                uv = self._folder_uidvalidity(lk["folder_id"])
                self.conn.execute(
                    "INSERT OR REPLACE INTO deleted_uids (folder_id, uid, uidvalidity, deleted_at) "
                    "VALUES (?,?,?,?)",
                    (lk["folder_id"], lk["uid"], uv, utc_now_iso()))
            if removed_links:
                self.conn.execute(
                    f"DELETE FROM message_folders WHERE message_id IN ({placeholders})"
                    + (" AND folder_id=?" if folder_id is not None else ""),
                    ids + ([int(folder_id)] if folder_id is not None else []))
            # A message row is only removed once no folder references it.
            survivor_rows = self.conn.execute(
                f"SELECT DISTINCT message_id FROM message_folders "
                f"WHERE message_id IN ({placeholders})", ids).fetchall()
            survivors = {r["message_id"] for r in survivor_rows}
            doomed = [i for i in ids if i in msgs and i not in survivors]
            files = []
            attachments = 0
            if doomed:
                doomp = ",".join("?" * len(doomed))
                for mid in doomed:
                    files.append(msgs[mid]["eml_relpath"])
                att_rows = self.conn.execute(
                    f"SELECT message_id, relpath FROM attachments "
                    f"WHERE message_id IN ({doomp})", doomed).fetchall()
                attachments = len(att_rows)
                files.extend(r["relpath"] for r in att_rows if r["relpath"])
                self.conn.execute(
                    f"DELETE FROM recipients WHERE message_id IN ({doomp})", doomed)
                self.conn.execute(
                    f"DELETE FROM attachments WHERE message_id IN ({doomp})", doomed)
                self.conn.execute(
                    f"DELETE FROM messages WHERE id IN ({doomp})", doomed)
            self.conn.commit()
        return {"messages": len(doomed), "memberships": len(removed_links),
                "attachments": attachments, "files": files}

    def referenced_attachment_paths(self, relpaths: list) -> set:
        """Subset of relpaths still referenced by at least one attachment row.

        Files referenced by a surviving message are never deleted."""
        if not relpaths:
            return set()
        with self._lock:
            marks = ",".join("?" * len(relpaths))
            return {r["relpath"] for r in self.conn.execute(
                f"SELECT DISTINCT relpath FROM attachments WHERE relpath IN ({marks})",
                list(relpaths))}

    # ------------------------------------------------------------- ingestion

    def message_hash_exists(self, content_hash: str) -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM messages WHERE content_hash=?", (content_hash,)).fetchone()
            return row is not None

    def add_folder_link(self, message_id: int, folder_id: int, uid: int):
        with self._lock:
            self.conn.execute(
                "INSERT OR IGNORE INTO message_folders (message_id, folder_id, uid) VALUES (?,?,?)",
                (message_id, folder_id, uid))
            self.conn.commit()

    def folder_has_uid(self, folder_id: int, uid: int) -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM message_folders WHERE folder_id=? AND uid=?", (folder_id, uid)
            ).fetchone()
            return row is not None

    def insert_message(self, msg: dict, folder_id: int, uid: int) -> bool:
        """Insert a parsed message. Returns True when a new row was created."""
        with self._lock:
            existing = self.conn.execute(
                "SELECT id FROM messages WHERE content_hash=?", (msg["content_hash"],)).fetchone()
            if existing:
                self.conn.execute(
                    "INSERT OR IGNORE INTO message_folders (message_id, folder_id, uid) "
                    "VALUES (?,?,?)", (existing["id"], folder_id, uid))
                self.conn.execute(
                    "UPDATE folders SET known_count = known_count + 1 WHERE id=?", (folder_id,))
                self.conn.commit()
                return False
            search_norm = msg.get("search_norm") or normalize_text(" \n ".join(
                str(msg.get(k) or "") for k in
                ("sender_name", "sender_email", "subject", "plain_body")))
            search_all = msg.get("search_all") or search.message_search_text(msg)
            # Linkage columns are only ever written for a row that has
            # actually been inspected (synchronization parses the headers
            # itself); a caller that provides none leaves the row pending
            # (NULL) for the background thread extractor instead of falsely
            # marking it 'inspected without linkage'.
            inspected = msg.get("msgid_norm") is not None
            cur = self.conn.execute(
                """INSERT INTO messages
                   (content_hash, message_id, msgid_norm, in_reply_to, ref_tail,
                    thread_root, thread_status, date_utc, date_ts, sender_name,
                    sender_email, subject, plain_body, html_body, search_norm,
                    search_all, size, eml_relpath, created_at, complete)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (msg["content_hash"], msg["message_id"],
                 msg.get("msgid_norm"), msg.get("in_reply_to"),
                 msg.get("ref_tail"), msg.get("thread_root"),
                 "ok" if inspected else None,
                 msg["date_utc"], msg["date_ts"],
                 msg["sender_name"], msg["sender_email"],
                 msg["subject"], msg["plain_body"], msg["html_body"], search_norm,
                 search_all, msg["size"], msg["eml_relpath"], utc_now_iso(),
                 1 if msg.get("complete", True) else 0))
            message_id = cur.lastrowid
            self.conn.execute(
                "INSERT OR IGNORE INTO message_folders (message_id, folder_id, uid) VALUES (?,?,?)",
                (message_id, folder_id, uid))
            self.conn.execute(
                "UPDATE folders SET known_count = known_count + 1 WHERE id=?", (folder_id,))
            for rec in msg.get("recipients", []):
                self.conn.execute(
                    "INSERT INTO recipients (message_id, rtype, name, email) VALUES (?,?,?,?)",
                    (message_id, rec["type"], rec["name"], rec["email"]))
            for att in msg.get("attachments", []):
                self.conn.execute(
                    "INSERT INTO attachments (message_id, filename, filename_safe, size, "
                    "mime_type, relpath) VALUES (?,?,?,?,?,?)",
                    (message_id, att["filename"], att["filename_safe"], att["size"],
                     att["mime_type"], att["relpath"]))
            self._update_contacts(msg)
            self.conn.commit()
            return True

    def complete_message(self, partial_msg_id: int, msg: dict) -> bool:
        """Upgrade a partial (no-attachment) message row with the full data.

        Returns True when the row was upgraded, False when a complete row with
        the same content_hash already exists (the partial row is dropped to
        avoid duplicates). Existing full EML files are never overwritten.
        """
        with self._lock:
            existing = self.conn.execute(
                "SELECT id FROM messages WHERE content_hash=? AND complete=1",
                (msg["content_hash"],)).fetchone()
            if existing:
                # The partial row is dropped, so its local organization
                # metadata (tags, collections, star, note) moves to the
                # surviving complete row instead of dying with it. Must run
                # inside this lock: _transfer_message_meta is lock-free.
                self._transfer_message_meta(partial_msg_id, existing["id"])
                self.conn.execute("DELETE FROM messages WHERE id=?", (partial_msg_id,))
                self.conn.commit()
                return False
            self.conn.execute(
                "UPDATE messages SET content_hash=?, eml_relpath=?, size=?, complete=1, "
                "msgid_norm=?, in_reply_to=?, ref_tail=?, thread_root=?, "
                "thread_status='ok' WHERE id=?",
                (msg["content_hash"], msg["eml_relpath"],
                               msg["size"],
                               msg.get("msgid_norm"),
                               msg.get("in_reply_to"),
                               msg.get("ref_tail"),
                               msg.get("thread_root"),
                               partial_msg_id))
            self.conn.execute("DELETE FROM attachments WHERE message_id=?", (partial_msg_id,))
            for att in msg.get("attachments", []):
                self.conn.execute(
                    "INSERT INTO attachments (message_id, filename, filename_safe, size, "
                    "mime_type, relpath) VALUES (?,?,?,?,?,?)",
                    (partial_msg_id, att["filename"], att["filename_safe"], att["size"],
                     att["mime_type"], att["relpath"]))
            self.conn.commit()
            return True

    def _transfer_message_meta(self, from_id: int, to_id: int) -> None:
        """Move local organization metadata to a surviving message row.

        Lock-free internal helper: callers already hold ``self._lock``.
        Memberships merge with INSERT OR IGNORE so the unique constraints
        hold; star is only applied where the survivor has none of its own.
        Notes are also carried over, and when both rows carry a different
        user note the source note is appended instead of dropped.
        """
        self.conn.execute(
            "INSERT OR IGNORE INTO message_tags (message_id, tag_id) "
            "SELECT ?, tag_id FROM message_tags WHERE message_id=?", (to_id, from_id))
        self.conn.execute(
            "INSERT OR IGNORE INTO collection_messages (collection_id, message_id, added_at) "
            "SELECT collection_id, ?, added_at FROM collection_messages WHERE message_id=?",
            (to_id, from_id))
        src = self.conn.execute(
            "SELECT starred, note FROM message_meta WHERE message_id=?",
            (from_id,)).fetchone()
        if not src:
            return
        now = utc_now_iso()
        dst = self.conn.execute(
            "SELECT starred, note FROM message_meta WHERE message_id=?",
            (to_id,)).fetchone()
        if dst is None:
            self.conn.execute(
                "INSERT INTO message_meta (message_id, starred, note, updated_at) "
                "VALUES (?,?,?,?)", (to_id, src["starred"], src["note"], now))
            return
        if not dst["starred"] and src["starred"]:
            self.conn.execute(
                "UPDATE message_meta SET starred=1, updated_at=? WHERE message_id=?",
                (now, to_id))
        src_note = (src["note"] or "").strip()
        dst_note = (dst["note"] or "").strip()
        if src_note and not dst_note:
            self.conn.execute(
                "UPDATE message_meta SET note=?, updated_at=? WHERE message_id=?",
                (src["note"], now, to_id))
        elif src_note and dst_note and src_note != dst_note:
            # Both rows carry a user note. Neither may be dropped silently,
            # so the source note is appended to the survivor's own note.
            merged = (dst["note"] or "").rstrip("\r\n") + "\n\n" + src["note"]
            self.conn.execute(
                "UPDATE message_meta SET note=?, updated_at=? WHERE message_id=?",
                (merged, now, to_id))

    def partial_messages(self):
        """All messages archived without their attachment payloads."""
        with self._lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT id, content_hash FROM messages WHERE complete=0").fetchall()]

    def _update_contacts(self, msg: dict):
        now = msg["date_utc"] or utc_now_iso()
        pairs = []
        if msg.get("sender_email"):
            pairs.append((msg["sender_email"], msg.get("sender_name"), "received", now))
        for rec in msg.get("recipients", []):
            if rec.get("email"):
                pairs.append((rec["email"], rec.get("name"), "sent", now))
        domains = set()
        for email, name, kind, ts in pairs:
            norm = email.strip().lower()
            if "@" not in norm:
                continue
            domain = norm.split("@", 1)[1]
            domains.add((domain, ts))
            col = "received_count" if kind == "received" else "sent_count"
            row = self.conn.execute(
                "SELECT id, first_seen, last_seen FROM contacts WHERE email_norm=?", (norm,)
            ).fetchone()
            if row:
                first = row["first_seen"] if row["first_seen"] and row["first_seen"] < ts else ts
                last = ts if not row["last_seen"] or ts > row["last_seen"] else row["last_seen"]
                self.conn.execute(
                    f"UPDATE contacts SET {col}={col}+1, first_seen=?, last_seen=?, "
                    "display_name=COALESCE(NULLIF(display_name,''), ?) WHERE id=?",
                    (first, last, name or "", row["id"]))
            else:
                self.conn.execute(
                    "INSERT INTO contacts (email_norm, display_name, domain, first_seen, "
                    f"last_seen, {col}) VALUES (?,?,?,?,?,1)",
                    (norm, name or "", domain, ts, ts))
        for domain, ts in domains:
            row = self.conn.execute(
                "SELECT id, first_seen, last_seen FROM organizations WHERE domain=?", (domain,)
            ).fetchone()
            if row:
                first = row["first_seen"] if row["first_seen"] and row["first_seen"] < ts else ts
                last = ts if not row["last_seen"] or ts > row["last_seen"] else row["last_seen"]
                self.conn.execute(
                    "UPDATE organizations SET message_count=message_count+1, first_seen=?, "
                    "last_seen=? WHERE id=?", (first, last, row["id"]))
            else:
                self.conn.execute(
                    "INSERT INTO organizations (domain, first_seen, last_seen, message_count) "
                    "VALUES (?,?,?,1)", (domain, ts, ts))
        # keep organization contact_count in sync
        if domains:
            self.conn.execute(
                """UPDATE organizations SET contact_count=(
                       SELECT COUNT(*) FROM contacts c WHERE c.domain=organizations.domain)""")

    def advance_checkpoint(self, folder_id: int, uid: int):
        """Advance the folder's UID watermark over completed work.

        Called with the highest UID actually completed in a batch. UIDs below
        the watermark that failed are kept eligible for the next
        synchronization by the ``sync_failures`` table, and UIDs the user
        deleted locally are suppressed by ``deleted_uids``; the watermark
        itself is monotonic and only ever moves forward.
        """
        with self._lock:
            self.conn.execute(
                "UPDATE folders SET last_completed_uid=? WHERE id=? AND last_completed_uid<?",
                (uid, folder_id, uid))
            self.conn.commit()

    # -------------------------------------------------------------- querying

    def list_folders(self):
        with self._lock:
            rows = self.conn.execute(
                """SELECT f.id, f.imap_name, f.display_name, f.has_error,
                          (SELECT COUNT(*) FROM message_folders mf WHERE mf.folder_id=f.id) AS count
                   FROM folders f ORDER BY f.imap_name COLLATE NOCASE""").fetchall()
            return [dict(r) for r in rows]

    def _build_where(self, filters: dict, search_fragment=None,
                     own_addresses=None, alias="m"):
        """SQL WHERE fragment (without the keyword) for the message filters.

        ``alias`` is the table alias the generated clauses address; it lets a
        predicate embed a second, independently scoped copy of the same
        filter set — that is how the conversation drill-downs compute their
        group sizes exactly inside the running query instead of
        approximating them.
        """
        a = alias
        clauses, params = [], []
        if filters.get("folder_ids"):
            ids = [int(f) for f in filters["folder_ids"] if f]
            if ids:
                marks = ",".join("?" * len(ids))
                clauses.append(
                    f"{a}.id IN (SELECT message_id FROM message_folders "
                    f"WHERE folder_id IN ({marks}))")
                params.extend(ids)
        if filters.get("folder_id"):
            clauses.append(
                f"{a}.id IN (SELECT message_id FROM message_folders WHERE folder_id=?)")
            params.append(int(filters["folder_id"]))
        if filters.get("date_from"):
            clauses.append(f"{a}.date_ts >= ?")
            params.append(filters["date_from"])
        if filters.get("date_to"):
            clauses.append(f"{a}.date_ts <= ?")
            params.append(filters["date_to"])
        if filters.get("party"):
            clauses.append(
                f"({a}.sender_email LIKE ? OR {a}.sender_name LIKE ? OR EXISTS("
                f"SELECT 1 FROM recipients r WHERE r.message_id={a}.id AND "
                f"(r.email LIKE ? OR r.name LIKE ?)))")
            like = f"%{filters['party'].replace('%', '\\%')}%"
            params.extend([like, like, like, like])
        if search_fragment is not None:
            clauses.append(search_fragment["sql"])
            params.extend(search_fragment["params"])
        elif filters.get("search"):
            norm = normalize_text(filters["search"])
            like = f"%{norm.replace('%', '\\%')}%"
            clauses.append(f"{a}.search_norm LIKE ? ESCAPE '\\'")
            params.append(like)
        # Analytics drill-down predicates. They describe the exact message
        # set behind one analytics number and are never set by the ordinary
        # archive controls. Direction-aware predicates need the account's own
        # addresses to reuse the report direction definition.
        has_entity = ("entity_emails" in filters
                      or "entity_domains" in filters)
        if (filters.get("direction") or filters.get("contact_email") or
                filters.get("external_participants") or
                filters.get("participant_domain") or
                filters.get("exclude_drafts") or has_entity):
            if own_addresses is None:
                raise ValueError(
                    "analytics drill-down filters require the account's "
                    "own addresses")
            expr, expr_params = self._direction_expr(own_addresses, alias=a)
            own = [str(a2).strip().lower()
                   for a2 in own_addresses if a2]
            marks = ",".join("?" * len(own))
            if filters.get("direction") and filters["direction"] != "both":
                # "both" is the analytics default: every scoped message, so
                # it adds no restriction (and must not become an = 'both'
                # predicate, which can never match a computed direction).
                clauses.append(f"({expr}) = ?")
                params += expr_params + [filters["direction"]]
            if filters.get("exclude_drafts"):
                # The scope behind a "drafts excluded" figure: every scoped
                # message except the ones living in a drafts folder.
                clauses.append(f"({expr}) <> 'draft'")
                params += expr_params
            if filters.get("contact_email"):
                email = str(filters["contact_email"]).strip().lower()
                clauses.append(
                    f"(lower({a}.sender_email) = ? OR (EXISTS ("
                    f"SELECT 1 FROM recipients r WHERE r.message_id={a}.id AND "
                    f"lower(r.email) = ?) AND ({expr}) = 'outgoing'))")
                params += [email, email] + expr_params
            if filters.get("external_participants"):
                clauses.append(
                    f"(instr({a}.sender_email, '@') > 0 AND "
                    f"lower({a}.sender_email) NOT IN ({marks}) OR "
                    f"({expr}) = 'outgoing' AND EXISTS ("
                    f"SELECT 1 FROM recipients r WHERE r.message_id={a}.id AND "
                    f"instr(r.email, '@') > 0 AND lower(r.email) NOT IN ({marks})))")
                params += own + expr_params + own
            if filters.get("participant_domain"):
                domain = str(filters["participant_domain"]).strip().lower()
                clauses.append(
                    f"({self._domain_of(a + '.sender_email')} = ? AND "
                    f"lower({a}.sender_email) NOT IN ({marks}) OR "
                    f"({expr}) = 'outgoing' AND EXISTS ("
                    f"SELECT 1 FROM recipients r WHERE r.message_id={a}.id AND "
                    f"{self._domain_of('r.email')} = ? AND "
                    f"lower(r.email) NOT IN ({marks})))")
                params += [domain] + own + expr_params + [domain] + own
            if has_entity:
                # One explicitly defined organization (or an ad-hoc entity
                # set): exactly the messages an entity profile counts, so a
                # profile number and its drilled message list reconcile.
                # Reuses the participant definition of the entity scope:
                # sender-side membership any direction, recipient-side
                # membership only on messages the account actually sent.
                emails = [str(x).strip().lower() for x in
                          filters.get("entity_emails") or [] if str(x).strip()]
                domains = [str(x).strip().lower() for x in
                           filters.get("entity_domains") or []
                           if str(x).strip()]
                if emails or domains:
                    entity_clause, entity_p = self._entity_where(
                        a, expr, expr_params, own, emails, domains)
                    clauses.append(entity_clause)
                    params += entity_p
                else:
                    # An explicitly empty entity set (a freshly created
                    # organization with no stored association yet) matches
                    # nothing — never the whole archive.
                    clauses.append("0")
        # Dateless predicates: neither needs the account's own addresses.
        if filters.get("subject_norm"):
            # One recurring-subject ranking entry of a Contact & Organization
            # profile: the same normalization the ranking uses
            # (lower(trim(subject))), so the drilled message list is exactly
            # the set behind the ranking row. Subject similarity never forms
            # a conversation here — this is a free-text predicate on the
            # recorded subject, nothing more.
            clauses.append(f"lower(trim(COALESCE({a}.subject, ''))) = ?")
            params.append(str(filters["subject_norm"]).strip().lower())
        if filters.get("undated"):
            # Exactly the messages the analytics KPIs count as undated: no
            # parseable stored date (date_ts is written together with the
            # text date, so its absence is the faithful marker).
            clauses.append(f"{a}.date_ts IS NULL")
        if filters.get("local_dow") is not None:
            # One row of the 7x24 activity heatmap: the local weekday
            # (SQLite %w convention, 0 = Sunday) through the same local-time
            # seam that drew the figure.
            clauses.append(f"{a}.date_ts IS NOT NULL AND "
                           f"an_dow({a}.date_ts) = ?")
            params.append(int(filters["local_dow"]))
        if filters.get("local_hour") is not None:
            # One column of the 7x24 activity heatmap: the local hour.
            clauses.append(f"{a}.date_ts IS NOT NULL AND "
                           f"an_hour({a}.date_ts) = ?")
            params.append(int(filters["local_hour"]))
        if filters.get("message_ids"):
            # An exact message set: the two sides of one representative
            # response pair, or the message behind one attachment record.
            ids = [int(i) for i in filters["message_ids"] if i is not None]
            if ids:
                marks = ",".join("?" * len(ids))
                clauses.append(f"{a}.id IN ({marks})")
                params.extend(ids)
            else:
                clauses.append("0")
        if filters.get("attachment_mime"):
            # Messages carrying one attachment of an exact MIME type.
            clauses.append(
                f"EXISTS (SELECT 1 FROM attachments a3 "
                f"WHERE a3.message_id = {a}.id "
                f"AND lower(a3.mime_type) = lower(?))")
            params.append(str(filters["attachment_mime"]))
        if filters.get("attachment_ext"):
            # Messages carrying one attachment of a normalized extension.
            clauses.append(
                f"EXISTS (SELECT 1 FROM attachments a3 "
                f"WHERE a3.message_id = {a}.id "
                f"AND an_ext(COALESCE(NULLIF(a3.filename, ''), "
                f"a3.filename_safe)) = ?)")
            params.append(str(filters["attachment_ext"]).lower())
        if filters.get("has_attachment"):
            clauses.append(
                f"EXISTS (SELECT 1 FROM attachments a3 "
                f"WHERE a3.message_id = {a}.id)")
        if filters.get("topic_id"):
            # One Topic & Market Insights figure: the exact messages behind
            # one topic statistic or ranking row. The predicate re-evaluates
            # the stored topic definition over the term index, so the drilled
            # list and the figure are always the same message set — a
            # definition change flows through both identically.
            clause = self.topic_predicate(filters["topic_id"], alias=a)
            clauses.append(clause[0])
            params += clause[1]
        elif filters.get("topic_ids_both"):
            # The exact overlap row of the comparative analysis: messages
            # matching BOTH topic definitions at once. Two predicates are
            # AND-ed (a message in either set alone is not shared), so the
            # drilled list is exactly the intersection the comparison
            # counted — never an approximation.
            pair = [int(x) for x in filters["topic_ids_both"][:2]]
            for tid in pair:
                clause = self.topic_predicate(tid, alias=a)
                clauses.append(clause[0])
                params += clause[1]
        raw_term = filters.get("topic_term")
        if raw_term and str(raw_term).strip():
            # One word/phrase-frequency row: the exact messages whose
            # indexed terms include the term. The n-gram length is derived
            # from the term itself (one token = single word, more = phrase),
            # so the drilled list is exactly the set behind the ranking row —
            # the same rows the ranking counted with COUNT(DISTINCT).
            norm = normalize_text(str(raw_term)).strip()
            if norm:
                toks = _TERM_TOKEN_RE.findall(norm)
                if toks:
                    term = " ".join(toks)
                    clauses.append(
                        f"EXISTS (SELECT 1 FROM topic_terms t WHERE "
                        f"t.message_id = {a}.id AND t.n = ? AND t.term = ?)")
                    params += [len(toks), term]
        # Local organization filters (Package 03): starred flag, tags and
        # manual collections. A tag list that yields no valid id still
        # constrains to nothing — it must never silently broaden the search
        # (a deleted tag matches no message, by design).
        if filters.get("starred"):
            clauses.append(
                f"EXISTS (SELECT 1 FROM message_meta mm "
                f"WHERE mm.message_id = {a}.id AND mm.starred = 1)")
        if filters.get("tag_ids"):
            ids = [int(t) for t in filters["tag_ids"]
                   if str(t).strip().lstrip("-").isdigit()]
            if ids:
                marks = ",".join("?" * len(ids))
                clauses.append(
                    f"{a}.id IN (SELECT message_id FROM message_tags "
                    f"WHERE tag_id IN ({marks}))")
                params.extend(ids)
            else:
                clauses.append("0")
        if filters.get("collection_id"):
            clauses.append(
                f"{a}.id IN (SELECT message_id FROM collection_messages "
                f"WHERE collection_id=?)")
            params.append(int(filters["collection_id"]))
        # Thread drill-downs (conversation analytics). Everything here works
        # on the normalized linkage columns; each predicate re-applies the
        # *same* filter set to a second alias so the drilled set is exactly
        # the message set behind the analytics figure, never an
        # approximation over the whole archive.
        if filters.get("thread_root"):
            # One linked conversation as the extractor reconstructed it.
            clauses.append(f"{a}.thread_root = ?")
            params.append(str(filters["thread_root"]))
        if filters.get("in_conversation"):
            # A message belongs to a *confirmed* conversation when at least
            # one other message of the same scope shares its recorded thread
            # root — with the same ambiguity rule as every conversation
            # figure: a root or Message-ID contested by a distinct content
            # never forms a drilled group, so the opened set is exactly the
            # set behind the conversation metrics.
            inner = {k: v for k, v in filters.items()
                     if k != "in_conversation"}
            inner_fragment, _ = self._search_fragment(
                str(inner.get("search") or ""), suggest=False, alias="m2")
            inner_where, inner_params = self._build_where(
                inner, inner_fragment, own_addresses=own_addresses,
                alias="m2")
            cond = inner_where[len("WHERE "):] if inner_where else ""
            group_sql = ("SELECT m2.thread_root FROM messages m2 "
                         + (("WHERE " + cond + " AND ")
                            if cond else "WHERE ")
                         + self._confirmed_thread_where("m2")
                         + " GROUP BY m2.thread_root HAVING COUNT(*) >= 2")
            clauses.append(
                f"({a}.thread_root <> '' AND {a}.thread_root IN ({group_sql}) "
                f"AND {a}.thread_root NOT IN ({self.CONTESTED_MSGIDS}) "
                f"AND {a}.msgid_norm NOT IN ({self.CONTESTED_MSGIDS}))")
            params = params + inner_params
        if (filters.get("is_reply") or filters.get("reply_latency")
                or filters.get("reply_side")):
            # A message is a *verified reply* when it is the response side
            # of one verified header-linked pair — exactly the pairing
            # policy of analytics_reply_pairs, re-derived in SQL so the
            # drilled set is precisely the set behind the response figure.
            # The origin (answered message) carries the shared scope; the
            # reply is searched over the whole archive because a reply to
            # a message at the end of the window legitimately arrives
            # after it. Ambiguous references (one Message-ID claimed by
            # distinct contents) are never resolved by a row-id guess, and
            # only the first qualifying response per source counts.
            if own_addresses is None:
                raise ValueError(
                    "response drill-down filters require the account's "
                    "own addresses")
            pairkey = self._thread_pair_key(a)
            self._materialize_reply_pairs(filters, own_addresses)
            latency = {
                "lt1h": (0, 3600), "1to24h": (3600, 86400),
                "1to7d": (86400, 604800), "gt7d": (604800, None),
            }.get(str(filters.get("reply_latency") or ""))
            parts = ["p.delta >= 0"]
            if latency:
                lo, hi = latency
                parts.append(f"p.delta >= {int(lo)}")
                if hi is not None:
                    parts.append(f"p.delta < {int(hi)}")
            side = str(filters.get("reply_side") or "")
            if side in ("yours", "theirs"):
                if side == "yours":
                    parts.append("p.odir = 'incoming' AND p.rdir = 'outgoing'")
                else:
                    parts.append("p.odir = 'outgoing' AND p.rdir = 'incoming'")
            clauses.append(
                f"({pairkey} <> '' AND {a}.id IN ("
                "SELECT reply_id FROM temp.mda_reply_pairs p "
                f"WHERE p.ref = {pairkey} AND "
                + " AND ".join(parts) + "))")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        return where, params

    def _materialize_reply_pairs(self, filters, own_addresses):
        """temp.mda_reply_pairs — one row per verified pair of one scope.

        Mirrors the pairing policy of :meth:`analytics_replies` in SQL for
        the drill-down path: see that method for the full definition. The
        result is cached on the connection for one identical filter set, so
        the count and the page of one drill-down share one materialization.
        """
        own = [str(a2).strip().lower()
               for a2 in (own_addresses or []) if a2]
        inner = {k: v for k, v in filters.items()
                 if k not in ("is_reply", "reply_latency", "reply_side")}
        # The materialization depends on the origin-side filters only: the
        # reply-side refinements (latency band, side) select from the same
        # pair table, so one set of pairs serves the count and the page.
        signature = (tuple(sorted((str(k), repr(v))
                                  for k, v in inner.items())), tuple(own))
        if getattr(self, "_reply_pairs_cache", None) == signature:
            return
        inner_fragment, _ = self._search_fragment(
            str(inner.get("search") or ""), suggest=False, alias="mx")
        inner_where, inner_params = self._build_where(
            inner, inner_fragment, own_addresses=own_addresses, alias="mx")
        cond = inner_where[len("WHERE "):] if inner_where else ""
        r_expr, r_params = self._direction_expr(own, alias="r")
        o_expr, o_params = self._direction_expr(own, alias="mx")
        own_marks = ",".join("?" * len(own)) if own else ""
        own_in = (f"lower(r.sender_email) IN ({own_marks})" if own
                  else "0")
        responder = (f"({own_in} OR EXISTS ("
                     "SELECT 1 FROM recipients rc "
                     "WHERE rc.message_id = q.oid "
                     "AND lower(rc.email) = lower(r.sender_email)))")
        # The origin side: scoped, dated, carrying exactly one distinct
        # content for its Message-ID (content-identical duplicates are one
        # message; a genuine conflict keeps every pair unconfirmed).
        origin = (
            "SELECT mx.id AS oid, mx.msgid_norm AS omid, mx.date_ts AS ots, "
            "lower(mx.sender_email) AS osender, "
            f"({o_expr}) AS odir "
            "FROM messages mx "
            "WHERE mx.msgid_norm <> '' "
            + ("AND " + cond + " " if cond else "")
            + "AND mx.date_ts IS NOT NULL "
            "AND (SELECT COUNT(DISTINCT o2.content_hash) FROM messages o2 "
            "WHERE o2.msgid_norm = mx.msgid_norm) = 1")
        branches = []
        for ref_col in ("r.in_reply_to", "r.ref_tail"):
            guard = ("r.in_reply_to <> ''" if ref_col == "r.in_reply_to"
                     else "r.in_reply_to = '' AND r.ref_tail <> ''")
            branches.append(
                f"SELECT r.id AS rid, r.date_ts AS rts, "
                f"lower(r.sender_email) AS rsender, "
                f"q.omid AS ref, q.oid AS oid, q.ots AS ots, q.osender AS "
                f"osender, q.odir AS odir, (r.date_ts - q.ots) AS delta, "
                f"({r_expr}) AS rdir "
                f"FROM messages r JOIN mda_reply_origin q "
                f"ON q.omid = {ref_col} "
                f"WHERE {guard} "
                f"AND r.date_ts IS NOT NULL "
                f"AND lower(r.sender_email) <> q.osender "
                f"AND r.id <> q.oid "
                f"AND {responder}")
        cand = " UNION ALL ".join(branches)
        with self._lock:
            self.conn.execute("DROP TABLE IF EXISTS temp.mda_reply_origin")
            self.conn.execute("DROP TABLE IF EXISTS temp.mda_reply_cand")
            self.conn.execute("DROP TABLE IF EXISTS temp.mda_reply_pairs")
            self.conn.execute(f"CREATE TEMP TABLE mda_reply_origin AS "
                              f"{origin}", o_params + inner_params)
            self.conn.execute("CREATE INDEX mda_reply_origin_omid "
                              "ON mda_reply_origin(omid)")
            self.conn.execute(f"CREATE TEMP TABLE mda_reply_cand AS {cand}",
                              r_params + own + r_params + own)
            self.conn.execute("CREATE INDEX mda_reply_cand_oid "
                              "ON mda_reply_cand(oid, rts, rid)")
            self.conn.execute(
                "CREATE TEMP TABLE mda_reply_pairs AS "
                "SELECT c.oid AS source_id, c.rid AS reply_id, c.ref AS ref, "
                "c.delta AS delta, c.odir AS odir, c.rdir AS rdir "
                f"FROM mda_reply_cand c "
                "WHERE c.delta >= 0 AND c.rdir <> 'draft' AND c.odir <> 'draft' "
                "AND NOT EXISTS ("
                "SELECT 1 FROM mda_reply_cand c2 "
                "WHERE c2.oid = c.oid AND c2.ref = c.ref "
                "AND c2.delta >= 0 AND c2.rdir <> 'draft' "
                "AND c2.odir <> 'draft' "
                "AND (c2.rts < c.rts OR (c2.rts = c.rts AND c2.rid < c.rid)))")
            self.conn.execute("DROP TABLE IF EXISTS temp.mda_reply_origin")
            self.conn.execute("DROP TABLE IF EXISTS temp.mda_reply_cand")
            self.conn.commit()
        self._reply_pairs_cache = signature

    def _search_fragment(self, raw_query: str, suggest: bool = True,
                         alias="m"):
        """Resolve a user search query through the layered search plan."""
        if not raw_query or not raw_query.strip():
            return None, None
        backend = search.SearchBackend(self.conn, self._fts_ok)
        result = search.plan(backend, raw_query, suggest=suggest, alias=alias)
        return result["fragment"], result["suggestion"]

    def count_messages(self, filters: dict, own_addresses=None) -> int:
        where, params = self._build_where(filters, own_addresses=own_addresses)
        with self._lock:
            row = self.conn.execute(
                f"SELECT COUNT(*) AS n FROM messages m {where}", params).fetchone()
            return row["n"] if row else 0

    def search_query(self, filters: dict, sort: str = "newest", page: int = 1,
                     page_size: int = 50, own_addresses=None):
        """Layered message search: count + page + suggestion in one round."""
        suggestion = None
        fragment = None
        raw = filters.get("search") if isinstance(filters, dict) else None
        if raw and str(raw).strip():
            fragment, suggestion = self._search_fragment(str(raw))
        where, params = self._build_where(filters, fragment,
                                          own_addresses=own_addresses)
        sort_map = {
            "newest": "m.date_ts DESC NULLS LAST, m.id DESC",
            "oldest": "m.date_ts ASC NULLS LAST, m.id ASC",
            "sender": "m.sender_name ASC NULLS LAST, m.date_ts DESC",
            "subject": "m.subject ASC NULLS LAST, m.date_ts DESC",
        }
        order = sort_map.get(sort, sort_map["newest"])
        offset = max(0, (page - 1) * page_size)
        with self._lock:
            row = self.conn.execute(
                f"SELECT COUNT(*) AS n FROM messages m {where}", params).fetchone()
            total = row["n"] if row else 0
            sql = f"""SELECT m.id, m.message_id, m.date_utc, m.date_ts, m.sender_name,
                             m.sender_email, m.subject, m.plain_body, m.size,
                             (SELECT COUNT(*) FROM attachments a WHERE a.message_id=m.id) AS att_count,
                             (SELECT GROUP_CONCAT(f.display_name, ', ') FROM message_folders mf
                              JOIN folders f ON f.id=mf.folder_id WHERE mf.message_id=m.id) AS folders,
                             (SELECT mm.starred FROM message_meta mm WHERE mm.message_id=m.id) AS starred,
                             (SELECT mm.note != '' FROM message_meta mm WHERE mm.message_id=m.id) AS has_note
                      FROM messages m {where} ORDER BY {order} LIMIT ? OFFSET ?"""
            rows = self.conn.execute(sql, params + [page_size, offset]).fetchall()
            results = []
            for r in rows:
                d = dict(r)
                if d.get("plain_body"):
                    d["preview"] = d["plain_body"][:160]
                results.append(d)
        return {"total": total, "page": int(page or 1), "rows": results,
                "suggestion": suggestion}

    def query_messages(self, filters: dict, sort: str = "newest", page: int = 1,
                       page_size: int = 50, own_addresses=None):
        where, params = self._build_where(filters,
                                          own_addresses=own_addresses)
        sort_map = {
            "newest": "m.date_ts DESC NULLS LAST, m.id DESC",
            "oldest": "m.date_ts ASC NULLS LAST, m.id ASC",
            "sender": "m.sender_name ASC NULLS LAST, m.date_ts DESC",
            "subject": "m.subject ASC NULLS LAST, m.date_ts DESC",
        }
        order = sort_map.get(sort, sort_map["newest"])
        offset = max(0, (page - 1) * page_size)
        sql = f"""SELECT m.id, m.message_id, m.date_utc, m.date_ts, m.sender_name,
                         m.sender_email, m.subject, m.plain_body, m.size,
                         (SELECT COUNT(*) FROM attachments a WHERE a.message_id=m.id) AS att_count,
                         (SELECT GROUP_CONCAT(f.display_name, ', ') FROM message_folders mf
                          JOIN folders f ON f.id=mf.folder_id WHERE mf.message_id=m.id) AS folders,
                         (SELECT mm.starred FROM message_meta mm WHERE mm.message_id=m.id) AS starred,
                         (SELECT mm.note != '' FROM message_meta mm WHERE mm.message_id=m.id) AS has_note
                  FROM messages m {where} ORDER BY {order} LIMIT ? OFFSET ?"""
        with self._lock:
            rows = self.conn.execute(sql, params + [page_size, offset]).fetchall()
            results = []
            for r in rows:
                d = dict(r)
                if d.get("plain_body"):
                    d["preview"] = d["plain_body"][:160]
                results.append(d)
            return results

    def get_message(self, message_id: int):
        with self._lock:
            row = self.conn.execute(
                """SELECT m.*, (SELECT GROUP_CONCAT(f.display_name, ' | ') FROM message_folders mf
                   JOIN folders f ON f.id=mf.folder_id WHERE mf.message_id=m.id) AS folder_names
                   FROM messages m WHERE m.id=?""", (message_id,)).fetchone()
            if not row:
                return None
            msg = dict(row)
            msg["recipients"] = [dict(r) for r in self.conn.execute(
                "SELECT rtype, name, email FROM recipients WHERE message_id=? ORDER BY rtype",
                (message_id,)).fetchall()]
            msg["attachments"] = [dict(a) for a in self.conn.execute(
                "SELECT id, filename, filename_safe, size, mime_type, relpath "
                "FROM attachments WHERE message_id=?", (message_id,)).fetchall()]
            meta = self.conn.execute(
                "SELECT starred, note FROM message_meta WHERE message_id=?",
                (message_id,)).fetchone()
            msg["starred"] = bool(meta and meta["starred"])
            msg["note"] = (meta["note"] if meta else "") or ""
            msg["tags"] = [dict(r) for r in self.conn.execute(
                "SELECT t.id, t.name, t.color FROM message_tags mt "
                "JOIN tags t ON t.id=mt.tag_id WHERE mt.message_id=? "
                "ORDER BY t.name_norm", (message_id,)).fetchall()]
            msg["complete"] = bool(msg.get("complete", 1))
            return msg

    def message_attachment(self, message_id: int, attachment_id: int):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM attachments WHERE id=? AND message_id=?",
                (attachment_id, message_id)).fetchone()

    def archive_stats(self):
        with self._lock:
            stats = {}
            row = self.conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(size),0) AS size FROM messages").fetchone()
            stats["messages"] = row["n"]
            stats["total_size"] = row["size"]
            stats["contacts"] = self.conn.execute(
                "SELECT COUNT(*) AS n FROM contacts").fetchone()["n"]
            stats["attachments"] = self.conn.execute(
                "SELECT COUNT(*) AS n FROM attachments").fetchone()["n"]
            stats["organizations"] = self.conn.execute(
                "SELECT COUNT(*) AS n FROM organizations").fetchone()["n"]
            stats["folders"] = self.conn.execute(
                "SELECT COUNT(*) AS n FROM folders").fetchone()["n"]
            return stats

    def start_sync_log(self) -> int:
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO sync_log (started_at, status) VALUES (?, 'running')",
                (utc_now_iso(),))
            self.conn.commit()
            return cur.lastrowid

    def finish_sync_log(self, log_id: int, status: str, new_messages: int,
                        deduped: int, errors: int, elapsed: float):
        with self._lock:
            self.conn.execute(
                "UPDATE sync_log SET finished_at=?, status=?, new_messages=?, deduped=?, "
                "errors=?, elapsed_seconds=? WHERE id=?",
                (utc_now_iso(), status, new_messages, deduped, errors, elapsed, log_id))
            self.conn.commit()

    # -------------------------------------------------------- archive health
    #
    # Read-only aggregates for the Archive Health workspace. Everything
    # here is a cheap SQL aggregation over the existing schema — no new
    # table, no persisted hash, nothing written.

    def health_overview(self) -> dict:
        """Archive completeness and storage figures for the overview.

        Counts stay strictly separate: message rows, attachment *records*
        (one per archived message part) and unique physical files, because
        deduplication means records and files never match one to one.
        Unknown values are reported as None, never as a misleading 0.
        """
        with self._lock:
            msgs = self.conn.execute(
                "SELECT COUNT(*) AS n, "
                "SUM(CASE WHEN complete=1 THEN 1 ELSE 0 END) AS complete, "
                "SUM(CASE WHEN complete=0 THEN 1 ELSE 0 END) AS incomplete, "
                "COALESCE(SUM(size),0) AS message_bytes "
                "FROM messages").fetchone()
            atts = self.conn.execute(
                "SELECT COUNT(*) AS n, "
                "SUM(CASE WHEN COALESCE(relpath,'')<>'' THEN 1 ELSE 0 END) "
                "AS available, "
                "SUM(CASE WHEN COALESCE(relpath,'')='' THEN 1 ELSE 0 END) "
                "AS not_downloaded, "
                "COALESCE(SUM(size),0) AS metadata_bytes "
                "FROM attachments").fetchone()
            folders = self.conn.execute(
                "SELECT COUNT(*) AS n, "
                "SUM(CASE WHEN has_error THEN 1 ELSE 0 END) AS with_error "
                "FROM folders").fetchone()
            eml_files = self.conn.execute(
                "SELECT COUNT(DISTINCT eml_relpath) AS n "
                "FROM messages WHERE COALESCE(eml_relpath,'')<>''").fetchone()
            att_files = self.conn.execute(
                "SELECT COUNT(DISTINCT relpath) AS n FROM attachments "
                "WHERE COALESCE(relpath,'')<>''").fetchone()
            last_sync = self.conn.execute(
                "SELECT finished_at, status FROM sync_log "
                "WHERE finished_at IS NOT NULL AND status IN "
                "('completed','incomplete') ORDER BY id DESC LIMIT 1"
            ).fetchone()
            last_run = self.conn.execute(
                "SELECT finished_at, status FROM sync_log "
                "WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
            sync_totals = self.conn.execute(
                "SELECT COUNT(*) AS runs, "
                "SUM(CASE WHEN status IN ('completed','incomplete') "
                "THEN 1 ELSE 0 END) AS ok, "
                "SUM(CASE WHEN status='error' THEN 1 ELSE 0 END) AS failed "
                "FROM sync_log WHERE finished_at IS NOT NULL").fetchone()
            unresolved = self.conn.execute(
                "SELECT COUNT(*) AS n FROM sync_failures sf "
                "JOIN folders f ON f.id=sf.folder_id "
                "WHERE sf.uidvalidity=f.uidvalidity").fetchone()
            return {
                "messages": msgs["n"],
                "messages_complete": msgs["complete"],
                "messages_incomplete": msgs["incomplete"],
                "message_metadata_bytes": msgs["message_bytes"],
                "attachment_records": atts["n"],
                "attachment_records_available": atts["available"],
                "attachment_records_not_downloaded": atts["not_downloaded"],
                "attachment_metadata_bytes": atts["metadata_bytes"],
                "unique_attachment_files": att_files["n"],
                "unique_eml_files": eml_files["n"],
                "folders": folders["n"],
                "folders_with_error": folders["with_error"],
                "sync_runs": sync_totals["runs"],
                "sync_runs_successful": sync_totals["ok"],
                "sync_runs_failed": sync_totals["failed"],
                "sync_unresolved_failures": unresolved["n"],
                "last_successful_sync": (last_sync["finished_at"]
                                         if last_sync else None),
                "last_sync_status": (last_run["status"] if last_run else None),
                "last_sync_at": (last_run["finished_at"] if last_run else None),
            }

    def health_sync_runs(self, limit: int = 15) -> list:
        """Most recent finished synchronization runs (history, not status)."""
        with self._lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT id, started_at, finished_at, status, new_messages, "
                "deduped, errors, elapsed_seconds FROM sync_log "
                "WHERE finished_at IS NOT NULL ORDER BY id DESC "
                "LIMIT ?", (max(1, int(limit)),)).fetchall()]

    def health_sync_failures(self) -> list:
        """Per-message failures that are still unresolved.

        A row only counts while its UIDVALIDITY matches the folder's
        current epoch — an older flag no longer identifies any message,
        and the caller must not present it as a current problem.
        """
        with self._lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT sf.folder_id, f.imap_name, f.display_name, sf.uid, "
                "sf.reason, sf.attempts, sf.last_attempt, sf.uidvalidity, "
                "f.uidvalidity = sf.uidvalidity AS unresolved "
                "FROM sync_failures sf JOIN folders f ON f.id=sf.folder_id "
                "ORDER BY sf.last_attempt DESC").fetchall()]

    def health_message_rows(self):
        """Cursor over every message row needed for file verification.

        Single-consumer iteration: the health scan owns this connection
        and pulls batches with fetchmany(), so memory stays bounded for
        large archives.
        """
        return self.conn.execute(
            "SELECT id, subject, content_hash, eml_relpath, complete "
            "FROM messages ORDER BY id")

    def health_attachment_rows(self):
        """Cursor over every attachment record needed for verification."""
        return self.conn.execute(
            "SELECT a.id, a.message_id, a.filename, a.relpath, a.size, "
            "m.subject AS message_subject "
            "FROM attachments a LEFT JOIN messages m ON m.id=a.message_id "
            "ORDER BY a.id")

    def referenced_relpaths(self) -> set:
        """Archive-relative paths (forward slashes) referenced by records."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT eml_relpath AS p FROM messages "
                "WHERE COALESCE(eml_relpath,'')<>'' "
                "UNION SELECT relpath FROM attachments "
                "WHERE COALESCE(relpath,'')<>''").fetchall()
        return {str(r["p"]).replace("\\", "/") for r in rows}

    # ------------------------------------------------------ organization api
    #
    # Local tags, starred flags, notes, saved searches and manual
    # collections. Everything is stored per message in this account's own
    # database; nothing is ever transmitted or synchronized, and no EML or
    # attachment file is touched by any operation here.

    def _existing_ids(self, message_ids) -> list:
        """Subset of the given message ids that exist in this archive.

        Lock-free internal helper for use inside already-locked methods.
        Ids from another account's archive simply do not resolve here.
        """
        ids = [int(i) for i in (message_ids or []) if i is not None]
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        return [r["id"] for r in self.conn.execute(
            f"SELECT id FROM messages WHERE id IN ({marks})", ids).fetchall()]

    def list_organization(self) -> dict:
        """Sidebar data: starred count, tags, collections and saved searches."""
        with self._lock:
            starred = self.conn.execute(
                "SELECT COUNT(*) AS n FROM message_meta WHERE starred=1"
            ).fetchone()["n"]
            tags = [dict(r) for r in self.conn.execute(
                "SELECT t.id, t.name, t.color, "
                "(SELECT COUNT(*) FROM message_tags mt WHERE mt.tag_id=t.id) AS count "
                "FROM tags t ORDER BY t.name_norm")]
            collections = [dict(r) for r in self.conn.execute(
                "SELECT c.id, c.name, "
                "(SELECT COUNT(*) FROM collection_messages cm "
                "WHERE cm.collection_id=c.id) AS count "
                "FROM collections c ORDER BY c.name_norm")]
            searches = [dict(r) for r in self.conn.execute(
                "SELECT id, name, filters, updated_at FROM saved_searches "
                "ORDER BY name_norm")]
        return {"starred": starred, "tags": tags, "collections": collections,
                "searches": searches}

    # ----------------------------------------------------------------- tags

    def create_tag(self, name: str, color: str = "") -> int:
        """Create a tag; returns its id, or None when the name is empty or
        a tag with the same normalized name already exists."""
        norm = normalize_name(name)
        if not norm:
            return None
        with self._lock:
            if self.conn.execute("SELECT 1 FROM tags WHERE name_norm=?",
                                 (norm,)).fetchone():
                return None
            cur = self.conn.execute(
                "INSERT INTO tags (name, name_norm, color, created_at) "
                "VALUES (?,?,?,?)",
                (str(name).strip(), norm, tag_color(color), utc_now_iso()))
            self.conn.commit()
            return cur.lastrowid

    def update_tag(self, tag_id: int, name: str, color: str = "") -> bool:
        """Rename a tag and/or change its color. Deleting happens through
        delete_tag; associations follow the tag, not its name."""
        norm = normalize_name(name)
        if not norm:
            return False
        tag_id = int(tag_id)
        with self._lock:
            clash = self.conn.execute(
                "SELECT 1 FROM tags WHERE name_norm=? AND id<>?", (norm, tag_id)
            ).fetchone()
            if clash:
                return False
            cur = self.conn.execute(
                "UPDATE tags SET name=?, name_norm=?, color=? WHERE id=?",
                (str(name).strip(), norm, tag_color(color), tag_id))
            self.conn.commit()
            return cur.rowcount > 0

    def delete_tag(self, tag_id: int) -> bool:
        """Remove a tag and all its message associations. Messages are never
        deleted (cascades only touch message_tags)."""
        with self._lock:
            cur = self.conn.execute("DELETE FROM tags WHERE id=?", (int(tag_id),))
            self.conn.commit()
            return cur.rowcount > 0

    def set_message_tags(self, message_ids, add_tag_ids, remove_tag_ids) -> int:
        """Add/remove tags on the given messages. Unknown message ids and
        unknown tag ids are ignored (they cannot exist in this account).
        Returns the number of messages actually addressed."""
        adds = [int(t) for t in (add_tag_ids or [])]
        rems = [int(t) for t in (remove_tag_ids or [])]
        if not adds and not rems:
            return 0
        with self._lock:
            ids = self._existing_ids(message_ids)
            if not ids:
                return 0
            tag_ids = sorted(set(adds) | set(rems))
            marks = ",".join("?" * len(tag_ids))
            known = {r["id"] for r in self.conn.execute(
                f"SELECT id FROM tags WHERE id IN ({marks})",
                tag_ids).fetchall()}
            for tid in [t for t in adds if t in known]:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO message_tags (message_id, tag_id) "
                    "VALUES (?,?)", [(mid, tid) for mid in ids])
            for tid in [t for t in rems if t in known]:
                self.conn.executemany(
                    "DELETE FROM message_tags WHERE message_id=? AND tag_id=?",
                    [(mid, tid) for mid in ids])
            self.conn.commit()
            return len(ids)

    # ---------------------------------------------- starred flags and notes

    def set_starred(self, message_ids, starred: bool) -> int:
        """Star or unstar messages; returns the number addressed. Unstarring
        keeps an existing note (the meta row is reused, not dropped), and a
        message that is neither starred nor noted ends up with no row at
        all — no dead rows are left behind."""
        with self._lock:
            ids = self._existing_ids(message_ids)
            if not ids:
                return 0
            now = utc_now_iso()
            self.conn.executemany(
                "INSERT INTO message_meta (message_id, starred, note, updated_at) "
                "VALUES (?,?,?,?) "
                "ON CONFLICT(message_id) DO UPDATE SET starred=excluded.starred, "
                "updated_at=excluded.updated_at",
                [(mid, 1 if starred else 0, "", now) for mid in ids])
            if not starred:
                # Unstarring an unstarred message would otherwise create an
                # empty row; drop those instead of keeping dead metadata.
                self.conn.executemany(
                    "DELETE FROM message_meta WHERE message_id=? AND starred=0 "
                    "AND (note IS NULL OR note='')", [(mid,) for mid in ids])
            self.conn.commit()
            return len(ids)

    def set_note(self, message_id: int, text: str) -> bool:
        """Create, replace or clear the private note of one message. Empty
        (or whitespace-only) text clears the note; the row stays while the
        message is still starred."""
        message_id = int(message_id)
        body = text if isinstance(text, str) else ""
        with self._lock:
            if self.conn.execute("SELECT 1 FROM messages WHERE id=?",
                                 (message_id,)).fetchone() is None:
                return False
            if not body.strip():
                self.conn.execute(
                    "DELETE FROM message_meta WHERE message_id=? AND starred=0",
                    (message_id,))
                self.conn.execute(
                    "UPDATE message_meta SET note='', updated_at=? WHERE message_id=?",
                    (utc_now_iso(), message_id))
            else:
                self.conn.execute(
                    "INSERT INTO message_meta (message_id, starred, note, updated_at) "
                    "VALUES (?,?,?,?) ON CONFLICT(message_id) DO UPDATE "
                    "SET note=excluded.note, updated_at=excluded.updated_at",
                    (message_id, 0, body, utc_now_iso()))
            self.conn.commit()
            return True

    # ---------------------------------------------------------- collections

    def create_collection(self, name: str) -> int:
        norm = normalize_name(name)
        if not norm:
            return None
        with self._lock:
            if self.conn.execute("SELECT 1 FROM collections WHERE name_norm=?",
                                 (norm,)).fetchone():
                return None
            cur = self.conn.execute(
                "INSERT INTO collections (name, name_norm, created_at) VALUES (?,?,?)",
                (str(name).strip(), norm, utc_now_iso()))
            self.conn.commit()
            return cur.lastrowid

    def update_collection(self, collection_id: int, name: str) -> bool:
        norm = normalize_name(name)
        if not norm:
            return False
        collection_id = int(collection_id)
        with self._lock:
            clash = self.conn.execute(
                "SELECT 1 FROM collections WHERE name_norm=? AND id<>?",
                (norm, collection_id)).fetchone()
            if clash:
                return False
            cur = self.conn.execute(
                "UPDATE collections SET name=?, name_norm=? WHERE id=?",
                (str(name).strip(), norm, collection_id))
            self.conn.commit()
            return cur.rowcount > 0

    def delete_collection(self, collection_id: int) -> bool:
        """Remove a collection and its memberships; never any message."""
        with self._lock:
            cur = self.conn.execute("DELETE FROM collections WHERE id=?",
                                    (int(collection_id),))
            self.conn.commit()
            return cur.rowcount > 0

    def update_collection_members(self, collection_id: int, add_ids, remove_ids) -> int:
        """Add/remove messages in one collection. Duplicate membership is
        prevented by the primary key; a message may live in many collections
        and its folder memberships are never touched."""
        collection_id = int(collection_id)
        adds = [int(i) for i in (add_ids or [])]
        rems = [int(i) for i in (remove_ids or [])]
        if not adds and not rems:
            return 0
        with self._lock:
            if self.conn.execute("SELECT 1 FROM collections WHERE id=?",
                                 (collection_id,)).fetchone() is None:
                return 0
            ids = set(self._existing_ids(adds + rems))
            now = utc_now_iso()
            for mid in [i for i in adds if i in ids]:
                self.conn.execute(
                    "INSERT OR IGNORE INTO collection_messages "
                    "(collection_id, message_id, added_at) VALUES (?,?,?)",
                    (collection_id, mid, now))
            for mid in [i for i in rems if i in ids]:
                self.conn.execute(
                    "DELETE FROM collection_messages WHERE collection_id=? "
                    "AND message_id=?", (collection_id, mid))
            self.conn.commit()
            return len(ids)

    # --------------------------------------------------------- saved searches

    def create_saved_search(self, name: str, filters: dict) -> int:
        norm = normalize_name(name)
        if not norm:
            return None
        with self._lock:
            if self.conn.execute("SELECT 1 FROM saved_searches WHERE name_norm=?",
                                 (norm,)).fetchone():
                return None
            now = utc_now_iso()
            cur = self.conn.execute(
                "INSERT INTO saved_searches (name, name_norm, filters, "
                "created_at, updated_at) VALUES (?,?,?,?,?)",
                (str(name).strip(), norm, json.dumps(filters or {}, ensure_ascii=False),
                 now, now))
            self.conn.commit()
            return cur.lastrowid

    def update_saved_search(self, search_id: int, name: str, filters: dict) -> bool:
        search_id = int(search_id)
        norm = normalize_name(name)
        if not norm:
            return False
        with self._lock:
            clash = self.conn.execute(
                "SELECT 1 FROM saved_searches WHERE name_norm=? AND id<>?",
                (norm, search_id)).fetchone()
            if clash:
                return False
            cur = self.conn.execute(
                "UPDATE saved_searches SET name=?, name_norm=?, filters=?, "
                "updated_at=? WHERE id=?",
                (str(name).strip(), norm,
                 json.dumps(filters or {}, ensure_ascii=False),
                 utc_now_iso(), search_id))
            self.conn.commit()
            return cur.rowcount > 0

    def delete_saved_search(self, search_id: int) -> bool:
        with self._lock:
            cur = self.conn.execute("DELETE FROM saved_searches WHERE id=?",
                                    (int(search_id),))
            self.conn.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------- report api
    #
    # Scope-driven reporting: every worksheet of a report is derived from
    # exactly the same message set (same account, date range, folders,
    # direction, drafts handling and keyword). Contact and domain statistics
    # are computed from the filtered messages themselves and can therefore
    # never be shown beside message counts from a wider scope.

    def _report_where(self, scope: dict):
        """WHERE clause selecting the messages of one report scope.

        `folder_ids` (empty = every folder), `date_from`/`date_to` (epoch
        seconds, inclusive) and `party`/`search` mirror the archive view so a
        report always matches what the user searched for.
        """
        clauses, params = [], []
        folder_ids = [int(f) for f in (scope.get("folder_ids") or []) if f]
        if folder_ids:
            marks = ",".join("?" * len(folder_ids))
            clauses.append(
                "m.id IN (SELECT message_id FROM message_folders "
                f"WHERE folder_id IN ({marks}))")
            params.extend(folder_ids)
        if scope.get("date_from"):
            clauses.append("m.date_ts >= ?")
            params.append(int(scope["date_from"]))
        if scope.get("date_to"):
            clauses.append("m.date_ts <= ?")
            params.append(int(scope["date_to"]))
        if scope.get("party"):
            clauses.append(
                "(m.sender_email LIKE ? OR m.sender_name LIKE ? OR EXISTS("
                "SELECT 1 FROM recipients r WHERE r.message_id=m.id AND "
                "(r.email LIKE ? OR r.name LIKE ?)))")
            like = f"%{str(scope['party']).replace('%', '\\%')}%"
            params.extend([like, like, like, like])
        raw = scope.get("search")
        if raw and str(raw).strip():
            fragment, _ = self._search_fragment(str(raw), suggest=False)
            if fragment:
                clauses.append(fragment["sql"])
                params.extend(fragment["params"])
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        return where, params

    def report_folders(self):
        """Folders present in the archive, offered as report scope choices."""
        with self._lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT id, imap_name, display_name FROM folders "
                "ORDER BY imap_name COLLATE NOCASE").fetchall()]

    def report_message_count(self, scope: dict) -> int:
        where, params = self._report_where(scope)
        with self._lock:
            row = self.conn.execute(
                f"SELECT COUNT(*) FROM messages m {where}", params).fetchone()
            return row[0] if row else 0

    def report_messages(self, scope: dict, with_body: bool = False,
                        limit: int = 100000):
        """Messages of the scope with their folder membership.

        Folder membership is needed to tell drafts from real correspondence
        and to describe each message without exporting internal paths.
        `with_body` defaults to False so a report without bodies never
        transfers large text payloads at all.
        """
        where, params = self._report_where(scope)
        body = ", m.plain_body" if with_body else ""
        sql = f"""SELECT m.id, m.message_id, m.date_utc, m.date_ts, m.sender_name,
                         m.sender_email, m.subject, m.size, m.eml_relpath{body},
                         GROUP_CONCAT(DISTINCT f.imap_name) AS folder_imap,
                         GROUP_CONCAT(DISTINCT f.display_name) AS folder_display
                  FROM messages m
                  LEFT JOIN message_folders mf ON mf.message_id = m.id
                  LEFT JOIN folders f ON f.id = mf.folder_id
                  {where}
                  GROUP BY m.id
                  ORDER BY m.date_ts DESC NULLS LAST, m.id DESC LIMIT ?"""
        with self._lock:
            return [dict(r) for r in
                    self.conn.execute(sql, params + [limit]).fetchall()]

    def _scope_participants_sql(self, message_ids, own_addresses=(),
                                sent_ids=()):
        """Union of the participants of the selected messages.

        The account's own address and aliases are excluded, while other
        addresses on the same domain stay included. The sender side ('from')
        is who a message came from; the recipient side ('to') is limited to
        messages the account actually sent (`sent_ids`), so contact and
        domain aggregation share one definition with the report summary
        (drafts are never sent messages).

        Empty dates become NULL: MIN/MAX then ignore undated messages
        instead of letting the empty string sort first and erase the known
        first/last dates.

        Returns (union_sql, own_clause, params) for the calling queries.
        """
        ids = ",".join("?" * len(message_ids))
        own = [str(a).strip().lower() for a in (own_addresses or []) if a]
        sent = [i for i in (sent_ids or []) if i is not None]
        # Without sent messages the recipient side contributes nothing: an
        # empty IN () list is not valid SQL, so the side is disabled outright.
        sent_clause = (f"AND r.message_id IN ({','.join('?' * len(sent))})"
                       if sent else "AND 0")
        own_clause = (f"AND lower(u.addr) NOT IN ({','.join('?' * len(own))})"
                      if own else "")
        union = f"""(
                    SELECT m.id AS mid, m.sender_email AS addr, m.sender_name AS nm,
                           NULLIF(m.date_utc, '') AS ts, 'from' AS side
                    FROM messages m WHERE m.id IN ({ids})
                    UNION ALL
                    SELECT r.message_id, r.email, r.name,
                           NULLIF(m.date_utc, ''), 'to' AS side
                    FROM recipients r
                    JOIN messages m ON m.id = r.message_id
                    WHERE r.message_id IN ({ids}) {sent_clause}
                  )"""
        params = list(message_ids) * 2 + sent + own
        return union, own_clause, params

    def report_contacts(self, message_ids, own_addresses=(), sent_ids=()):
        """External correspondents derived only from the selected messages.

        The account's own address and registered aliases are excluded, so
        rankings and the unique-correspondent metric cover actual
        counterparties only. Per-contact incoming/outgoing uses the same
        definitions as the report summary: incoming counts messages
        received from the correspondent (their sender-side messages),
        outgoing counts messages the account actually sent to them
        (`sent_ids`; drafts never qualify). First/last seen ignore undated
        messages but are never blanked by them.

        Every returned row has activity by construction; zero-activity rows
        exist only in the explicitly requested complete directory
        (report_contact_directory).
        """
        if not message_ids:
            return []
        union, own_clause, params = self._scope_participants_sql(
            message_ids, own_addresses, sent_ids)
        sql = f"""SELECT lower(u.addr) AS email,
                         GROUP_CONCAT(DISTINCT u.nm) AS names,
                         substr(lower(u.addr), instr(lower(u.addr), '@') + 1) AS domain,
                         COUNT(DISTINCT u.mid) AS messages,
                         SUM(CASE WHEN u.side='from' THEN 1 ELSE 0 END) AS incoming,
                         SUM(CASE WHEN u.side='to' THEN 1 ELSE 0 END) AS outgoing,
                         MIN(u.ts) AS first_seen, MAX(u.ts) AS last_seen
                  FROM {union} AS u
                  WHERE u.addr IS NOT NULL AND u.addr <> ''
                        AND instr(u.addr, '@') > 0 {own_clause}
                  GROUP BY lower(u.addr)
                  ORDER BY messages DESC, email ASC"""
        with self._lock:
            return [dict(r) for r in
                    self.conn.execute(sql, params).fetchall()]

    def report_domains(self, message_ids, own_addresses=(), sent_ids=()):
        """External email domains derived only from the selected messages.

        Uses exactly the same participant set as report_contacts: the
        account's own addresses are excluded (so the account's own domain
        only counts genuine external contacts on it), and every count
        (messages, unique participants) follows the counterparty definition
        of the report summary.
        """
        if not message_ids:
            return []
        union, own_clause, params = self._scope_participants_sql(
            message_ids, own_addresses, sent_ids)
        sql = f"""SELECT lower(substr(u.addr, instr(u.addr, '@') + 1)) AS domain,
                         COUNT(DISTINCT lower(u.addr)) AS contacts,
                         COUNT(DISTINCT u.mid) AS messages,
                         MIN(u.ts) AS first_seen, MAX(u.ts) AS last_seen
                  FROM {union} AS u
                  WHERE u.addr IS NOT NULL AND instr(u.addr, '@') > 0 {own_clause}
                  GROUP BY lower(substr(u.addr, instr(u.addr, '@') + 1))
                  ORDER BY messages DESC, domain ASC"""
        with self._lock:
            return [dict(r) for r in
                    self.conn.execute(sql, params).fetchall()]

    def report_attachments(self, message_ids):
        """Attachment metadata of the selected messages with their context."""
        if not message_ids:
            return []
        ids = ",".join("?" * len(message_ids))
        sql = f"""SELECT a.message_id, a.filename, a.filename_safe, a.mime_type,
                         a.size AS bytes, m.date_utc, m.subject, m.sender_email,
                         m.sender_name
                  FROM attachments a JOIN messages m ON m.id = a.message_id
                  WHERE a.message_id IN ({ids})
                  ORDER BY m.date_ts DESC NULLS LAST, a.id ASC"""
        with self._lock:
            return [dict(r) for r in
                    self.conn.execute(sql, list(message_ids)).fetchall()]

    def report_contact_directory(self):
        """Complete contact directory of the account.

        Includes contacts with no message inside the report scope; used only
        when the user explicitly asks for the complete directory.
        """
        with self._lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT email_norm, display_name, domain, first_seen, last_seen "
                "FROM contacts ORDER BY email_norm").fetchall()]

    # Recipient groups of the selected messages (to/cc/bcc columns).

    def report_recipients_for(self, message_ids):
        """to/cc/bcc rows of the selected messages, grouped by message."""
        if not message_ids:
            return []
        ids = ",".join("?" * len(message_ids))
        with self._lock:
            return [dict(r) for r in self.conn.execute(
                f"SELECT message_id, rtype, name, email FROM recipients "
                f"WHERE message_id IN ({ids}) "
                f"ORDER BY message_id, rtype, email", list(message_ids)).fetchall()]

    # ------------------------------------------------------------- analytics api
    #
    # Scope-driven aggregation for the Analytics workspace. Like the report
    # API, every number is derived from exactly one configured scope (same
    # account, date range, folders, party, domain, keyword, direction and
    # drafts handling). Unlike the report API nothing is ever fetched into
    # Python: the direction classification of export.message_direction is
    # translated to SQL and evaluated once, and every figure is computed by
    # SQLite itself, so archives larger than the report retrieval limit stay
    # complete without transferring rows to the caller.

    # Folders that hold unsent messages, as SQL: the exact rule of
    # export._DRAFT_RE ('(^|\.)drafts?$', case-insensitive). SQLite LIKE is
    # case-insensitive for ASCII, so the patterns reproduce the regex.
    _DRAFT_FOLDER_SQL = (
        "(f.imap_name LIKE 'draft' OR f.imap_name LIKE 'drafts' OR "
        "f.imap_name LIKE '%.draft' OR f.imap_name LIKE '%.drafts' OR "
        "f.display_name LIKE 'draft' OR f.display_name LIKE 'drafts' OR "
        "f.display_name LIKE '%.draft' OR f.display_name LIKE '%.drafts')")

    def _direction_expr(self, own_addresses=(), alias="m"):
        """SQL CASE classifying one message, exactly matching the approved
        direction definition of the Excel reports (export.message_direction):
        a message in a drafts folder is a draft, a message sent from one of
        the account's own addresses is outgoing, everything else incoming.
        """
        own = [str(a2).strip().lower() for a2 in (own_addresses or []) if a2]
        draft = (f"EXISTS (SELECT 1 FROM message_folders mf JOIN folders f "
                 f"ON f.id = mf.folder_id WHERE mf.message_id = {alias}.id AND "
                 f"{self._DRAFT_FOLDER_SQL})")
        if own:
            marks = ",".join("?" * len(own))
            outgoing = f"lower({alias}.sender_email) IN ({marks})"
            params = list(own)
        else:
            # Without own addresses nothing can be outgoing; the classifier
            # then separates drafts from incoming only.
            outgoing = "0"
            params = []
        expr = (f"CASE WHEN {draft} THEN 'draft' WHEN {outgoing} "
                "THEN 'outgoing' ELSE 'incoming' END")
        return expr, params

    @staticmethod
    def _domain_of(column):
        """lower() domain part of an email column, '' when there is none."""
        return f"lower(substr({column}, instr({column}, '@') + 1))"

    def _domain_scope_sql(self):
        """Messages with at least one participant on one email domain."""
        return (f"({self._domain_of('m.sender_email')} = ? OR EXISTS ("
                "SELECT 1 FROM recipients r WHERE r.message_id = m.id AND "
                f"{self._domain_of('r.email')} = ?))")

    def _entity_where(self, alias, expr, expr_params, own, emails, domains):
        """Exact participant predicate of one entity set for a messages alias.

        Shared by populate_analytics_scope (entity profiles) and
        _build_where (drill-downs), so a profile count and its drilled
        message list are always the same message set. Sender-side
        membership matches in any direction; recipient-side membership only
        on messages the account actually sent (the shared participant
        definition). The account's own addresses are never entity members
        of a domain.
        """
        a = alias
        marks_own = ",".join("?" * len(own)) if own else ""
        conds, params = [], []
        sender_parts = []
        if emails:
            sender_parts.append(f"lower({a}.sender_email) IN "
                                f"({','.join('?' * len(emails))})")
            params += list(emails)
        if domains:
            dmarks = ",".join("?" * len(domains))
            part = (f"{self._domain_of(a + '.sender_email')} IN ({dmarks})")
            params += list(domains)
            if own:
                part += f" AND lower({a}.sender_email) NOT IN ({marks_own})"
                params += list(own)
            sender_parts.append("(" + part + ")")
        conds.append("(" + " OR ".join(sender_parts) + ")")
        recip_parts, recip_params = [], []
        if emails:
            recip_parts.append(
                "EXISTS (SELECT 1 FROM recipients r WHERE r.message_id="
                f"{a}.id AND lower(r.email) IN "
                f"({','.join('?' * len(emails))}))")
            recip_params += list(emails)
        if domains:
            dmarks = ",".join("?" * len(domains))
            part = ("EXISTS (SELECT 1 FROM recipients r WHERE r.message_id="
                    f"{a}.id AND {self._domain_of('r.email')} IN ({dmarks})")
            recip_params += list(domains)
            if own:
                part += f" AND lower(r.email) NOT IN ({marks_own})"
                recip_params += list(own)
            recip_parts.append(part + ")")
        params += list(expr_params) + recip_params
        conds.append(f"(({expr}) = 'outgoing' AND "
                     + " OR ".join(recip_parts) + ")")
        return "(" + " OR ".join(conds) + ")", params

    def _entity_scope_clauses(self, scope, own_addresses=()):
        """Exact participant predicates of one Contact & Organization entity.

        Three shapes are supported, all sharing the participant definition of
        the analytics workspace (sender side: any direction; recipient side:
        only messages the account actually sent), so a message belongs to an
        entity exactly once no matter how many of its participants match:

        * ``contact_email`` — one contact address: the message is from the
          contact, or the account sent it to the contact.
        * ``entity_emails`` — a set of contact addresses (an organization's
          explicitly associated contacts).
        * ``entity_domains`` — a set of email domains (an organization's
          explicitly associated domains); the account's own addresses never
          count as entity members of a domain.

        Returns (clauses, params); empty when the scope carries no entity.
        A scope that carries an entity key but resolved to no member (a
        freshly created organization with no stored association yet) yields
        a never-matching clause: the entity owns no message, which must
        never widen into the whole archive.
        """
        own = [str(x).strip().lower() for x in (own_addresses or []) if x]
        expr, expr_params = self._direction_expr(own)
        email = str(scope.get("contact_email") or "").strip().lower()
        emails = [str(x).strip().lower() for x in
                  (scope.get("entity_emails") or []) if str(x).strip()]
        domains = [str(x).strip().lower() for x in
                   (scope.get("entity_domains") or []) if str(x).strip()]
        if email:
            emails = sorted(set(emails + [email]))
        if not (emails or domains):
            if ("contact_email" in scope or "entity_emails" in scope
                    or "entity_domains" in scope):
                return ["0"], []
            return [], []
        clause, params = self._entity_where("m", expr, expr_params, own,
                                            emails, domains)
        return [clause], params

    def populate_analytics_scope(self, name, scope, own_addresses=(),
                                direction="both", include_drafts=False):
        """Create a per-request temporary table for one analytics scope.

        The table holds every message of the scope once (a message filed in
        several folders appears exactly once, like the reports deduplicate
        on content) together with its approved direction, its UTC date and
        its completeness flag. All analytics aggregates read from it, so the
        scope — including the drafts/direction handling — is evaluated once
        instead of per figure. `direction` is 'both', 'incoming' or
        'outgoing'; 'both' with include_drafts=False keeps the report
        default (drafts excluded).
        """
        expr, expr_params = self._direction_expr(own_addresses)
        where, where_params = self._report_where(scope)
        # Predicates on the messages table (m.*) themselves: the report
        # scope, then the exact domain filter and the exact participant
        # predicates of a Contact & Organization entity.
        domain = str(scope.get("domain") or "").strip().lower()
        inner_clauses = []
        if domain:
            inner_clauses.append(self._domain_scope_sql())
        entity_clauses, entity_params = self._entity_scope_clauses(
            scope, own_addresses)
        inner_clauses.extend(entity_clauses)
        if inner_clauses:
            where = ((where + " AND ") if where else "WHERE ") + \
                " AND ".join(inner_clauses)
        params = (list(expr_params) + list(where_params)
                  + [domain] * (2 if domain else 0) + entity_params)
        # Predicates on the classified direction of the derived table.
        outer = []
        if not include_drafts:
            outer.append("t.direction <> 'draft'")
        if direction in ("incoming", "outgoing"):
            outer.append("t.direction = ?")
            params.append(direction)
        filter_sql = ("WHERE " + " AND ".join(outer)) if outer else ""
        sql = (f'CREATE TEMP TABLE "{name}" AS '
               "SELECT * FROM ("
               "SELECT m.id AS message_id, m.date_ts, "
               "NULLIF(m.date_utc, '') AS date_text, "
               "m.complete AS complete, "
               f"({expr}) AS direction "
               f"FROM messages m {where}) AS t {filter_sql}")
        with self._lock:
            self.conn.execute(f'DROP TABLE IF EXISTS temp."{name}"')
            self.conn.execute(sql, params)

    def analytics_kpis(self, name):
        """Counts and date range of one populated analytics scope.

        Undated messages (no parseable date) count towards `total` and
        `undated` but never towards `first_date`/`latest_date`, exactly as
        the report summary ignores them for first/last while keeping them
        in the totals. `incomplete` counts messages archived without full
        metadata: their attachment rows may be absent even though the
        original email had attachments. The first/latest dates are local
        wall-clock dates (see analytics_activity): every figure of the
        workspace shares one local-day interpretation of the archive.
        """
        local = "an_local(date_ts)"
        with self._lock:
            row = self.conn.execute(
                f'''SELECT COUNT(*) AS total,
                           COALESCE(SUM(direction = 'incoming'), 0) AS incoming,
                           COALESCE(SUM(direction = 'outgoing'), 0) AS outgoing,
                           COALESCE(SUM(direction = 'draft'), 0) AS drafts,
                           COALESCE(SUM(date_ts IS NULL), 0) AS undated,
                           COALESCE(SUM(complete = 0), 0) AS incomplete,
                           MIN(CASE WHEN date_ts IS NOT NULL
                               THEN {local} END) AS first_date,
                           MAX(CASE WHEN date_ts IS NOT NULL
                               THEN {local} END) AS latest_date
                    FROM temp."{name}"''').fetchone()
            return dict(row)

    def analytics_activity(self, name, granularity="month", calendar="gregorian"):
        """Date buckets of one populated scope, with undated reported once.

        Buckets are prefixes of the LOCAL wall-clock date ('YYYY' for
        years, 'YYYY-MM' for months, 'YYYY-MM-DD' for days): the local day
        comes from the storage.local_time seam (operating-system timezone,
        DST included), so a bucket boundary always falls on local midnight
        — the same boundary the scope's day range and the drill-down of one
        bucket use.

        `calendar='jalali'` groups those local days by the real Jalali
        calendar (keys 'jYYYY…'), used by the Persian interface so a chart
        labeled with a Jalali month aggregates by that month's actual
        boundaries; Jalali keys are zero-padded so sorting stays
        chronological. Drafts count towards each bucket's total but towards
        neither incoming nor outgoing, as in the reports; the separate
        drafts column lets the caller keep a stacked view and the workbook
        reconciled with the bucket totals.
        """
        if calendar == "jalali":
            # The Jalali bucket is derived from the same local day, so the
            # local-midnight seam is shared with every Gregorian figure.
            day_expr = "an_jbucket(an_day(date_ts), 'day')"
            # Jalali keys carry the 'j' prefix: 'jYYYY' (5), 'jYYYY-MM' (8),
            # 'jYYYY-MM-DD' (11 characters).
            cut = {"day": 11, "month": 8, "year": 5}.get(granularity, 8)
        else:
            day_expr = "an_day(date_ts)"
            cut = {"day": 10, "month": 7, "year": 4}.get(granularity, 7)
        day_sql = "substr(" + day_expr + ",1," + str(cut) + ")"
        with self._lock:
            rows = self.conn.execute(
                f'''SELECT {day_sql} AS bucket,
                           COUNT(*) AS total,
                           COALESCE(SUM(direction = 'incoming'), 0) AS incoming,
                           COALESCE(SUM(direction = 'outgoing'), 0) AS outgoing,
                           COALESCE(SUM(direction = 'draft'), 0) AS drafts
                    FROM temp."{name}"
                    WHERE date_ts IS NOT NULL
                    GROUP BY bucket
                    ORDER BY bucket''').fetchall()
            undated = self.conn.execute(
                f'SELECT COUNT(*) AS n FROM temp."{name}" '
                "WHERE date_ts IS NULL").fetchone()["n"]
            return {"rows": [dict(r) for r in rows], "undated": undated}

    def _analytics_participants_sql(self, name, own_addresses=()):
        """Participant union of one populated scope.

        The same construction as _scope_participants_sql, driven by the
        scope predicates instead of an id list: the sender side ('from')
        contributes every scoped message, the recipient side ('to') only
        messages the account actually sent (never drafts), and the
        account's own addresses and aliases are excluded so rankings and
        the unique-correspondent metric cover counterparties only.
        """
        own = [str(a).strip().lower() for a in (own_addresses or []) if a]
        own_clause = (f"AND lower(u.addr) NOT IN ({','.join('?' * len(own))})"
                      if own else "")
        valid = ("u.addr IS NOT NULL AND u.addr <> '' "
                 "AND instr(lower(u.addr), '@') > 0")
        # A bare compound select (SQLite rejects parenthesized UNION
        # branches); every caller wraps it once: FROM ({union}) AS u.
        # The seen timestamps are local wall-clock values, matching the
        # local-day interpretation of every other analytics figure.
        _ts = "an_local(s.date_ts)"
        union = (
            "SELECT s.message_id AS mid, m.sender_email AS addr, "
            "m.sender_name AS nm, " + _ts + " AS ts, 'from' AS side "
            f'FROM temp."{name}" s JOIN messages m ON m.id = s.message_id '
            "UNION ALL "
            "SELECT s.message_id, r.email, r.name, " + _ts + ", 'to' AS side "
            f'FROM temp."{name}" s JOIN recipients r '
            "ON r.message_id = s.message_id "
            "WHERE s.direction = 'outgoing'")
        return union, valid, own_clause, list(own)

    def analytics_participant_counts(self, name, own_addresses=()):
        """Unique external correspondents and domains of one scope."""
        union, valid, own_clause, own = self._analytics_participants_sql(
            name, own_addresses)
        sql = f"""SELECT
                    (SELECT COUNT(*) FROM (
                       SELECT 1 FROM ({union}) AS u
                       WHERE {valid} {own_clause}
                       GROUP BY lower(u.addr))) AS correspondents,
                    (SELECT COUNT(*) FROM (
                       SELECT 1 FROM ({union}) AS u
                       WHERE {valid} {own_clause}
                       GROUP BY {self._domain_of('u.addr')})) AS domains"""
        with self._lock:
            return dict(self.conn.execute(sql, own + own).fetchone())

    def analytics_correspondents(self, name, own_addresses=(), limit=10):
        """Top external correspondents of one scope, report-style.

        Uses exactly the aggregations of report_contacts: unique messages
        per address and sender-side (incoming) / sent-side (outgoing)
        counts, with the same note that in+out may exceed the unique
        message count when a message lists the same address twice.
        """
        union, valid, own_clause, own = self._analytics_participants_sql(
            name, own_addresses)
        sql = f"""SELECT lower(u.addr) AS email,
                         GROUP_CONCAT(DISTINCT u.nm) AS names,
                         {self._domain_of('u.addr')} AS domain,
                         COUNT(DISTINCT u.mid) AS messages,
                         SUM(CASE WHEN u.side = 'from' THEN 1 ELSE 0 END) AS incoming,
                         SUM(CASE WHEN u.side = 'to' THEN 1 ELSE 0 END) AS outgoing,
                         MIN(u.ts) AS first_seen, MAX(u.ts) AS last_seen
                  FROM ({union}) AS u
                  WHERE {valid} {own_clause}
                  GROUP BY lower(u.addr)
                  ORDER BY messages DESC, email ASC
                  LIMIT ?"""
        with self._lock:
            return [dict(r) for r in
                    self.conn.execute(sql, own + [int(limit)]).fetchall()]

    def analytics_domains(self, name, own_addresses=(), limit=10):
        """Top external email domains of one scope, report-style.

        Same aggregations as report_domains. `registered_org` marks domains
        recorded in the account's organization directory; distinguishing a
        real organization from a public provider shared by unrelated users
        is the caller's job (it owns the provider list).
        """
        union, valid, own_clause, own = self._analytics_participants_sql(
            name, own_addresses)
        grouped = f"""SELECT {self._domain_of('u.addr')} AS domain,
                             COUNT(DISTINCT lower(u.addr)) AS contacts,
                             COUNT(DISTINCT u.mid) AS messages,
                             MIN(u.ts) AS first_seen, MAX(u.ts) AS last_seen
                      FROM ({union}) AS u
                      WHERE {valid} {own_clause}
                      GROUP BY {self._domain_of('u.addr')}"""
        sql = f"""SELECT x.domain, x.contacts, x.messages,
                         x.first_seen, x.last_seen,
                         o.id IS NOT NULL AS registered_org
                  FROM ({grouped}) AS x
                  LEFT JOIN organizations o ON o.domain = x.domain
                  ORDER BY x.messages DESC, x.domain ASC
                  LIMIT ?"""
        with self._lock:
            return [dict(r) for r in
                    self.conn.execute(sql, own + [int(limit)]).fetchall()]

    def analytics_attachments(self, name):
        """Attachment metadata of one scope.

        `metadata_bytes` is the volume known from stored attachment
        metadata; `stored_bytes` counts only attachments whose payload was
        actually downloaded. Rows missing from the metadata never show up
        here at all — the caller reports them as unknown, never as zero.
        """
        with self._lock:
            row = self.conn.execute(
                f'''SELECT COUNT(*) AS attachments,
                           COALESCE(SUM(a.size), 0) AS metadata_bytes,
                           COALESCE(SUM(CASE WHEN a.relpath IS NOT NULL
                                             AND a.relpath <> ''
                                        THEN a.size ELSE 0 END), 0) AS stored_bytes
                    FROM attachments a
                    JOIN temp."{name}" s ON s.message_id = a.message_id
                    ''').fetchone()
            return dict(row)

    def analytics_heatmap(self, name, window_from=None, window_to=None):
        """7x24 activity matrix (local weekday x hour) of one scope.

        Every cell counts the scoped messages whose local day-of-week
        (SQLite convention, 0 = Sunday) and local hour match, split into
        incoming and outgoing; drafts and undated messages never land in a
        cell and are reported apart. The averages carry their denominators
        in the payload: `days_in_scope` is the number of distinct local days
        WITH MESSAGES of the scope (the denominator of the per-hour
        averages), while the span behind the per-weekday denominators runs
        from the explicit window when the scope has one, else from the
        observed span; `weekday_days` counts how often each weekday
        occurs in that span — pure calendar arithmetic on local dates, so
        the average per weekday is 'messages on that weekday ÷ calendar
        days carrying that weekday', never '÷ messages observed'. The
        local day itself comes from the local_time seam, so a DST
        transition assigns every instant to its single true local (day,
        hour): nothing is dropped around a skipped hour and a 25-hour
        fall-back day is fully covered.
        """
        with self._lock:
            # Cells and span count the dated, non-draft messages only, so
            # the matrix grand total always equals the dated non-draft
            # messages of the scope: a dated draft never lands in a cell
            # (the timeline counts drafts towards its bucket totals, the
            # activity matrix reports them apart instead).
            rows = self.conn.execute(
                f'''SELECT an_dow(m.date_ts) AS dow, an_hour(m.date_ts) AS hour,
                           COALESCE(SUM(s.direction = 'incoming'), 0)
                               AS incoming,
                           COALESCE(SUM(s.direction = 'outgoing'), 0)
                               AS outgoing,
                           COUNT(*) AS total
                    FROM temp."{name}" s JOIN messages m ON m.id = s.message_id
                    WHERE m.date_ts IS NOT NULL
                      AND s.direction <> 'draft'
                    GROUP BY dow, hour''').fetchall()
            undated = self.conn.execute(
                f'SELECT COUNT(*) AS n FROM temp."{name}" '
                "WHERE date_ts IS NULL").fetchone()["n"]
            drafts = self.conn.execute(
                f'SELECT COUNT(*) AS n FROM temp."{name}" '
                "WHERE direction = 'draft' AND date_ts IS NOT NULL"
            ).fetchone()["n"]
            span = self.conn.execute(
                f'''SELECT COUNT(DISTINCT an_day(m.date_ts)) AS days,
                           MIN(an_day(m.date_ts)) AS first_day,
                           MAX(an_day(m.date_ts)) AS last_day
                    FROM temp."{name}" s JOIN messages m ON m.id = s.message_id
                    WHERE m.date_ts IS NOT NULL
                      AND s.direction <> 'draft' ''').fetchone()
            if window_from is not None:
                first_day = time.strftime("%Y-%m-%d", local_time(window_from))
            else:
                first_day = span["first_day"]
            if window_to is not None:
                last_day = time.strftime("%Y-%m-%d", local_time(window_to))
            else:
                last_day = span["last_day"]
        cells = {(row["dow"], row["hour"]): dict(row) for row in rows}
        grid = []
        weekday_in = [0] * 7
        weekday_out = [0] * 7
        hour_in = [0] * 24
        hour_out = [0] * 24
        for dow in range(7):
            for hour in range(24):
                cell = cells.get((dow, hour))
                if cell:
                    grid.append({"dow": dow, "hour": hour,
                                 "incoming": cell["incoming"],
                                 "outgoing": cell["outgoing"],
                                 "total": cell["total"]})
                    weekday_in[dow] += cell["incoming"]
                    weekday_out[dow] += cell["outgoing"]
                    hour_in[hour] += cell["incoming"]
                    hour_out[hour] += cell["outgoing"]
                else:
                    grid.append({"dow": dow, "hour": hour, "incoming": 0,
                                 "outgoing": 0, "total": 0})
        peak_cell = max(grid, key=lambda cell: (cell["total"],
                                                -(cell["dow"] * 24
                                                  + cell["hour"]))) \
            if grid else None
        peak = None
        if peak_cell and peak_cell["total"] > 0:
            peak = {"dow": peak_cell["dow"], "hour": peak_cell["hour"],
                    "total": peak_cell["total"]}

        def weekday_count(dow):
            """Calendar days carrying one weekday inside the local span.

            Python's date.weekday() is Monday-based (0 = Monday) while the
            analytics weekday convention is SQLite's %w (0 = Sunday), so
            the target weekday maps as (dow + 6) % 7: %w Sunday (0) is
            Python's weekday 6, %w Monday (1) is weekday 0.
            """
            if not first_day or not last_day:
                return 0
            start = _dt.datetime.strptime(first_day, "%Y-%m-%d").date()
            end = _dt.datetime.strptime(last_day, "%Y-%m-%d").date()
            if end < start:
                return 0
            offset = (dow + 6 - start.weekday()) % 7
            first_match = start + _dt.timedelta(days=offset)
            if first_match > end:
                return 0
            return 1 + ((end - first_match).days // 7)

        days_in_scope = span["days"] or 0
        return {
            "cells": grid,
            "undated": undated,
            "drafts": drafts,
            "peak": peak,
            "days_in_scope": days_in_scope,
            "span_first_day": first_day,
            "span_last_day": last_day,
            "weekday_days": [weekday_count(d) for d in range(7)],
            "weekday_incoming": weekday_in,
            "weekday_outgoing": weekday_out,
            "weekday_total": [weekday_in[d] + weekday_out[d] for d in range(7)],
            "weekday_average": [
                round((weekday_in[d] + weekday_out[d]) / weekday_count(d), 1)
                if weekday_count(d) else 0 for d in range(7)],
            "hour_incoming": hour_in,
            "hour_outgoing": hour_out,
            "hour_total": [hour_in[h] + hour_out[h] for h in range(24)],
            "hour_average": [
                round((hour_in[h] + hour_out[h]) / days_in_scope, 2)
                if days_in_scope else 0 for h in range(24)],
            "messages_per_day": (round(sum(r["total"] for r in rows)
                                       / days_in_scope, 1)
                                 if days_in_scope else 0),
        }

    def analytics_network(self, name, own_addresses, limit=25):
        """Communication network of one scope: the account and its edges.

        Edges exist only between the account and a correspondent, and
        between the account and an email domain — never between two
        external participants, whose direct correspondence cannot be
        observed from this account's archive and is therefore never
        inferred. Each edge counts unique messages: the incoming side
        (correspondent sent), the outgoing side (the account sent and the
        correspondent was listed), the total, and the first/latest
        communication dates. Domain nodes aggregate the correspondents on
        that domain; a domain is a *domain*, never presented as a verified
        organization (the payload carries the same public-provider and
        organization-directory classification as the domain ranking, as
        classification only). `limit` bounds the displayed network only;
        the totals still count every correspondent and domain of the
        scope.
        """
        own = [str(a2).strip().lower() for a2 in (own_addresses or []) if a2]
        own_marks = ",".join("?" * len(own))
        not_own_sender = (f"lower(m.sender_email) NOT IN ({own_marks})"
                          if own else "1")
        not_own_recip = (f"lower(r.email) NOT IN ({own_marks})"
                         if own else "1")
        valid_sender = "instr(lower(m.sender_email), '@') > 0"
        valid_recip = "instr(lower(r.email), '@') > 0"
        union, u_valid, u_own_clause, u_own = \
            self._analytics_participants_sql(name, own_addresses)
        grouped = f"""SELECT {self._domain_of('u.addr')} AS domain,
                              COUNT(DISTINCT lower(u.addr)) AS contacts,
                              COUNT(DISTINCT u.mid) AS messages,
                              COUNT(DISTINCT CASE WHEN u.side = 'from'
                                                  THEN u.mid END) AS incoming,
                              COUNT(DISTINCT CASE WHEN u.side = 'to'
                                                  THEN u.mid END) AS outgoing,
                              MIN(u.ts) AS first_seen, MAX(u.ts) AS last_seen
                       FROM ({union}) AS u
                       WHERE {u_valid} {u_own_clause}
                       GROUP BY {self._domain_of('u.addr')}"""
        domain_sql = f"""SELECT x.domain, x.contacts, x.messages,
                                x.incoming, x.outgoing,
                                x.first_seen, x.last_seen,
                                o.id IS NOT NULL AS registered_org
                         FROM ({grouped}) AS x
                         LEFT JOIN organizations o ON o.domain = x.domain
                         ORDER BY x.messages DESC, x.domain ASC"""
        with self._lock:
            incoming = self.conn.execute(
                f'''SELECT lower(m.sender_email) AS addr,
                           GROUP_CONCAT(DISTINCT m.sender_name) AS names,
                           COUNT(DISTINCT m.id) AS messages,
                           MIN(m.date_ts) AS first_ts, MAX(m.date_ts) AS last_ts
                    FROM temp."{name}" s JOIN messages m ON m.id = s.message_id
                    WHERE s.direction = 'incoming'
                    AND {valid_sender} AND {not_own_sender}
                    GROUP BY lower(m.sender_email)''', own).fetchall()
            outgoing = self.conn.execute(
                f'''SELECT lower(r.email) AS addr,
                           GROUP_CONCAT(DISTINCT r.name) AS names,
                           COUNT(DISTINCT m.id) AS messages,
                           MIN(m.date_ts) AS first_ts, MAX(m.date_ts) AS last_ts
                    FROM temp."{name}" s JOIN messages m ON m.id = s.message_id
                    JOIN recipients r ON r.message_id = m.id
                    WHERE s.direction = 'outgoing'
                    AND {valid_recip} AND {not_own_recip}
                    GROUP BY lower(r.email)''', own).fetchall()
            domain_rows = self.conn.execute(domain_sql, u_own).fetchall()
        # The two aggregates carry the same correspondent on either side;
        # merge incoming and outgoing counters instead of overwriting.
        correspondents = {}
        for side, rows in (("incoming", incoming), ("outgoing", outgoing)):
            for row in rows:
                entry = correspondents.setdefault(row["addr"], {
                    "incoming": 0, "outgoing": 0, "first_ts": None,
                    "last_ts": None, "names": []})
                entry[side] = row["messages"]
                entry["names"].extend(
                    [n for n in str(row["names"] or "").split(",") if n])
                for key, compare in (("first_ts", min), ("last_ts", max)):
                    value = row[key]
                    if value is not None:
                        entry[key] = (value if entry[key] is None
                                      else compare(entry[key], value))
        ranked = sorted(correspondents.items(),
                        key=lambda item: (item[1]["incoming"]
                                          + item[1]["outgoing"],
                                          item[0]),
                        reverse=True)
        # The account's communication volume is counted over EVERY
        # correspondent of the scope (the underlying total) while the graph
        # node sums only its visible edges, so the display limit can never
        # shrink a total and the drawn subnetwork stays internally
        # consistent: node value == sum of its shown edges.
        all_messages = sum(entry["incoming"] + entry["outgoing"]
                           for entry in correspondents.values())
        nodes, edges = [], []
        account_messages = 0
        for addr, entry in ranked[:int(limit)]:
            total = entry["incoming"] + entry["outgoing"]
            account_messages += total
            nodes.append({
                "id": addr, "type": "correspondent", "messages": total,
                "incoming": entry["incoming"], "outgoing": entry["outgoing"],
                "names": entry["names"],
                "domain": addr.split("@", 1)[-1] if "@" in addr else "",
            })
            edges.append({
                "source": "__account__", "target": addr,
                "incoming": entry["incoming"], "outgoing": entry["outgoing"],
                "total": total,
                "first_date": (time.strftime("%Y-%m-%d",
                                             local_time(entry["first_ts"]))
                               if entry["first_ts"] is not None else None),
                "last_date": (time.strftime("%Y-%m-%d",
                                            local_time(entry["last_ts"]))
                              if entry["last_ts"] is not None else None),
            })
        domains = sorted(
            (dict(row) for row in domain_rows),
            key=lambda row: (row["messages"], row["domain"]),
            reverse=True)
        for row in domains[:int(limit)]:
            domain = row["domain"]
            nodes.append({
                "id": "__domain__" + domain, "type": "domain",
                "messages": row["messages"], "label": domain,
                "contacts": row["contacts"],
                "incoming": row["incoming"], "outgoing": row["outgoing"],
                # The raw organization-directory fact; analytics.compute
                # classifies it (public provider vs directory domain) exactly
                # like the domain ranking, so a domain is never presented as
                # a verified organization.
                "registered_org": bool(row["registered_org"]),
            })
            edges.append({
                "source": "__account__", "target": "__domain__" + domain,
                "incoming": row["incoming"], "outgoing": row["outgoing"],
                "total": row["messages"],
                "first_date": (row["first_seen"][:10]
                               if row["first_seen"] else None),
                "last_date": (row["last_seen"][:10]
                              if row["last_seen"] else None),
            })
        nodes.insert(0, {
            "id": "__account__", "type": "account",
            "label": "account", "messages": account_messages,
        })
        return {
            "nodes": nodes,
            "edges": edges,
            "totals": {
                "correspondents": len(correspondents),
                "domains": len(domain_rows),
                "messages": all_messages,
            },
            "shown": {"correspondents": min(len(correspondents), int(limit)),
                      "domains": min(len(domain_rows), int(limit)),
                      "messages": account_messages},
            "limit": int(limit),
        }

    def analytics_attachments_detailed(self, name, limit=10,
                                       own_addresses=()):
        """Detailed attachment analytics of one scope (metadata only).

        Everything here is read from the recorded attachment metadata —
        filename, declared size, MIME type and the recorded payload path —
        without hashing or parsing any file content for the statistics.
        A *logical record* is one attachment row of one scoped message;
        *unique physical files* are the distinct recorded payload paths
        (two records sharing a path share one file and its volume is never
        counted twice); *known metadata volume* sums declared sizes
        (unknown sizes stay unknown: rows with a NULL or non-positive
        declared size are counted apart, never as zero); *intentionally
        undownloaded* records carry no payload path (MailDaan archives
        message bodies first and downloads attachments on demand); the
        actual on-disk payload volume and the records whose payload file
        is missing are resolved by the caller against the account's files.
        Rankings are deduplicated on the physical file, so a file shared
        by records appears once with its largest recorded size. The
        correspondent and domain rankings attribute each record to every
        distinct external counterparty of its message (sender of an
        incoming message, recipients of an outgoing one), so the ranking
        sums may exceed the logical record count while each record counts
        once per correspondent.
        """
        base = (f'FROM temp."{name}" s JOIN messages m ON m.id = s.message_id '
                "JOIN attachments a ON a.message_id = m.id")
        union, u_valid, u_own_clause, u_own = \
            self._analytics_participants_sql(name, own_addresses)
        rank_base = (f"FROM ({union}) AS u "
                     "JOIN attachments a ON a.message_id = u.mid")
        rank_select = (
            "COUNT(DISTINCT a.id) AS records, "
            "COUNT(DISTINCT CASE WHEN a.relpath IS NOT NULL "
            "AND a.relpath <> '' THEN a.relpath END) AS unique_files, "
            "COALESCE(SUM(CASE WHEN a.size > 0 THEN a.size ELSE 0 END), 0) "
            "AS known_bytes, "
            "MIN(u.ts) AS first_seen, MAX(u.ts) AS last_seen")
        with self._lock:
            row = self.conn.execute(
                f'''SELECT COUNT(*) AS records,
                           COUNT(DISTINCT m.id) AS messages_with_attachments,
                           COUNT(DISTINCT CASE WHEN a.relpath IS NOT NULL
                                               AND a.relpath <> ''
                                          THEN a.relpath END) AS unique_files,
                           COALESCE(SUM(CASE WHEN a.size IS NOT NULL
                                             AND a.size > 0
                                        THEN a.size ELSE 0 END), 0)
                               AS known_metadata_bytes,
                           COALESCE(SUM(CASE WHEN (a.relpath IS NULL
                                                   OR a.relpath = '')
                                             OR a.size IS NULL
                                             OR a.size <= 0
                                        THEN 1 ELSE 0 END), 0)
                               AS unknown_or_missing_size_records,
                           COALESCE(SUM(CASE WHEN a.relpath IS NULL
                                             OR a.relpath = ''
                                        THEN 1 ELSE 0 END), 0)
                               AS not_downloaded_records,
                           COALESCE(SUM(CASE WHEN a.size IS NULL
                                             OR a.size <= 0
                                        THEN 1 ELSE 0 END), 0)
                               AS unknown_size_records
                    {base}''').fetchone()
            def sql_list(order_sql, extra_where=""):
                rows = self.conn.execute(
                    f'''SELECT x.* FROM (
                        SELECT a.id AS att_id, a.filename AS filename,
                               a.filename_safe AS filename_safe, a.size AS size,
                               a.mime_type AS mime_type, a.relpath AS relpath,
                               m.id AS message_id, m.subject AS subject,
                               m.sender_email AS sender_email,
                               an_day(m.date_ts) AS local_date,
                               substr(an_local(m.date_ts), 1, 7) AS month,
                               ROW_NUMBER() OVER (
                                   PARTITION BY a.relpath
                                   ORDER BY a.size DESC) AS rn
                        {base} {extra_where}) x
                        WHERE x.rn = 1 OR x.relpath = ''
                        ORDER BY {order_sql}
                        LIMIT ?''', (int(limit),)).fetchall()
                return [dict(r) for r in rows]
            types = self.conn.execute(
                f'''SELECT COALESCE(NULLIF(a.mime_type, ''),
                                    '(unknown)') AS mime_type,
                           COUNT(*) AS records,
                           COUNT(DISTINCT CASE WHEN a.relpath IS NOT NULL
                                               AND a.relpath <> ''
                                          THEN a.relpath END) AS unique_files,
                           COALESCE(SUM(CASE WHEN a.size > 0
                                        THEN a.size ELSE 0 END), 0)
                               AS known_bytes
                    {base}
                    GROUP BY COALESCE(NULLIF(a.mime_type, ''), '(unknown)')
                    ORDER BY records DESC
                    LIMIT ?''', (int(limit),)).fetchall()
            extensions = self.conn.execute(
                f'''SELECT an_ext(COALESCE(NULLIF(a.filename, ''),
                                            a.filename_safe)) AS extension,
                           COUNT(*) AS records,
                           COUNT(DISTINCT CASE WHEN a.relpath IS NOT NULL
                                               AND a.relpath <> ''
                                          THEN a.relpath END) AS unique_files,
                           COALESCE(SUM(CASE WHEN a.size > 0
                                        THEN a.size ELSE 0 END), 0)
                               AS known_bytes
                    {base}
                    GROUP BY extension
                    ORDER BY records DESC
                    LIMIT ?''', (int(limit),)).fetchall()
            trend = self.conn.execute(
                f'''SELECT substr(an_local(m.date_ts), 1, 7) AS bucket,
                           COUNT(*) AS records,
                           COALESCE(SUM(CASE WHEN a.size > 0
                                        THEN a.size ELSE 0 END), 0)
                               AS known_bytes
                    {base} AND m.date_ts IS NOT NULL
                    GROUP BY bucket
                    ORDER BY bucket''').fetchall()
            largest = sql_list("x.size DESC NULLS LAST, x.att_id ASC",
                               "AND a.size > 0")
            by_correspondent = self.conn.execute(
                f'''SELECT lower(u.addr) AS addr,
                           GROUP_CONCAT(DISTINCT u.nm) AS names,
                           {rank_select}
                    {rank_base}
                    WHERE {u_valid} {u_own_clause}
                    GROUP BY lower(u.addr)
                    ORDER BY records DESC, addr ASC
                    LIMIT ?''', tuple(u_own) + (int(limit),)).fetchall()
            by_domain = self.conn.execute(
                f'''SELECT {self._domain_of('u.addr')} AS domain,
                           COUNT(DISTINCT lower(u.addr)) AS contacts,
                           {rank_select}
                    {rank_base}
                    WHERE {u_valid} {u_own_clause}
                    GROUP BY {self._domain_of('u.addr')}
                    ORDER BY records DESC, domain ASC
                    LIMIT ?''', tuple(u_own) + (int(limit),)).fetchall()
        overview = dict(row)
        overview["unique_physical_files"] = overview.pop("unique_files")
        return {
            "overview": overview,
            "types": [dict(r) for r in types],
            "extensions": [dict(r) for r in extensions],
            "trend": [dict(r) for r in trend],
            "largest": self._attachment_rows(largest),
            "by_correspondent": [dict(r) for r in by_correspondent],
            "by_domain": [dict(r) for r in by_domain],
            "physical": self._attachment_physical(name),
        }

    def _attachment_rows(self, rows):
        """Display names and types for one list of attachment records."""
        return [{
            "att_id": row["att_id"], "filename": row["filename"] or "",
            "size": row["size"], "mime_type": row["mime_type"] or "",
            "relpath": row["relpath"] or "",
            "message_id": row["message_id"],
            "subject": row["subject"] or "",
            "sender_email": row["sender_email"] or "",
            "local_date": row["local_date"],
        } for row in rows]

    def _attachment_physical(self, name):
        """Distinct recorded payload paths of the scoped attachments.

        The caller resolves each path against the account's archive and
        reports the actually available payload volume; the recorded sizes
        are carried along so a shared physical file is counted once even
        when several records reference it.
        """
        with self._lock:
            rows = self.conn.execute(
                f'''SELECT DISTINCT a.relpath AS relpath,
                           MAX(a.size) AS size
                    FROM attachments a
                    JOIN temp."{name}" s ON s.message_id = a.message_id
                    WHERE a.relpath IS NOT NULL AND a.relpath <> ''
                    GROUP BY a.relpath''').fetchall()
        return [dict(r) for r in rows]

    # --------------------------------------------------------- thread analytics
    #
    # Conversation and response-time figures over one populated analytics
    # scope. Everything links through the normalized thread columns
    # (msgid_norm / in_reply_to / ref_tail / thread_root), which the
    # resumable extractor of threads.py derives from the recorded
    # Message-ID, In-Reply-To and References headers. Conservative by
    # construction: two messages join a conversation only when both carry a
    # recorded reference to a common root, and a reply pairs with a message
    # only when its recorded reference resolves to a scoped message.

    # The set of normalized Message-IDs claimed by more than one distinct
    # message content: a reference to such an id cannot be resolved to one
    # message, so both conversation grouping and response pairing treat it
    # as ambiguous and count it apart instead of silently picking a row.
    # "Distinct content" is the recorded content hash: content-identical
    # duplicates are one message seen twice, while different hashes are a
    # genuine conflict (forged or duplicated Message-ID) that is never
    # resolved by a lowest-row-id guess.
    CONTESTED_MSGIDS = ("(SELECT msgid_norm FROM messages "
                        "WHERE msgid_norm <> '' "
                        "GROUP BY msgid_norm "
                        "HAVING COUNT(DISTINCT content_hash) > 1)")

    def _confirmed_thread_where(self, alias="m"):
        """Confirmed-linkage WHERE fragment for one messages alias.

        Same rule as _confirmed_thread_sql for callers that already hold
        their own FROM clause (the participant unions): neither the
        message's own Message-ID nor the claimed root may be contested by
        a distinct content elsewhere in the archive.
        """
        return (f"{alias}.thread_root <> '' "
                f"AND {alias}.thread_root NOT IN ({self.CONTESTED_MSGIDS}) "
                f"AND {alias}.msgid_norm NOT IN ({self.CONTESTED_MSGIDS})")

    def _confirmed_thread_sql(self, name, alias="m"):
        """Scoped messages with non-ambiguous recorded thread linkage.

        Conversations are grouped by the recorded thread root only where
        neither the message's own Message-ID nor the claimed root is
        contested by a distinct content elsewhere in the archive, so a
        forged or duplicated Message-ID cannot merge unrelated messages
        into one conversation.
        """
        return (f'FROM temp."{name}" s JOIN messages {alias} '
                f"ON {alias}.id = s.message_id "
                f"WHERE {self._confirmed_thread_where(alias)}")

    def analytics_threads_coverage(self, name, missing_retry_limit=None):
        """Extraction state of the scoped messages.

        `pending` counts messages whose thread columns are still NULL
        (never read): conversation figures are withheld while any scoped
        message is pending, so a half-extracted archive never shows
        half-true conversation counts. `linked` messages carry a thread
        root, `unlinked` were processed but record no reference headers.

        The lifecycle statuses of the extraction are reported as the four
        observable outcomes of one message: `extracted_ok` (headers read,
        with or without linkage), `missing_file` (payload file not
        accessible at read time — pending while its bounded retries last,
        then reported apart so it withholds nothing forever),
        `parse_error` (readable file without a usable header block) and
        `pending` (never read). `ambiguous` counts the messages whose
        recorded Message-ID or claimed root is contested by a distinct
        content in the archive: they stay linked but are excluded from the
        confirmed conversation figures. `roots_missing` counts messages
        whose claimed root is not archived anywhere, and `cycle_links`
        the messages whose recorded references form a mutual two-cycle —
        both are reported as linkage-quality signals, never silently
        repaired.
        """
        exhausted = ""
        if missing_retry_limit is not None:
            exhausted = (" AND NOT (m.thread_status='missing' AND "
                         "m.thread_attempts >= %d)" % int(missing_retry_limit))
        contested = self.CONTESTED_MSGIDS
        with self._lock:
            row = self.conn.execute(
                f'''SELECT COUNT(*) AS total,
                           COALESCE(SUM(m.thread_root IS NULL), 0) AS pending_raw,
                           COALESCE(SUM(m.thread_root IS NOT NULL
                                         AND m.thread_root <> ''), 0) AS linked,
                           COALESCE(SUM(m.thread_root = ''), 0) AS unlinked,
                           COALESCE(SUM(m.thread_status = 'ok'), 0) AS extracted_ok,
                           COALESCE(SUM(m.thread_status = 'missing'
                                         AND m.thread_attempts < ?), 0)
                               AS missing_retryable,
                           COALESCE(SUM(m.thread_status = 'missing'
                                         AND m.thread_attempts >= ?), 0)
                               AS missing_exhausted,
                           COALESCE(SUM(m.thread_status = 'parse_error'), 0)
                               AS parse_error,
                           COALESCE(SUM(m.thread_root <> '' AND (
                               m.thread_root IN ({contested})
                               OR m.msgid_norm IN ({contested}))), 0)
                               AS ambiguous,
                           COALESCE(SUM(m.thread_root <> '' AND NOT EXISTS (
                               SELECT 1 FROM messages o
                               WHERE o.msgid_norm = m.thread_root)), 0)
                               AS roots_missing,
                           COALESCE(SUM(EXISTS (
                               SELECT 1 FROM messages o
                               WHERE o.msgid_norm = m.thread_root
                               AND o.thread_root = m.msgid_norm
                               AND o.id <> m.id
                               AND m.msgid_norm <> ''
                               -- A message whose root is its own id is the
                                -- root of its own (singleton) group: it
                                -- answers nothing, so it forms no cycle.
                               AND m.thread_root <> m.msgid_norm)), 0)
                               AS cycle_links
                    FROM temp."{name}" s JOIN messages m ON m.id = s.message_id
                    ''',
                (int(missing_retry_limit or 0), int(missing_retry_limit or 0))
            ).fetchone()
        result = dict(row)
        result["pending"] = (result.pop("pending_raw")
                             - result["missing_exhausted"])
        result["missing_file"] = (result["missing_retryable"]
                                  + result["missing_exhausted"])
        return result

    def analytics_conversations(self, name, limit=10):
        """Conversation metrics of one populated scope.

        A conversation is a group of two or more scoped messages sharing one
        thread root (the first entry of References — or the In-Reply-To id
        when References is absent — chosen at extraction time), where neither
        the root nor any member's Message-ID is contested by a distinct
        content in the archive. Groups of one are reported as singletons:
        their linkage is recorded but no partner message is in scope.

        Group durations run from the first to the last dated member, so a
        `duration` figure exists only when both bounds are dated; the
        participating addresses are the union of every member's sender and
        recipients. A group counts as `outgoing_participating` when at least
        one member was sent by the account, and as `incoming_only` when no
        member was.
        """
        base = self._confirmed_thread_sql(name, "m")
        sizes = (f"SELECT m.thread_root AS root, COUNT(*) AS n, "
                 f"MIN(m.date_ts) AS first_ts, MAX(m.date_ts) AS last_ts "
                 f"{base} GROUP BY m.thread_root")
        with self._lock:
            row = self.conn.execute(f'''SELECT
                    (SELECT COUNT(*) {base}) AS linked,
                    (SELECT COUNT(*) FROM ({sizes}) g WHERE n >= 2) AS conversations,
                    COALESCE((SELECT SUM(n) FROM ({sizes}) g WHERE n >= 2), 0)
                        AS conv_messages,
                    COALESCE((SELECT MAX(n) FROM ({sizes}) g WHERE n >= 2), 0)
                        AS largest,
                    COALESCE((SELECT SUM(n) FROM ({sizes}) g WHERE n = 1), 0)
                        AS singletons,
                    COALESCE((SELECT AVG(n) FROM ({sizes}) g WHERE n >= 2), 0)
                        AS avg_size,
                    COALESCE((SELECT COUNT(*) FROM ({sizes}) g WHERE n >= 2
                              AND g.last_ts IS NOT NULL
                              AND g.first_ts IS NOT NULL
                              AND g.last_ts - g.first_ts < 86400), 0)
                        AS dur_lt1d,
                    COALESCE((SELECT COUNT(*) FROM ({sizes}) g WHERE n >= 2
                              AND g.last_ts IS NOT NULL
                              AND g.first_ts IS NOT NULL
                              AND g.last_ts - g.first_ts >= 86400
                              AND g.last_ts - g.first_ts < 604800), 0)
                        AS dur_1_7d,
                    COALESCE((SELECT COUNT(*) FROM ({sizes}) g WHERE n >= 2
                              AND g.last_ts IS NOT NULL
                              AND g.first_ts IS NOT NULL
                              AND g.last_ts - g.first_ts >= 604800
                              AND g.last_ts - g.first_ts < 2592000), 0)
                        AS dur_7_30d,
                    COALESCE((SELECT COUNT(*) FROM ({sizes}) g WHERE n >= 2
                              AND g.last_ts IS NOT NULL
                              AND g.first_ts IS NOT NULL
                              AND g.last_ts - g.first_ts >= 2592000), 0)
                        AS dur_gt30d,
                    (SELECT COUNT(*) FROM ({sizes}) g WHERE n >= 2
                     AND EXISTS (SELECT 1 FROM temp."{name}" s2
                                 JOIN messages m2 ON m2.id = s2.message_id
                                 WHERE m2.thread_root = g.root
                                 AND s2.direction = 'outgoing'))
                        AS outgoing_participating,
                    COALESCE((SELECT MIN(x.ts) FROM (
                        SELECT MIN(g2.first_ts) AS ts FROM ({sizes}) g2
                        WHERE g2.n >= 2 AND g2.first_ts IS NOT NULL) x), 0)
                        AS first_ts,
                    COALESCE((SELECT MAX(x.ts) FROM (
                        SELECT MAX(g2.last_ts) AS ts FROM ({sizes}) g2
                        WHERE g2.n >= 2 AND g2.last_ts IS NOT NULL) x), 0)
                        AS last_ts
                ''').fetchone()
            bands = self.conn.execute(f'''SELECT
                    CASE WHEN n = 2 THEN '2'
                         WHEN n <= 5 THEN '3-5'
                         WHEN n <= 10 THEN '6-10'
                         WHEN n <= 25 THEN '11-25'
                         ELSE '26+' END AS band,
                    COUNT(*) AS groups
                FROM ({sizes}) g WHERE n >= 2 GROUP BY band''').fetchall()
            part = self.conn.execute(f'''SELECT
                    COUNT(*) AS groups,
                    COALESCE(AVG(p.n), 0) AS avg_participants,
                    COALESCE(MAX(p.n), 0) AS max_participants
                FROM (SELECT pm.root AS root, COUNT(DISTINCT pm.email) AS n
                      FROM (SELECT m4.thread_root AS root,
                                   lower(m4.sender_email) AS email
                            {self._confirmed_thread_sql(name, "m4")}
                            UNION
                            SELECT m5.thread_root AS root,
                                   lower(r.email) AS email
                            FROM temp."{name}" s5 JOIN messages m5
                                 ON m5.id = s5.message_id
                            JOIN recipients r ON r.message_id = m5.id
                            WHERE {self._confirmed_thread_where("m5")}) pm
                      WHERE pm.root IN (SELECT g3.root FROM ({sizes}) g3
                                        WHERE g3.n >= 2)
                      GROUP BY pm.root) p''').fetchone()
        result = dict(row)
        with self._lock:
            for key, ts_key in (("first_date", "first_ts"),
                                ("last_date", "last_ts")):
                ts = result.pop(ts_key)
                result[key] = (None if not ts else
                               self.conn.execute(
                                   "SELECT an_day(?)",
                                   (ts,)).fetchone()[0])
        distribution = {row["band"]: row["groups"] for row in bands}
        result["size_distribution"] = [
            {"band": band, "conversations": distribution.get(band, 0)}
            for band in ("2", "3-5", "6-10", "11-25", "26+")]
        result["duration_distribution"] = [
            {"band": band, "conversations": result.pop(key)}
            for band, key in (("1d", "dur_lt1d"), ("1-7d", "dur_1_7d"),
                              ("7-30d", "dur_7_30d"), ("30d+", "dur_gt30d"))]
        result["avg_participants"] = round(part["avg_participants"], 1) \
            if part else 0
        result["max_participants"] = part["max_participants"] if part else 0
        result["incoming_only"] = (result["conversations"]
                                   - result["outgoing_participating"])
        result["avg_size"] = round(result["avg_size"], 1) \
            if result["avg_size"] else 0
        return result

    def analytics_conversation_extremes(self, name, limit=10):
        """Largest groups by member count and by duration, with subjects.

        Two rankings: the conversations with the most members and the ones
        spanning the longest time between first and last member. Both carry
        the subject of the group's earliest member (lowest row id on ties),
        member count, first/last local dates and the distinct participating
        addresses, so each ranking can open a drill-down of exactly that
        conversation.
        """
        base = self._confirmed_thread_sql(name, "m")
        sizes = (f"SELECT m.thread_root AS root, COUNT(*) AS size, "
                 f"MIN(m.date_ts) AS first_ts, MAX(m.date_ts) AS last_ts "
                 f"{base} GROUP BY m.thread_root HAVING COUNT(*) >= 2")
        members = (f"SELECT m.thread_root AS root, "
                   f"lower(m.sender_email) AS email {base} "
                   f"UNION "
                   f"SELECT m2.thread_root AS root, lower(r.email) AS email "
                   f'FROM temp."{name}" s JOIN messages m2 '
                   f"ON m2.id = s.message_id "
                   f"JOIN recipients r ON r.message_id = m2.id "
                   f"WHERE {self._confirmed_thread_where('m2')}")
        subj = (f'SELECT mx.subject FROM temp."{name}" sx '
                f"JOIN messages mx ON mx.id = sx.message_id "
                f"WHERE mx.thread_root = g.root "
                f"AND mx.date_ts = g.first_ts "
                f"ORDER BY mx.id LIMIT 1")
        with self._lock:
            part = (f"LEFT JOIN (SELECT pm.root AS proot, "
                    f"COUNT(DISTINCT pm.email) AS n FROM ({members}) pm "
                    f"GROUP BY pm.root) p ON p.proot = g.root")

            def ranking(order):
                rows = self.conn.execute(
                    f'''SELECT g.root, g.size AS messages, g.first_ts,
                               g.last_ts,
                               (g.last_ts - g.first_ts) AS duration_seconds,
                               ({subj}) AS subject,
                               COALESCE(p.n, 0) AS participants
                        FROM ({sizes}) g {part}
                        ORDER BY {order} DESC, g.first_ts ASC
                        LIMIT ?''', (int(limit),)).fetchall()
                return [self._conversation_row(r) for r in rows]

            return {
                "longest_by_count": ranking("g.size"),
                "longest_by_duration": ranking(
                    "CASE WHEN g.last_ts IS NULL OR g.first_ts IS NULL "
                    "THEN -1 ELSE g.last_ts - g.first_ts END"),
            }

    def _conversation_row(self, row):
        # Pure projection: the caller already holds the connection lock, so
        # the local day comes from the module seam directly — never re-enter
        # the lock here (it is not re-entrant).
        result = dict(row)
        for key, ts_key in (("first_date", "first_ts"),
                            ("last_date", "last_ts")):
            ts = result.pop(ts_key)
            result[key] = (None if ts is None else
                           time.strftime("%Y-%m-%d", local_time(ts)))
        return result

    def analytics_thread_subjects(self, name, limit=10):
        """Most frequent subjects among the confirmed conversations.

        A subject is ranked by the number of conversation members carrying
        it — never used to *form* a group (threading is header-only), it
        only reports which headers dominate the scoped conversations.
        """
        base = self._confirmed_thread_sql(name, "m")
        groups = (f"SELECT m.thread_root AS root, COUNT(*) AS size "
                  f"{base} GROUP BY m.thread_root HAVING COUNT(*) >= 2")
        with self._lock:
            rows = self.conn.execute(
                f'''SELECT lower(trim(COALESCE(g2.subject, ''))) AS subject_key,
                           COUNT(DISTINCT g2.root) AS conversations,
                           COUNT(*) AS messages,
                           MIN(g2.subject) AS subject
                    FROM (SELECT g.root, m3.subject
                          FROM ({groups}) g
                          JOIN (SELECT m3.thread_root AS root, m3.subject
                                {self._confirmed_thread_sql(name, "m3")}
                                ) m3 ON m3.root = g.root) g2
                    GROUP BY subject_key
                    ORDER BY messages DESC, subject_key ASC
                    LIMIT ?''', (int(limit),)).fetchall()
        out = []
        for row in rows:
            text = row["subject"] or ""
            out.append({"subject": text if text else "(no subject)",
                        "conversations": row["conversations"],
                        "messages": row["messages"]})
        return out

    def _thread_pair_key(self, alias):
        """The recorded reference one message answers: In-Reply-To when the
        message carries one, the tail of References otherwise."""
        return (f"CASE WHEN COALESCE({alias}.in_reply_to, '') <> '' "
                f"THEN {alias}.in_reply_to "
                f"ELSE COALESCE({alias}.ref_tail, '') END")

    def analytics_replies(self, name, own_addresses, limit=10,
                          responder_emails=None):
        """Response pairing and response-time statistics of one scope.

        Pairing policy (every figure of the response analytics and its
        drill-downs follows exactly this definition):

        * An *eligible source* is a scoped message that is not a draft and
          carries a recorded normalized Message-ID (a reply can only
          reference a message by its Message-ID). Sources are counted per
          side: incoming messages for the account's replies, outgoing
          messages for the correspondents'.
        * A *verified pair* consists of one eligible source and its first
          qualifying response, where the response is any archived message
          of the account — not only the date window, because a reply to a
          message at the end of the window legitimately arrives after it —
          that is not a draft, whose recorded reference (In-Reply-To, or
          the tail of References when In-Reply-To is absent) resolves to
          exactly one distinct content among all archived messages with
          that Message-ID: content-identical duplicates resolve
          deterministically, while a genuine conflict (different content,
          forged or duplicated Message-ID) keeps the pair unconfirmed and
          counted as ambiguous. The responder must be an intended
          participant of the source (a listed recipient; the account's own
          replies are proven by sitting in the sent archive), source and
          response must both be dated, the response must not predate the
          source (a negative gap is untrustworthy: clock skew or a forged
          date), and no earlier qualifying response to the same source may
          exist — later replies to the same source are duplicate responses
          and counted apart.
        * When ``responder_emails`` is given (an entity profile), a response
          from an address that is neither the account nor a member of the
          entity is counted apart as ``responder_outside_entity`` instead
          of pairing: entity response figures must be attributable to the
          entity, while the account's own replies remain the 'yours' side
          of the same scope.
        * An eligible source without a verified response is `unmatched`,
          never reported as confirmed unanswered: the reply may exist
          outside the archive or without recorded headers.

        Percentiles: the median averages the two middle values when the
        sample is even; the 90th percentile uses the nearest-rank method
        (the smallest observed value that is at least as large as 90% of
        the sample). Sample sizes are always reported alongside.
        """
        own = [str(a2).strip().lower() for a2 in (own_addresses or []) if a2]
        residents = {str(x).strip().lower() for x in
                     (responder_emails or []) if str(x).strip()}
        r_expr, r_params = self._direction_expr(own, alias="r")
        contested = self.CONTESTED_MSGIDS
        with self._lock:
            contested_ids = {row["msgid_norm"] for row in
                             self.conn.execute(
                                 f"SELECT msgid_norm FROM {contested}")}
            eligible = self.conn.execute(
                f'''SELECT s.direction AS direction, COUNT(*) AS n
                    FROM temp."{name}" s JOIN messages o
                         ON o.id = s.message_id
                    WHERE s.direction <> 'draft' AND o.msgid_norm <> ''
                    GROUP BY s.direction''').fetchall()
            origins = self.conn.execute(
                f'''SELECT o.id AS oid, o.msgid_norm AS ref,
                           o.date_ts AS ots, lower(o.sender_email) AS osender,
                           s.direction AS odir, o.subject AS subject
                    FROM temp."{name}" s JOIN messages o
                         ON o.id = s.message_id
                    WHERE s.direction <> 'draft' AND o.msgid_norm <> ''
                      AND o.date_ts IS NOT NULL''').fetchall()
            replies = self.conn.execute(
                f'''SELECT r.id AS rid, r.date_ts AS rts,
                           lower(r.sender_email) AS rsender, r.subject AS subject,
                           ({r_expr}) AS rdir,
                           r.in_reply_to AS irt, r.ref_tail AS tail
                    FROM messages r
                    WHERE r.date_ts IS NOT NULL
                    AND (r.in_reply_to <> '' OR r.ref_tail <> '')''',
                r_params).fetchall()
            missing_ts = self.conn.execute(
                f'''SELECT COUNT(*) AS n FROM messages r
                    WHERE r.date_ts IS NULL AND EXISTS (
                        SELECT 1 FROM temp."{name}" s
                        JOIN messages o ON o.id = s.message_id
                        WHERE s.direction <> 'draft' AND o.msgid_norm <> ''
                        AND (o.msgid_norm = r.in_reply_to
                             OR (r.in_reply_to = ''
                                 AND o.msgid_norm = r.ref_tail)))'''
            ).fetchone()["n"]
        origins_by_ref = {}
        for row in origins:
            origins_by_ref.setdefault(row["ref"], []).append(dict(row))
        recipients = {}
        if origins:
            ids = [row["oid"] for row in origins]
            # SQLite caps the host parameters of one statement (999 by
            # default); an archive-wide scope can carry far more origins
            # than that, so the recipient lookup is chunked. Each chunk is
            # an index-driven lookup on recipients(message_id).
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                with self._lock:
                    rows = self.conn.execute(
                        "SELECT message_id, lower(email) AS email "
                        "FROM recipients "
                        f"WHERE message_id IN ({','.join('?' * len(chunk))})",
                        chunk).fetchall()
                for row in rows:
                    recipients.setdefault(row["message_id"],
                                          set()).add(row["email"])

        counters = {"ambiguous_reference": 0, "draft_reply": 0,
                    "self_reply": 0, "responder_not_participant": 0,
                    "negative_duration": 0, "missing_timestamp": missing_ts,
                    "duplicate_response": 0, "self_reference": 0,
                    "responder_outside_entity": 0}
        candidates = {}
        for row in replies:
            rep = dict(row)
            ref = rep["irt"] if rep["irt"] else rep["tail"]
            if not ref:
                continue
            if ref in contested_ids:
                counters["ambiguous_reference"] += 1
                continue
            olist = origins_by_ref.get(ref)
            if not olist:
                continue                      # a reply to an out-of-scope message
            origin = min(olist, key=lambda item: item["oid"])
            if rep["rid"] == origin["oid"]:
                counters["self_reference"] += 1
                continue
            if rep["rdir"] == "draft":
                counters["draft_reply"] += 1
                continue
            if rep["rsender"] == origin["osender"]:
                counters["self_reply"] += 1
                continue
            if residents and rep["rsender"] not in own \
                    and rep["rsender"] not in residents:
                # Entity profiles: a response from a participant who is not
                # a member of the selected entity is reported apart, never
                # silently adopted as the entity's response time.
                counters["responder_outside_entity"] += 1
                continue
            if rep["rsender"] not in own and \
                    rep["rsender"] not in recipients.get(origin["oid"], ()):
                counters["responder_not_participant"] += 1
                continue
            delta = rep["rts"] - origin["ots"]
            if delta < 0:
                counters["negative_duration"] += 1
                continue
            candidates.setdefault(origin["oid"], []).append(
                (rep["rts"], rep["rid"], rep, origin, delta))

        def side_of(odir, rdir):
            if odir == "incoming" and rdir == "outgoing":
                return "yours"
            if odir == "outgoing" and rdir == "incoming":
                return "theirs"
            return None

        pairs = []
        for oid, cands in candidates.items():
            # The first qualifying response per source: earliest date, the
            # lowest row id on ties; every later qualifying response to the
            # same source is a duplicate and counted apart.
            cands.sort(key=lambda item: (item[0], item[1]))
            rts, rid, rep, origin, delta = cands[0]
            counters["duplicate_response"] += len(cands) - 1
            pairs.append({
                "source_id": oid, "reply_id": rid,
                "delta_seconds": delta,
                "side": side_of(origin["odir"], rep["rdir"]),
                "source_subject": origin["subject"],
                "reply_subject": rep["subject"],
                "reply_ts": rep["rts"],
                "source_ts": origin["ots"],
            })

        def stats(values):
            """Median (two-middle average), mean and nearest-rank p90."""
            if not values:
                return {"median_seconds": None, "mean_seconds": None,
                        "p90_seconds": None, "min_seconds": None,
                        "max_seconds": None, "sample": 0}
            ordered = sorted(values)
            n = len(ordered)
            mid = (ordered[(n - 1) // 2] + ordered[n // 2]) / 2
            p90 = ordered[min(((90 * n + 99) // 100) - 1, n - 1)]
            return {"median_seconds": round(mid),
                    "mean_seconds": round(sum(ordered) / n),
                    "p90_seconds": round(p90),
                    "min_seconds": ordered[0], "max_seconds": ordered[-1],
                    "sample": n}

        def bucket(delta):
            return (0 if delta < 3600 else 1 if delta < 86400
                    else 2 if delta < 604800 else 3)

        by_side = {"yours": [], "theirs": []}
        buckets = {"all": [0, 0, 0, 0], "yours": [0, 0, 0, 0],
                   "theirs": [0, 0, 0, 0]}
        trend = {}
        for pair in pairs:
            buckets["all"][bucket(pair["delta_seconds"])] += 1
            if pair["side"]:
                by_side[pair["side"]].append(pair["delta_seconds"])
                buckets[pair["side"]][bucket(pair["delta_seconds"])] += 1
            month = time.strftime("%Y-%m", local_time(pair["reply_ts"]))
            trend.setdefault(month, []).append(pair["delta_seconds"])
        all_deltas = [pair["delta_seconds"] for pair in pairs]
        yours = stats(by_side["yours"])
        theirs = stats(by_side["theirs"])
        overall = stats(all_deltas)

        eligible_counts = {row["direction"]: row["n"] for row in eligible}
        el_yours = eligible_counts.get("incoming", 0)
        el_theirs = eligible_counts.get("outgoing", 0)
        y_verified = len(by_side["yours"])
        t_verified = len(by_side["theirs"])

        ordered = sorted(pairs, key=lambda item: item["delta_seconds"])

        def represent(subset):
            return [{
                "source_id": pair["source_id"], "reply_id": pair["reply_id"],
                "delta_seconds": pair["delta_seconds"],
                "side": pair["side"] or "",
                "source_subject": pair["source_subject"] or "",
                "reply_subject": pair["reply_subject"] or "",
                "source_date": time.strftime("%Y-%m-%d",
                                             local_time(pair["source_ts"])),
                "reply_date": time.strftime("%Y-%m-%d",
                                            local_time(pair["reply_ts"])),
            } for pair in subset]

        return {
            "pairs": len(pairs),
            "timed": len(pairs),
            "your_pairs": y_verified,
            "their_pairs": t_verified,
            "your_timed": y_verified,
            "their_timed": t_verified,
            "eligible_sources": {"yours": el_yours, "theirs": el_theirs,
                                 "all": el_yours + el_theirs},
            "verified": {"yours": y_verified, "theirs": t_verified,
                         "all": len(pairs)},
            "unmatched": {
                "yours": max(el_yours - y_verified, 0),
                "theirs": max(el_theirs - t_verified, 0),
                "all": max(el_yours + el_theirs - len(pairs), 0)},
            "coverage": {
                "yours": round(100.0 * y_verified / el_yours, 1)
                if el_yours else None,
                "theirs": round(100.0 * t_verified / el_theirs, 1)
                if el_theirs else None},
            "exclusions": counters,
            "median_seconds": {"all": overall["median_seconds"],
                               "yours": yours["median_seconds"],
                               "theirs": theirs["median_seconds"]},
            "your_median_seconds": yours["median_seconds"],
            "their_median_seconds": theirs["median_seconds"],
            "mean_seconds": overall["mean_seconds"],
            "your_mean_seconds": yours["mean_seconds"],
            "their_mean_seconds": theirs["mean_seconds"],
            "p90_seconds": {"all": overall["p90_seconds"],
                            "yours": yours["p90_seconds"],
                            "theirs": theirs["p90_seconds"]},
            "min_seconds": overall["min_seconds"],
            "max_seconds": overall["max_seconds"],
            "samples": {"all": overall["sample"], "yours": yours["sample"],
                        "theirs": theirs["sample"]},
            "buckets": buckets,
            "trend": [{"bucket": month, "pairs": len(values),
                       "median_seconds": stats(values)["median_seconds"],
                       "mean_seconds": stats(values)["mean_seconds"]}
                      for month, values in sorted(trend.items())],
            "representative_pairs": {
                "fastest": represent(ordered[:int(limit)]),
                # Descending: the "Slowest responses" table leads with the
                # genuinely slowest pair, mirroring the fastest table.
                "slowest": represent(ordered[-int(limit):][::-1]),
            },
        }

    def analytics_top_conversations(self, name, limit=10):
        """Largest conversations of one scope, for the ranking chart.

        Each row reports the group size, its first/last local dates and the
        subject of the earliest message of the group (lowest row id on
        ties), so the ranking stays stable across re-computations. The
        confirmed base of analytics_conversations applies here too: a
        Message-ID or root contested by a distinct content never forms a
        displayed conversation.
        """
        base = self._confirmed_thread_sql(name, "m")
        groups = (f"SELECT m.thread_root AS root, COUNT(*) AS size, "
                  f"MIN(m.date_ts) AS first_ts, MAX(m.date_ts) AS last_ts "
                  f"{base} GROUP BY m.thread_root HAVING COUNT(*) >= 2 "
                  f"ORDER BY size DESC, first_ts ASC LIMIT ?")
        link = (f' FROM temp."{name}" sx JOIN messages mx ON mx.id = sx.message_id '
                "WHERE mx.thread_root = g.root AND mx.date_ts = g.first_ts ")
        with self._lock:
            rows = self.conn.execute(
                f'''SELECT g.root, g.size AS messages,
                           an_day(g.first_ts) AS first_date,
                           an_day(g.last_ts) AS last_date,
                           (SELECT mx.subject{link}
                            ORDER BY mx.id LIMIT 1) AS subject
                    FROM ({groups}) g
                    ORDER BY g.size DESC, g.first_ts ASC''',
                (int(limit),)).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------ thread extraction

    def thread_pending_count(self, missing_retry_limit=None):
        """Complete messages whose thread metadata has not been read yet.

        Partial rows (attachment payloads not yet downloaded) are excluded
        until they are upgraded; their headers are parsed at upgrade time.
        This is the resume point of the background extraction: it counts
        exactly the rows the next batch must read, so an interrupted run
        continues where it stopped instead of restarting.

        A row whose payload file was missing is pending as long as it may
        still be retried: once ``missing_retry_limit`` attempts are spent it
        is no longer pending (the linkage stays unknown and is reported
        separately), so a permanently absent file cannot withhold the
        conversation figures forever.
        """
        limit_clause = ""
        if missing_retry_limit is not None:
            limit_clause = (" AND NOT (thread_status='missing' AND "
                            "thread_attempts >= %d)" % int(missing_retry_limit))
        with self._lock:
            row = self.conn.execute(
                "SELECT COUNT(*) AS n FROM messages "
                "WHERE complete = 1 AND thread_root IS NULL"
                + limit_clause).fetchone()
            return row["n"] if row else 0

    def thread_extraction_batch(self, batch_size=250,
                                missing_retry_limit=None):
        """The next batch of never-read messages, in row order.

        A row whose payload file was missing stays out of the fetch set for
        the rest of its run: its file cannot return mid-run, so re-reading
        it would spin. Recovery across runs goes through
        :meth:`thread_requeue` (:func:`threads.requeue_recovered_files`),
        bounded by the attempt counter. ``missing_retry_limit`` is kept for
        signature compatibility with :meth:`thread_pending_count`.
        """
        del missing_retry_limit  # the fetch set is never-read rows only
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, eml_relpath, message_id FROM messages "
                "WHERE complete = 1 AND thread_root IS NULL "
                "AND thread_status IS NULL"
                " ORDER BY id LIMIT ?", (int(batch_size),)).fetchall()
            return [dict(r) for r in rows]

    def thread_missing_rows(self):
        """Rows still marked 'missing' (payload file absent at read time)."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, eml_relpath, thread_attempts FROM messages "
                "WHERE thread_status='missing' AND complete=1 "
                "ORDER BY id").fetchall()
            return [dict(r) for r in rows]

    def thread_fetch_rows(self, message_ids=None, batch_size=250,
                          missing_retry_limit=None):
        """The next batch of rows to read, in row order.

        Without ``message_ids`` the batch is the never-read rows (the resume
        point of the archive-wide run: a row whose payload file was missing
        is not re-fetched — its bounded recovery goes through
        :meth:`thread_requeue` at the start of the next run). With
        ``message_ids`` the batch is exactly those rows — the explicit user
        re-parse path, which may include already processed rows and must not
        pick up unrelated pending work.
        """
        del missing_retry_limit  # the fetch set is never-read rows only
        with self._lock:
            if message_ids is None:
                rows = self.conn.execute(
                    "SELECT id, eml_relpath, message_id FROM messages "
                    "WHERE complete = 1 AND thread_root IS NULL "
                    "AND thread_status IS NULL"
                    " ORDER BY id LIMIT ?", (int(batch_size),)).fetchall()
            else:
                ids = [int(i) for i in message_ids if i is not None]
                if not ids:
                    return []
                marks = ",".join("?" * len(ids))
                rows = self.conn.execute(
                    f"SELECT id, eml_relpath, message_id FROM messages "
                    f"WHERE complete = 1 AND id IN ({marks}) "
                    f"ORDER BY id LIMIT ?", ids + [int(batch_size)]
                ).fetchall()
            return [dict(r) for r in rows]

    def thread_requeue(self, message_ids):
        """Reset rows to pending so the extraction reads them again.

        Used for the bounded retry of rows whose payload file has since
        become available: each requeue consumes one attempt, and the
        extraction stops offering a row once the retry limit is spent.
        """
        ids = [int(i) for i in (message_ids or []) if i is not None]
        if not ids:
            return 0
        marks = ",".join("?" * len(ids))
        with self._lock:
            cur = self.conn.execute(
                "UPDATE messages SET msgid_norm=NULL, in_reply_to=NULL, "
                "ref_tail=NULL, thread_root=NULL, thread_status=NULL, "
                "thread_attempts=thread_attempts+1 "
                f"WHERE id IN ({marks}) AND complete=1", ids)
            self.conn.commit()
            return cur.rowcount

    def thread_spend_attempt(self, message_ids):
        """Consume one missing-file retry attempt of each given row.

        The recovery scan of one extraction run checks every 'missing' row
        whose budget is not yet spent; a row whose payload file is *still*
        absent has used up one of its bounded retries by that very check;
        the row keeps its unknown linkage and stays 'missing' (reported
        apart as exhausted once the budget is spent, so it cannot withhold
        the conversation figures forever). Rows that are not 'missing' are
        left untouched.
        """
        ids = [int(i) for i in (message_ids or []) if i is not None]
        if not ids:
            return 0
        marks = ",".join("?" * len(ids))
        with self._lock:
            cur = self.conn.execute(
                "UPDATE messages SET thread_attempts=thread_attempts+1 "
                f"WHERE id IN ({marks}) AND complete=1 "
                "AND thread_status='missing'", ids)
            self.conn.commit()
            return cur.rowcount

    def thread_reparse(self, message_ids=None):
        """User-requested re-read of thread metadata.

        Resets rows of every status (including 'ok' and 'parse_error') back
        to pending and clears the attempt counter, so an explicit user
        request is not bound by the automatic retry limit. Without ids the
        whole archive is re-read.
        """
        with self._lock:
            if message_ids is None:
                cur = self.conn.execute(
                    "UPDATE messages SET msgid_norm=NULL, in_reply_to=NULL, "
                    "ref_tail=NULL, thread_root=NULL, thread_status=NULL, "
                    "thread_attempts=0 WHERE complete=1")
            else:
                ids = [int(i) for i in message_ids if i is not None]
                if not ids:
                    return 0
                marks = ",".join("?" * len(ids))
                cur = self.conn.execute(
                    "UPDATE messages SET msgid_norm=NULL, in_reply_to=NULL, "
                    "ref_tail=NULL, thread_root=NULL, thread_status=NULL, "
                    "thread_attempts=0 "
                    f"WHERE id IN ({marks}) AND complete=1", ids)
            self.conn.commit()
            return cur.rowcount

    def thread_status_counts(self):
        """Lifecycle counts of the thread extraction over the archive."""
        with self._lock:
            rows = self.conn.execute(
                """SELECT COALESCE(thread_status, 'pending') AS status,
                          COUNT(*) AS n
                   FROM messages WHERE complete=1
                   GROUP BY thread_status""").fetchall()
            return {row["status"]: row["n"] for row in rows}

    def apply_thread_batch(self, updates):
        """Persist one batch of extracted thread metadata.

        `updates` maps the message row id to (msgid_norm, in_reply_to,
        ref_tail, thread_root, status): ``status`` is 'ok' when the header
        block was read, 'parse_error' when the file carried no usable
        header block and 'missing' when the payload file was not
        accessible — the last case keeps the linkage columns NULL, so the
        row stays pending for its bounded retry instead of being recorded
        as 'inspected without linkage'. A plain None marks a message whose
        EML file could not be read (legacy shape: missing).
        """
        if not updates:
            return
        with self._lock:
            for row_id, values in updates.items():
                if values is None:
                    self.conn.execute(
                        "UPDATE messages SET thread_status='missing', "
                        "thread_attempts=thread_attempts+1, "
                        "thread_root=NULL WHERE id=? AND complete=1",
                        (row_id,))
                    continue
                msgid, irt, tail, root, status = values
                if status == "missing":
                    self.conn.execute(
                        "UPDATE messages SET thread_status='missing', "
                        "thread_attempts=thread_attempts+1, "
                        "thread_root=NULL WHERE id=? AND complete=1",
                        (row_id,))
                    continue
                if status == "parse_error":
                    self.conn.execute(
                        "UPDATE messages SET msgid_norm='', in_reply_to='', "
                        "ref_tail='', thread_root='', "
                        "thread_status='parse_error' WHERE id=? AND complete=1",
                        (row_id,))
                    continue
                self.conn.execute(
                    "UPDATE messages SET msgid_norm=?, in_reply_to=?, "
                    "ref_tail=?, thread_root=?, thread_status='ok', "
                    # A successful read resets the missing-file retry budget:
                    # the counter counts consecutive failures, not reads.
                    "thread_attempts=0 WHERE id=? AND complete=1",
                    (msgid, irt, tail, root, row_id))
            self.conn.commit()

    # --------------------------------- contact & organization intelligence
    #
    # Directories and entity profiles of the Contacts & Organizations
    # workspace. Every count reuses the shared participant definition of the
    # analytics workspace (sender side: any direction; recipient side: only
    # messages the account actually sent; the account's own addresses and
    # registered aliases excluded, other addresses on the same domain kept),
    # so the directory reconciles with the analytics rankings by construction
    # and every figure stays non-additive across entities, exactly as the
    # workspace documents.

    def entity_participant_union_sql(self, own_addresses=(),
                                     include_drafts=False):
        """All-time external-participant union, one row per (message, address).

        The sender side contributes every non-draft message (a draft was
        never sent, so it is no correspondence); the recipient side only
        messages the account actually sent, mirroring the analytics
        participant union. Each side is deduplicated per (message,
        lowercased address), so an address listed twice in to/cc/bcc counts
        its message once. ``atts`` is the number of attachment records of
        the message — recorded metadata, never a payload read.

        Returns ``(sql, params, own)``: the union SQL, its parameters (the
        embedded direction expression appears once or twice), and the
        lowered own-address list the caller excludes in its outer WHERE.
        """
        own = [str(a).strip().lower() for a in (own_addresses or []) if a]
        expr, expr_params = self._direction_expr(own, alias="m")
        sender_guard = f"AND ({expr}) <> 'draft'" if not include_drafts else ""
        union = (
            "SELECT m.id AS mid, lower(m.sender_email) AS addr, "
            "MIN(m.sender_name) AS nm, m.date_ts AS ts, 'from' AS side, "
            "(SELECT COUNT(*) FROM attachments a WHERE a.message_id = m.id) "
            "AS atts "
            "FROM messages m "
            f"WHERE instr(lower(m.sender_email), '@') > 0 {sender_guard} "
            "GROUP BY m.id, lower(m.sender_email) "
            "UNION ALL "
            "SELECT r.message_id AS mid, lower(r.email) AS addr, "
            "MIN(r.name) AS nm, m.date_ts AS ts, 'to' AS side, "
            "(SELECT COUNT(*) FROM attachments a "
            "WHERE a.message_id = r.message_id) AS atts "
            "FROM recipients r JOIN messages m ON m.id = r.message_id "
            f"WHERE instr(lower(r.email), '@') > 0 AND ({expr}) = 'outgoing' "
            "GROUP BY r.message_id, lower(r.email)")
        params = list(expr_params) * (2 if not include_drafts else 1)
        return union, params, own

    def entity_materialize_participants(self, name, scope_name=None,
                                        own_addresses=(),
                                        include_drafts=False):
        """temp.name — the participant union with scope membership.

        One row per (message, external address) plus ``inscope``: whether
        the message belongs to the selected analytics scope (period,
        folders, direction, drafts handling). Without ``scope_name`` every
        row counts as in scope — the stateless equivalent of a scope without
        filters, and the fast path the workspace takes for its default
        view (no period, no folder restriction, both directions, drafts
        excluded), because the union already carries exactly that scope.
        """
        union, uparams, own = self.entity_participant_union_sql(
            own_addresses, include_drafts)
        own_marks = ",".join("?" * len(own)) if own else ""
        own_clause = f"WHERE u.addr NOT IN ({own_marks})" if own else ""
        join = ""
        if scope_name:
            join = (f'LEFT JOIN temp."{scope_name}" s '
                    "ON s.message_id = u.mid")
        inscope = ("CASE WHEN s.message_id IS NOT NULL THEN 1 ELSE 0 END"
                   if scope_name else "1")
        sql = (f'CREATE TEMP TABLE "{name}" AS '
               "SELECT u.mid AS mid, u.addr AS addr, u.nm AS nm, u.ts AS ts, "
               f"u.side AS side, u.atts AS atts, {inscope} AS inscope "
               f"FROM ({union}) AS u {join} {own_clause}")
        with self._lock:
            self.conn.execute(f'DROP TABLE IF EXISTS temp."{name}"')
            self.conn.execute(sql, uparams + list(own))

    @staticmethod
    def _entity_status_expr(column, aggregate=True):
        """Active/inactive/unknown classification of one last-seen column.

        'unknown' when no dated correspondence is locally known; otherwise
        the comparison of 'now' against the latest known date over the
        configured inactivity threshold (days). Inactivity is a statement
        about recorded correspondence only — never about customers,
        relationships or commercial intent.

        ``aggregate`` wraps the column in MAX(): on for the grouped inner
        queries (one status per grouped entity), off when the column is
        already one value per result row — the organization directory's
        outer query, where a MAX would silently turn the whole paged query
        into one single-group aggregate and collapse every organization
        into a single arbitrary row.
        """
        col = f"MAX({column})" if aggregate else f"({column})"
        return (f"CASE WHEN {col} IS NULL THEN 'unknown' "
                f"WHEN ? - {col} <= ? * 86400 THEN 'active' "
                f"ELSE 'inactive' END")

    def _entity_search_clause(self, query, columns):
        """LIKE search over normalized columns, '' when there is no query.

        The term is matched against the address, the recorded display names
        and the domain of an entity; '%', '_' and backslash are escaped so
        a typed percent stays literal.
        """
        term = str(query or "").strip().lower()
        if not term:
            return "", []
        like = "%" + term.replace("\\", "\\\\").replace("%", "\\%") \
            .replace("_", "\\_") + "%"
        parts = [f"lower(COALESCE({c}, '')) LIKE ? ESCAPE '\\'"
                 for c in columns]
        return "(" + " OR ".join(parts) + ")", [like] * len(columns)

    @staticmethod
    def _entity_org_filter(org_id, domain_column, email_column=None,
                           public_domains=()):
        """Explicit-association filter of one directory, or '' for 'any'.

        ``org_id`` None selects every entity; a negative value selects the
        entities with NO explicit association; a positive id selects the
        entities explicitly associated with that organization. Domains
        associate through domains only, so their directory passes no email
        column. Only stored associations match — nothing is inferred from a
        public provider or a name similarity.

        When ``email_column`` is given (the contact directory) the shared
        public-provider domains of ``public_domains`` (the caller owns the
        list) never attribute an organization to a contact: the unrelated
        users of a shared provider are not members of the organization
        through it. The domain directory passes no email column because a
        domain row reports its own stored association — including a shared
        provider it was explicitly associated with.
        """
        if org_id is None:
            return "", []
        org_id = int(org_id)
        pub = [str(d).strip().lower() for d in (public_domains or []) if d]
        pub_marks = ",".join("?" * len(pub)) if pub else ""
        # A domain association only attributes the organization when the
        # domain is not a shared public provider.
        dom_assoc = (f"SELECT 1 FROM org_directory_domains od "
                     f"WHERE od.org_id = ? AND od.domain = {domain_column}")
        if pub:
            dom_assoc += f" AND od.domain NOT IN ({pub_marks})"
        domain_org = f"EXISTS ({dom_assoc})"
        contact_org = ""
        if email_column:
            contact_org = (" OR EXISTS (SELECT 1 FROM org_directory_contacts "
                           f"oc WHERE oc.org_id = ? AND "
                           f"oc.email = {email_column})")
        if org_id <= 0:
            contact_none = ""
            if email_column:
                contact_none = (" AND NOT EXISTS ("
                                "SELECT 1 FROM org_directory_contacts oc "
                                f"WHERE oc.email = {email_column})")
            dom_none = ("NOT EXISTS (SELECT 1 FROM org_directory_domains od "
                        f"WHERE od.domain = {domain_column}")
            if pub:
                dom_none += f" AND od.domain NOT IN ({pub_marks})"
            return (dom_none + ")" + contact_none), pub
        # Binding order is the lexical order of the placeholders: the domain
        # case carries the organization id, then the provider exclusion
        # list, then (for the contact directory) the contact case carries
        # the organization id again.
        params = [org_id] + pub + ([org_id] if email_column else [])
        return ("(" + domain_org + contact_org + ")", params)

    def entity_contact_directory(self, part_name, query="", sort="recent",
                                 org_id=None, page=1, page_size=25,
                                 inactive_days=90, now=None,
                                 public_domains=()):
        """One page of the contact directory over a materialized participant
        table.

        Every row reconciles with the analytics correspondents ranking of
        the same scope: ``messages``/``incoming``/``outgoing`` count
        deduplicated messages of the selected scope (a message listing the
        same address twice can make in+out exceed the unique count, exactly
        as in the reports); ``first_seen``/``last_seen`` are the dates
        recorded over the entire local archive — they drive the relationship
        status and stay correct when a narrower scope is selected.
        ``attachments`` is the number of attachment records (metadata) of
        the in-scope messages. ``org_*`` carry the names and ids of the
        explicitly associated organizations (contact association or domain
        association), never an inference. A domain association attributes
        the organization only when the domain is not a shared public
        provider (``public_domains``): the unrelated users of a shared
        provider are never members of the organization through it.
        """
        now = int(now if now is not None else time.time())
        days = int(inactive_days if inactive_days is not None else 90)
        pub = [str(d).strip().lower() for d in (public_domains or []) if d]
        pub_marks = ",".join("?" * len(pub)) if pub else ""
        # The domain branch of one attribution subquery: the organization
        # is attributed through the contact's own address, or through its
        # email domain when that domain is not a shared public provider.
        dom_org = (f"SELECT od.org_id FROM org_directory_domains od "
                   f"WHERE od.domain = {self._domain_of('u.addr')}")
        if pub:
            dom_org += f" AND od.domain NOT IN ({pub_marks})"
        order = {
            "messages": "g.messages DESC, g.email ASC",
            "recent": "g.last_seen DESC NULLS LAST, g.email ASC",
            "first": "g.first_seen ASC NULLS LAST, g.email ASC",
            "name": "g.name_sort ASC, g.email ASC",
        }.get(sort, "g.last_seen DESC NULLS LAST, g.email ASC")
        inner = f"""
            SELECT u.addr AS email,
                   GROUP_CONCAT(DISTINCT u.nm) AS names,
                   {self._domain_of('u.addr')} AS domain,
                   COUNT(DISTINCT u.mid) AS messages_all,
                   MIN(u.ts) AS first_seen, MAX(u.ts) AS last_seen,
                   COUNT(DISTINCT CASE WHEN u.inscope = 1 THEN u.mid END)
                       AS messages,
                   SUM(CASE WHEN u.side = 'from' AND u.inscope = 1
                            THEN 1 ELSE 0 END) AS incoming,
                   SUM(CASE WHEN u.side = 'to' AND u.inscope = 1
                            THEN 1 ELSE 0 END) AS outgoing,
                   SUM(CASE WHEN u.inscope = 1 THEN u.atts ELSE 0 END)
                       AS attachments,
                   MIN(COALESCE(NULLIF(u.nm, ''), u.addr)) AS name_sort,
                   {self._entity_status_expr('u.ts')} AS status,
                   (SELECT GROUP_CONCAT(DISTINCT o.name)
                      FROM org_directory o WHERE o.id IN (
                        SELECT oc.org_id FROM org_directory_contacts oc
                        WHERE oc.email = u.addr
                        UNION
                        {dom_org}))
                       AS org_names,
                   (SELECT GROUP_CONCAT(DISTINCT o.id)
                      FROM org_directory o WHERE o.id IN (
                        SELECT oc.org_id FROM org_directory_contacts oc
                        WHERE oc.email = u.addr
                        UNION
                        {dom_org}))
                       AS org_ids
            FROM temp."{part_name}" u
            GROUP BY u.addr
            HAVING COUNT(DISTINCT CASE WHEN u.inscope = 1 THEN u.mid END) > 0"""
        search_clause, search_params = self._entity_search_clause(
            query, ["g.email", "g.names", "g.domain"])
        org_clause, org_params = self._entity_org_filter(
            org_id, "g.domain", "g.email", public_domains=pub)
        parts = [str(t).strip() for t in ("1=1", search_clause, org_clause)
                 if str(t).strip()]
        where = "WHERE " + " AND ".join(parts)
        outer = f"""SELECT g.email AS email, COALESCE(g.names, '') AS names,
                           g.domain AS domain, g.messages AS messages,
                           g.incoming AS incoming, g.outgoing AS outgoing,
                           g.attachments AS attachments,
                           g.first_seen AS first_seen, g.last_seen AS last_seen,
                           g.messages_all AS messages_all,
                           g.status AS status,
                           COALESCE(g.org_names, '') AS org_names,
                           COALESCE(g.org_ids, '') AS org_ids
                    FROM ({inner.strip()}) g {where}
                    ORDER BY {order} LIMIT ? OFFSET ?"""
        offset = max(0, (int(page) - 1) * int(page_size))
        # Binding order follows the lexical position of the parameters: the
        # status expression, then the two attribution subqueries of the
        # inner query (each carries the provider list once), then the outer
        # search and organization filters, then the page.
        params = ([now, days] + pub + pub + search_params + org_params
                  + [int(page_size), offset])
        with self._lock:
            rows = [dict(r) for r in self.conn.execute(outer, params).fetchall()]
            total = self.conn.execute(
                f"SELECT COUNT(*) AS n FROM ({inner.strip()}) g {where}",
                [now, days] + pub + pub + search_params + org_params
            ).fetchone()["n"]
        return {"rows": rows, "total": total, "page": int(page),
                "page_size": int(page_size)}

    def entity_domain_directory(self, part_name, query="", sort="messages",
                                org_id=None, page=1, page_size=25,
                                inactive_days=90, now=None):
        """One page of the email-domain directory.

        The account's own addresses are excluded while other contacts on
        the account's own domain stay included, exactly as the analytics
        domain ranking. ``messages`` counts each relevant message once no
        matter how many of its participants are on the domain. Whether a
        domain is a public provider is the caller's classification
        (export.PUBLIC_PROVIDERS) — a domain is never itself an
        organization here, and ``org_*`` reports only stored associations.
        """
        now = int(now if now is not None else time.time())
        days = int(inactive_days if inactive_days is not None else 90)
        order = {
            "messages": "g.messages DESC, g.domain ASC",
            "recent": "g.last_seen DESC NULLS LAST, g.domain ASC",
            "first": "g.first_seen ASC NULLS LAST, g.domain ASC",
            "name": "g.domain ASC",
        }.get(sort, "g.messages DESC, g.domain ASC")
        inner = f"""
            SELECT {self._domain_of('u.addr')} AS domain,
                   COUNT(DISTINCT u.addr) AS contacts_all,
                   COUNT(DISTINCT CASE WHEN u.inscope = 1 THEN u.addr END)
                       AS contacts,
                   COUNT(DISTINCT u.mid) AS messages_all,
                   MIN(u.ts) AS first_seen, MAX(u.ts) AS last_seen,
                   COUNT(DISTINCT CASE WHEN u.inscope = 1 THEN u.mid END)
                       AS messages,
                   SUM(CASE WHEN u.side = 'from' AND u.inscope = 1
                            THEN 1 ELSE 0 END) AS incoming,
                   SUM(CASE WHEN u.side = 'to' AND u.inscope = 1
                            THEN 1 ELSE 0 END) AS outgoing,
                   SUM(CASE WHEN u.inscope = 1 THEN u.atts ELSE 0 END)
                       AS attachments,
                   {self._entity_status_expr('u.ts')} AS status,
                   (SELECT GROUP_CONCAT(DISTINCT o.name)
                      FROM org_directory o WHERE o.id IN (
                        SELECT od.org_id FROM org_directory_domains od
                        WHERE od.domain = {self._domain_of('u.addr')}))
                       AS org_names,
                   (SELECT GROUP_CONCAT(DISTINCT o.id)
                      FROM org_directory o WHERE o.id IN (
                        SELECT od.org_id FROM org_directory_domains od
                        WHERE od.domain = {self._domain_of('u.addr')}))
                       AS org_ids
            FROM temp."{part_name}" u
            WHERE {self._domain_of('u.addr')} <> ''
            GROUP BY {self._domain_of('u.addr')}
            HAVING COUNT(DISTINCT CASE WHEN u.inscope = 1 THEN u.mid END) > 0"""
        search_clause, search_params = self._entity_search_clause(
            query, ["g.domain", "g.org_names"])
        org_clause, org_params = self._entity_org_filter(org_id, "g.domain")
        parts = [str(t).strip() for t in ("1=1", search_clause, org_clause)
                 if str(t).strip()]
        where = "WHERE " + " AND ".join(parts)
        outer = f"""SELECT g.domain AS domain, g.contacts AS contacts,
                           g.contacts_all AS contacts_all,
                           g.messages AS messages, g.incoming AS incoming,
                           g.outgoing AS outgoing, g.attachments AS attachments,
                           g.first_seen AS first_seen, g.last_seen AS last_seen,
                           g.messages_all AS messages_all, g.status AS status,
                           COALESCE(g.org_names, '') AS org_names,
                           COALESCE(g.org_ids, '') AS org_ids
                    FROM ({inner.strip()}) g {where}
                    ORDER BY {order} LIMIT ? OFFSET ?"""
        offset = max(0, (int(page) - 1) * int(page_size))
        params = ([now, days] + search_params + org_params
                  + [int(page_size), offset])
        with self._lock:
            rows = [dict(r) for r in self.conn.execute(outer, params).fetchall()]
            total = self.conn.execute(
                f"SELECT COUNT(*) AS n FROM ({inner.strip()}) g {where}",
                [now, days] + search_params + org_params).fetchone()["n"]
        return {"rows": rows, "total": total, "page": int(page),
                "page_size": int(page_size)}

    def entity_org_materialize(self, name, part_name, public_domains=()):
        """temp.name(org_id, mid, ts, atts, inscope) — the membership of
        every explicitly associated organization, one row per
        (organization, message), deduplicated across all associated
        contacts and domains: a message spanning several members of one
        organization counts exactly once for it.

        Built only from stored associations (org_directory_domains and
        org_directory_contacts); no domain is ever assumed to be an
        organization, and the account's own addresses are already excluded
        from the participant table. A shared public-provider domain
        (``public_domains``, the caller owns the list) never expands the
        membership to the unrelated users of that provider: its
        association stays stored and is labelled as a shared provider,
        but only the explicitly associated contact addresses are members
        of the organization through it.
        """
        dom = self._domain_of('u.addr')
        pub = [str(d).strip().lower() for d in (public_domains or []) if d]
        # The domain branch keeps the provider domains out of the join, so
        # an address on a shared provider can only enter the membership
        # through its own explicitly stored contact association.
        dom_where = f"JOIN org_directory_domains dd ON dd.domain = {dom}"
        if pub:
            dom_where += (" AND dd.domain NOT IN ("
                          + ",".join("?" * len(pub)) + ")")
        sql = (f'CREATE TEMP TABLE "{name}" AS '
               "SELECT x.org_id AS org_id, x.mid AS mid, "
               "MAX(x.inscope) AS inscope, MAX(x.ts) AS ts, "
               "MAX(x.atts) AS atts FROM ("
               f"SELECT o.id AS org_id, u.mid AS mid, u.inscope AS inscope, "
               f"u.ts AS ts, u.atts AS atts "
               f'FROM temp."{part_name}" u '
               f"{dom_where} "
               f"JOIN org_directory o ON o.id = dd.org_id "
               "UNION "
               f"SELECT o.id AS org_id, u.mid AS mid, u.inscope AS inscope, "
               f"u.ts AS ts, u.atts AS atts "
               f'FROM temp."{part_name}" u '
               "JOIN org_directory_contacts oc ON oc.email = u.addr "
               "JOIN org_directory o ON o.id = oc.org_id) x "
               "GROUP BY x.org_id, x.mid")
        with self._lock:
            self.conn.execute(f'DROP TABLE IF EXISTS temp."{name}"')
            self.conn.execute(sql, pub)

    def entity_org_directory(self, mem_name, query="", sort="messages",
                             page=1, page_size=25, inactive_days=90,
                             now=None, own_addresses=()):
        """One page of the explicitly associated organizations directory.

        Row counts come from the membership table of ``entity_org_materialize``
        (deduplicated per organization), so a message involving several
        associated contacts counts once. Organizations without any
        association — nothing links them to correspondence yet — are listed
        with zero counts instead of being hidden.
        """
        own = [str(a).strip().lower() for a in (own_addresses or []) if a]
        expr, expr_params = self._direction_expr(own, alias="m")
        now = int(now if now is not None else time.time())
        days = int(inactive_days if inactive_days is not None else 90)
        order = {
            "messages": "g.messages DESC, g.name ASC",
            "recent": "g.last_seen DESC NULLS LAST, g.name ASC",
            "first": "g.first_seen ASC NULLS LAST, g.name ASC",
            "name": "g.name ASC",
        }.get(sort, "g.messages DESC, g.name ASC")
        inner = f"""
            SELECT o.id AS id, o.name AS name, o.note AS note,
                   o.created_at AS created_at,
                   (SELECT COUNT(*) FROM org_directory_domains x
                    WHERE x.org_id = o.id) AS domain_count,
                   (SELECT COUNT(*) FROM org_directory_contacts x
                    WHERE x.org_id = o.id) AS contact_count,
                   COALESCE(m.messages_all, 0) AS messages_all,
                   COALESCE(m.messages, 0) AS messages,
                   COALESCE(m.incoming, 0) AS incoming,
                   COALESCE(m.outgoing, 0) AS outgoing,
                   COALESCE(m.attachments, 0) AS attachments,
                   m.first_seen AS first_seen, m.last_seen AS last_seen,
                   (SELECT GROUP_CONCAT(DISTINCT dd.domain)
                    FROM org_directory_domains dd WHERE dd.org_id = o.id)
                       AS domain_list,
                   (SELECT GROUP_CONCAT(DISTINCT oc.email)
                    FROM org_directory_contacts oc WHERE oc.org_id = o.id)
                       AS contact_list
            FROM org_directory o LEFT JOIN (
                SELECT om.org_id AS org_id,
                       COUNT(*) AS messages_all,
                       SUM(om.inscope) AS messages,
                       SUM(CASE WHEN om.inscope = 1 AND ({expr}) = 'incoming'
                                THEN 1 ELSE 0 END) AS incoming,
                       SUM(CASE WHEN om.inscope = 1 AND ({expr}) = 'outgoing'
                                THEN 1 ELSE 0 END) AS outgoing,
                       SUM(CASE WHEN om.inscope = 1 THEN om.atts ELSE 0 END)
                           AS attachments,
                       MIN(om.ts) AS first_seen, MAX(om.ts) AS last_seen
                FROM temp."{mem_name}" om JOIN messages m ON m.id = om.mid
                GROUP BY om.org_id) m ON m.org_id = o.id"""
        search_clause, search_params = self._entity_search_clause(
            query, ["g.name", "g.note", "g.domain_list"])
        parts = [str(t).strip() for t in ("1=1", search_clause)
                 if str(t).strip()]
        where = "WHERE " + " AND ".join(parts)
        status = self._entity_status_expr("g.last_seen", aggregate=False)
        outer = f"""SELECT g.id AS id, g.name AS name, g.note AS note,
                           g.created_at AS created_at,
                           g.domain_count AS domain_count,
                           g.contact_count AS contact_count,
                           g.messages_all AS messages_all,
                           g.messages AS messages, g.incoming AS incoming,
                           g.outgoing AS outgoing,
                           g.attachments AS attachments,
                           g.first_seen AS first_seen, g.last_seen AS last_seen,
                           {status} AS status,
                           COALESCE(g.domain_list, '') AS domain_list,
                           COALESCE(g.contact_list, '') AS contact_list
                    FROM ({inner.strip()}) g {where}
                    ORDER BY {order} LIMIT ? OFFSET ?"""
        offset = max(0, (int(page) - 1) * int(page_size))
        # The direction expression appears twice inside the inner subquery
        # (incoming/outgoing), so its parameters are bound twice.
        # Binding order follows the lexical position of the placeholders:
        # the status expression of the outer SELECT comes first, then the
        # two direction cases of the inner subquery, then the search term
        # and the page. (A different order here silently classifies every
        # message as incoming — the parameters are plain values, so SQLite
        # never raises a count error.)
        params = ([now, days] + list(expr_params) * 2 + search_params
                  + [int(page_size), offset])
        with self._lock:
            rows = [dict(r) for r in self.conn.execute(outer, params).fetchall()]
            total = self.conn.execute(
                f"SELECT COUNT(*) AS n FROM ({inner.strip()}) g {where}",
                list(expr_params) * 2 + search_params).fetchone()["n"]
        return {"rows": rows, "total": total, "page": int(page),
                "page_size": int(page_size)}

    def entity_domain_members(self, part_name, domains):
        """Distinct archived participant addresses on one set of domains.

        Used by the Contacts & Organizations workspace to attribute a
        response to a domain or organization entity: every address of the
        materialized participant union that sits on one of the given email
        domains is a member of that entity. The account's own addresses are
        already absent from the participant union.
        """
        doms = [str(d).strip().lower() for d in (domains or [])
                if str(d).strip()]
        if not doms:
            return []
        marks = ",".join("?" * len(doms))
        with self._lock:
            rows = self.conn.execute(
                f'''SELECT DISTINCT u.addr AS addr
                    FROM temp."{part_name}" u
                    WHERE {self._domain_of('u.addr')} IN ({marks})''',
                doms).fetchall()
        return sorted(row["addr"] for row in rows)

    def entity_recorded_stats(self, part_name, kind, key, mem_name=None,
                              inactive_days=90, now=None):
        """First/latest recorded correspondence and totals of one entity
        over the ENTIRE local archive (no scope), for the relationship
        status card and the 'recorded' dates of the profile.

        ``kind`` is 'contact' (one address), 'domain' (one email domain) or
        'org' (an explicitly associated organization, counted over its
        membership table). Undated messages contribute to the message count
        but never to first/latest, matching the analytics date handling.
        """
        if kind == "contact":
            where, params = "u.addr = ?", [str(key or "").strip().lower()]
            source = f'FROM temp."{part_name}" u'
        elif kind == "domain":
            where = f"{self._domain_of('u.addr')} = ?"
            params = [str(key or "").strip().lower()]
            source = f'FROM temp."{part_name}" u'
        else:
            where, params = "om.org_id = ?", [int(key or 0)]
            source = f'FROM temp."{mem_name}" om'
        now = int(now if now is not None else time.time())
        days = int(inactive_days if inactive_days is not None else 90)
        with self._lock:
            row = self.conn.execute(
                f"""SELECT COUNT(*) AS messages,
                           MIN(ts) AS first_seen, MAX(ts) AS last_seen
                    {source} WHERE {where}""", params).fetchone()
            result = dict(row)
            result["first_seen_ts"] = result["first_seen"]
            result["last_seen_ts"] = result["last_seen"]
            result["first_seen"] = (self.conn.execute(
                "SELECT substr(an_local(?), 1, 10)", (result["first_seen"],)
            ).fetchone()[0] if result["first_seen"] else None)
            result["last_seen"] = (self.conn.execute(
                "SELECT substr(an_local(?), 1, 10)", (result["last_seen"],)
            ).fetchone()[0] if result["last_seen"] else None)
        # Same classification as the directory rows: 'unknown' when no dated
        # correspondence is locally known, otherwise the configured
        # inactivity threshold over the latest RECORDED date — a statement
        # about recorded correspondence only.
        last = result["last_seen_ts"]
        if last is None:
            result["status"] = "unknown"
        elif now - last <= days * 86400:
            result["status"] = "active"
        else:
            result["status"] = "inactive"
        result.pop("first_seen_ts", None)
        result.pop("last_seen_ts", None)
        return result

    def entity_names(self, email):
        """Recorded display names of one contact address, with the number
        of messages carrying each.

        Names are collected from the sender side and the recipient side
        across the whole archive; conflicting names are all reported —
        nothing is merged, and no two addresses are ever combined because
        their names look similar.
        """
        addr = str(email or "").strip().lower()
        with self._lock:
            rows = self.conn.execute(
                """SELECT n.nm AS name, COUNT(*) AS messages,
                          MIN(n.ts) AS first_seen, MAX(n.ts) AS last_seen
                   FROM (
                     SELECT m.id AS mid, m.sender_name AS nm, m.date_ts AS ts
                     FROM messages m WHERE lower(m.sender_email) = ?
                     UNION
                     SELECT r.message_id, r.name, m.date_ts
                     FROM recipients r JOIN messages m ON m.id = r.message_id
                     WHERE lower(r.email) = ?) n
                   GROUP BY n.nm
                   ORDER BY messages DESC, n.nm ASC NULLS LAST""",
                (addr, addr)).fetchall()
        return [dict(r) for r in rows]

    def entity_subjects(self, name, limit=10):
        """Recurring recorded subjects of one populated scope.

        Ranking key is the NORMALIZED subject (lower-cased, surrounding
        whitespace trimmed), so ' Hello ' and 'hello' join one entry (case
        and surrounding whitespace only — a 'Re:' prefix is never
        stripped); the shown literal is the alphabetically first recorded
        variant, never a reconstructed or generated subject. Messages
        without a recorded subject are excluded (no subject is not a
        subject).
        Subject similarity is never used to form a conversation: linkage
        comes only from the recorded thread headers.
        """
        with self._lock:
            rows = self.conn.execute(
                f'''SELECT lower(trim(COALESCE(m.subject, ''))) AS subject_key,
                           COUNT(DISTINCT m.id) AS messages,
                           MIN(COALESCE(m.subject, '')) AS subject
                    FROM temp."{name}" s JOIN messages m ON m.id = s.message_id
                    WHERE lower(trim(COALESCE(m.subject, ''))) <> ''
                    GROUP BY subject_key
                    ORDER BY messages DESC, subject_key ASC
                    LIMIT ?''', (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    def entity_window_counts(self, name, date_from=None, date_to=None):
        """Deduplicated message counts of one populated scope inside one
        date window, for the current-versus-previous-period comparison of
        an entity profile. Drafts follow the scope (included only when the
        scope includes them); undated messages never fall inside a bounded
        window, exactly as the analytics scope handles them.
        """
        clauses, params = [], []
        if date_from is not None:
            clauses.append("date_ts >= ?")
            params.append(int(date_from))
        if date_to is not None:
            clauses.append("date_ts <= ?")
            params.append(int(date_to))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            row = self.conn.execute(
                f'''SELECT COUNT(*) AS messages,
                           COALESCE(SUM(direction = 'incoming'), 0) AS incoming,
                           COALESCE(SUM(direction = 'outgoing'), 0) AS outgoing
                    FROM temp."{name}" {where}''', params).fetchone()
        return dict(row)

    # --------------------------------------------------- organization directory

    def org_directory_list(self):
        """All explicitly associated organizations (id, name, note and the
        count of stored associations), newest first."""
        with self._lock:
            rows = self.conn.execute(
                """SELECT o.id AS id, o.name AS name, o.note AS note,
                          o.created_at AS created_at, o.updated_at AS updated_at,
                          (SELECT COUNT(*) FROM org_directory_domains x
                           WHERE x.org_id = o.id) AS domain_count,
                          (SELECT COUNT(*) FROM org_directory_contacts x
                           WHERE x.org_id = o.id) AS contact_count
                   FROM org_directory o
                   ORDER BY o.name_norm ASC""").fetchall()
        return [dict(r) for r in rows]

    def org_directory_all_associations(self):
        """Every stored association, grouped per organization.

        The directory filter and the contact/domain rows resolve
        associations with one lookup each; the profile resolves the
        association lists the same way.
        """
        with self._lock:
            rows = self.conn.execute(
                """SELECT o.id AS org_id, o.name AS org_name,
                          'domain' AS kind, dd.domain AS value,
                          dd.source AS source, dd.created_at AS created_at
                   FROM org_directory o JOIN org_directory_domains dd
                     ON dd.org_id = o.id
                   UNION ALL
                   SELECT o.id, o.name, 'contact', oc.email, oc.source,
                          oc.created_at
                   FROM org_directory o JOIN org_directory_contacts oc
                     ON oc.org_id = o.id
                   ORDER BY 2 ASC, 4 ASC, 5 ASC""").fetchall()
        return [dict(r) for r in rows]

    def org_directory_get(self, org_id):
        """One organization with its stored association lists, or None."""
        with self._lock:
            row = self.conn.execute(
                """SELECT o.id AS id, o.name AS name, o.note AS note,
                          o.created_at AS created_at, o.updated_at AS updated_at
                   FROM org_directory o WHERE o.id = ?""",
                (int(org_id),)).fetchone()
            if row is None:
                return None
            result = dict(row)
            result["domains"] = [dict(r) for r in self.conn.execute(
                """SELECT domain AS value, source, created_at
                   FROM org_directory_domains WHERE org_id = ?
                   ORDER BY domain ASC""", (int(org_id),)).fetchall()]
            result["contacts"] = [dict(r) for r in self.conn.execute(
                """SELECT email AS value, source, created_at
                   FROM org_directory_contacts WHERE org_id = ?
                   ORDER BY email ASC""", (int(org_id),)).fetchall()]
        return result

    def org_directory_create(self, name, note=""):
        """Create one explicitly associated organization. Returns its id,
        or None when the name is empty or already taken."""
        clean = str(name or "").strip()
        if not clean:
            return None
        norm = normalize_name(clean)
        if not norm:
            return None
        stamp = utc_now_iso()
        with self._lock:
            exists = self.conn.execute(
                "SELECT 1 FROM org_directory WHERE name_norm = ?",
                (norm,)).fetchone()
            if exists:
                return None
            cur = self.conn.execute(
                "INSERT INTO org_directory (name, name_norm, note, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (clean, norm, str(note or "").strip(), stamp, stamp))
            self.conn.commit()
            return cur.lastrowid

    def org_directory_update(self, org_id, name=None, note=None):
        """Rename and/or re-note one organization. Returns whether it
        existed and the new name was not already taken by another."""
        org_id = int(org_id)
        clean = str(name or "").strip() if name is not None else None
        if clean == "":
            return False  # an explicitly empty name is never a rename
        norm = normalize_name(clean) if clean else None
        if clean and not norm:
            return False
        with self._lock:
            row = self.conn.execute(
                "SELECT name_norm FROM org_directory WHERE id = ?",
                (org_id,)).fetchone()
            if row is None:
                return False
            if norm and norm != row["name_norm"]:
                clash = self.conn.execute(
                    "SELECT 1 FROM org_directory WHERE name_norm = ? "
                    "AND id <> ?", (norm, org_id)).fetchone()
                if clash:
                    return False
            sets, params = [], []
            if clean:
                sets.extend(["name = ?", "name_norm = ?"])
                params += [clean, norm]
            if note is not None:
                sets.append("note = ?")
                params.append(str(note or "").strip())
            if not sets:
                return True
            sets.append("updated_at = ?")
            params.append(utc_now_iso())
            params.append(org_id)
            self.conn.execute(
                f"UPDATE org_directory SET {', '.join(sets)} WHERE id = ?",
                params)
            self.conn.commit()
            return True

    def org_directory_delete(self, org_id):
        """Delete one organization and ONLY its local associations.

        Archived messages, contacts and attachment records are untouched:
        the cascade removes association rows, nothing else, and the
        correspondence of the former members stays fully intact.
        """
        with self._lock:
            self.conn.execute(
                "DELETE FROM org_directory WHERE id = ?", (int(org_id),))
            self.conn.commit()
            return True

    def org_directory_associate(self, org_id, kind, value):
        """Associate one domain or contact address with one organization.

        The value is normalized (lower-cased, trimmed) and must carry an '@'
        for a contact (a bare local part is never an address). Duplicates
        are ignored. Returns True when a new association was stored.
        """
        org_id = int(org_id)
        kind = str(kind or "").strip().lower()
        clean = str(value or "").strip().lower()
        if kind not in ("domain", "contact") or not clean:
            return False
        if kind == "contact" and "@" not in clean:
            return False
        table = ("org_directory_domains" if kind == "domain"
                 else "org_directory_contacts")
        column = "domain" if kind == "domain" else "email"
        with self._lock:
            cur = self.conn.execute(
                f"INSERT OR IGNORE INTO {table} (org_id, {column}, source, "
                "created_at) VALUES (?, ?, 'user', ?)",
                (org_id, clean, utc_now_iso()))
            self.conn.commit()
            return cur.rowcount > 0

    def org_directory_dissociate(self, org_id, kind, value):
        """Remove one stored association. The messages that matched it stay
        exactly where they are; only the association is forgotten."""
        org_id = int(org_id)
        kind = str(kind or "").strip().lower()
        clean = str(value or "").strip().lower()
        if kind not in ("domain", "contact") or not clean:
            return False
        table = ("org_directory_domains" if kind == "domain"
                 else "org_directory_contacts")
        column = "domain" if kind == "domain" else "email"
        with self._lock:
            self.conn.execute(
                f"DELETE FROM {table} WHERE org_id = ? AND {column} = ?",
                (org_id, clean))
            self.conn.commit()
            return True

    # --------------------------------------------------------- topic insights

    def topic_pending_count(self):
        """Messages still waiting for the term index (complete rows only).

        Partial rows (archived without full metadata) are never offered to
        the extractor; their terms stay unknown instead of half-indexed.
        """
        with self._lock:
            (n,) = self.conn.execute(
                "SELECT COUNT(*) FROM messages "
                "WHERE topic_index IS NULL AND complete = 1").fetchone()
            return n

    def topic_fetch_rows(self, batch_size):
        """One bounded batch of pending messages with their stored text.

        The subject and the plain body live in the archive database (written
        at synchronization time), so the extraction never opens an EML file
        and never touches an attachment payload.
        """
        with self._lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT id, subject, plain_body FROM messages "
                "WHERE topic_index IS NULL AND complete = 1 "
                "ORDER BY id LIMIT ?", (int(batch_size),)).fetchall()]

    def topic_apply_batch(self, terms_by_message, indexes):
        """Persist one extraction batch: term rows plus the lifecycle mark.

        ``terms_by_message`` maps a message id to a list of
        (n, src, term, count, stop) rows; ``indexes`` maps it to its
        'topic_index' lifecycle value. The batch only ever inserts rows and
        fills a NULL column, so a cancellation mid-run leaves a partially
        indexed archive that the next run completes from where it stopped.
        """
        rows = []
        for mid, terms in terms_by_message.items():
            for n, src, term, count, stop in terms:
                rows.append((mid, n, src, term, count, stop))
        with self._lock:
            if rows:
                self.conn.executemany(
                    "INSERT OR REPLACE INTO topic_terms "
                    "(message_id, n, src, term, count, stop) "
                    "VALUES (?, ?, ?, ?, ?, ?)", rows)
            for mid, status in indexes.items():
                self.conn.execute(
                    "UPDATE messages SET topic_index = ? WHERE id = ?",
                    (status, int(mid)))
            self.conn.commit()

    def topic_reparse(self, message_ids=None):
        """Reset rows back to pending so the extractor reads them again.

        An explicit user request: the term rows of the selected messages are
        dropped and their lifecycle mark cleared. Without ids the whole index
        is reset. Message data is never touched. Deleting rows only frees
        B-tree pages inside the database file; reclaiming the space on disk
        is the caller's separate, explicit step (see topic_vacuum), so the
        two effects are never conflated.
        """
        with self._lock:
            if message_ids:
                marks = ",".join("?" * len(message_ids))
                params = [int(i) for i in message_ids]
                self.conn.execute(
                    f"DELETE FROM topic_terms WHERE message_id IN ({marks})",
                    params)
                self.conn.execute(
                    f"UPDATE messages SET topic_index = NULL "
                    f"WHERE id IN ({marks})", params)
            else:
                self.conn.execute("DELETE FROM topic_terms")
                self.conn.execute(
                    "UPDATE messages SET topic_index = NULL")
            self.conn.commit()

    def topic_vacuum(self):
        """Reclaim the database file space freed by a full index reset.

        VACUUM rewrites the whole file outside any transaction, so it is only
        ever called for an explicit, user-visible removal of the whole term
        index — and only when no other writer can be active. Partial
        reparse deliberately does NOT vacuum: the freed pages are reused by
        the next extraction batches, which is honest and cheap.
        """
        with self._lock:
            self.conn.execute("VACUUM")
            self.conn.commit()

    # Row overhead of the compact (WITHOUT ROWID) term index measured on a
    # synthetic sample: about 37 bytes per row regardless of vocabulary
    # (the term text itself lives in the key plus the two indexes). Used only
    # for the labeled "about" estimate of index storage; row counts are exact.
    TOPIC_TERMS_BYTES_PER_ROW = 37

    def topic_terms_stats(self):
        """Exact row counts plus a labeled storage estimate of the term index.

        Rows, distinct terms and the pending text volume are exact; the byte
        figure is an approximation, surfaced as "about", because per-object
        page accounting (dbstat) is unavailable in this SQLite build.
        """
        with self._lock:
            rows, distinct = self.conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT term) FROM topic_terms"
            ).fetchone()
            pending_text = self.conn.execute(
                "SELECT COALESCE(SUM(LENGTH(subject) + LENGTH(plain_body)), 0) "
                "FROM messages WHERE topic_index IS NULL AND complete = 1"
            ).fetchone()[0]
        est = rows * self.TOPIC_TERMS_BYTES_PER_ROW
        # A pending message carries the same text shape as an indexed one:
        # the measured sample held about 4.44 text bytes per term row, so the
        # same per-row constant estimates the storage a full build would add.
        est_build = pending_text * self.TOPIC_TERMS_BYTES_PER_ROW / 4.44
        return {"rows": int(rows), "distinct_terms": int(distinct),
                "est_bytes": int(est), "est_build_bytes": int(est_build)}

    def topic_terms_migrate_layout(self):
        """One-time move of an old rowid topic_terms table to the compact
        WITHOUT ROWID layout (~4x smaller for the same rows).

        The table is derived data, so a failed migration is never fatal: the
        layout simply stays the old (larger) one and everything still works.
        Idempotent — a table already in the compact layout is a no-op.
        """
        with self._lock:
            row = self.conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' "
                "AND name = 'topic_terms'").fetchone()
            if not row or "WITHOUT ROWID" in (row[0] or ""):
                return False
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                self.conn.execute("ALTER TABLE topic_terms RENAME TO topic_terms_old")
                self.conn.execute(
                    "CREATE TABLE topic_terms ("
                    "message_id INTEGER NOT NULL REFERENCES messages(id) "
                    "ON DELETE CASCADE, n INTEGER NOT NULL, "
                    "src TEXT NOT NULL, term TEXT NOT NULL, "
                    "count INTEGER NOT NULL DEFAULT 1, "
                    "stop INTEGER NOT NULL DEFAULT 0, "
                    "PRIMARY KEY (message_id, n, src, term)) WITHOUT ROWID")
                self.conn.execute(
                    "INSERT INTO topic_terms (message_id, n, src, term, count, stop) "
                    "SELECT message_id, n, src, term, count, stop "
                    "FROM topic_terms_old")
                self.conn.execute("DROP TABLE topic_terms_old")
                self.conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_topic_terms_rank "
                    "ON topic_terms(n, src, term)")
                self.conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_topic_terms_term "
                    "ON topic_terms(term)")
                self.conn.commit()
                return True
            except Exception:
                self.conn.rollback()
                logger.error("topic_terms layout migration failed\n%s",
                             traceback.format_exc())
                return False

    def topic_index_status(self):
        """Coverage of the term index over the complete rows of the archive."""
        with self._lock:
            row = self.conn.execute(
                """SELECT COUNT(*) AS total,
                          COALESCE(SUM(topic_index IS NULL), 0) AS pending,
                          COALESCE(SUM(topic_index = 'ok'), 0) AS full_text,
                          COALESCE(SUM(topic_index IN
                                       ('subject_only', 'body_only')), 0)
                              AS partial,
                          COALESCE(SUM(topic_index = 'empty'), 0) AS empty_text
                   FROM messages WHERE complete = 1""").fetchone()
            return dict(row)

    def topic_list(self):
        """Every stored topic definition with its keyword counts."""
        with self._lock:
            return [dict(r) for r in self.conn.execute(
                """SELECT t.id AS id, t.name AS name,
                          t.match_mode AS match_mode, t.sources AS sources,
                          t.note AS note, t.created_at AS created_at,
                          t.updated_at AS updated_at,
                          (SELECT COUNT(*) FROM topic_keywords k
                           WHERE k.topic_id = t.id AND k.mode = 'include')
                              AS include_count,
                          (SELECT COUNT(*) FROM topic_keywords k
                           WHERE k.topic_id = t.id AND k.mode = 'exclude')
                              AS exclude_count
                   FROM topics t ORDER BY t.name ASC""").fetchall()]

    def topic_get(self, topic_id):
        """One topic definition with its keywords, or None."""
        with self._lock:
            row = self.conn.execute(
                "SELECT id, name, match_mode, sources, note, created_at, "
                "updated_at FROM topics WHERE id = ?",
                (int(topic_id),)).fetchone()
            if row is None:
                return None
            result = dict(row)
            result["keywords"] = [dict(r) for r in self.conn.execute(
                "SELECT mode, kind, value, value_raw, position "
                "FROM topic_keywords WHERE topic_id = ? "
                "ORDER BY mode ASC, position ASC", (int(topic_id),)
            ).fetchall()]
            return result

    def topic_create(self, name, match_mode, sources, note, keywords):
        """Create one topic definition. Returns its id, or None when the
        name is empty or already taken."""
        clean = str(name or "").strip()
        norm = normalize_name(clean)
        if not norm:
            return None
        with self._lock:
            try:
                cur = self.conn.execute(
                    "INSERT INTO topics (name, name_norm, match_mode, "
                    "sources, note, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (clean, norm, str(match_mode or "any"),
                     str(sources or "both"), str(note or ""),
                     utc_now_iso(), utc_now_iso()))
            except sqlite3.IntegrityError:
                return None
            topic_id = cur.lastrowid
            self._topic_store_keywords(topic_id, keywords)
            self.conn.commit()
            return topic_id

    def topic_update(self, topic_id, name, match_mode, sources, note,
                     keywords):
        """Rename and/or re-define one topic. A name clash with another
        topic is rejected (None), as is an unknown topic id (False); the
        definition change never touches the term index — the index is
        definition-independent, so changing a topic re-evaluates it over
        the same indexed terms."""
        topic_id = int(topic_id)
        clean = str(name or "").strip()
        norm = normalize_name(clean)
        if not norm:
            return False
        with self._lock:
            clash = self.conn.execute(
                "SELECT id FROM topics WHERE name_norm = ? AND id <> ?",
                (norm, topic_id)).fetchone()
            if clash is not None:
                return None
            cur = self.conn.execute(
                "UPDATE topics SET name = ?, name_norm = ?, match_mode = ?, "
                "sources = ?, note = ?, updated_at = ? WHERE id = ?",
                (clean, norm, str(match_mode or "any"),
                 str(sources or "both"), str(note or ""),
                 utc_now_iso(), topic_id))
            if cur.rowcount == 0:
                # Unknown topic: refuse here, before the keyword rows would
                # violate their foreign key to a topics row that does not
                # exist.
                return False
            self._topic_store_keywords(topic_id, keywords)
            self.conn.commit()
            return True

    def _topic_store_keywords(self, topic_id, keywords):
        """Replace the keyword rows of one topic (normalized and validated
        by the caller; storage only persists them)."""
        self.conn.execute(
            "DELETE FROM topic_keywords WHERE topic_id = ?", (int(topic_id),))
        rows = []
        for i, kw in enumerate(keywords or []):
            rows.append((int(topic_id), str(kw["mode"]), str(kw["kind"]),
                         str(kw["value"]), str(kw["value_raw"]), int(i)))
        if rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO topic_keywords "
                "(topic_id, mode, kind, value, value_raw, position) "
                "VALUES (?, ?, ?, ?, ?, ?)", rows)

    def topic_delete(self, topic_id):
        """Delete one topic definition and only its keyword rows. The term
        index and every archived message stay exactly where they are."""
        with self._lock:
            self.conn.execute(
                "DELETE FROM topics WHERE id = ?", (int(topic_id),))
            self.conn.commit()
            return True

    @staticmethod
    def _topic_src_marks(sources):
        """Literal SQL source list of one topic's source selection. The
        values are constrained to the two stored literals, so inlining them
        cannot inject anything."""
        if sources == "subject":
            return "'subject'"
        if sources == "body":
            return "'body'"
        return "'subject','body'"

    def topic_predicate(self, topic_id, alias="m"):
        """Canonical SQL fragment (AND-able) selecting exactly the messages
        of one topic definition.

        The fragment addresses the messages table through ``alias`` and
        re-evaluates the stored definition over topic_terms, so the topic
        statistics, its drilled message list and the exported workbook all
        share one definition of the message set — a figure and its drill can
        never drift apart. ANY/ALL applies to the included terms; the
        excluded ones always apply. Returns ('0', []) for an unknown,
        keyword-less or include-less topic: an undefined topic matches
        nothing, never the whole archive.
        """
        topic_id = int(topic_id)
        with self._lock:
            topic = self.conn.execute(
                "SELECT match_mode, sources FROM topics WHERE id = ?",
                (topic_id,)).fetchone()
            if topic is None:
                return "0", []
            kws = [dict(r) for r in self.conn.execute(
                "SELECT mode, kind, value FROM topic_keywords "
                "WHERE topic_id = ?", (topic_id,)).fetchall()]
        src_marks = self._topic_src_marks(topic["sources"])
        inc_conds, inc_params = [], []
        exc_conds, exc_params = [], []
        for kw in kws:
            # The n-gram length of the stored term: one for a word, the
            # token count for a phrase (the normalized value joins its
            # tokens with single spaces).
            n = 1 if kw["kind"] == "word" else max(
                1, len(str(kw["value"]).split()))
            exists = (f"EXISTS (SELECT 1 FROM topic_terms t "
                      f"WHERE t.message_id = {alias}.id AND t.n = {int(n)} "
                      f"AND t.src IN ({src_marks}) AND t.term = ?)")
            if str(kw["mode"]) == "exclude":
                exc_conds.append("NOT " + exists)
                exc_params.append(str(kw["value"]))
            else:
                inc_conds.append(exists)
                inc_params.append(str(kw["value"]))
        if not inc_conds:
            return "0", []
        joiner = " AND " if topic["match_mode"] == "all" else " OR "
        sql = "(" + joiner.join(inc_conds) + ")"
        if exc_conds:
            sql += " AND " + " AND ".join(exc_conds)
        return sql, inc_params + exc_params

    def topic_message_count(self, topic_id):
        """Number of messages matching one topic definition (no temp table:
        a single bounded aggregate over topic_terms)."""
        pred, params = self.topic_predicate(topic_id)
        if pred == "0":
            return 0
        with self._lock:
            (n,) = self.conn.execute(
                f"SELECT COUNT(*) FROM messages m WHERE {pred}",
                params).fetchone()
            return n

    def topic_materialize(self, name, topic_id, own_addresses=(),
                          direction="both", include_drafts=False,
                          date_from=None, date_to=None, folder_ids=()):
        """temp.name in the analytics-scope shape: exactly the messages of
        one topic definition, with their classified direction and date, so
        every analytics aggregate (KPIs, activity, correspondents, domains)
        reads the topic's message set through the very aggregations of the
        analytics workspace. The optional date window and folder selection
        narrow the set without changing how the definition is evaluated.
        """
        pred, pred_params = self.topic_predicate(topic_id)
        expr, expr_params = self._direction_expr(own_addresses)
        clauses = [pred]
        params = list(expr_params) + list(pred_params)
        if date_from is not None:
            clauses.append("m.date_ts >= ?")
            params.append(int(date_from))
        if date_to is not None:
            clauses.append("m.date_ts <= ?")
            params.append(int(date_to))
        folders = [int(f) for f in (folder_ids or []) if f]
        if folders:
            marks = ",".join("?" * len(folders))
            clauses.append(
                f"m.id IN (SELECT message_id FROM message_folders "
                f"WHERE folder_id IN ({marks}))")
            params.extend(folders)
        outer = []
        if not include_drafts:
            outer.append("t.direction <> 'draft'")
        if direction in ("incoming", "outgoing"):
            outer.append("t.direction = ?")
            params.append(direction)
        filter_sql = ("WHERE " + " AND ".join(outer)) if outer else ""
        sql = (f'CREATE TEMP TABLE "{name}" AS '
               "SELECT * FROM ("
               "SELECT m.id AS message_id, m.date_ts, "
               "NULLIF(m.date_utc, '') AS date_text, "
               "m.complete AS complete, "
               f"({expr}) AS direction "
               "FROM messages m WHERE "
               + " AND ".join(clauses) + f") AS t {filter_sql}")
        with self._lock:
            self.conn.execute(f'DROP TABLE IF EXISTS temp."{name}"')
            self.conn.execute(sql, params)

    def topic_term_ranking(self, n, limit=25, date_from=None, date_to=None,
                           folder_ids=(), min_len=2, own_addresses=None,
                           direction="both", include_drafts=False):
        """Top terms of one n-gram length over an optional period/folder
        window.

        Each row reports the term, its total occurrences (SUM count) and the
        unique messages carrying it (COUNT DISTINCT): the two figures are
        always reported apart — an occurrence count is never presented as a
        message count. Stopword-flagged terms and one-character tokens stay
        out of the ranking; the flags are presentation-level only, the
        stored terms are never altered and a topic keyword always matches
        its terms verbatim.

        Direction and drafts follow the same toolbar semantics as the topic
        statistics (the shared classifier of every workspace), so the
        ranking and its drill-down cover exactly the same messages.
        """
        clauses = ["tt.n = ?", "tt.stop = 0"]
        params = [int(n)]
        if n == 1:
            clauses.append("length(tt.term) >= ?")
            params.append(int(min_len))
        # Message-level window (period, folders, direction, drafts). The
        # classifier runs once per message inside the subquery, never once
        # per term row: a ranking aggregates millions of term rows, and
        # evaluating the draft/direction CASE per row made the ranking a
        # background job instead of an interactive figure.
        msg_clauses = []
        msg_params = []
        if date_from is not None:
            msg_clauses.append("m.date_ts >= ?")
            msg_params.append(int(date_from))
        if date_to is not None:
            msg_clauses.append("m.date_ts <= ?")
            msg_params.append(int(date_to))
        if folder_ids:
            marks = ",".join("?" * len(folder_ids))
            msg_clauses.append(
                f"m.id IN (SELECT message_id FROM message_folders "
                f"WHERE folder_id IN ({marks}))")
            msg_params += [int(f) for f in folder_ids]
        # Optional direction/drafts window: the same classifier the topic
        # statistics materialize, applied on the joined messages table so
        # the ranking and the drill-down of one of its rows agree exactly.
        if own_addresses is not None and (
                direction in ("incoming", "outgoing") or not include_drafts):
            expr, expr_params = self._direction_expr(own_addresses)
            if not include_drafts:
                msg_clauses.append(f"({expr}) <> 'draft'")
                msg_params += list(expr_params)
            if direction in ("incoming", "outgoing"):
                msg_clauses.append(f"({expr}) = ?")
                msg_params += list(expr_params) + [str(direction)]
        if msg_clauses:
            clauses.append("tt.message_id IN (SELECT m.id FROM messages m "
                           "WHERE " + " AND ".join(msg_clauses) + ")")
            params += msg_params
        where = " AND ".join(clauses)
        sql = f"""SELECT tt.term AS term, SUM(tt.count) AS occurrences,
                         COUNT(DISTINCT tt.message_id) AS messages
                  FROM topic_terms tt
                  WHERE {where}
                  GROUP BY tt.term
                  ORDER BY occurrences DESC, messages DESC, tt.term ASC
                  LIMIT ?"""
        params.append(int(limit))
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def topic_set_overlap(self, name_a, name_b):
        """Messages shared by two materialized topic sets (the exact
        intersection of the two message sets, not an estimate)."""
        with self._lock:
            (n,) = self.conn.execute(
                f'SELECT COUNT(*) FROM temp."{name_a}" a '
                f'JOIN temp."{name_b}" b '
                f'ON b.message_id = a.message_id').fetchone()
            return n

    def message_count(self):
        """Total archived messages of this account database (content-level
        dedup: one row per unique message, exactly as the KPIs count)."""
        with self._lock:
            (n,) = self.conn.execute(
                "SELECT COUNT(*) FROM messages").fetchone()
            return n


def content_hash_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def eml_relpath_for(content_hash: str) -> str:
    return os.path.join("eml", content_hash[:2], content_hash + ".eml")
