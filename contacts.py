"""Contacts & Organizations workspace core for MailDaan.

A fully offline workspace over the archive of the active account. It adds
no second analytics engine: the directories and entity profiles reuse the
approved statistical infrastructure of the analytics workspace — the scope
(period, folders, direction, drafts handling), the participant definition
(sender side any direction, recipient side only messages the account
actually sent, the account's own addresses and registered aliases
excluded, other addresses on the same domain kept), the verified response
pairing, the attachment analytics, the bilingual Excel reports and the
drill-downs. Every count is computed by SQLite aggregation over temporary
tables, nothing is fetched into Python, nothing is cached persistently and
the workspace reads no message bodies or attachment payloads.

Organizations are never inferred: an organization exists only as an
explicitly stored local association of email domains and contact addresses
(a public-provider domain is never auto-associated), and deleting one
removes only the association rows — messages, contacts and attachment
records stay fully intact. Relationship status (active/inactive/unknown)
is a statement about locally recorded correspondence over the configured
inactivity threshold, never about customers or commercial intent.
"""

import time

import export
from analytics import (THREAD_MISSING_RETRY_LIMIT, changes, comparison_windows,
                       normalize_scope_cfg, resolve_attachment_volume,
                       resolve_granularity, resolve_scope, window_dates,
                       window_metrics)

# Per-request temporary tables (temp. schema, dropped when the connection
# closes). SCOPE_TABLE holds the messages of the selected analytics scope
# restricted to one entity; PART_TABLE the all-time participant union with
# scope membership; ORG_MEM_TABLE the deduplicated message membership of
# every explicitly associated organization.
SCOPE_TABLE = "mda_co_scope"
SCOPE_TABLE_PREV = "mda_co_scope_prev"
PART_TABLE = "mda_co_part"
ORG_MEM_TABLE = "mda_co_orgs"

ENTITY_KINDS = ("contact", "domain", "org")

# The sections of one entity profile. 'overview' is always computed — the
# identity card, the scope KPIs, the all-time recorded figures, the
# relationship status, the associations and the period comparison; the
# remaining sections are the analyses behind one profile tab each and are
# computed on demand, so opening a profile never pays for a figure that is
# not displayed. When 'sections' is absent every section is computed: the
# Excel export of one entity needs the complete payload in one call.
SECTION_KEYS = ("overview", "timeline", "subjects", "conversations",
                "responses", "attachments")

DIRECTORY_OPTIONS = {
    "entity": "contact", "query": "", "sort": "recent", "org_id": None,
    "page": 1, "page_size": 25,
}

SORTS = ("recent", "messages", "first", "name")


def normalize_sections(option):
    """The sections one request asks for; an absent choice means all.

    Accepts a list of section keys or one comma-separated string; unknown
    keys are dropped and an empty selection falls back to the overview.
    """
    if option is None:
        return set(SECTION_KEYS)
    keys = option.split(",") if isinstance(option, str) else list(option or ())
    sections = {str(k).strip().lower() for k in keys}
    sections &= set(SECTION_KEYS)
    return sections or {"overview"}


def normalize_directory_options(options):
    """Coerce one directory request into a known shape."""
    cfg = dict(DIRECTORY_OPTIONS)
    cfg.update({k: v for k, v in (options or {}).items()
                if k in DIRECTORY_OPTIONS})
    if cfg["entity"] not in ENTITY_KINDS:
        cfg["entity"] = "contact"
    if cfg["sort"] not in SORTS:
        cfg["sort"] = "recent"
    cfg["query"] = str(cfg["query"] or "").strip()
    cfg["page"] = max(1, int(cfg["page"] or 1))
    cfg["page_size"] = max(1, min(int(cfg["page_size"] or 25), 100))
    raw_org = cfg["org_id"]
    if raw_org in (None, "", "any"):
        cfg["org_id"] = None
    elif raw_org in ("none", "unassociated", 0):
        cfg["org_id"] = -1                      # no explicit association
    else:
        try:
            cfg["org_id"] = int(raw_org)
        except (TypeError, ValueError):
            cfg["org_id"] = None
    return cfg


def normalize_entity_key(kind, key):
    """Canonical form of one entity key: lowercased address/domain or int."""
    if kind == "org":
        try:
            return int(key)
        except (TypeError, ValueError):
            return None
    return str(key or "").strip().lower()


def entity_definition(db, kind, key, part_name):
    """Scope dict, drill filters and responder members of one entity.

    Returns None when the entity does not exist (an unknown organization
    id, an empty address). An organization with no stored association yet
    is a valid entity: it simply has no members, so it owns no message and
    its profile reports zeros (the workspace states this explicitly rather
    than refusing the entity). The scope dict carries the exact participant
    predicate shared with the analytics scope, so the profile counts and
    the drilled message list reconcile with the directory figures; the
    members are the archived addresses a response is attributed to when the
    response pairing of the profile runs.
    """
    if kind == "contact":
        email = str(key or "").strip().lower()
        if not email or "@" not in email:
            return None
        return {
            "scope": {"contact_email": email},
            "drill": {"contact_email": email},
            "members": [email], "member_domains": [],
        }
    if kind == "domain":
        domain = str(key or "").strip().lower()
        if not domain or "@" in domain:
            return None
        members = db.entity_domain_members(part_name, [domain])
        return {
            "scope": {"entity_domains": [domain]},
            "drill": {"entity_domains": [domain]},
            "members": members, "member_domains": [domain],
        }
    org = db.org_directory_get(int(key or 0))
    if org is None:
        return None
    emails = [a["value"] for a in org.get("contacts") if a.get("value")]
    domains = [a["value"] for a in org.get("domains") if a.get("value")]
    # A shared public-provider domain never expands the membership of an
    # organization to the unrelated users of that provider: only the
    # explicitly associated contact addresses are members through it. The
    # association itself stays stored (and is labelled as a shared
    # provider) — membership is what never follows from it.
    eff_domains = [d for d in domains if d not in export.PUBLIC_PROVIDERS]
    members = sorted(set(emails) | set(db.entity_domain_members(part_name,
                                                                eff_domains)))
    return {
        "scope": {"entity_emails": emails, "entity_domains": eff_domains},
        "drill": {"entity_emails": emails, "entity_domains": eff_domains},
        "members": members, "member_domains": eff_domains,
    }


def _entity_scope_cfg(scope_cfg):
    """The analytics scope configuration without the domain filter: in this
    workspace the entity selection replaces the analytics domain filter, so
    a stray 'domain' key can never double-restrict the entity scope."""
    cfg = normalize_scope_cfg(scope_cfg)
    cfg.pop("domain", None)
    return cfg


def _enrich_contact_rows(rows):
    """Display names and provider classification for contact rows."""
    for row in rows:
        row["display_name"] = export.choose_display_name(
            row.get("names"), row.get("email") or "")
    return rows


def _enrich_domain_rows(rows, associations):
    """Public-provider classification for domain rows.

    A domain is never an organization by itself: the classification only
    repeats the account's own organization directory (explicitly stored
    associations) and the known public providers. Nothing is inferred from
    a name similarity.
    """
    org_domains = {str(a.get("value") or "").lower()
                   for a in associations if a.get("kind") == "domain"}
    for row in rows:
        domain = (row.get("domain") or "").lower()
        row["is_public_provider"] = domain in export.PUBLIC_PROVIDERS
        row["is_organization"] = (domain in org_domains
                                  and not row["is_public_provider"])
    return rows


def directory(db, account, scope_cfg=None, options=None, inactive_days=90):
    """One page of the selected entity directory.

    The directory reuses the analytics scope: the counts are bounded by the
    selected period, folders, direction and drafts handling exactly as the
    analytics correspondents ranking, while first/last recorded dates and
    the relationship status cover the entire local archive (they are the
    basis the status documents). The payload also carries the organization
    list for the association filter and the scope window for the header.
    """
    started = time.perf_counter()
    cfg = _entity_scope_cfg(scope_cfg)
    opt = normalize_directory_options(options)
    own = sorted(export.own_addresses(account))
    scope = resolve_scope(cfg)
    days = int(inactive_days if inactive_days is not None else 90)
    now = int(time.time())

    db.populate_analytics_scope(SCOPE_TABLE, scope, own, cfg["direction"],
                                cfg["include_drafts"])
    db.entity_materialize_participants(PART_TABLE, scope_name=SCOPE_TABLE,
                                       own_addresses=own,
                                       include_drafts=cfg["include_drafts"])
    entity = opt["entity"]
    result = {"entity": entity, "options": opt, "scope": cfg,
              "inactive_days": days,
              "scope_window": {"date_from": scope.get("date_from"),
                               "date_to": scope.get("date_to")}}
    if entity == "contact":
        page = db.entity_contact_directory(
            PART_TABLE, query=opt["query"], sort=opt["sort"],
            org_id=opt["org_id"], page=opt["page"],
            page_size=opt["page_size"], inactive_days=days, now=now,
            public_domains=export.PUBLIC_PROVIDERS)
        _enrich_contact_rows(page["rows"])
        result["rows"] = page["rows"]
        result["total"] = page["total"]
    elif entity == "domain":
        page = db.entity_domain_directory(
            PART_TABLE, query=opt["query"], sort=opt["sort"],
            org_id=opt["org_id"], page=opt["page"],
            page_size=opt["page_size"], inactive_days=days, now=now)
        _enrich_domain_rows(page["rows"], db.org_directory_all_associations())
        result["rows"] = page["rows"]
        result["total"] = page["total"]
    else:
        db.entity_org_materialize(ORG_MEM_TABLE, PART_TABLE,
                                   export.PUBLIC_PROVIDERS)
        page = db.entity_org_directory(
            ORG_MEM_TABLE, query=opt["query"], sort=opt["sort"],
            page=opt["page"], page_size=opt["page_size"],
            inactive_days=days, now=now, own_addresses=own)
        result["rows"] = page["rows"]
        result["total"] = page["total"]
    result["page"] = page["page"]
    result["page_size"] = page["page_size"]
    result["organizations"] = db.org_directory_list()
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return result


def profile(db, account, kind, key, scope_cfg=None, sections=None,
            archive_root=None, inactive_days=90, limit=10):
    """One entity profile of the active account.

    `kind` is 'contact' (one address), 'domain' (one email domain) or
    'org' (one explicitly associated organization); `key` the address,
    domain or organization id. The overview block is always present; each
    requested section (see SECTION_KEYS) adds its own block, so the
    expensive analyses — the response pairing above all — are computed on
    demand only. `archive_root` is used exclusively to report which
    recorded attachment payload files are locally available (existence
    checks, never content reads).
    """
    started = time.perf_counter()
    wanted = normalize_sections(sections)
    cfg = _entity_scope_cfg(scope_cfg)
    own = sorted(export.own_addresses(account))
    days = int(inactive_days if inactive_days is not None else 90)
    now = int(time.time())
    kind = str(kind or "").strip().lower()
    if kind not in ENTITY_KINDS:
        raise ValueError("unknown entity kind")
    clean = normalize_entity_key(kind, key)
    if clean is None or (kind != "org" and not clean):
        raise ValueError("invalid entity key")

    # The all-time participant union drives the recorded figures, the
    # member attribution and the organization membership.
    db.entity_materialize_participants(PART_TABLE, own_addresses=own)
    definition = entity_definition(db, kind, clean, PART_TABLE)
    if definition is None:
        raise KeyError("entity not found")

    entity_scope = dict(resolve_scope(cfg))
    entity_scope.update(definition["scope"])
    db.populate_analytics_scope(SCOPE_TABLE, entity_scope, own,
                                cfg["direction"], cfg["include_drafts"])
    kpis = db.analytics_kpis(SCOPE_TABLE)
    members = definition["members"]

    identity = {"kind": kind, "key": clean,
                "drill": definition["drill"],
                "member_count": len(members),
                "member_domain_count": len(definition["member_domains"])}
    recorded_names = db.entity_names(clean) if kind == "contact" else []
    if kind == "contact":
        identity["email"] = clean
        seen = ",".join(n.get("name") or "" for n in recorded_names)
        identity["display_name"] = export.choose_display_name(seen, clean) \
            or clean
    elif kind == "domain":
        identity["domain"] = clean
        identity["is_public_provider"] = clean in export.PUBLIC_PROVIDERS

    mem_name = ORG_MEM_TABLE if kind == "org" else None
    if kind == "org":
        db.entity_org_materialize(ORG_MEM_TABLE, PART_TABLE,
                                   export.PUBLIC_PROVIDERS)
    recorded = db.entity_recorded_stats(PART_TABLE, kind, clean,
                                        mem_name=mem_name,
                                        inactive_days=days, now=now)

    # Associations: explicitly stored organizations only. For a contact the
    # association may come from its address or its domain; for a domain
    # from the domain itself; an organization reports its own lists.
    associations = []
    if kind == "org":
        org = db.org_directory_get(clean)
        identity.update({"name": org["name"], "note": org.get("note") or "",
                         "created_at": org.get("created_at") or ""})
        # Every member row carries its kind and the organization id
        # (the directory rows carry neither): the interface
        # distinguishes a contact address from a domain and addresses
        # the remove button of exactly one stored association. A
        # shared public-provider domain is flagged — the association
        # stays stored, but it never expands the membership to the
        # unrelated users of that provider.
        associations = []
        for a in org.get("contacts"):
            row = dict(a)
            row["kind"] = "contact"
            row["org_id"] = org["id"]
            associations.append(row)
        for a in org.get("domains"):
            row = dict(a)
            row["kind"] = "domain"
            row["org_id"] = org["id"]
            if str(row.get("value") or "").lower() \
                    in export.PUBLIC_PROVIDERS:
                row["is_public_provider"] = True
            associations.append(row)
    else:
        oid_list = db.org_directory_all_associations()
        if kind == "contact":
            domain = clean.split("@", 1)[-1] if "@" in clean else ""
            # The domain branch never attributes an organization through a
            # shared public provider: only the contact's own explicitly
            # stored association (or one on a non-shared domain) does.
            domain_ok = bool(domain) and domain not in export.PUBLIC_PROVIDERS
            associations = [a for a in oid_list
                            if (a.get("kind") == "contact"
                                and str(a.get("value") or "").lower() == clean)
                            or (domain_ok and a.get("kind") == "domain"
                                and str(a.get("value") or "").lower()
                                == domain)]
        else:
            associations = [a for a in oid_list
                            if a.get("kind") == "domain"
                            and str(a.get("value") or "").lower() == clean]

    # The response pairing needs the thread metadata; the coverage is
    # always reported (it is what tells the profile why its response
    # figures are withheld while the extractor is still running). The
    # optional conversation and response blocks nest under 'threads' and
    # the activity block lands under 'activity' exactly as the analytics
    # payload, so the bilingual workbook and the drill-downs of the
    # analytics workspace reuse them verbatim.
    coverage = db.analytics_threads_coverage(SCOPE_TABLE,
                                             THREAD_MISSING_RETRY_LIMIT)
    threads = {"available": coverage["pending"] == 0,
               "pending": coverage["pending"], "coverage": coverage}
    attachments = db.analytics_attachments(SCOPE_TABLE)
    granularity = resolve_granularity("auto", kpis)
    # The Persian interface buckets the entity timeline by the real Jalali
    # calendar, like the analytics workspace (the scope carries the lang).
    calendar = ("jalali"
                if str((scope_cfg or {}).get("lang") or "en") == "fa"
                else "gregorian")
    if threads["available"]:
        if "conversations" in wanted:
            threads.update({
                "conversations": db.analytics_conversations(
                    SCOPE_TABLE, int(limit)),
                "extremes": db.analytics_conversation_extremes(
                    SCOPE_TABLE, int(limit)),
                "subjects": db.analytics_thread_subjects(
                    SCOPE_TABLE, int(limit)),
                "top": db.analytics_top_conversations(SCOPE_TABLE,
                                                       int(limit)),
            })
        if "responses" in wanted:
            threads["replies"] = db.analytics_replies(
                SCOPE_TABLE, own, int(limit), responder_emails=members)

    # Period comparison over the entity scope: the same windows as the
    # analytics workspace, computed on a second temporary scope so the
    # figures reuse the identical aggregation.
    comparison = {"enabled": False}
    windows = comparison_windows(cfg)
    if windows is not None:
        frm, to, prev_from, prev_to = windows
        prev_scope = dict(entity_scope)
        prev_scope["date_from"] = frm
        prev_scope["date_to"] = to
        db.populate_analytics_scope(SCOPE_TABLE_PREV, prev_scope, own,
                                    cfg["direction"], cfg["include_drafts"])
        current = window_metrics(db, SCOPE_TABLE_PREV, own)
        prev_scope["date_from"] = prev_from
        prev_scope["date_to"] = prev_to
        db.populate_analytics_scope(SCOPE_TABLE_PREV, prev_scope, own,
                                    cfg["direction"], cfg["include_drafts"])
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
    if kpis["total"] == 0:
        notes.append("empty")
    if kind == "domain" and identity.get("is_public_provider"):
        notes.append("public_provider")
    if kind == "org" and not members:
        notes.append("no_members")
    if kind == "org" and any(a.get("is_public_provider")
                             for a in associations):
        notes.append("shared_provider_domain")

    payload = {
        "identity": identity,
        "scope": cfg,
        "kpis": kpis,
        "recorded": recorded,
        "status": recorded["status"],
        "inactive_days": days,
        "names": recorded_names,
        "associations": associations,
        "attachments": attachments,
        "threads": threads,
        "comparison": comparison,
        "notes": notes,
        "granularity": granularity,
        "calendar": calendar,
        "sections": sorted(wanted),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }

    if "timeline" in wanted:
        payload["activity"] = db.analytics_activity(SCOPE_TABLE,
                                                     granularity, calendar)
    if "subjects" in wanted:
        payload["subjects"] = db.entity_subjects(SCOPE_TABLE, int(limit))
    if "attachments" in wanted:
        detailed = db.analytics_attachments_detailed(SCOPE_TABLE, int(limit),
                                                     own)
        detailed["physical_volume"] = resolve_attachment_volume(
            archive_root, detailed.get("physical"))
        payload["attachments_detail"] = detailed
    return payload


# ------------------------------------------------------- organization edits

def org_create(db, name, note=""):
    """Create one explicitly associated organization.

    Returns {'ok': True, 'id': id} or {'ok': False, 'error': key} when the
    name is empty or already taken (the name is normalized like a tag
    name, so whitespace and case variants do not bypass the check).
    """
    org_id = db.org_directory_create(name, note)
    if org_id is None:
        return {"ok": False, "error": "name_taken"}
    return {"ok": True, "id": org_id}


def org_update(db, org_id, name=None, note=None):
    """Rename and/or re-note one organization (name clash rejected)."""
    if db.org_directory_update(org_id, name, note):
        return {"ok": True}
    return {"ok": False, "error": "name_taken"}


def org_delete(db, org_id):
    """Delete one organization and only its local associations."""
    db.org_directory_delete(org_id)
    return {"ok": True}


def org_associate(db, org_id, kind, value, account):
    """Store one domain or contact association with an organization.

    The account's own addresses and registered aliases can never become an
    organization member: the directories exclude them by construction and
    storing them as members would only hide real members. Domains and
    addresses are normalized (lower-cased, trimmed); a public-provider
    domain may be associated explicitly — auto-association is what never
    happens — and the interface labels it as a shared provider.
    """
    clean = str(value or "").strip().lower()
    kind = str(kind or "").strip().lower()
    if kind not in ("domain", "contact") or not clean:
        return {"ok": False, "error": "invalid_value"}
    if kind == "contact":
        if "@" not in clean:
            return {"ok": False, "error": "invalid_value"}
        if clean in export.own_addresses(account):
            return {"ok": False, "error": "own_address"}
    if db.org_directory_get(org_id) is None:
        return {"ok": False, "error": "unknown_org"}
    db.org_directory_associate(org_id, kind, clean)
    return {"ok": True}


def org_dissociate(db, org_id, kind, value):
    """Remove one stored association; the matched messages stay intact."""
    db.org_directory_dissociate(org_id, kind, value)
    return {"ok": True}
