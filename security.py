"""MailDaan — Email Security Inspector for one archived message.

Read-only, completely offline inspection of ONE locally stored message:
the complete raw and decoded header set, the SPF/DKIM/DMARC results
recorded inside the message headers (claims by whoever wrote them), the
Received transport path, a comparison of
From/Sender/Reply-To/Return-Path, every link the HTML body carries
together with its visible text, attachment filename observations and the
observed attachment hashes, and a SHA-256 comparison of the stored EML
against the reference hash recorded when the message was archived.

Every observation is labelled with a transparent evidence category — an
observed fact, something informational, something that deserves a closer
look, a recorded authentication result (produced by a server, never
verified here), a local hash comparison MailDaan performed itself, or
evidence that is unavailable or inconclusive. Nothing here is a verdict:
the inspector holds no reputation data, performs no network lookups and
takes no remediation. No archived file is ever modified, and a message
with no observations at all is never implied to be safe.
"""

import datetime as _dt
import email.utils
import os
import re
import threading
import time
from email.header import decode_header as _decode_words
from html.parser import HTMLParser
from urllib.parse import urlsplit

import health

# ---------------------------------------------------------------------------
# Attachment filename policy (reused from the filename checks)
#
# Every list below is curated for the threat that actually matters on the
# platform MailDaan runs on: a Windows user double-clicking a downloaded
# attachment. A suffix is compared case-insensitively after trailing
# whitespace and dots are stripped, because both are hidden by Explorer.

# Opening one of these runs a program, script or installer on Windows.
DANGEROUS_EXTENSIONS = frozenset({
    ".exe", ".scr", ".com", ".pif", ".msi", ".msp",
    ".hta", ".cpl", ".reg", ".bat", ".cmd",
    ".dll", ".ocx", ".sys", ".drv", ".lnk",
    ".vb", ".vbe", ".vbs", ".js", ".jse", ".ws", ".wsf", ".wsh",
    ".ps1", ".psm1", ".ps1xml",
    ".jar",
    ".xla", ".xlam",
})

# Suffixes a reader is meant to trust: the "bait" half of a double
# extension such as invoice.pdf.exe.
DOCUMENT_EXTENSIONS = frozenset({
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".txt", ".csv", ".rtf", ".md",
    ".odt", ".ods", ".odp",
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff",
    ".mp3", ".mp4", ".mov", ".mkv", ".wav",
    ".zip", ".rar", ".7z",
    ".html", ".htm",
})

# Formats that can carry embedded macros or self-running import logic.
# Informational only: the overwhelming majority of these are ordinary
# documents, and no embedded macro is ever inspected.
MACRO_EXTENSIONS = frozenset({
    ".doc", ".xls", ".ppt",
    ".docm", ".dotm", ".xlsm", ".xltm", ".pptm", ".potm", ".xlsb", ".sldm",
})

# An address embedded in a display name (the classic display-name spoof).
ADDRESS_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")

# Character blocks that a Latin-script reader cannot tell apart from
# their ASCII lookalikes, plus the general "not ASCII at all" case. A
# domain written with them is not automatically hostile, but it deserves
# one look before it is trusted.
SCRIPT_BLOCKS = (
    (0x0400, 0x052F, "cyrillic"),
    (0x0370, 0x03FF, "greek"),
    (0xFF00, 0xFFEF, "fullwidth"),
)

# ---------------------------------------------------------------------------
# Transparent evidence categories. These replace any High/Medium/Low
# severity: an observation states what kind of evidence it is, never how
# dangerous the message is, and the counts are presentation only.

CATEGORIES = (
    "observed_fact",   # what the message factually contains
    "informational",   # context, not a risk signal on its own
    "attention",       # worth a closer look before trusting
    "auth_record",     # an SPF/DKIM/DMARC result recorded in the headers
                       # (a claim by whoever wrote them, not verified here)
    "hash_verified",   # a local hash comparison MailDaan performed
    "unavailable",     # evidence is missing or inconclusive
)

AREAS = (
    "overview", "headers", "authentication", "transport",
    "sender", "links", "attachments", "integrity",
)

# Result keywords of recorded authentication checks, bucketed only so the
# summary can count them. The raw recorded value is always shown as-is.
RESULT_BUCKETS = {
    "pass": "pass", "ok": "pass", "hardpass": "pass",
    "fail": "fail", "hardfail": "fail",
    "softfail": "softfail",
    "neutral": "neutral",
    "none": "none", "policy": "none", "skipped": "none",
    "temperror": "error", "permerror": "error",
    "unknown": "unknown", "unspecified": "unknown",
}

# Link schemes an ordinary mail link never needs. Anything else
# (javascript:, data:, vbscript:, file:) is worth a closer look.
PLAIN_LINK_SCHEMES = frozenset({"http", "https", "mailto", "cid", ""})

URL_TEXT_RE = re.compile(r"(?i)^(https?://|www\.)")
PLAIN_URL_RE = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>\"'{}|\\^`]+")

MAX_ANCHORS = 250
MAX_PLAIN_URLS = 250
MAX_ATTENTION_NOTES = 10   # the tables hold everything; observations sample
TRUNCATE_HASH_TAGS = {"b", "bh"}


# ---------------------------------------------------------------------------
# Filename and address helpers (reused)


def split_dotted(name):
    """Lowercase parts of a filename split on dots, trailing space/dots
    removed first so "invoice.pdf " and "invoice.pdf" agree."""
    text = (name or "").strip().lower()
    text = text.rstrip(" .")
    if not text:
        return []
    return [part for part in text.split(".") if part]


def dangerous_suffix(name):
    """The dangerous suffix of a filename, or "" when the name does not
    end in a program, script or installer type."""
    parts = split_dotted(name)
    if not parts:
        return ""
    suffix = "." + parts[-1]
    return suffix if suffix in DANGEROUS_EXTENSIONS else ""


def is_double_extension(name):
    """True when a dangerous final suffix follows a safer-looking one.

    The classic shape is "invoice.pdf.exe": the reader trusting the
    document half while Windows executes the program half. Requires at
    least one non-dangerous document suffix before the final one.
    """
    parts = split_dotted(name)
    if len(parts) < 3:
        return False
    suffixes = ["." + part for part in parts[1:]]
    if suffixes[-1] not in DANGEROUS_EXTENSIONS:
        return False
    return any(suffix in DOCUMENT_EXTENSIONS for suffix in suffixes[:-1])


def hidden_name_tricks(name):
    """Obfuscation a file viewer hides from the reader.

    Returns a list of stable reason keys found in the filename:
    "trailing" — spaces or dots Windows strips from the display;
    "rtlo" — a bidirectional override character that visually flips or
    masks the suffix;
    "control" — invisible control characters.
    """
    text = name or ""
    tricks = []
    if text != text.rstrip(" .") or text != text.strip():
        tricks.append("trailing")
    # U+202E (right-to-left override) and U+202D (left-to-right override)
    # are compared by codepoint: a literal invisible character must never
    # enter the source only to be edited again.
    if any(ord(ch) in (0x202E, 0x202D) for ch in text):
        tricks.append("rtlo")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        tricks.append("control")
    return tricks


def macro_suffix(name):
    """The macro-capable suffix of a filename, or "" when it is not one
    of the documented macro formats."""
    parts = split_dotted(name)
    if not parts:
        return ""
    suffix = "." + parts[-1]
    return suffix if suffix in MACRO_EXTENSIONS else ""


def foreign_address(display_name, own_email):
    """An email address embedded in a display name that is not the
    sender's own, or "".

    This is the commonest display-name spoof: the reader sees a familiar
    address in the name line and never inspects the real From header.
    A name that merely mentions or quotes the sender's own address is
    not a spoof.
    """
    text = display_name or ""
    if "@" not in text:
        return ""
    own = (own_email or "").strip().lower()
    for found in ADDRESS_RE.findall(text):
        if found.lower() != own:
            return found
    return ""


def domain_of(address):
    """Lowercased domain part of one address, or "" when there is none.

    Surrounding angle brackets are stripped so an address passed in the
    common "Name <user@host>" shape still resolves to its domain.
    """
    text = (address or "").strip().strip("<>").strip().lower()
    if "@" not in text:
        return ""
    return text.rsplit("@", 1)[1]


def suspicious_script(domain):
    """A script block in a domain that a Latin reader cannot distinguish
    from ASCII, or "" when the domain is plain ASCII.

    Punycode (xn--…) is deliberately not flagged: it is the normalized
    form the resolver already produced, and an internationalized domain
    is not suspicious by itself.
    """
    for ch in domain or "":
        code = ord(ch)
        for low, high, _key in SCRIPT_BLOCKS:
            if low <= code <= high:
                return "script"
        if code > 0x7F:
            return "non_ascii"
    return ""


# ---------------------------------------------------------------------------
# Observation bookkeeping


class Observations:
    """An ordered list of transparently classified observations."""

    def __init__(self):
        self.items = []

    def add(self, area, category, title, detail=""):
        if area not in AREAS or category not in CATEGORIES:
            raise ValueError("unknown area or category")
        item = {"id": len(self.items) + 1, "area": area,
                "category": category, "title": title, "detail": detail or ""}
        self.items.append(item)
        return item

    def counts(self):
        out = {cat: 0 for cat in CATEGORIES}
        for item in self.items:
            out[item["category"]] += 1
        return out


class InspectionState:
    """Thread-safe snapshot of one message inspection's progress.

    Mirrors the health scan's state object so the frontend can poll one
    bounded message inspection the same way: a running report must show
    real progress (which stage, how far) and stay cancellable, because
    hashing a large attachment set can take seconds on a slow disk.
    """

    STAGES = ("reading", "headers", "authentication", "transport",
              "sender", "links", "attachments", "integrity")

    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        # idle | running | completed | cancelled | error
        self.status = "idle"
        self.stage_key = "security.stageReading"
        self.percent = 0.0
        self.message_id = None
        self.account_id = None
        self.started_at = 0.0
        self.elapsed_seconds = 0.0
        self.result = None
        self.error_key = ""

    def begin(self, message_id, account_id):
        with self.lock:
            self.running = True
            self.status = "running"
            self.message_id = message_id
            self.account_id = account_id
            self.started_at = time.time()
            self.stage_key = "security.stageReading"
            self.percent = 0.0
            self.result = None
            self.error_key = ""

    def stage(self, name, done=None, total=None):
        """Advance to one named stage; ``done``/``total`` refine the
        hashing stages that process many attachments."""
        with self.lock:
            self.stage_key = "security.stage" + "".join(
                part.capitalize() for part in (name or "").split("_"))
            index = self.STAGES.index(name) if name in self.STAGES else 0
            base = 100.0 * index / len(self.STAGES)
            span = 100.0 / len(self.STAGES)
            if total:
                self.percent = round(
                    min(100.0, base + span * (float(done or 0) / total)), 1)
            else:
                self.percent = round(min(100.0, base + span), 1)

    def finish(self, status, result=None, error_key=""):
        with self.lock:
            self.running = False
            self.status = status
            self.result = result
            self.error_key = error_key
            self.elapsed_seconds = (time.time() - self.started_at
                                    if self.started_at else 0.0)

    def snapshot(self):
        with self.lock:
            elapsed = max(time.time() - self.started_at, 0.0) \
                if self.started_at else 0.0
            return {"running": self.running, "status": self.status,
                    "stage_key": self.stage_key, "percent": self.percent,
                    "message_id": self.message_id,
                    "account_id": self.account_id,
                    "elapsed_seconds": round(elapsed, 1),
                    "result": self.result, "error_key": self.error_key}


class InspectionCancelled(Exception):
    """Raised inside an inspection when the user cancelled it.

    Every hashing helper returns ``None`` on cancel instead of raising,
    so a caller cannot distinguish a cancelled hash from an absent one;
    this exception is raised at the stage boundaries to make the
    cancellation explicit and to stop the inspection cleanly.
    """


def _raise_if_cancelled(cancel):
    if cancel is not None and cancel.is_set():
        raise InspectionCancelled()


def filename_notes(filename):
    """Stable observation notes for one attachment filename (list of keys)."""
    notes = []
    if is_double_extension(filename):
        notes.append("double_extension")
    elif dangerous_suffix(filename):
        notes.append("dangerous_type")
    tricks = hidden_name_tricks(filename)
    if tricks:
        notes.append("masked_name")
    if macro_suffix(filename):
        notes.append("macro_format")
    return notes


# ---------------------------------------------------------------------------
# Headers


def header_section(raw):
    """The raw header block, byte-exact: everything up to the first
    empty line, decoded one byte per character (latin-1) so no byte of
    the original is ever lost or substituted."""
    if not raw:
        return ""
    markers = [raw.find(m) for m in (b"\r\n\r\n", b"\n\n")]
    markers = [m for m in markers if m != -1]
    return (raw[:min(markers)] if markers else raw).decode("latin-1")


def _decode_value(text):
    """Decode RFC 2047 encoded-words in one unfolded header value.

    Undecodable byte runs survive as replacement characters rather than
    raising: the decoded view is for reading, never for verification.
    """
    try:
        parts = _decode_words(text)
    except Exception:
        return text
    out = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            try:
                out.append(chunk.decode(charset or "ascii", "replace"))
            except (LookupError, ValueError):
                out.append(chunk.decode("latin-1", "replace"))
        else:
            out.append(chunk)
    return "".join(out)


def header_pairs(raw):
    """All headers as (name, decoded value) pairs, in received order.

    The raw view stays byte-exact; this decoded view only unfolds the
    continuation lines and decodes RFC 2047 encoded-words. Nothing is
    re-serialized by a structured parser, so a malformed address such as
    "support@paypal.com <attacker@evil.tld>" survives exactly as the
    message wrote it, and repeated headers (Received, Received-SPF, …)
    stay repeated.
    """
    pairs = []
    name = ""
    lines = []
    for line in header_section(raw).split("\n"):
        line = line.rstrip("\r")
        if not line:
            continue
        if line[:1] in (" ", "\t") and name:
            # Folded continuation: unfold onto the previous header.
            lines.append(line.strip())
            continue
        if name:
            pairs.append({"name": name, "value": _decode_value(" ".join(lines))})
        head, sep, rest = line.partition(":")
        if not sep:
            continue
        name = head.strip()
        lines = [rest.strip()]
    if name:
        pairs.append({"name": name, "value": _decode_value(" ".join(lines))})
    return pairs


def header_values(pairs, name):
    """Every decoded value of one header, upper/lower-case insensitive."""
    want = (name or "").lower()
    return [pair["value"] for pair in pairs
            if pair["name"].lower() == want]


# ---------------------------------------------------------------------------
# Recorded authentication


def parse_auth_results(value):
    """One ``Authentication-Results`` header into its recorded methods.

    The header is produced by the *receiving* server: it states what that
    server observed, nothing more. MailDaan never re-runs the checks and
    treats every value as a recorded result.
    """
    entries = []
    rest = (value or "").strip()
    if not rest:
        return entries
    # The authserv-id precedes the first ';' ("mail.example.com; spf=pass …").
    authserv, _, tail = rest.partition(";")
    if "=" in authserv:
        # No authserv-id: the whole value is the recorded method list.
        tokens, authserv = rest.split(";"), ""
    else:
        tokens = tail.split(";")
    for token in tokens:
        token = token.strip()
        if not token:
            continue
        match = re.match(r"([A-Za-z0-9._+-]+)\s*=\s*([A-Za-z0-9_.-]+)", token)
        if not match:
            entries.append({"authserv_id": authserv.strip(), "method": "",
                            "result": "", "bucket": "unknown", "reason": token,
                            "props": {}})
            continue
        method = match.group(1).lower()
        result = match.group(2).lower()
        remainder = token[match.end():].strip()
        reason = ""
        comment = re.match(r"\(([^)]*)\)", remainder)
        if comment:
            reason = comment.group(1).strip()
            remainder = remainder[comment.end():].strip()
        props = {}
        for prop in re.finditer(r"([A-Za-z0-9_.-]+)\s*=\s*([^\s;]+)", remainder):
            props[prop.group(1).lower()] = prop.group(2)
        entries.append({"authserv_id": authserv.strip(), "method": method,
                        "result": result,
                        "bucket": RESULT_BUCKETS.get(result, "unknown"),
                        "reason": reason, "props": props})
    return entries


def parse_received_spf(value):
    """One ``Received-SPF`` header: the verdict word plus the properties
    recorded beside it in the same header."""
    rest = (value or "").strip()
    if not rest:
        return None
    match = re.match(r"([A-Za-z0-9_.-]+)", rest)
    result = match.group(1).lower() if match else ""
    after = rest[match.end():] if match else rest
    comment = ""
    found = re.match(r"\s*\(([^)]*)\)", after)
    if found:
        comment = found.group(1).strip()
        after = after[found.end():]
    params = {}
    for prop in re.finditer(r"([A-Za-z0-9_.-]+)\s*=\s*([^\s;()]+)", after):
        params[prop.group(1).lower()] = prop.group(2)
    return {"result": result, "bucket": RESULT_BUCKETS.get(result, "unknown"),
            "comment": comment, "params": params}


def parse_dkim_signature(value):
    """One ``DKIM-Signature`` header into its declared tags.

    Inspection only: the tags state what the signer claims. The
    cryptographic signature itself can only be verified with the DNS
    public key, which MailDaan never fetches (it is offline), so the
    signature is never reported as valid or invalid. The opaque base64
    blobs (b=, bh=) are truncated for display.
    """
    tags = {}
    for token in (value or "").split(";"):
        token = token.strip()
        if "=" not in token:
            continue
        tag, _, val = token.partition("=")
        tag = tag.strip().lower()
        val = val.strip()
        if tag in TRUNCATE_HASH_TAGS and len(val) > 20:
            val = val[:16] + "… (" + str(len(val)) + " chars)"
        tags[tag] = val
    return tags


def authentication_summary(auth_results, spf_results, dkim_signatures,
                            arc_sets=None, arc_seals=0, arc_signatures=0):
    """Count of recorded methods per bucket (presentation only)."""
    buckets = {}
    for entry in auth_results:
        if entry["method"]:
            buckets[entry["bucket"]] = buckets.get(entry["bucket"], 0) + 1
    for spf in spf_results:
        buckets[spf["bucket"]] = buckets.get(spf["bucket"], 0) + 1
    return {"result_buckets": buckets,
            "auth_results_headers": len(auth_results),
            "received_spf_headers": len(spf_results),
            "dkim_signatures": len(dkim_signatures),
            "arc_authentication_results": len(arc_sets or []),
            "arc_message_signatures": int(arc_signatures),
            "arc_seals": int(arc_seals)}


def parse_arc_authentication_results(value):
    """One ``ARC-Authentication-Results`` header into the claims recorded
    by one ARC instance.

    ARC headers are written by intermediate forwarding servers: the entry
    states what *that* server observed when the message passed through.
    The chain is only as trustworthy as the server that wrote it, so the
    instance number and every method result are shown as recorded claims
    only — the seals and signatures that would bind them are never
    verified here (MailDaan is offline and fetches no DNS key).
    """
    rest = (value or "").strip()
    instance = None
    match = re.match(r"i\s*=\s*(\d+)\s*;", rest, re.IGNORECASE)
    if match:
        instance = int(match.group(1))
        rest = rest[match.end():].strip()
    entries = parse_auth_results(rest)
    authserv = entries[0]["authserv_id"] if entries else ""
    return {"instance": instance, "authserv_id": authserv,
            "results": entries}


def arc_summary(pairs):
    """The ARC chain as recorded: every ARC-Authentication-Results header
    plus the declared (unverified) tags of the seals and message
    signatures."""
    sets = [parse_arc_authentication_results(value)
            for value in header_values(pairs, "ARC-Authentication-Results")]
    signatures = [parse_dkim_signature(value)
                  for value in header_values(pairs, "ARC-Message-Signature")]
    seals = [parse_dkim_signature(value)
             for value in header_values(pairs, "ARC-Seal")]
    return {"authentication_results": sets,
            "message_signatures": signatures,
            "seals": seals}


# ---------------------------------------------------------------------------
# Transport path (_field ("Received" header) analysis)


def parse_received(value):
    """One ``Received`` header into its recorded hop fields.

    Parenthetical comments (usually the peer's address claims) are kept
    separately from the structured fields, and the raw header is always
    carried alongside so nothing the server wrote is lost.
    """
    text = (value or "").strip()
    if not text:
        return None
    head, sep, date_part = text.rpartition(";")
    if not sep:
        head, date_part = text, ""
    comments = re.findall(r"\(([^)]*)\)", head)
    bare = re.sub(r"\([^)]*\)", " ", head)

    def field(keyword):
        match = re.search(r"(?:^|\s)" + keyword + r"\s+(\S+)", bare,
                          re.IGNORECASE)
        if not match:
            return ""
        return match.group(1).strip(";,.")

    return {"from": field("from"), "by": field("by"),
            "with": field("with"), "for": field("for"),
            "id": field("id"), "date": date_part.strip(),
            "date_utc": _hop_utc(date_part), "epoch": _hop_epoch(date_part),
            "comments": comments, "raw": text}


def _hop_time(text):
    """One Recorded timestamp as a UTC datetime, or ``None``.

    Only stamps that carry an explicit UTC offset are accepted: a stamp
    without a zone cannot be placed on any timeline, and MailDaan never
    assigns it one. Malformed stamps likewise resolve to ``None``.
    """
    try:
        parsed = email.utils.parsedate_tz(text or "")
    except (TypeError, ValueError):
        return None
    if not parsed or len(parsed) < 10 or parsed[9] is None:
        return None
    try:
        moment = _dt.datetime(*parsed[:6], tzinfo=_dt.timezone.utc)
    except ValueError:
        return None
    return moment - _dt.timedelta(seconds=parsed[9])


def _hop_utc(text):
    moment = _hop_time(text)
    return moment.strftime("%Y-%m-%d %H:%M:%S") if moment else ""


def _hop_epoch(text):
    moment = _hop_time(text)
    return moment.timestamp() if moment else None


def hop_intervals(hops):
    """Elapsed time between consecutive Received hops, in recorded order.

    Received headers are listed most-recent-first, so each row is older
    than the row above it. ``gap_seconds`` on row *i* is the time between
    that row's stamp and the (newer) row above: a positive figure when
    the recorded stamps agree, a negative one when the two servers'
    clocks disagree. Clock skew is reported exactly as recorded and never
    presented as proof of rerouting or forgery.
    """
    for index, hop in enumerate(hops):
        hop["gap_seconds"] = None
        if index == 0:
            continue
        this_epoch = hop.get("epoch")
        newer_epoch = hops[index - 1].get("epoch")
        if this_epoch is None or newer_epoch is None:
            continue
        hop["gap_seconds"] = round(newer_epoch - this_epoch, 3)


def hop_span(hops):
    """Total elapsed time between the newest and the oldest dated hop."""
    epochs = [hop.get("epoch") for hop in hops]
    if not epochs or epochs[0] is None or epochs[-1] is None:
        return None
    return round(epochs[0] - epochs[-1], 3)


def humanize_seconds(seconds):
    """A short readable form of an interval ('3 s', '2 min 14 s',
    '1 h 5 min'), '—' for anything that is not a finite number."""
    try:
        value = round(float(seconds))
    except (TypeError, ValueError):
        return "—"
    if value < 0:
        return "-" + humanize_seconds(-value)
    if value < 60:
        return "%d s" % value
    if value < 3600:
        return "%d min %d s" % (value // 60, value % 60)
    return "%d h %d min" % (value // 3600, (value % 3600) // 60)


# ---------------------------------------------------------------------------
# Sender analysis


def split_address(raw_value):
    """One decoded header value into (display name, address).

    Deliberately lenient: real mail routinely carries an unquoted '@'
    inside the display name — "support@paypal.com <attacker@evil.tld>" —
    which the strict RFC 5322 parser rewrites beyond recognition. When
    angle brackets are present they always win; without them the value
    is a bare address only when it is nothing else.
    """
    text = (raw_value or "").strip()
    if not text:
        return "", ""
    if "<" in text:
        before, rest = text.split("<", 1)
        address, _, _ = rest.partition(">")
        name = before.strip().strip('"').strip()
        return name, address.strip().lower()
    candidate = text.strip('"').strip()
    if ADDRESS_RE.fullmatch(candidate):
        return "", candidate.lower()
    if " " not in candidate and "@" not in candidate:
        return candidate, ""
    # Neither bracketed nor a bare address: treat the whole line as a
    # display name so the spoof check can still examine it.
    return candidate, ""


def sender_comparison(pairs):
    """From/Sender/Reply-To/Return-Path as recorded, plus factual
    comparisons between them."""
    rows = []
    for name in ("From", "Sender", "Reply-To", "Return-Path"):
        for value in header_values(pairs, name):
            display, address = split_address(value)
            rows.append({"header": name, "value": value.strip(),
                         "name": display, "address": address,
                         "domain": domain_of(address)})
    return rows


# ---------------------------------------------------------------------------
# Links and domains


class _AnchorParser(HTMLParser):
    """Collect anchor destinations and their visible text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.anchors = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            attr = dict(attrs)
            self.stack.append({"href": (attr.get("href") or "").strip(),
                               "text": ""})

    def handle_endtag(self, tag):
        if tag == "a" and self.stack:
            self.anchors.append(self.stack.pop())

    def handle_data(self, data):
        if self.stack:
            self.stack[-1]["text"] += data

    def close(self):
        super().close()
        # Tolerate unclosed anchors instead of dropping their text.
        while self.stack:
            self.anchors.append(self.stack.pop())


def _host_of(href):
    try:
        parts = urlsplit(href)
    except ValueError:
        return "", "", ""
    try:
        host = parts.hostname or ""
    except ValueError:
        host = ""
    return parts.scheme.lower(), host, parts.netloc


def _normalize_url(value):
    """Case- and trailing-slash-insensitive key of one link.

    A bare "www.host" visible text means the same destination as the
    "http://www.host" href behind it, so both normalize to one key.
    """
    text = (value or "").strip().strip(".,;:!?)]}\"'>")
    try:
        parts = urlsplit(text)
    except ValueError:
        return text.lower()
    scheme = parts.scheme.lower()
    if not scheme and text.lower().startswith("www."):
        scheme = "http"
    return "|".join((scheme, (parts.hostname or "").lower(),
                     parts.path.rstrip("/")))


def _looks_like_url(text):
    return bool(URL_TEXT_RE.match((text or "").strip()))


def anchor_notes(href, text):
    """Stable note keys for one anchor (the table holds all detail)."""
    notes = []
    if not href:
        notes.append("no_href")
        return notes
    scheme, host, netloc = _host_of(href)
    if scheme and scheme not in PLAIN_LINK_SCHEMES:
        notes.append("scheme")
    if host and re.match(r"^(\d{1,3}\.){3}\d{1,3}$", host):
        notes.append("ip_host")
    elif host and ":" in host:
        # IPv6 literal, which urlsplit exposes without its brackets.
        notes.append("ip_host")
    if "@" in netloc and ":" in netloc.rsplit("@", 1)[0]:
        # user:pass credentials embedded in the destination.
        notes.append("credentials")
    if host and suspicious_script(host):
        notes.append("script_host")
    if _looks_like_url(text) and _normalize_url(text) != _normalize_url(href):
        notes.append("text_destination_mismatch")
    return notes


def extract_links(html, plain):
    """Every anchor of the HTML body and every bare URL of the plain body.

    Parsing is purely local with the standard library - no remote
    content is ever fetched, and the destinations are surfaced as plain
    text, never followed.
    """
    anchors = []
    truncated = False
    if html and html.strip():
        parser = _AnchorParser()
        try:
            parser.feed(html)
            parser.close()
        except Exception:
            pass
        truncated = len(parser.anchors) > MAX_ANCHORS
        for anchor in parser.anchors[:MAX_ANCHORS]:
            text = re.sub(r"\s+", " ", anchor["text"]).strip()
            anchors.append({"href": anchor["href"], "text": text[:120],
                            "notes": anchor_notes(anchor["href"], text)})
    plain_urls = []
    seen = set()
    for match in PLAIN_URL_RE.findall(plain or ""):
        value = match.rstrip(".,;:!?)]}\"'>")
        if value not in seen:
            seen.add(value)
            plain_urls.append(value)
    return {"anchors": anchors,
            "plain_urls": plain_urls[:MAX_PLAIN_URLS],
            "truncated_anchors": truncated,
            "parse_note": ""}


# ---------------------------------------------------------------------------
# Integrity


def eml_integrity(root, relpath, reference_hash, cancel=None):
    """Local SHA-256 of the stored EML compared with its reference.

    The reference hash is the SHA-256 of the exact bytes archived at
    download time, so this comparison verifies the stored file *is* the
    file that was archived - nothing more, nothing less.
    """
    resolved, _subdir, err = health.resolve_account_relpath(root, relpath)
    if err:
        return {"relpath": relpath or "", "resolved": False, "error": err,
                "status": "invalid_path", "size": None, "sha256": None,
                "reference_hash": reference_hash or "", "comparison": None}
    status, _detail = health.check_file(resolved)
    size = None
    digest = None
    if status == "present":
        try:
            size = os.path.getsize(resolved)
        except OSError:
            size = None
        try:
            digest = health.stream_sha256(resolved, cancel)
        except OSError:
            return {"relpath": relpath or "", "resolved": True,
                    "path": resolved, "error": "",
                    "status": "inconclusive", "size": size, "sha256": None,
                    "reference_hash": reference_hash or "",
                    "comparison": None}
    return {"relpath": relpath or "", "resolved": True, "path": resolved,
            "error": "", "status": status if digest else
            ("inconclusive" if status == "present" else status),
            "size": size, "sha256": digest,
            "reference_hash": reference_hash or "",
            "comparison": health.compare_hash(reference_hash, digest)}


def attachment_record(att, root, cancel=None):
    """One attachment row enriched with its local availability and the
    observed SHA-256 of its payload (computed now, at inspection time).

    The archive stores no reference hash for attachment payloads, so this
    hash is an observation of the current file, never a verification
    against a trusted value.
    """
    resolved, _subdir, err = health.resolve_account_relpath(
        root, att.get("relpath"))
    record = {
        "filename": att.get("filename") or "",
        "mime_type": att.get("mime_type") or "",
        "size": att.get("size"),
        "relpath": att.get("relpath") or "",
        "available": not err,
        "error": err or "",
        "sha256": None,
        "notes": filename_notes(att.get("filename") or ""),
    }
    if err:
        record["status"] = "invalid_path"
        return record
    status, _detail = health.check_file(resolved)
    record["status"] = status
    if status == "present":
        try:
            record["sha256"] = health.stream_sha256(resolved, cancel)
        except OSError:
            record["status"] = "inconclusive"
    return record


# ---------------------------------------------------------------------------
# The inspection itself


def _utc_now():
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())


def inspect_message(msg, root, cancel=None, progress=None):
    """Inspect ONE archived message, read-only and offline.

    ``msg`` is the archive record (``ArchiveDB.get_message``), ``root``
    the account's archive root. ``progress(stage, done, total)`` is
    called as the inspection advances so the caller can report it, and
    ``cancel`` (a ``threading.Event``) aborts it: when set, the next
    stage boundary raises :class:`InspectionCancelled` and no partial
    result is ever returned. Returns the result dictionary; the message
    itself is never modified.
    """
    def stage(name, done=None, total=None):
        if progress:
            progress(name, done, total)

    obs = Observations()

    stage("reading")
    raw = None
    eml = eml_integrity(root, msg.get("eml_relpath"),
                        msg.get("content_hash"), cancel)
    _raise_if_cancelled(cancel)
    if eml.get("path"):
        try:
            with open(eml["path"], "rb") as fh:
                raw = fh.read()
        except OSError:
            raw = None

    stage("headers")
    pairs = header_pairs(raw)
    headers = {
        "raw": header_section(raw),
        "pairs": pairs,
        "count": len(pairs),
    }
    if not raw:
        obs.add("headers", "unavailable", "EML file unavailable",
                "The archived EML file could not be read, so no header "
                "can be inspected.")
    elif not pairs:
        obs.add("headers", "unavailable", "No decodable headers",
                "The stored EML carries no header block the inspector "
                "could unfold and decode.")

    stage("authentication")
    _raise_if_cancelled(cancel)
    auth_results = []
    for value in header_values(pairs, "Authentication-Results"):
        auth_results.extend(parse_auth_results(value))
    spf_results = []
    for value in header_values(pairs, "Received-SPF"):
        parsed = parse_received_spf(value)
        if parsed:
            spf_results.append(parsed)
    dkim_signatures = [parse_dkim_signature(v)
                       for v in header_values(pairs, "DKIM-Signature")]
    arc = arc_summary(pairs)
    authentication = {
        "auth_results": auth_results,
        "received_spf": spf_results,
        "dkim_signatures": dkim_signatures,
        "arc": arc,
        "summary": authentication_summary(auth_results, spf_results,
                                          dkim_signatures,
                                          arc_sets=arc["authentication_results"],
                                          arc_signatures=len(arc["message_signatures"]),
                                          arc_seals=len(arc["seals"])),
    }
    if auth_results or spf_results or dkim_signatures:
        # Each recorded result becomes one observation, stated as a
        # recorded result and never as a verified one.
        for entry in auth_results:
            obs.add("authentication", "auth_record",
                    "Recorded authentication result",
                    "%s=%s (recorded as a claim in the message headers)"
                    % (entry["method"] or "?", entry["result"] or "?"))
        for spf in spf_results:
            obs.add("authentication", "auth_record",
                    "Recorded Received-SPF result",
                    "spf=%s (recorded as a claim in the message headers)"
                    % spf["result"])
        if dkim_signatures:
            obs.add("authentication", "auth_record",
                    "DKIM signature present",
                    "%d signature(s) recorded; MailDaan does not fetch the "
                    "DNS key and cannot verify them" % len(dkim_signatures))
    else:
        obs.add("authentication", "unavailable",
                "No recorded authentication results",
                "This message carries no Authentication-Results, "
                "Received-SPF or DKIM-Signature header, so no SPF, DKIM or "
                "DMARC outcome was recorded.")
    for arc_set in arc["authentication_results"]:
        obs.add("authentication", "auth_record",
                "Recorded ARC authentication result",
                "ARC instance %s (recorded by the forwarding server that "
                "wrote it; its seal is never verified here)"
                % (arc_set["instance"] or "?"))

    stage("transport")
    _raise_if_cancelled(cancel)
    hops = []
    for value in header_values(pairs, "Received"):
        parsed = parse_received(value)
        if parsed:
            hops.append(parsed)
    hop_intervals(hops)
    transport = {"hops": hops, "count": len(hops),
                 "span_seconds": hop_span(hops),
                 "span_text": humanize_seconds(hop_span(hops)),
                 "dated_count": sum(1 for h in hops if h.get("epoch") is not None)}
    if not hops:
        obs.add("transport", "informational",
                "No Received headers",
                "The message records no transport hops; it was not seen "
                "passing through the usual mail-server chain.")
    else:
        obs.add("transport", "informational",
                "Transport path recorded",
                "%d Received header(s). The first hop listed is the last "
                "server that handled the message; read the chain upwards "
                "to trace it back." % len(hops))
        negatives = [h for h in hops
                     if h.get("gap_seconds") is not None and h["gap_seconds"] < 0]
        if negatives:
            obs.add("transport", "informational",
                    "Hop timestamps disagree",
                    "%d hop interval(s) run backwards, which means two "
                    "servers' clocks disagreed. This is a recorded fact "
                    "about the timestamps, never proof of tampering."
                    % len(negatives))

    stage("sender")
    _raise_if_cancelled(cancel)
    rows = sender_comparison(pairs)
    from_rows = [r for r in rows if r["header"] == "From"]
    from_address = from_rows[0]["address"] if from_rows else \
        (msg.get("sender_email") or "")
    from_name = from_rows[0]["name"] if from_rows else \
        (msg.get("sender_name") or "")
    sender = {"rows": rows, "from_address": from_address, "from_name": from_name,
              "archive_sender_email": msg.get("sender_email") or ""}
    # Recorded address comparisons: stated as facts, never as verdicts.
    for head_a, head_b in (("From", "Sender"), ("From", "Reply-To"),
                           ("From", "Return-Path")):
        values_a = [r["address"] for r in rows if r["header"] == head_a]
        values_b = [r["address"] for r in rows if r["header"] == head_b]
        if values_a and values_b and values_a != values_b:
            obs.add("sender", "observed_fact",
                    "%s and %s differ" % (head_a, head_b),
                    "%s: %s — %s: %s" % (head_a, ", ".join(values_a),
                                         head_b, ", ".join(values_b)))
        elif values_a and values_b:
            obs.add("sender", "observed_fact",
                    "%s and %s match" % (head_a, head_b),
                    "%s" % ", ".join(values_a))
    spoofed = foreign_address(from_name, from_address)
    if spoofed:
        obs.add("sender", "attention",
                "Display name quotes another address",
                "The From display name embeds %s while the actual From "
                "address is %s — read the address, not the name line."
                % (spoofed, from_address or "(none)"))
    script = suspicious_script(domain_of(from_address))
    if script:
        obs.add("sender", "attention",
                "Mixed-script sender domain",
                "The From domain mixes characters from another script that "
                "look identical to Latin letters; read the address "
                "character by character before trusting it.")

    stage("links")
    _raise_if_cancelled(cancel)
    links = extract_links(msg.get("html_body"), msg.get("plain_body"))
    mismatch_sample = [a for a in links["anchors"]
                       if "text_destination_mismatch" in a["notes"]][:MAX_ATTENTION_NOTES]
    for anchor in mismatch_sample:
        obs.add("links", "attention",
                "Visible text and link destination differ",
                "The visible text reads “%s” but the destination is %s"
                % (anchor["text"] or "(no text)", anchor["href"]))
    for anchor in links["anchors"]:
        if "scheme" in anchor["notes"]:
            obs.add("links", "attention",
                    "Link uses an unusual scheme",
                    "The destination %s does not use http(s) or mailto."
                    % anchor["href"][:120])
            break
    if not links["anchors"] and not links["plain_urls"]:
        obs.add("links", "informational", "No links found",
                "No anchor elements and no bare URLs were extracted from "
                "the message bodies.")

    stage("attachments")
    _raise_if_cancelled(cancel)
    attachments = []
    att_rows = msg.get("attachments") or []
    for index, att in enumerate(att_rows):
        attachments.append(attachment_record(att, root, cancel))
        stage("attachments", index + 1, len(att_rows))
    _raise_if_cancelled(cancel)
    for record in attachments:
        for note in record["notes"]:
            if note == "double_extension":
                obs.add("attachments", "attention",
                        "Double-extension attachment name",
                        "%s hides a program suffix behind a document name."
                        % record["filename"])
            elif note == "dangerous_type":
                obs.add("attachments", "attention",
                        "Executable-looking attachment name",
                        "%s announces a program, script or installer type."
                        % record["filename"])
            elif note == "masked_name":
                obs.add("attachments", "attention",
                        "Hidden characters in attachment name",
                        "%s contains characters a file viewer hides."
                        % record["filename"])
            elif note == "macro_format":
                obs.add("attachments", "informational",
                        "Macro-capable document format",
                        "%s can carry macros; most such documents are "
                        "ordinary files and no macro was inspected."
                        % record["filename"])
        if record["status"] in ("missing", "inaccessible", "invalid_path",
                                "inconclusive"):
            obs.add("attachments", "unavailable",
                    "Attachment payload unavailable",
                    "%s: %s" % (record["filename"], record["status"]))
    if attachments:
        computed = sum(1 for r in attachments if r["sha256"])
        if computed:
            obs.add("attachments", "informational",
                    "Observed attachment hashes",
                    "%d of %d attachment payload(s) hashed at inspection "
                    "time. The archive stores no reference hash for "
                    "attachment payloads, so these are observations of the "
                    "current files." % (computed, len(attachments)))

    stage("integrity")
    if eml["comparison"] == "match":
        obs.add("integrity", "hash_verified",
                "Stored EML matches its reference hash",
                "The SHA-256 of the stored EML equals the reference hash "
                "recorded when the message was archived: the file is the "
                "exact file that was downloaded.")
    elif eml["comparison"] == "mismatch":
        obs.add("integrity", "hash_verified",
                "Stored EML differs from its reference hash",
                "The stored file is not byte-identical to the message that "
                "was archived. This proves the file changed (or the record "
                "was repaired); it says nothing about the sender.")
    elif eml["status"] == "missing":
        obs.add("integrity", "unavailable", "EML file missing",
                "The archived EML file is not present, so its integrity "
                "cannot be compared.")
    elif eml["status"] == "inconclusive":
        obs.add("integrity", "unavailable",
                "EML hash inconclusive",
                "The file could not be read during this inspection; its "
                "integrity is not determined.")
    if not msg.get("complete", True):
        obs.add("integrity", "unavailable",
                "Message archived without all attachments",
                "The archive row is marked incomplete: some attachment "
                "payloads were not downloaded or could not be decoded. The "
                "EML itself is the message exactly as fetched.")

    subject = msg.get("subject") or ""
    result = {
        "message_id": msg.get("id"),
        "content_hash": msg.get("content_hash") or "",
        "subject": subject,
        "no_subject": not subject.strip(),
        "date_utc": msg.get("date_utc") or "",
        "complete": bool(msg.get("complete", True)),
        "generated_at": _utc_now(),
        "headers": headers,
        "authentication": authentication,
        "transport": transport,
        "sender": sender,
        "links": links,
        "attachments": attachments,
        "integrity": eml,
        "observations": obs.items,
        "counts": obs.counts(),
    }
    return result
