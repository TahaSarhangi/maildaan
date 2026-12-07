"""Email analytics core for MailDaan.

Every figure is computed by SQLite aggregation over the archive of the
active account, reusing the approved statistical definitions of the Excel
reports: message direction (incoming/outgoing/draft), drafts handling,
external correspondents (own address and registered aliases excluded,
other people on the same domain kept) and email domains. The analytics
scope is the report scope — folders, date range, party, keyword — plus
the report's direction and drafts handling and an exact domain filter, and
every component of the workspace is derived from that one scope.

Nothing is fetched into Python and nothing is cached persistently: the
scope is materialized as a temporary table per request and aggregates read
from it, so archives larger than the report retrieval limit stay complete.
"""

import datetime as dt
import os
import time

import export
import storage

# Per-request temporary scope tables (temp. schema, dropped on close).
SCOPE_TABLE = "mda_scope"
SCOPE_TABLE_PREV = "mda_scope_prev"

# The five sections of the analytics workspace. 'overview' is always
# computed: it is the shared header of the workspace (KPIs, activity
# buckets, direction split, top correspondents and domains, the attachment
# summary, the period comparison and the notes) and it stays cheap. The
# other four are the expensive analyses and are computed on demand, one
# per workspace tab, so navigating the workspace never recomputes a figure
# that is not displayed. When 'sections' is absent every section is
# computed: the export workbook and the verification harnesses need the
# complete payload in one call.
SECTION_KEYS = ("overview", "activity", "network", "conversations",
                "attachments")

# Bounded automatic retry for thread rows whose EML payload file was not
# accessible at extraction time: the extraction re-offers such a row while
# it has fewer than this many attempts, so a file that returns (a restored
# backup, a finished download) is picked up without user action, and a file
# that never returns stops being reported as pending. An explicit user
# re-parse bypasses the bound (thread_reparse resets the counter).
THREAD_MISSING_RETRY_LIMIT = 3

DEFAULTS = {
    "range": "all", "date_from": "", "date_to": "", "folder_ids": [],
    "direction": "both", "include_drafts": False,
    "party": "", "domain": "", "keyword": "",
}


def normalize_sections(scope_cfg):
    """The sections one request asks for; an absent choice means all.

    Accepts a list of section keys or one comma-separated string, so both
    the interface (JSON array) and a URL-ish debug call work. Unknown keys
    are dropped; an empty selection falls back to the overview only.
    """
    raw = (scope_cfg or {}).get("sections")
    if raw is None:
        return set(SECTION_KEYS)
    keys = raw.split(",") if isinstance(raw, str) else list(raw or ())
    sections = {str(k).strip().lower() for k in keys}
    sections &= set(SECTION_KEYS)
    return sections or {"overview"}


def normalize_scope_cfg(scope_cfg):
    """Coerce one analytics scope configuration into a known shape."""
    cfg = dict(DEFAULTS)
    cfg.update({k: v for k, v in (scope_cfg or {}).items()
                if k in DEFAULTS})
    if cfg["direction"] not in ("both", "incoming", "outgoing"):
        cfg["direction"] = "both"
    if not isinstance(cfg["folder_ids"], list):
        cfg["folder_ids"] = []
    cfg["folder_ids"] = [int(f) for f in cfg["folder_ids"] if f]
    cfg["include_drafts"] = bool(cfg["include_drafts"])
    for key in ("party", "domain", "keyword", "date_from", "date_to"):
        cfg[key] = str(cfg.get(key) or "").strip()
    return cfg


def parse_day(value, end_of_day):
    """Epoch seconds of a 'YYYY-MM-DD' boundary in the local timezone.

    Mirrors export.resolve_scope: an incomplete custom range keeps that
    side open instead of silently dropping messages. Day boundaries fall on
    local midnight through the operating-system timezone (DST included).
    """
    day = export.parse_local_day(value)
    return export.local_day_epoch(day, end_of_day=end_of_day)


def resolve_scope(scope_cfg):
    """Storage scope (report semantics) plus the analytics domain filter."""
    scope = export.resolve_scope(scope_cfg)
    domain = str((scope_cfg or {}).get("domain") or "").strip().lower()
    scope["domain"] = domain or None
    return scope


def resolve_granularity(granularity, kpis):
    """Concrete bucket width: user choice, or one that fits the dated span."""
    if granularity in ("day", "month", "year"):
        return granularity
    first, latest = kpis.get("first_date"), kpis.get("latest_date")
    if not first or not latest:
        return "year"
    span = dt.datetime.strptime(latest[:19], "%Y-%m-%d %H:%M:%S") - \
        dt.datetime.strptime(first[:19], "%Y-%m-%d %H:%M:%S")
    if span.days <= 45:
        return "day"
    if span.days <= 800:
        return "month"
    return "year"


def comparison_windows(scope_cfg):
    """Equal-length adjacent LOCAL-day windows of the selected range.

    Returns (current_from, current_to, previous_from, previous_to) or None
    when no meaningful previous period exists: 'all' has no lower bound,
    and a custom range needs both dates to bound the previous window. The
    windows are aligned on local midnights, so a 'last 30 days' figure
    covers the same local days the activity buckets draw and the previous
    window compares like for like — including across a DST transition,
    where a fixed-UTC window would shift by an hour.
    """
    now = int(time.time())
    rng = (scope_cfg or {}).get("range") or "all"
    if rng == "30d":
        frm = export.local_days_ago_epoch(30)
    elif rng == "year":
        frm = export.local_days_ago_epoch(365)
    elif rng == "custom":
        frm = parse_day((scope_cfg or {}).get("date_from"), False)
        to = parse_day((scope_cfg or {}).get("date_to"), True)
        if frm is None or to is None or to < frm:
            return None
        width = to - frm + 1
        return frm, to, frm - width, frm - 1
    else:
        return None
    return frm, now, frm - (now - frm + 1), frm - 1


def window_metrics(db, table, own):
    """Volume metrics of one comparison window."""
    kpis = db.analytics_kpis(table)
    counts = db.analytics_participant_counts(table, own)
    return {
        "total": kpis["total"],
        "incoming": kpis["incoming"],
        "outgoing": kpis["outgoing"],
        "undated": kpis["undated"],
        "correspondents": counts["correspondents"],
        "domains": counts["domains"],
    }


def changes(current, previous):
    """Absolute and percentage change per metric.

    Percentage change is omitted (null) when the previous value is zero —
    a percentage of an empty baseline is not mathematically defined.
    """
    changes = {}
    for key, value in current.items():
        delta = value - previous.get(key, 0)
        previous_value = previous.get(key, 0)
        changes[key] = {
            "delta": delta,
            "percent": round(100.0 * delta / previous_value, 1)
            if previous_value else None,
        }
    return changes


def _enrich_correspondents(rows):
    """Pick the best display name, exactly as the report contacts sheet."""
    for row in rows:
        row["display_name"] = export.choose_display_name(
            row.pop("names", None), row.get("email") or "")
    return rows


def _enrich_domains(rows):
    """Classify each domain: public provider, or organization domain.

    An email domain is never an organization by itself: public providers
    are shared by unrelated users, and only a domain recorded in the
    account's own organization directory (and not a public provider)
    counts as an organization domain of this account. That is a
    classification derived from this account's own archive, not an
    independently verified organization.
    """
    for row in rows:
        registered = bool(row.pop("registered_org", False))
        row["is_public_provider"] = row.get("domain") in export.PUBLIC_PROVIDERS
        row["is_organization"] = registered and not row["is_public_provider"]
    return rows


def _enrich_network_nodes(network):
    """Classify the domain nodes of the communication network.

    Same rule as :func:`_enrich_domains`: the node only repeats the
    account's own organization-directory classification, never an
    inference of the domain's real-world owner — a domain is a
    classification hint, not a verified organization.
    """
    for node in (network or {}).get("nodes", []):
        registered = bool(node.pop("registered_org", False))
        public = (node.get("label") or "") in export.PUBLIC_PROVIDERS
        node["is_public_provider"] = public
        node["is_organization"] = registered and not public
        if node.get("type") == "correspondent":
            # The display name chosen exactly as the report contacts sheet,
            # so the ranking table shows the same name everywhere.
            node["display_name"] = export.choose_display_name(
                node.pop("names", None), node.get("id") or "")
    return network


def window_dates(frm, to):
    """YYYY-MM-DD boundaries of one comparison window, in local time."""
    fmt = "%Y-%m-%d"
    return (time.strftime(fmt, time.localtime(frm)),
            time.strftime(fmt, time.localtime(to)))


def resolve_attachment_volume(archive_root, physical):
    """Available local payload volume of the recorded physical files.

    ``physical`` is the distinct recorded payload path list of the scoped
    attachments (one row per path, deduplicated by the storage layer). Each
    path is resolved against ``archive_root`` without opening or hashing a
    file: a path that exists contributes its largest recorded size once (a
    shared physical file is never counted twice), a path that does not
    exist counts as missing. Returns None when no archive root is known.
    """
    if not archive_root:
        return None
    available_files, available_bytes = 0, 0
    missing_files = 0
    for row in physical or []:
        rel = row.get("relpath") or ""
        if not rel:
            continue
        path = os.path.join(archive_root, rel)
        if os.path.isfile(path):
            available_files += 1
            size = row.get("size") or 0
            if size > 0:
                available_bytes += int(size)
        else:
            missing_files += 1
    return {
        "available_files": available_files,
        "available_bytes": available_bytes,
        "missing_files": missing_files,
    }


def compute(db, scope_cfg, account, lang="en", granularity="auto", limit=10,
            archive_root=None):
    """Full analytics payload of one shared scope for the active account.

    `db` is an open ArchiveDB; `account` the active account registry entry
    (own addresses and aliases come from it); `archive_root` the account's
    archive root, used only to report which recorded attachment payload
    files are locally available (existence checks, never content reads).
    Returns a dict with the KPIs, activity buckets, direction distribution,
    top correspondents, top domains and the period comparison, plus notes
    the workspace must show (incomplete metadata, undated messages).

    The optional sections of `scope_cfg` select the expensive analyses
    (see SECTION_KEYS): the overview block is always present, and each
    requested section adds its own block — 'activity' the 7x24 heatmap,
    'network' the communication graph, 'conversations' the conversation
    and verified response-time figures, 'attachments' the detailed
    attachment analytics. `network_limit` and `attachment_limit` bound the
    displayed rankings of those sections (the underlying totals are always
    counted in full).
    """
    started = time.perf_counter()
    options = scope_cfg or {}
    sections = normalize_sections(options)
    cfg = normalize_scope_cfg(scope_cfg)
    own = export.own_addresses(account)
    direction = cfg["direction"]
    include_drafts = cfg["include_drafts"]
    scope = resolve_scope(cfg)

    db.populate_analytics_scope(SCOPE_TABLE, scope, own,
                                direction, include_drafts)
    kpis = db.analytics_kpis(SCOPE_TABLE)
    counts = db.analytics_participant_counts(SCOPE_TABLE, own)
    resolved = resolve_granularity(granularity, kpis)
    # The Persian interface buckets by the real Jalali calendar so a chart
    # labeled with a Jalali month aggregates by that month's actual
    # boundaries; the payload carries the calendar so labels and drill-down
    # ranges stay consistent with the keys.
    calendar = "jalali" if lang == "fa" else "gregorian"
    activity = db.analytics_activity(SCOPE_TABLE, resolved, calendar)
    correspondents = _enrich_correspondents(
        db.analytics_correspondents(SCOPE_TABLE, own, int(limit)))
    domains = _enrich_domains(
        db.analytics_domains(SCOPE_TABLE, own, int(limit)))
    attachments = db.analytics_attachments(SCOPE_TABLE)

    # Conversation and response-time figures. The extraction coverage is
    # always reported (one aggregate, and it is what tells the workspace
    # why the conversation tab withholds its numbers while the extractor
    # is still running); the figures themselves belong to the
    # 'conversations' section and are computed on demand only.
    coverage = db.analytics_threads_coverage(SCOPE_TABLE,
                                             THREAD_MISSING_RETRY_LIMIT)
    threads = {
        "available": coverage["pending"] == 0,
        "pending": coverage["pending"],
        "coverage": coverage,
    }
    if threads["available"] and "conversations" in sections:
        threads.update({
            "conversations": db.analytics_conversations(SCOPE_TABLE,
                                                         int(limit)),
            "replies": db.analytics_replies(SCOPE_TABLE, own, int(limit)),
            "top": db.analytics_top_conversations(SCOPE_TABLE, int(limit)),
            "extremes": db.analytics_conversation_extremes(SCOPE_TABLE,
                                                            int(limit)),
            "subjects": db.analytics_thread_subjects(SCOPE_TABLE,
                                                      int(limit)),
        })

    # On-demand sections. Each block is absent when its section was not
    # requested, so the payload stays bounded and the interface can tell
    # 'not loaded' apart from 'loaded and empty'.
    heatmap = None
    if "activity" in sections:
        heatmap = db.analytics_heatmap(SCOPE_TABLE, scope.get("date_from"),
                                       scope.get("date_to"))
    network = None
    if "network" in sections:
        network = db.analytics_network(
            SCOPE_TABLE, own,
            int(options.get("network_limit") or 10))
        _enrich_network_nodes(network)
    attachments_detail = None
    if "attachments" in sections:
        attachments_detail = db.analytics_attachments_detailed(
            SCOPE_TABLE, int(options.get("attachment_limit") or limit), own)
        attachments_detail["physical_volume"] = resolve_attachment_volume(
            archive_root, attachments_detail.get("physical"))

    total = kpis["total"]
    direction_rows = [
        {"key": key, "count": kpis[column]}
        for key, column in (("incoming", "incoming"),
                            ("outgoing", "outgoing"),
                            ("draft", "drafts"))
    ]
    for row in direction_rows:
        row["percent"] = round(100.0 * row["count"] / total, 1) if total else 0

    # Period comparison: the same scope with the date window shifted back
    # over an equal-length, adjacent interval. Computed on a second
    # temporary scope so the figures reuse the identical aggregation.
    comparison = {"enabled": False}
    windows = comparison_windows(cfg)
    if windows is not None:
        frm, to, prev_from, prev_to = windows
        prev_scope = dict(scope)
        prev_scope["date_from"] = frm
        prev_scope["date_to"] = to
        db.populate_analytics_scope(SCOPE_TABLE_PREV, prev_scope, own,
                                    direction, include_drafts)
        current = window_metrics(db, SCOPE_TABLE_PREV, own)
        prev_scope["date_from"] = prev_from
        prev_scope["date_to"] = prev_to
        db.populate_analytics_scope(SCOPE_TABLE_PREV, prev_scope, own,
                                    direction, include_drafts)
        previous = window_metrics(db, SCOPE_TABLE_PREV, own)
        comparison = {
            "enabled": True,
            "current": current,
            "previous": previous,
            "changes": changes(current, previous),
            "current_period": window_dates(frm, to),
            "previous_period": window_dates(prev_from, prev_to),
        }

    notes = []
    if kpis["undated"]:
        notes.append("undated")
    if kpis["incomplete"]:
        notes.append("incomplete")
    if total == 0:
        notes.append("empty")

    payload = {
        "scope": cfg,
        "scope_window": {"date_from": scope.get("date_from"),
                         "date_to": scope.get("date_to")},
        "granularity": resolved,
        "calendar": calendar,
        "kpis": kpis,
        "unique_correspondents": counts["correspondents"],
        "unique_domains": counts["domains"],
        "activity": activity,
        "direction": direction_rows,
        "correspondents": correspondents,
        "domains": domains,
        "attachments": attachments,
        "threads": threads,
        "comparison": comparison,
        "notes": notes,
        "sections": sorted(sections),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }
    if heatmap is not None:
        payload["heatmap"] = heatmap
    if network is not None:
        payload["network"] = network
    if attachments_detail is not None:
        payload["attachments_detail"] = attachments_detail
    return payload
