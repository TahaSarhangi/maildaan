"""Topic & Market Insights workspace core for MailDaan.

A fully offline workspace over the user's own archived correspondence:

* word- and phrase-frequency analysis (one-, two- and three-word terms,
  Persian and English side by side — the archive's own languages are the
  analysis's languages);
* user-defined topics: included and excluded keywords and phrases, ANY or
  ALL matching, and a choice of message sources (subject, body or both);
* per-topic statistics, timelines and period comparisons, the topic's
  contacts, email domains and the organizations explicitly associated with
  them in the Contacts & Organizations workspace;
* comparative topic analysis, including the exact overlap between two
  topics' message sets;
* exact drill-down into the matching archived messages, and bilingual Excel
  reports.

Everything is computed locally from the per-message term index
(``topic_terms``), built once by the resumable extractor of this module;
every later figure is a SQL aggregation over that index and the stored
message metadata, so ordinary navigation never rescans a message body.

Honesty rules this workspace the same way it rules the analytics one. A
topic is a research lens over the user's own archive — never a claim about
a verified market share, demand, sentiment or intent; word and phrase
frequencies count occurrences and unique matching messages and never dress
one as the other; and the workspace reports what its text evidence covers
(subject-only, body-only or both) instead of pretending every archived
message is fully available. Quoted replies, forwarded content and
signatures stay in the analyzed text (they are part of the archive's own
correspondence); the stopword list below is presentation-level only: it
shapes the frequency rankings but never alters a topic definition — the
keywords of a topic always match the indexed terms verbatim.
"""

import re
import threading
import time

import analytics
import export
import storage

# Per-request temporary tables (the same namespace convention as the
# analytics and contacts workspaces; every request drops and recreates its
# own, so a concurrent request can never read another request's table).
SCOPE_TABLE = "mda_tp_scope"        # one topic's message set (scope shape)
SCOPE_TABLE_PREV = "mda_tp_prev"    # shifted window of the period compare
SET_TABLE = "mda_tp_set"            # comparative analysis: one topic's set

# One extraction batch: bounded so the run reports progress often and can
# be cancelled at a batch boundary at any archive size.
BATCH = 500

# Presentation-level stopword list. It keeps the word/phrase rankings
# meaningful (the, and, و، در … dominate every corpus) and is shown as-is
# in the workspace; it is NEVER applied to a topic definition — topic
# keywords match the indexed terms verbatim.
ENGLISH_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "of", "to",
    "in", "on", "at", "by", "for", "with", "from", "as", "is", "are", "was",
    "were", "be", "been", "being", "am", "it", "its", "this", "that",
    "these", "those", "he", "she", "they", "we", "you", "i", "his", "her",
    "their", "our", "your", "my", "me", "him", "them", "us", "not", "no",
    "so", "too", "very", "can", "will", "just", "should", "would", "could",
    "may", "might", "must", "about", "into", "over", "under", "after",
    "before", "between", "out", "off", "up", "down", "again", "once",
    "here", "there", "when", "where", "why", "how", "what", "which", "who",
    "whom", "has", "have", "had", "do", "does", "did", "done", "also",
    "more", "most", "some", "any", "all", "other", "such", "than", "only",
    "its",
})
PERSIAN_STOPWORDS = frozenset({
    "و", "در", "به", "از", "که", "را", "با", "این", "آن", "است", "بود",
    "برای", "تا", "بر", "هر", "نه", "یا", "نیز", "هم", "شده", "بودن",
    "همه", "اگر", "اما", "چون", "پس", "زیرا", "خود", "ما", "شما", "او",
    "من", "تو", "آنها", "اینها", "چه", "کی", "می", "نمی", "های", "ها",
    "شد", "شوند", "کنند", "کرده",
})
STOPWORDS = ENGLISH_STOPWORDS | PERSIAN_STOPWORDS

# Word tokens: letters and digits (Unicode — Persian/Arabic script
# included). Underscore is NOT a word character, so snake_case identifiers
# split into their parts like every other punctuation-separated word.
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
# Sentence and line terminators: phrases are never built across one of
# these (no "regards. best" bigram), while punctuation inside a sentence
# does not break a phrase ("meeting, agenda" is one segment).
_SEGMENT_RE = re.compile(r"[.!?؟…\n\r]+")


class TopicExtractionCancelled(Exception):
    """Raised inside an extraction when it must stop.

    Cancellation is always safe: the extraction only ever inserts term
    rows and fills the NULL lifecycle column, so stopping mid-run leaves a
    partially indexed archive that the next run completes from where it
    stopped — no message is ever half-analyzed and none is re-read.
    """


class TopicExtractionState:
    """Thread-safe snapshot of one term-index extraction's progress.

    Mirrors the thread extraction state so the frontend polls one bounded
    archive-wide pass the same way: real progress (how many of how many
    messages indexed) and cancellation at any time.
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
        self.terms = 0          # term rows written by this run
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
            self.terms = 0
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

    def note_terms(self, n):
        with self.lock:
            self.terms += int(n)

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
                "terms": self.terms,
                "elapsed_seconds": round(elapsed, 1),
                "error_key": self.error_key,
            }


def tokenize(text):
    """Word tokens of one text, normalized (NFKC, Persian variants folded,
    case-folded) — the very normalization the search index uses, so a term
    and a search hit agree on the same word form."""
    norm = storage.normalize_text(text or "")
    return _TOKEN_RE.findall(norm)


def _is_stop_token(tok):
    return len(tok) <= 1 or tok in STOPWORDS


def index_text(text):
    """(n, term) -> [count, stop] map of one source text.

    Single words (n=1) plus two- and three-word phrases (n=2, n=3) built
    only inside one sentence/line segment — never across a boundary.
    """
    counts = {}
    norm = storage.normalize_text(text or "")
    for segment in _SEGMENT_RE.split(norm):
        tokens = _TOKEN_RE.findall(segment)
        for tok in tokens:
            entry = counts.get((1, tok))
            if entry is None:
                counts[(1, tok)] = [1, 1 if _is_stop_token(tok) else 0]
            else:
                entry[0] += 1
        for n in (2, 3):
            for i in range(len(tokens) - n + 1):
                chunk = tokens[i:i + n]
                phrase = " ".join(chunk)
                stop = 1 if all(_is_stop_token(w) for w in chunk) else 0
                entry = counts.get((n, phrase))
                if entry is None:
                    counts[(n, phrase)] = [1, stop]
                else:
                    entry[0] += 1
    return counts


def message_index(subject, body):
    """(n, src, term) -> (count, stop) of one message, from its two stored
    text sources. The lifecycle value follows which source carried text —
    the workspace reports that coverage instead of pretending every
    archived message is fully available."""
    out = {}
    for src, text in (("subject", subject), ("body", body)):
        for (n, term), (count, stop) in index_text(text).items():
            out[(n, src, term)] = (count, stop)
    has_subject = bool(str(subject or "").strip())
    has_body = bool(str(body or "").strip())
    status = ("ok" if has_subject and has_body else
              "subject_only" if has_subject else
              "body_only" if has_body else "empty")
    return out, status


def extract_topic_index(db, state, cancel=None, progress=None,
                        abort_check=None, batch_size=BATCH):
    """Index the archived text of every message of one account, once.

    ``db`` is an open ``ArchiveDB``, ``state`` a
    :class:`TopicExtractionState` updated as the run advances, ``cancel`` a
    ``threading.Event`` and ``abort_check`` a callable returning a reason
    string (or None); setting either stops the run at the next batch
    boundary as cancelled. The run is resumable: rows are read in id order
    and each processed row is marked, so restarting continues with the
    first unprocessed message instead of redoing work. Never raises except
    for unexpected errors, which the caller logs; cancellation is reported
    via the state.
    """
    try:
        total = db.topic_pending_count()
        done = 0
        while True:
            if cancel is not None and cancel.is_set():
                raise TopicExtractionCancelled()
            reason = abort_check() if abort_check else None
            if reason:
                raise TopicExtractionCancelled()
            batch = db.topic_fetch_rows(batch_size)
            if not batch:
                break
            terms_by_message = {}
            indexes = {}
            term_rows = 0
            for row in batch:
                terms, status = message_index(row.get("subject"),
                                              row.get("plain_body"))
                rows = [(n, src, term, count, stop)
                        for (n, src, term), (count, stop) in terms.items()]
                terms_by_message[row["id"]] = rows
                indexes[row["id"]] = status
                term_rows += len(rows)
            db.topic_apply_batch(terms_by_message, indexes)
            done += len(batch)
            state.progress(done, total)
            state.note_terms(term_rows)
            if progress:
                progress(done, total)
        state.finish("completed")
    except TopicExtractionCancelled:
        state.finish("cancelled")
    except Exception:
        state.finish("error", "topics.extractFailed")
        raise


# --------------------------------------------------------------- definitions

def normalize_keyword(raw):
    """Normalize one user-typed keyword to its stored term form.

    Returns ``(kind, value)`` — ``('word', token)`` or
    ``('phrase', 'tok1 tok2 …')`` — or ``None`` when nothing usable
    remains, or when the phrase is longer than three words (only one-, two-
    and three-word terms are indexed, so a longer phrase could never match;
    telling the user now is honest, and the definition is rejected rather
    than silently stored as unmatchable).
    """
    tokens = tokenize(raw)
    if not tokens or len(tokens) > 3:
        return None
    kind = "word" if len(tokens) == 1 else "phrase"
    return kind, " ".join(tokens)


def validate_definition(name, match_mode, sources, include, exclude, note=""):
    """Check one topic definition before it is stored.

    Returns ``(keywords, error_key)``: ``keywords`` is the row list for
    storage (empty when invalid), ``error_key`` '' when the definition is
    acceptable. A topic without at least one included keyword matches
    nothing — storing it would show an always-empty topic, so it is
    rejected up front with the same reasoning the predicate uses.
    """
    if not storage.normalize_name(name):
        return [], "topics.invalidName"
    if match_mode not in ("any", "all"):
        return [], "topics.invalidMatch"
    if sources not in ("subject", "body", "both"):
        return [], "topics.invalidSources"
    keywords = []
    seen = set()
    for mode, raws in (("include", include or []), ("exclude", exclude or [])):
        for raw in raws:
            normalized = normalize_keyword(raw)
            if normalized is None:
                return [], "topics.invalidKeyword"
            kind, value = normalized
            key = (mode, value)
            if key in seen:
                continue
            seen.add(key)
            keywords.append({
                "mode": mode, "kind": kind, "value": value,
                "value_raw": str(raw or "").strip(),
            })
    if not any(k["mode"] == "include" for k in keywords):
        return [], "topics.noInclude"
    return keywords, ""


def definition_payload(db, topic_id):
    """One topic definition for the interface, grouped the way the editor
    shows it (included and excluded keywords, raw and normalized)."""
    topic = db.topic_get(topic_id)
    if topic is None:
        return None
    include = [k["value_raw"] for k in topic["keywords"]
               if k["mode"] == "include"]
    exclude = [k["value_raw"] for k in topic["keywords"]
               if k["mode"] == "exclude"]
    return {
        "id": topic["id"],
        "name": topic["name"],
        "match_mode": topic["match_mode"],
        "sources": topic["sources"],
        "note": topic["note"],
        # The stored keyword rows (mode, value_raw, …): the statistics card
        # renders its keyword chips and the editor pre-fills its keyword
        # textareas from this list. The flat include/exclude groupings below
        # stay for programmatic consumers; a topic whose keywords are lost
        # on the way into the editor would save an empty definition.
        "keywords": topic["keywords"],
        "include": include,
        "exclude": exclude,
        "created_at": topic.get("created_at") or "",
        "updated_at": topic.get("updated_at") or "",
        "messages": db.topic_message_count(topic["id"]),
    }


def topic_list(db):
    """Every topic definition with its live message count (a single bounded
    aggregate per topic — no message-body rescan)."""
    rows = db.topic_list()
    for row in rows:
        row["messages"] = db.topic_message_count(row["id"])
    return rows


def create_topic(db, name, match_mode, sources, include, exclude, note=""):
    """Create one topic definition after validation. Returns
    ``{'ok': True, 'id': id}`` or ``{'ok': False, 'error_key': …}``."""
    keywords, error = validate_definition(name, match_mode, sources,
                                          include, exclude, note)
    if error:
        return {"ok": False, "error_key": error}
    topic_id = db.topic_create(name, match_mode, sources, note, keywords)
    if topic_id is None:
        return {"ok": False, "error_key": "topics.nameTaken"}
    return {"ok": True, "id": topic_id}


def update_topic(db, topic_id, name, match_mode, sources, include, exclude,
                 note=""):
    """Re-define one topic. The term index is definition-independent, so no
    re-indexing is needed: the new definition is evaluated over the already
    indexed terms."""
    keywords, error = validate_definition(name, match_mode, sources,
                                          include, exclude, note)
    if error:
        return {"ok": False, "error_key": error}
    result = db.topic_update(topic_id, name, match_mode, sources, note,
                             keywords)
    if result is None:
        return {"ok": False, "error_key": "topics.nameTaken"}
    if not result:
        return {"ok": False, "error_key": "topics.notFound"}
    return {"ok": True}


def delete_topic(db, topic_id):
    """Delete one topic definition and only its keyword rows."""
    if db.topic_get(topic_id) is None:
        return {"ok": False, "error_key": "topics.notFound"}
    db.topic_delete(topic_id)
    return {"ok": True}


# ------------------------------------------------------------------ figures

def _window(scope_cfg):
    """The date/folder window of one topic request (analytics semantics:
    the same range resolution, so a topic figure and the analytics figure
    of the same period cover exactly the same local days)."""
    cfg = {k: v for k, v in (scope_cfg or {}).items()
           if k in ("range", "date_from", "date_to", "folder_ids")}
    scope = export.resolve_scope(cfg)
    return {
        "date_from": scope.get("date_from") or None,
        "date_to": scope.get("date_to") or None,
        "folder_ids": [int(f) for f in (scope.get("folder_ids") or []) if f],
        "range": str((scope_cfg or {}).get("range") or "all"),
    }


def _coverage(db):
    """Term-index coverage of the archive, for the transparency notes."""
    return db.topic_index_status()


def _pending_note(coverage):
    """The note that states figures cover only part of the archive while
    the index is still being built (or has gaps)."""
    pending = int(coverage.get("pending") or 0)
    total = int(coverage.get("total") or 0)
    if pending and total:
        return {
            "key": "topics.indexPending",
            "done": total - pending,
            "total": total,
        }
    return None


def _partial_note(coverage):
    """The note that states how much of the archive carries partial or no
    text evidence — the figures are computed over what exists, and the
    workspace says so instead of implying full coverage."""
    partial = int(coverage.get("partial") or 0)
    empty = int(coverage.get("empty_text") or 0)
    if partial or empty:
        return {"key": "topics.partialText", "partial": partial,
                "empty": empty}
    return None


def term_frequency(db, account, options=None):
    """Word and phrase frequency rankings of the archive.

    Returns the top single words, two-word phrases and three-word phrases
    over the requested period/folder window, with the toolbar's direction
    and drafts selection applied exactly as the topic statistics apply it
    (the shared classifier), so a ranking row and its drill-down cover the
    same messages. Every row reports the term, its occurrences and the
    unique messages carrying it — the two figures are always apart, and
    occurrences are never presented as messages. Rankings exclude
    stopword-flagged terms and one-character tokens; the underlying index
    never alters them and topic keywords still match them.
    """
    started = time.perf_counter()
    options = options or {}
    limit = int(options.get("limit") or 25)
    window = _window(options)
    date_from = window["date_from"]
    date_to = window["date_to"]
    folder_ids = window["folder_ids"]
    include_drafts = bool(options.get("include_drafts"))
    direction = str(options.get("direction") or "both")
    if direction not in ("both", "incoming", "outgoing"):
        direction = "both"
    own = sorted(export.own_addresses(account))
    coverage = _coverage(db)
    payload = {
        "coverage": coverage,
        "scope": {"range": window["range"], "date_from": date_from,
                  "date_to": date_to, "folder_ids": folder_ids,
                  "direction": direction, "include_drafts": include_drafts},
        "limit": limit,
        "words": db.topic_term_ranking(1, limit, date_from, date_to,
                                       folder_ids, own_addresses=own,
                                       direction=direction,
                                       include_drafts=include_drafts),
        "bigrams": db.topic_term_ranking(2, limit, date_from, date_to,
                                         folder_ids, own_addresses=own,
                                         direction=direction,
                                         include_drafts=include_drafts),
        "trigrams": db.topic_term_ranking(3, limit, date_from, date_to,
                                          folder_ids, own_addresses=own,
                                          direction=direction,
                                          include_drafts=include_drafts),
        "notes": [],
        "elapsed_ms": 0,
    }
    for note in (_pending_note(coverage), _partial_note(coverage)):
        if note:
            payload["notes"].append(note)
    payload["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
    return payload


def _org_attachments(db, correspondents, domains):
    """Organizations explicitly associated with a topic's contacts and
    domains — and only those.

    Reuses the Contacts & Organizations directory: an association comes
    from the contact's own stored address, or from its email domain when
    that domain is not a shared public provider (the Package 07 rule: a
    shared provider never attributes an organization to its unrelated
    users). Nothing is inferred; a domain by itself is never an
    organization.
    """
    associations = db.org_directory_all_associations()
    by_contact = {str(a.get("value") or "").lower(): a for a in associations
                  if a.get("kind") == "contact"}
    domain_assoc = {}
    for a in associations:
        if a.get("kind") == "domain":
            domain_assoc.setdefault(str(a.get("value") or "").lower(),
                                    []).append(a)
    orgs = {}
    for row in correspondents or []:
        email = str(row.get("email") or "").lower()
        if not email:
            continue
        assoc = by_contact.get(email)
        if assoc is not None:
            orgs.setdefault(int(assoc["org_id"]), {
                "id": int(assoc["org_id"]),
                "name": str(assoc.get("org_name") or ""),
                "contacts": [], "domains": [],
            })["contacts"].append(email)
    for row in domains or []:
        domain = str(row.get("domain") or "").lower()
        if not domain or domain in export.PUBLIC_PROVIDERS:
            continue
        for assoc in domain_assoc.get(domain, []):
            orgs.setdefault(int(assoc["org_id"]), {
                "id": int(assoc["org_id"]),
                "name": str(assoc.get("org_name") or ""),
                "contacts": [], "domains": [],
            })["domains"].append(domain)
    # Keep the organization names canonical from the directory itself.
    for org_id, entry in orgs.items():
        stored = db.org_directory_get(org_id)
        if stored:
            entry["name"] = stored["name"]
        entry["contacts"] = sorted(set(entry["contacts"]))
        entry["domains"] = sorted(set(entry["domains"]))
    return sorted(orgs.values(), key=lambda x: x["name"].lower())


def topic_stats(db, account, topic_id, options=None):
    """Full statistics payload of one topic definition.

    Materializes the topic's message set into a scope-shaped temporary
    table, then reads it through the very aggregates of the analytics
    workspace — KPIs, activity buckets, top correspondents and top domains
    — so a topic figure and the analytics figure of the same message set
    can never disagree. Adds the period comparison over equal-length
    adjacent windows and the explicitly associated organizations of the
    topic's contacts and domains.
    """
    started = time.perf_counter()
    options = options or {}
    topic = db.topic_get(topic_id)
    if topic is None:
        return {"error_key": "topics.notFound"}
    limit = int(options.get("limit") or 10)
    granularity = str(options.get("granularity") or "auto")
    include_drafts = bool(options.get("include_drafts"))
    direction = str(options.get("direction") or "both")
    if direction not in ("both", "incoming", "outgoing"):
        direction = "both"
    own = sorted(export.own_addresses(account))
    coverage = _coverage(db)
    window = _window(options)

    db.topic_materialize(SCOPE_TABLE, topic_id, own, direction,
                         include_drafts, date_from=window["date_from"],
                         date_to=window["date_to"],
                         folder_ids=window["folder_ids"])
    kpis = db.analytics_kpis(SCOPE_TABLE)
    resolved = analytics.resolve_granularity(granularity, kpis)
    # The Persian interface buckets the topic timeline by the real Jalali
    # calendar, exactly like the analytics workspace.
    calendar = ("jalali" if str(options.get("lang") or "en") == "fa"
                else "gregorian")
    activity = db.analytics_activity(SCOPE_TABLE, resolved, calendar)
    correspondents = analytics._enrich_correspondents(
        db.analytics_correspondents(SCOPE_TABLE, own, limit))
    domains = analytics._enrich_domains(
        db.analytics_domains(SCOPE_TABLE, own, limit))
    organizations = _org_attachments(db, correspondents, domains)

    # Period comparison: the same topic definition evaluated over the
    # current window and the equal-length adjacent one before it
    # (analytics semantics — the same windows the analytics workspace
    # compares, aligned on local midnights).
    comparison = {"enabled": False}
    windows = analytics.comparison_windows(options)
    if windows is not None:
        frm, to, prev_from, prev_to = windows
        db.topic_materialize(SCOPE_TABLE_PREV, topic_id, own, direction,
                             include_drafts, date_from=frm, date_to=to,
                             folder_ids=window["folder_ids"])
        current = analytics.window_metrics(db, SCOPE_TABLE_PREV, own)
        db.topic_materialize(SCOPE_TABLE_PREV, topic_id, own, direction,
                             include_drafts, date_from=prev_from,
                             date_to=prev_to,
                             folder_ids=window["folder_ids"])
        previous = analytics.window_metrics(db, SCOPE_TABLE_PREV, own)
        comparison = {
            "enabled": True,
            "current": current,
            "previous": previous,
            "changes": analytics.changes(current, previous),
            "current_period": analytics.window_dates(frm, to),
            "previous_period": analytics.window_dates(prev_from, prev_to),
        }

    payload = {
        "topic": definition_payload(db, topic_id),
        "coverage": coverage,
        "scope": {"range": window["range"],
                  "date_from": window["date_from"],
                  "date_to": window["date_to"],
                  "folder_ids": window["folder_ids"],
                  "direction": direction,
                  "include_drafts": include_drafts},
        "kpis": kpis,
        "granularity": resolved,
        "calendar": calendar,
        "activity": activity,
        "direction": [
            {"key": key, "count": kpis[column]}
            for key, column in (("incoming", "incoming"),
                                ("outgoing", "outgoing"),
                                ("draft", "drafts"))
        ],
        "correspondents": correspondents,
        "domains": domains,
        "organizations": organizations,
        "comparison": comparison,
        "notes": [],
        "elapsed_ms": 0,
    }
    for note in (_pending_note(coverage), _partial_note(coverage)):
        if note:
            payload["notes"].append(note)
    if topic["match_mode"] == "any":
        payload["notes"].append({"key": "topics.anyMatch"})
    payload["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
    return payload


def compare(db, account, topic_ids, options=None):
    """Comparative analysis of the selected topics.

    Per-topic message totals (with the incoming/outgoing split and the
    dated span) plus the EXACT pairwise overlap of the topics' message
    sets. The overlap is a count of shared messages — never a percentage
    of a combined total: overlapping topics are not additive, and this
    workspace never offers a combined figure that would double-count them.
    """
    started = time.perf_counter()
    options = options or {}
    include_drafts = bool(options.get("include_drafts"))
    direction = str(options.get("direction") or "both")
    if direction not in ("both", "incoming", "outgoing"):
        direction = "both"
    own = sorted(export.own_addresses(account))
    coverage = _coverage(db)
    window = _window(options)
    ids = []
    for raw in topic_ids or []:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value not in ids:
            ids.append(value)
    rows = []
    for pos, topic_id in enumerate(ids):
        topic = db.topic_get(topic_id)
        if topic is None:
            continue
        name = SCOPE_TABLE if pos == 0 else "%s_%d" % (SET_TABLE, pos)
        db.topic_materialize(name, topic_id, own, direction, include_drafts,
                             date_from=window["date_from"],
                             date_to=window["date_to"],
                             folder_ids=window["folder_ids"])
        kpis = db.analytics_kpis(name)
        rows.append({
            "topic_id": topic_id, "name": name,
            "topic_name": topic["name"],
            "match_mode": topic["match_mode"], "sources": topic["sources"],
            "total": kpis["total"], "incoming": kpis["incoming"],
            "outgoing": kpis["outgoing"], "drafts": kpis["drafts"],
            "first_date": kpis.get("first_date"),
            "latest_date": kpis.get("latest_date"),
        })
    overlaps = []
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            overlaps.append({
                "a": rows[i]["topic_id"], "a_name": rows[i]["topic_name"],
                "b": rows[j]["topic_id"], "b_name": rows[j]["topic_name"],
                "messages": db.topic_set_overlap(rows[i]["name"],
                                                 rows[j]["name"]),
            })
    archive_total = db.message_count()
    payload = {
        "topics": [{k: row[k] for k in row if k != "name"} for row in rows],
        "overlaps": overlaps,
        "archive_total": archive_total,
        "coverage": coverage,
        "scope": {"range": window["range"],
                  "date_from": window["date_from"],
                  "date_to": window["date_to"],
                  "folder_ids": window["folder_ids"],
                  "direction": direction, "include_drafts": include_drafts},
        "notes": [],
        "elapsed_ms": 0,
    }
    payload["notes"].append({"key": "topics.notAdditive"})
    for note in (_pending_note(coverage), _partial_note(coverage)):
        if note:
            payload["notes"].append(note)
    payload["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
    return payload


def export_payload(db, account, topic_ids, options=None):
    """Collect the workbook figures of one export request.

    One full statistics payload per selected topic (the workbook covers
    every section, never just the visible tab), the term-frequency
    rankings of the same window, and the comparative block — the numbers
    of the workbook and the workspace come from the same calls, so they
    can never drift apart.
    """
    options = options or {}
    stats = [topic_stats(db, account, int(topic_id), options)
             for topic_id in (topic_ids or [])]
    terms = term_frequency(db, account, options)
    comparison = compare(db, account, topic_ids, options) \
        if (topic_ids or []) else None
    notes = list(terms.get("notes") or [])
    if comparison:
        notes += [n for n in (comparison.get("notes") or [])
                  if n not in notes]
    return {
        "topics": stats,
        "terms": terms,
        "comparison": comparison,
        "coverage": terms.get("coverage") or {},
        "notes": notes,
        "account": account,
    }
