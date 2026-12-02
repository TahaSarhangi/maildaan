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
import time

import export
import storage

# Per-request temporary scope tables (temp. schema, dropped on close).
SCOPE_TABLE = "mda_scope"
SCOPE_TABLE_PREV = "mda_scope_prev"

DEFAULTS = {
    "range": "all", "date_from": "", "date_to": "", "folder_ids": [],
    "direction": "both", "include_drafts": False,
    "party": "", "domain": "", "keyword": "",
}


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


def _parse_day(value, end_of_day):
    """Epoch seconds of a 'YYYY-MM-DD' boundary in UTC, or None.

    Mirrors export.resolve_scope: an incomplete custom range keeps that
    side open instead of silently dropping messages.
    """
    if not value:
        return None
    try:
        parsed = dt.datetime.strptime(str(value)[:10], "%Y-%m-%d") \
            .replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None
    if end_of_day:
        parsed += dt.timedelta(days=1) - dt.timedelta(seconds=1)
    return int(parsed.timestamp())


def resolve_scope(scope_cfg):
    """Storage scope (report semantics) plus the analytics domain filter."""
    scope = export.resolve_scope(scope_cfg)
    domain = str((scope_cfg or {}).get("domain") or "").strip().lower()
    scope["domain"] = domain or None
    return scope


def _resolve_granularity(granularity, kpis):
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


def _comparison_windows(scope_cfg):
    """Equal-length adjacent UTC windows of the selected range.

    Returns (current_from, current_to, previous_from, previous_to) or None
    when no meaningful previous period exists: 'all' has no lower bound,
    and a custom range needs both dates to bound the previous window.
    """
    now = int(dt.datetime.now(dt.timezone.utc).timestamp())
    rng = (scope_cfg or {}).get("range") or "all"
    if rng == "30d":
        frm = now - 30 * 86400
    elif rng == "year":
        frm = now - 365 * 86400
    elif rng == "custom":
        frm = _parse_day((scope_cfg or {}).get("date_from"), False)
        to = _parse_day((scope_cfg or {}).get("date_to"), True)
        if frm is None or to is None or to < frm:
            return None
        width = to - frm + 1
        return frm, to, frm - width, frm - 1
    else:
        return None
    return frm, now, frm - (now - frm + 1), frm - 1


def _window_metrics(db, table, own):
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


def _changes(current, previous):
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


def _window_dates(frm, to):
    """YYYY-MM-DD boundaries of one comparison window (for labels)."""
    return (dt.datetime.fromtimestamp(frm, dt.timezone.utc)
            .strftime("%Y-%m-%d"),
            dt.datetime.fromtimestamp(to, dt.timezone.utc)
            .strftime("%Y-%m-%d"))


def compute(db, scope_cfg, account, lang="en", granularity="auto", limit=10):
    """Full analytics payload of one shared scope for the active account.

    `db` is an open ArchiveDB; `account` the active account registry entry
    (own addresses and aliases come from it). Returns a dict with the
    KPIs, activity buckets, direction distribution, top correspondents,
    top domains and the period comparison, plus notes the workspace must
    show (incomplete metadata, undated messages).
    """
    started = time.perf_counter()
    cfg = normalize_scope_cfg(scope_cfg)
    own = export.own_addresses(account)
    direction = cfg["direction"]
    include_drafts = cfg["include_drafts"]
    scope = resolve_scope(cfg)

    db.populate_analytics_scope(SCOPE_TABLE, scope, own,
                                direction, include_drafts)
    kpis = db.analytics_kpis(SCOPE_TABLE)
    counts = db.analytics_participant_counts(SCOPE_TABLE, own)
    resolved = _resolve_granularity(granularity, kpis)
    activity = db.analytics_activity(SCOPE_TABLE, resolved)
    correspondents = _enrich_correspondents(
        db.analytics_correspondents(SCOPE_TABLE, own, int(limit)))
    domains = _enrich_domains(
        db.analytics_domains(SCOPE_TABLE, own, int(limit)))
    attachments = db.analytics_attachments(SCOPE_TABLE)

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
    windows = _comparison_windows(cfg)
    if windows is not None:
        frm, to, prev_from, prev_to = windows
        prev_scope = dict(scope)
        prev_scope["date_from"] = frm
        prev_scope["date_to"] = to
        db.populate_analytics_scope(SCOPE_TABLE_PREV, prev_scope, own,
                                    direction, include_drafts)
        current = _window_metrics(db, SCOPE_TABLE_PREV, own)
        prev_scope["date_from"] = prev_from
        prev_scope["date_to"] = prev_to
        db.populate_analytics_scope(SCOPE_TABLE_PREV, prev_scope, own,
                                    direction, include_drafts)
        previous = _window_metrics(db, SCOPE_TABLE_PREV, own)
        comparison = {
            "enabled": True,
            "current": current,
            "previous": previous,
            "changes": _changes(current, previous),
            "current_period": _window_dates(frm, to),
            "previous_period": _window_dates(prev_from, prev_to),
        }

    notes = []
    if kpis["undated"]:
        notes.append("undated")
    if kpis["incomplete"]:
        notes.append("incomplete")
    if total == 0:
        notes.append("empty")

    return {
        "scope": cfg,
        "scope_window": {"date_from": scope.get("date_from"),
                         "date_to": scope.get("date_to")},
        "granularity": resolved,
        "kpis": kpis,
        "unique_correspondents": counts["correspondents"],
        "unique_domains": counts["domains"],
        "activity": activity,
        "direction": direction_rows,
        "correspondents": correspondents,
        "domains": domains,
        "attachments": attachments,
        "comparison": comparison,
        "notes": notes,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }
