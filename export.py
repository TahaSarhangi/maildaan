"""Bilingual professional Excel report builder for MailDaan (openpyxl only).

A report is always generated from an explicitly configured scope: selected
account, date range, folders, direction, drafts handling and optional
keyword. Every worksheet is derived from that same filtered message set, so
contact and domain statistics can never appear beside message counts that
were computed from a different scope.

The archived source data is never modified: MIME quirks of older archives
(quoted-printable payloads, RFC 2047 encoded-words) are repaired for display
only, at export time.

Report options (built by the "Create Report" dialog):

  {
    "purpose":  "comprehensive" | "activity" | "contacts" | "domains" | "messages",
    "scope":    {"range": "all"|"30d"|"year"|"custom",
                 "date_from": "YYYY-MM-DD", "date_to": "YYYY-MM-DD",
                 "folder_ids": [int], "direction": "both"|"incoming"|"outgoing",
                 "include_drafts": bool, "keyword": ""},
    "content":  {"summary": bool, "messages": bool, "contacts": bool,
                 "domains": bool, "attachments": bool, "body": bool,
                 "eml_path": bool, "all_contacts": bool, "charts": bool},
    "columns":  {"date": bool, "direction": bool, "sender_name": bool, ...},
    "lang":     "fa" | "en"
  }
"""

import datetime as dt
import email.header
import json
import os
import quopri
import re

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import config

# Characters Excel forbids inside text cells: C0 except TAB/LF/CR, plus DEL.
_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
EXCEL_CELL_LIMIT = 32767
# Bodies are kept well inside the 32 767 character cell limit so the
# truncation marker still fits and the report stays reasonably sized.
BODY_LIMIT = 20000

_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
_ENCODED_WORD_RE = re.compile(r"=\?[^?]*\?[BbQq]\?[^?]*\?=")
_HEX_ESCAPE_RE = re.compile(r"=[0-9A-Fa-f]{2}")

# Domains of well-known public email services. They are shared by unrelated
# users, so a report never presents one as an organization; they are shown
# separately under their own type.
PUBLIC_PROVIDERS = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "ymail.com",
    "rocketmail.com", "outlook.com", "hotmail.com", "live.com", "msn.com",
    "aol.com", "icloud.com", "me.com", "mac.com", "proton.me",
    "protonmail.com", "tutanota.com", "gmx.com", "gmx.de", "web.de",
    "zoho.com", "mail.ru", "yandex.com", "rambler.ru", "163.com", "126.com",
    "qq.com", "naver.com", "daum.net", "seznam.cz", "wp.pl", "op.pl",
    "onet.pl", "orange.fr", "free.fr", "laposte.net", "libero.it",
    "terra.com.br", "uol.com.br", "bigpond.com", "xtra.co.nz",
    "sympatico.ca", "rogers.com", "shaw.ca", "comcast.net", "verizon.net",
    "att.net", "bellsouth.net", "cox.net", "earthlink.net", "charter.net",
    "sbcglobal.net", "hetnet.nl", "planet.nl", "facebook.com",
})

# Folders that hold unsent messages. A draft is reported in its own category
# and is never counted as a sent message.
_DRAFT_RE = re.compile(r"(^|\.)drafts?$", re.IGNORECASE)


# --------------------------------------------------------------------- decoding

def decode_words(value):
    """Decode RFC 2047 encoded-words; leave everything else untouched."""
    if not value or not isinstance(value, str):
        return value or ""
    if "=?" not in value:
        return value
    try:
        parts = email.header.decode_header(value)
    except Exception:
        return value
    out = []
    for text, charset in parts:
        if isinstance(text, bytes):
            out.append(text.decode(charset or "utf-8", "replace"))
        else:
            out.append(text)
    return "".join(out)


def _looks_quoted_printable(text: str) -> bool:
    """Heuristic for stored text that was never QP-decoded.

    Requires either RFC 2045 soft line breaks or a clear majority of
    hex escapes among all '=' characters, so ordinary text that simply
    contains a fragment like '=3D' is never altered.
    """
    if "=\n" in text or "=\r" in text:
        return True
    escapes = len(_HEX_ESCAPE_RE.findall(text))
    return escapes >= 4 and escapes >= text.count("=") - 1


def readable_text(value):
    """Human-readable display text for one stored archive value.

    Repairs RFC 2047 encoded-words and quoted-printable payloads left over
    from older MailDaan archives. Display-only: the archive is untouched.
    """
    text = decode_words(value)
    if not text or not isinstance(text, str):
        return text or ""
    if _looks_quoted_printable(text):
        try:
            decoded = quopri.decodestring(
                text.encode("utf-8", "replace")).decode("utf-8", "replace")
        except Exception:
            return text
        if decoded and decoded != text:
            return decoded
    return text


def sanitize_cell(value, limit=True):
    """Clean a value for safe Excel writing without altering source data."""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return value
    text = str(value)
    text = _ILLEGAL_RE.sub("", text)
    text = text.replace("\r", "")
    if limit and len(text) > EXCEL_CELL_LIMIT:
        text = text[:EXCEL_CELL_LIMIT - 12] + "\n[…]"
    # never let a value be interpreted as a formula
    if text[:1] in ("=", "+", "-", "@"):
        text = "​" + text
    return text


# ------------------------------------------------------------------- calendars

def gregorian_to_jalali(gy: int, gm: int, gd: int):
    """Gregorian date -> Solar Hijri (Jalali) date as (year, month, day).

    Classic 979/12053 algorithm (Pournader/Toossi): days are counted from
    1600-03-01 (Gregorian) == 979-01-01 (Jalali).
    """
    g_days_in_month = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
    j_days_in_month = (31, 31, 31, 31, 31, 31, 30, 30, 30, 30, 30, 29)

    gy2 = gy - 1600
    g_day_no = 365 * gy2 + (gy2 + 3) // 4 - (gy2 + 99) // 100 + (gy2 + 399) // 400
    for i in range(gm - 1):
        g_day_no += g_days_in_month[i]
    if gm > 2 and ((gy % 4 == 0 and gy % 100 != 0) or gy % 400 == 0):
        g_day_no += 1
    g_day_no += gd - 1

    j_day_no = g_day_no - 79
    j_np = j_day_no // 12053
    j_day_no %= 12053
    jy = 979 + 33 * j_np + 4 * (j_day_no // 1461)
    j_day_no %= 1461

    if j_day_no >= 366:
        jy += (j_day_no - 1) // 365
        j_day_no = (j_day_no - 1) % 365

    jm, jd = 1, j_day_no + 1
    for i in range(12):
        if j_day_no < j_days_in_month[i]:
            jm, jd = i + 1, j_day_no + 1
            break
        j_day_no -= j_days_in_month[i]
    return jy, jm, jd


def fa_digits(text) -> str:
    return str(text).translate(_FA_DIGITS)


def jalali_text(value, with_time=True) -> str:
    """Zero-padded Jalali text for a stored 'YYYY-MM-DD HH:MM:SS' value.

    The fixed width keeps the column lexicographically sortable in Excel.
    """
    parsed = parse_date(value)
    if parsed is None:
        return ""
    jy, jm, jd = gregorian_to_jalali(parsed.year, parsed.month, parsed.day)
    text = f"{jy:04d}/{jm:02d}/{jd:02d}"
    if with_time:
        text += f" {parsed.hour:02d}:{parsed.minute:02d}"
    return fa_digits(text)


def parse_date(value):
    if not value or not isinstance(value, str):
        return None
    try:
        return dt.datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


# ---------------------------------------------------------------------- locale

def load_locale(lang: str) -> dict:
    path = os.path.join(config.get_ui_dir(), "locales", f"{lang or 'en'}.json")
    fallback = os.path.join(config.get_ui_dir(), "locales", "en.json")
    for candidate in (path, fallback):
        if os.path.exists(candidate):
            try:
                with open(candidate, "r", encoding="utf-8") as fh:
                    return json.load(fh)
            except (OSError, ValueError):
                pass
    return {}


# ---------------------------------------------------------------------- styling

_TITLE_COLOR = "FF1F4E79"
_HEADER_COLOR = "FF1F4E79"
_SECTION_COLOR = "FF2E5A88"
_BAND_COLOR = "FFDCE6F1"


class Style:
    """Language-dependent workbook typography and direction."""

    def __init__(self, lang: str):
        self.fa = (lang == "fa")
        self.font_name = "Tahoma" if self.fa else "Calibri"
        self.t = load_locale(lang).get("excel", {})
        self.rtl = self.fa
        self.text_align = "right" if self.fa else "left"
        self.base = Font(name=self.font_name, size=10)
        self.base_bold = Font(name=self.font_name, size=10, bold=True)
        self.title = Font(name=self.font_name, size=16, bold=True,
                          color=_TITLE_COLOR)
        self.subtitle = Font(name=self.font_name, size=10,
                             color="FF5A6B7E")
        self.section = Font(name=self.font_name, size=12, bold=True,
                            color=_SECTION_COLOR)
        self.header_font = Font(name=self.font_name, size=10, bold=True,
                                color="FFFFFFFF")
        self.header_fill = PatternFill("solid", start_color=_HEADER_COLOR)
        self.title_fill = PatternFill("solid", start_color=_BAND_COLOR)
        self.value_font = Font(name=self.font_name, size=10, bold=True,
                               color=_TITLE_COLOR)

    def tr(self, key, fallback=""):
        value = self.t.get(key, fallback)
        return value if value else fallback


def _set_widths(ws, widths):
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width


def _write_header(ws, row, headers, style, height=24):
    for col_idx, header in enumerate(headers, start=1):
        cell = ws.cell(row=row, column=col_idx, value=header)
        cell.font = style.header_font
        cell.fill = style.header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center",
                                   wrap_text=True)
    ws.row_dimensions[row].height = height


def _value_cell(ws, row, col, value, style, *, num=False, date=False,
                wrap=False, ltr=False, center=False, bold=False):
    """Write one styled data cell (numbers stay numeric, dates stay dates)."""
    cell = ws.cell(row=row, column=col)
    if date and value:
        parsed = parse_date(value)
        if parsed is not None:
            cell.value = parsed
            cell.number_format = "yyyy-mm-dd hh:mm"
            cell.alignment = Alignment(horizontal=style.text_align)
            cell.font = style.base
            return cell
    if num and isinstance(value, (int, float)):
        cell.value = value
        cell.number_format = "#,##0"
    else:
        cell.value = sanitize_cell(readable_text(value))
    horizontal = "center" if center else ("left" if ltr else style.text_align)
    cell.alignment = Alignment(horizontal=horizontal, vertical="top",
                               wrap_text=bool(wrap))
    cell.font = style.base_bold if bold else style.base
    return cell


def _finish_table(ws, row, ncols, style, widths, first_row=1):
    """Freeze the header, enable autofilter and set print layout."""
    _set_widths(ws, widths)
    # Only the header row stays frozen; freezing the data rows would lock
    # the whole table in place (e.g. hundreds of rows) and break scrolling.
    ws.freeze_panes = f"A{first_row + 1}"
    if row >= first_row:
        ws.auto_filter.ref = (f"{get_column_letter(1)}{first_row}:"
                              f"{get_column_letter(ncols)}{max(row, first_row)}")
    ws.sheet_view.rightToLeft = style.rtl
    ws.page_setup.orientation = "landscape"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_title_rows = f"{first_row}:{first_row}"


def _value_cell(ws, row, col, value, style, *, num=False, date=False,
                wrap=False, ltr=False, center=False, bold=False):
    """Write one styled data cell (numbers stay numeric, dates stay dates)."""
    cell = ws.cell(row=row, column=col)
    if date and value:
        parsed = parse_date(value)
        if parsed is not None:
            cell.value = parsed
            cell.number_format = "yyyy-mm-dd hh:mm"
            cell.alignment = Alignment(horizontal=style.text_align)
            cell.font = style.base
            return cell
    if num and isinstance(value, (int, float)):
        cell.value = value
        cell.number_format = "#,##0"
    else:
        cell.value = sanitize_cell(readable_text(value))
    horizontal = "center" if center else ("left" if ltr else style.text_align)
    cell.alignment = Alignment(horizontal=horizontal, vertical="top",
                               wrap_text=bool(wrap))
    cell.font = style.base_bold if bold else style.base
    return cell


# --------------------------------------------------------------------- scoping

def own_addresses(account) -> set:
    """Addresses of the selected account (email plus any registered alias).

    Incoming/outgoing direction is derived from the account's own addresses;
    a message the account did not send is incoming.
    """
    addresses = set()
    email = (account or {}).get("email") or ""
    if email:
        addresses.add(email.strip().lower())
    for alias in (account or {}).get("aliases") or []:
        if alias:
            addresses.add(str(alias).strip().lower())
    return {a for a in addresses if a}


def message_direction(row, addresses) -> str:
    """'incoming' | 'outgoing' | 'draft' for one archive message row.

    Drafts are detected from folder membership and always reported as their
    own category, never as sent messages.
    """
    names = []
    for key in ("folder_imap", "folder_display"):
        value = row.get(key)
        if value:
            names.extend(str(value).split(","))
    if any(_DRAFT_RE.search(str(n).strip()) for n in names if n):
        return "draft"
    sender = (row.get("sender_email") or "").strip().lower()
    if sender and sender in addresses:
        return "outgoing"
    return "incoming"


def resolve_scope(scope_cfg: dict) -> dict:
    """Normalize the dialog scope into the storage query scope.

    Date ranges are computed in UTC so the report matches the stored
    `date_ts` (epoch seconds) exactly.
    """
    scope_cfg = scope_cfg or {}
    scope = {
        "folder_ids": scope_cfg.get("folder_ids") or [],
        "party": (str(scope_cfg.get("party") or "").strip() or None),
        "search": (scope_cfg.get("keyword") or "").strip() or None,
    }
    now = dt.datetime.now(dt.timezone.utc)
    rng = scope_cfg.get("range") or "all"
    if rng == "30d":
        scope["date_from"] = int((now - dt.timedelta(days=30)).timestamp())
        scope["date_to"] = None
    elif rng == "year":
        scope["date_from"] = int((now - dt.timedelta(days=365)).timestamp())
        scope["date_to"] = None
    elif rng == "custom":
        for key, sign in (("date_from", 1), ("date_to", -1)):
            value = scope_cfg.get(key)
            parsed = None
            if value:
                try:
                    parsed = dt.datetime.strptime(
                        str(value)[:10], "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
                except ValueError:
                    parsed = None
            if parsed is None:
                # An incomplete custom range deliberately matches everything
                # on that side instead of silently dropping all messages.
                scope["date_from" if sign > 0 else "date_to"] = None
            elif sign > 0:
                scope["date_from"] = int(parsed.timestamp())
            else:
                scope["date_to"] = int((parsed + dt.timedelta(days=1)
                                        - dt.timedelta(seconds=1)).timestamp())
    else:
        scope["date_from"] = None
        scope["date_to"] = None
    return scope


def filter_messages(rows, direction, include_drafts, addresses):
    """Apply direction/drafts handling to the already scoped messages."""
    kept = []
    for row in rows:
        way = message_direction(row, addresses)
        if way == "draft":
            if not include_drafts:
                continue
        elif direction == "incoming" and way != "incoming":
            continue
        elif direction == "outgoing" and way != "outgoing":
            continue
        row["direction"] = way
        kept.append(row)
    return kept


# The dialog sends mixed camelCase/snake_case keys (emlPath, allContacts,
# senderName …). Normalize once so every lookup below uses snake_case.
_CAMEL_TO_SNAKE = {
    "emlPath": "eml_path", "allContacts": "all_contacts",
    "senderName": "sender_name", "senderEmail": "sender_email",
}


def _norm_keys(mapping):
    return {_CAMEL_TO_SNAKE.get(key, key): value
            for key, value in (mapping or {}).items()}


def scope_description(scope_cfg, locale, account) -> str:
    """One localized sentence describing the applied reporting scope."""
    d = locale.get("reportDialog", {})
    parts = []
    email = (account or {}).get("email") or ""
    if email:
        parts.append(f"{d.get('account', 'Account')}: {email}")
    ranges = {"all": "rangeAll", "30d": "range30", "year": "rangeYear",
              "custom": "rangeCustom"}
    rng = scope_cfg.get("range") or "all"
    parts.append(d.get(ranges.get(rng, "rangeAll"), "All time"))
    if rng == "custom":
        parts.append(f"{scope_cfg.get('date_from', '')} – {scope_cfg.get('date_to', '')}")
    folder_ids = scope_cfg.get("folder_ids") or []
    parts.append(f"{len(folder_ids)} {d.get('folders', 'Mail folders')}"
                 if folder_ids else d.get("appliedFolders", "All folders"))
    dirs = {"both": "dirBoth", "incoming": "dirIncoming",
            "outgoing": "dirOutgoing"}
    parts.append(d.get(dirs.get(scope_cfg.get("direction") or "both", "dirBoth"),
                       "Incoming and outgoing"))
    parts.append(d.get("draftsIncluded" if scope_cfg.get("include_drafts")
                       else "draftsExcluded", "Drafts"))
    keyword = (scope_cfg.get("keyword") or "").strip()
    if keyword:
        parts.append(f"{d.get('keyword', 'Keyword')}: “{keyword}”")
    return " • ".join(str(p) for p in parts)


# ------------------------------------------------------------------- analytics

def monthly_activity(messages) -> list:
    """(month key, total, incoming, outgoing) rows in chronological order.

    The incoming/outgoing buckets use the same definitions as the summary
    (drafts belong to neither). Messages without a stored date are not
    dropped: they form their own final row with key None so the monthly
    totals always reconcile with the overall report total.
    """
    counts, undated = {}, None

    def bump(entry):
        total, inc, out = entry
        total += 1
        if way == "incoming":
            inc += 1
        elif way == "outgoing":
            out += 1
        return (total, inc, out)

    for m in messages:
        way = m.get("direction")
        parsed = parse_date(m.get("date_utc"))
        if parsed is None:
            undated = bump(undated or (0, 0, 0))
            continue
        key = parsed.strftime("%Y-%m")
        counts[key] = bump(counts.get(key, (0, 0, 0)))
    rows = [(key, *counts[key]) for key in sorted(counts)]
    if undated:
        rows.append((None, *undated))
    return rows


# Persian (Jalali) month names, in calendar order.
_JALALI_MONTHS = ("فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
                  "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند")


def month_label(key, style) -> str:
    """Display label for one monthly_activity key.

    Persian reports use Jalali year/month labels; the underlying rows stay
    sorted by the Gregorian key, so chronological order is preserved.
    """
    if key is None:
        return style.tr("undated", "Undated")
    if not style.fa:
        return key
    jy, jm, _ = gregorian_to_jalali(int(key[:4]), int(key[5:7]), 1)
    if 1 <= jm <= len(_JALALI_MONTHS):
        return f"{_JALALI_MONTHS[jm - 1]} {fa_digits(f'{jy:04d}')}"
    return fa_digits(f"{jy:04d}/{jm:02d}")


def human_size(total_bytes):
    """(value, unit, number_format) for a byte count, scaled to KB/MB/GB.

    The cell stays a real Excel number; the unit travels in the number
    format, so the size column remains sortable and summable.
    """
    size = float(total_bytes or 0) / 1024
    for unit in ("KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return round(size, 1), unit, f'#,##0.0" {unit}"'
        size /= 1024
    return 0.0, "KB", '#,##0.0" KB"'


def choose_display_name(names, email) -> str:
    """Best display name for a contact: the longest non-empty one seen."""
    candidates = [str(n).strip() for n in str(names or "").split(",")
                  if n and str(n).strip()]
    candidates = [c for c in candidates if c.lower() != email]
    if not candidates:
        return ""
    return sorted(candidates, key=lambda c: (-len(c), c))[0]


def contact_rows(db, message_ids, own, sent_ids, include_directory):
    """External correspondents of the selected messages.

    The account's own address and registered aliases are excluded from the
    rankings and from the unique-correspondent metric; other people on the
    same domain stay included. `sent_ids` are the messages actually sent by
    the account, so per-contact incoming/outgoing uses the same definitions
    as the summary. Optionally merged with the full account directory (rows
    without activity are clearly marked).
    """
    own = own or set()
    rows = []
    active = {c["email"]: c for c in
              db.report_contacts(message_ids, own, sent_ids)}
    for contact in active.values():
        contact["display_name"] = choose_display_name(
            contact.get("names"), contact.get("email"))
        contact["in_scope"] = True
        rows.append(contact)
    if include_directory:
        for contact in db.report_contact_directory():
            email = (contact.get("email_norm") or "").strip().lower()
            if email in active or email in own:
                continue
            rows.append({
                "email": email, "display_name": contact.get("display_name") or "",
                "domain": contact.get("domain") or "",
                "messages": 0, "outgoing": 0, "incoming": 0,
                "first_seen": contact.get("first_seen") or "",
                "last_seen": contact.get("last_seen") or "",
                "in_scope": False,
            })
    return rows


# ------------------------------------------------------------------- worksheets

def _title_block(ws, style, lines, ncols):
    """Report title area: colored band, title, subtitle and scope line."""
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)
    cell = ws.cell(row=1, column=1, value=lines[0])
    cell.font = style.title
    cell.fill = style.title_fill
    cell.alignment = Alignment(horizontal=style.text_align, vertical="center",
                               indent=1)
    ws.row_dimensions[1].height = 30
    row = 2
    for line in lines[1:]:
        ws.merge_cells(start_row=row, start_column=1, end_row=row,
                       end_column=ncols)
        cell = ws.cell(row=row, column=1, value=line)
        cell.font = style.subtitle
        cell.alignment = Alignment(horizontal=style.text_align, vertical="center",
                                   indent=1, wrap_text=False)
        ws.row_dimensions[row].height = 16
        row += 1
    return row + 1


def _section(ws, row, text, style, ncols):
    cell = ws.cell(row=row, column=1, value=text)
    cell.font = style.section
    cell.alignment = Alignment(horizontal=style.text_align)
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=ncols)
    return row + 1


def _kv_row(ws, row, label, value, style, value_is_number=False,
            num_fmt="#,##0"):
    _value_cell(ws, row, 1, label, style, bold=True)
    cell = _value_cell(ws, row, 2, value, style)
    if value_is_number and isinstance(value, (int, float)):
        cell.number_format = num_fmt
        cell.alignment = Alignment(horizontal=style.text_align)
        cell.font = style.value_font
    else:
        cell.font = style.value_font
    return row + 1


def _write_summary(wb, style, ctx, with_charts):
    t = style.t
    stats = ctx["stats"]
    ws = wb.create_sheet(t.get("sheetSummary", "Executive Summary"))
    ws.sheet_view.showGridLines = False
    ws.sheet_view.rightToLeft = style.rtl
    ncols = 6
    row = _title_block(ws, style, [
        t.get("reportTitle", "MailDaan Correspondence Report"),
        t.get("subtitle", "Offline email archive analysis"),
        f"{t.get('account', 'Account')}: {ctx['account_label']}",
        f"{t.get('generatedAt', 'Generated')}: {ctx['generated']}",
        f"{t.get('scope', 'Scope')}: {ctx['scope_label']}",
    ], ncols)

    # ------------------------------------------------------- key metrics
    row = _section(ws, row, t.get("metricsTitle", "Key metrics"), style, ncols)
    att_size, _att_unit, att_fmt = human_size(stats["attachment_bytes"])
    metrics = [
        (t.get("totalMessages", "Total matching messages"), stats["total"], True),
        (t.get("incoming", "Incoming"), stats["incoming"], True),
        (t.get("outgoing", "Outgoing"), stats["outgoing"], True),
        (t.get("drafts", "Drafts"), stats["drafts"], True),
        (t.get("uniqueCorrespondents", "Unique correspondents"), stats["contacts"], True),
        (t.get("uniqueDomains", "Relevant email domains"), stats["domains"], True),
        (t.get("customDomains", "Custom domains"), stats["custom_domains"], True),
        (t.get("publicProviders", "Public email providers"), stats["public_providers"], True),
        (t.get("attachments", "Attachments"), stats["attachments"], True),
        (t.get("attachmentVolume", "Attachment volume"),
         att_size, True, att_fmt),
        (t.get("firstMessage", "First message"), stats["first"], False),
        (t.get("latestMessage", "Latest message"), stats["latest"], False),
    ]
    for label, value, is_number, *fmt in metrics:
        row = _kv_row(ws, row, label, value, style, value_is_number=is_number,
                      num_fmt=(fmt[0] if fmt else "#,##0"))

    # -------------------------------------------------- activity by month
    row += 1
    row = _section(ws, row, t.get("monthlyTitle", "Activity by month"),
                   style, ncols)
    header_row = row
    _write_header(ws, row, [
        t.get("month", "Month"), t.get("messagesCol", "Messages"),
        t.get("monthIncoming", "Incoming"), t.get("monthOutgoing", "Outgoing"),
    ], style)
    row += 1
    months = ctx["months"]
    first_data_row = row
    for month, total, incoming, outgoing in months:
        _value_cell(ws, row, 1, month, style, ltr=not style.fa)
        _value_cell(ws, row, 2, total, style, num=True, center=True)
        _value_cell(ws, row, 3, incoming, style, num=True, center=True)
        _value_cell(ws, row, 4, outgoing, style, num=True, center=True)
        row += 1
    _set_widths(ws, [36, 22, 15, 15, 14, 14])
    if with_charts and len(months) >= 2:
        chart = BarChart()
        chart.type = "col"
        chart.style = 10
        chart.title = t.get("monthlyTitle", "Activity by month")
        chart.y_axis.title = t.get("messagesCol", "Messages")
        data = Reference(ws, min_col=2, max_col=4,
                         min_row=header_row, max_row=max(row - 1, header_row))
        cats = Reference(ws, min_col=1, min_row=first_data_row,
                         max_row=max(row - 1, first_data_row))
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        chart.width = 16
        chart.height = 8
        chart.legend.position = "b"
        ws.add_chart(chart, f"{get_column_letter(ncols + 1)}2")
    row += 1

    # --------------------------------------------- most frequent contacts
    row = _section(ws, row, t.get("topCorrespondents", "Most frequent correspondents"),
                   style, ncols)
    _write_header(ws, row, [
        t.get("correspondent", "Correspondent"), t.get("email", "Email address"),
        t.get("messagesCount", "Messages"),
    ], style)
    row += 1
    for contact in ctx["top_contacts"]:
        _value_cell(ws, row, 1, contact["display"] or contact["email"], style)
        _value_cell(ws, row, 2, contact["email"], style, ltr=True)
        _value_cell(ws, row, 3, contact["messages"], style, num=True, center=True)
        row += 1

    # -------------------------------------------------- most active domains
    row += 1
    row = _section(ws, row, t.get("topDomains", "Most active email domains"),
                   style, ncols)
    _write_header(ws, row, [
        t.get("domain", "Domain"), t.get("domainType", "Domain type"),
        t.get("messagesCount", "Messages"),
    ], style)
    row += 1
    for domain in ctx["top_domains"]:
        _value_cell(ws, row, 1, domain["domain"], style, ltr=True)
        _value_cell(ws, row, 2, domain["type"], style)
        _value_cell(ws, row, 3, domain["messages"], style, num=True, center=True)
        row += 1
    ws.page_setup.orientation = "landscape"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    return ws


def _write_messages(wb, style, ctx):
    t = style.t
    columns = ctx["columns"]
    content = ctx["content"]
    ws = wb.create_sheet(t.get("sheetMessages", "Messages"))

    # (key, header, width, flags) of the selected message columns.
    cols = []

    def add(key, header, width, **flags):
        cols.append((key, header, width, flags))

    if columns.get("date", True):
        if style.fa:
            add("jalali", t.get("dateJalali", "Persian date"), 19, ltr=True)
            add("date_utc", t.get("dateGreg", "Gregorian date"), 18, date=True)
        else:
            add("date_utc", t.get("dateGreg", "Date"), 18, date=True)
    if columns.get("direction", True):
        add("direction", t.get("direction", "Direction"), 12, center=True)
    if columns.get("sender_name", True):
        add("sender_name", t.get("senderName", "Sender"), 26)
    if columns.get("sender_email", True):
        add("sender_email", t.get("senderEmail", "Sender email"), 30, ltr=True)
    if columns.get("recipients", True):
        add("recipients", t.get("recipients", "Recipients"), 36)
    if columns.get("cc", False):
        add("cc", t.get("cc", "CC"), 26)
    if columns.get("bcc", False):
        add("bcc", t.get("bcc", "BCC"), 26)
    if columns.get("subject", True):
        add("subject", t.get("subject", "Subject"), 48, wrap=True)
    if columns.get("folders", True):
        add("folders", t.get("folders", "Folders"), 24)
    if columns.get("size", True):
        add("size", t.get("sizeCol", "Size"), 12, kb=True)
    if columns.get("attachments", True):
        add("attachment_count", t.get("attachmentCount", "Attachments"), 12,
            num=True, center=True)
        if content.get("attachments"):
            add("attachment_names", t.get("attachmentNames", "Attachment names"),
                36)
    if content.get("body"):
        add("body", t.get("body", "Body"), 70, body=True)
    if content.get("eml_path"):
        add("eml_relpath", t.get("emlPath", "Original EML file"), 44, ltr=True)

    row = 1
    _write_header(ws, row, [header for _, header, _, _ in cols], style)
    row += 1
    direction_labels = {
        "incoming": t.get("dirIncoming", "Incoming"),
        "outgoing": t.get("dirOutgoing", "Outgoing"),
        "draft": t.get("dirDraft", "Draft"),
    }
    groups = ctx["recipient_lists"]
    for message in ctx["messages"]:
        enriched = dict(message)
        group = groups.get(message["id"], {})
        # The stored column is `plain_body`; the selected report column
        # presents it as the human-readable body.
        enriched["body"] = message.get("plain_body") or ""
        enriched["jalali"] = jalali_text(message.get("date_utc"))
        enriched["recipients"] = group.get("to", "")
        enriched["cc"] = group.get("cc", "")
        enriched["bcc"] = group.get("bcc", "")
        enriched["folders"] = ctx["folder_names"](message)
        enriched["attachment_count"] = ctx["attachment_counts"].get(message["id"], 0)
        enriched["attachment_names"] = ctx["attachment_names"].get(message["id"], "")
        enriched["size"] = message.get("size") or 0
        enriched["direction"] = direction_labels.get(message.get("direction"), "")
        for col_idx, (key, _, _, flags) in enumerate(cols, start=1):
            value = enriched.get(key, "")
            if flags.get("body"):
                text = sanitize_cell(readable_text(value), limit=False)
                if len(text) > BODY_LIMIT:
                    marker = t.get("bodyTruncated", "(truncated)")
                    text = text[:BODY_LIMIT] + "\n" + marker
                cell = ws.cell(row=row, column=col_idx, value=sanitize_cell(text))
                cell.alignment = Alignment(horizontal=style.text_align,
                                           vertical="top", wrap_text=True)
                cell.font = style.base
            elif flags.get("kb"):
                size, _unit, size_fmt = human_size(value or 0)
                cell = _value_cell(ws, row, col_idx, size, style,
                                   num=True, center=True)
                cell.number_format = size_fmt
            else:
                _value_cell(ws, row, col_idx, value, style,
                            ltr=flags.get("ltr"), wrap=flags.get("wrap"),
                            date=flags.get("date"), num=flags.get("num"),
                            center=flags.get("center"))
        row += 1
    _finish_table(ws, row - 1, len(cols), style,
                  [width for _, _, width, _ in cols])
    if style.fa:
        # The Gregorian column is only a sorting/filtering companion to the
        # Persian date; hide it instead of presenting two date columns.
        for idx, (key, _, _, _) in enumerate(cols, start=1):
            if key == "date_utc":
                ws.column_dimensions[get_column_letter(idx)].hidden = True
    return ws


def _write_contacts(wb, style, ctx):
    t = style.t
    ws = wb.create_sheet(t.get("sheetContacts", "Contacts"))
    headers = [t.get("name", "Name"), t.get("email", "Email address"),
               t.get("domain", "Domain"), t.get("messagesCount", "Messages"),
               t.get("incomingCount", "Incoming"),
               t.get("outgoingCount", "Outgoing"),
               t.get("firstSeen", "First message"),
               t.get("lastSeen", "Last message")]
    widths = [28, 34, 24, 12, 12, 12, 20, 20]
    if style.fa:
        # Jalali text (sortable by construction) next to the sortable
        # Gregorian value keeps Persian dates readable without breaking
        # filtering and sorting.
        headers = [t.get("name", "Name"), t.get("email", "Email address"),
                   t.get("domain", "Domain"), t.get("messagesCount", "Messages"),
                   t.get("incomingCount", "Incoming"),
                   t.get("outgoingCount", "Outgoing"),
                   t.get("firstSeen", "First message"), t.get("dateGreg", "Gregorian date"),
                   t.get("lastSeen", "Last message"), t.get("dateGreg", "Gregorian date")]
        widths = [28, 34, 24, 12, 12, 12, 19, 18, 19, 18]
    row = 1
    _write_header(ws, row, headers, style)
    row += 1
    for contact in ctx["contacts"]:
        _value_cell(ws, row, 1, contact.get("display_name")
                    or t.get("noName", "(no display name)"), style)
        _value_cell(ws, row, 2, contact.get("email") or "", style, ltr=True)
        _value_cell(ws, row, 3, contact.get("domain") or "", style, ltr=True)
        _value_cell(ws, row, 4, contact.get("messages") or 0, style,
                    num=True, center=True)
        _value_cell(ws, row, 5, contact.get("incoming") or 0, style,
                    num=True, center=True)
        _value_cell(ws, row, 6, contact.get("outgoing") or 0, style,
                    num=True, center=True)
        if style.fa:
            _value_cell(ws, row, 7, jalali_text(contact.get("first_seen")),
                        style, ltr=True)
            _value_cell(ws, row, 8, contact.get("first_seen") or "", style,
                        date=True)
            _value_cell(ws, row, 9, jalali_text(contact.get("last_seen")),
                        style, ltr=True)
            _value_cell(ws, row, 10, contact.get("last_seen") or "", style,
                        date=True)
        else:
            _value_cell(ws, row, 7, contact.get("first_seen") or "", style,
                        date=True)
            _value_cell(ws, row, 8, contact.get("last_seen") or "", style,
                        date=True)
        if contact.get("in_scope") is False:
            for col_idx in range(1, len(headers) + 1):
                ws.cell(row=row, column=col_idx).font = style.subtitle
        row += 1
    _finish_table(ws, row - 1, len(headers), style, widths)
    if style.fa:
        # The Gregorian first/last-seen columns only back the Jalali text
        # for sorting and filtering; hide them from the printed view.
        for col_idx in (8, 10):
            ws.column_dimensions[get_column_letter(col_idx)].hidden = True
    return ws


def _write_domains(wb, style, ctx):
    t = style.t
    ws = wb.create_sheet(t.get("sheetDomains", "Email Domains"))
    headers = [t.get("domain", "Domain"), t.get("domainType", "Domain type"),
               t.get("uniqueCorrespondents", "Contacts"),
               t.get("messagesCount", "Messages"),
               t.get("firstSeen", "First message"),
               t.get("lastSeen", "Last message")]
    widths = [30, 24, 14, 14, 20, 20]
    row = 1
    _write_header(ws, row, headers, style)
    row += 1
    for domain in ctx["domains"]:
        _value_cell(ws, row, 1, domain.get("domain") or "", style, ltr=True)
        _value_cell(ws, row, 2, domain.get("type") or "", style)
        _value_cell(ws, row, 3, domain.get("contacts") or 0, style,
                    num=True, center=True)
        _value_cell(ws, row, 4, domain.get("messages") or 0, style,
                    num=True, center=True)
        if style.fa:
            _value_cell(ws, row, 5, jalali_text(domain.get("first_seen")),
                        style, ltr=True)
            _value_cell(ws, row, 6, jalali_text(domain.get("last_seen")),
                        style, ltr=True)
        else:
            _value_cell(ws, row, 5, domain.get("first_seen") or "", style,
                        date=True)
            _value_cell(ws, row, 6, domain.get("last_seen") or "", style,
                        date=True)
        row += 1
    _finish_table(ws, row - 1, len(headers), style, widths)
    return ws


def _write_attachments(wb, style, ctx):
    t = style.t
    ws = wb.create_sheet(t.get("sheetAttachments", "Attachments"))
    if style.fa:
        headers = [t.get("dateJalali", "Persian date"),
                   t.get("dateGreg", "Gregorian date"),
                   t.get("subject", "Subject"), t.get("senderName", "Sender"),
                   t.get("fileName", "File name"), t.get("fileType", "Type"),
                   t.get("sizeCol", "Size")]
        widths = [19, 18, 44, 24, 34, 18, 12]
    else:
        headers = [t.get("dateGreg", "Date"), t.get("subject", "Subject"),
                   t.get("senderName", "Sender"),
                   t.get("fileName", "File name"), t.get("fileType", "Type"),
                   t.get("sizeCol", "Size")]
        widths = [18, 44, 24, 34, 18, 12]
    row = 1
    _write_header(ws, row, headers, style)
    row += 1
    for attachment in ctx["attachments"]:
        col = 1
        if style.fa:
            _value_cell(ws, row, col, jalali_text(attachment.get("date_utc")),
                        style, ltr=True)
            col += 1
        _value_cell(ws, row, col, attachment.get("date_utc") or "", style,
                    date=True)
        col += 1
        _value_cell(ws, row, col, attachment.get("subject") or "", style,
                    wrap=True)
        col += 1
        _value_cell(ws, row, col, attachment.get("sender_name")
                    or attachment.get("sender_email") or "", style)
        col += 1
        _value_cell(ws, row, col, attachment.get("filename") or "", style)
        col += 1
        _value_cell(ws, row, col, attachment.get("mime_type") or "", style,
                    ltr=True)
        col += 1
        att_size, _att_unit, att_fmt = human_size(attachment.get("bytes") or 0)
        cell = _value_cell(ws, row, col, att_size, style, num=True,
                           center=True)
        cell.number_format = att_fmt
        row += 1
    _finish_table(ws, row - 1, len(headers), style, widths)
    if style.fa:
        # The Gregorian date only backs the Persian date for sorting; hide
        # it instead of presenting two date columns.
        ws.column_dimensions[get_column_letter(2)].hidden = True
    return ws


def _write_info(wb, style, ctx):
    t = style.t
    ws = wb.create_sheet(t.get("sheetInfo", "Report Information"))
    ws.sheet_view.showGridLines = False
    ws.sheet_view.rightToLeft = style.rtl
    row = _title_block(ws, style, [
        t.get("sheetInfo", "Report Information"),
        f"{t.get('generatedAt', 'Generated')}: {ctx['generated']}",
    ], 2)
    purpose_keys = {
        "comprehensive": "purposeComprehensive", "activity": "purposeActivity",
        "contacts": "purposeContacts", "domains": "purposeDomains",
        "messages": "purposeMessages",
    }
    d = load_locale("fa" if style.fa else "en").get("reportDialog", {})
    scope_cfg = ctx["scope_cfg"]
    dirs = {"both": "dirBoth", "incoming": "dirIncoming",
            "outgoing": "dirOutgoing"}
    folder_ids = scope_cfg.get("folder_ids") or []
    folder_counts = (d.get("appliedFolders", "All folders")
                     if not folder_ids else
                     "{}: {}".format(d.get("folders", "Mail folders"),
                                     len(folder_ids)))
    keyword = (scope_cfg.get("keyword") or "").strip()
    rows = [
        (t.get("infoLanguage", "Report language"),
         "فارسی" if style.fa else "English"),
        (t.get("infoPurpose", "Report purpose"),
         d.get(purpose_keys.get(ctx["purpose"], "purposeComprehensive"),
               "Comprehensive Report")),
        (t.get("account", "Account"), ctx["account_label"]),
        (t.get("infoFolders", "Folders"), folder_counts),
        (t.get("infoDirection", "Direction"),
         d.get(dirs.get(scope_cfg.get("direction") or "both", "dirBoth"),
               "Incoming and outgoing")),
        (t.get("infoDrafts", "Drafts"),
         d.get("draftsIncluded" if scope_cfg.get("include_drafts")
               else "draftsExcluded", "Drafts")),
        (t.get("infoKeyword", "Keyword filter"),
         keyword if keyword else "—"),
        (t.get("scope", "Scope"), ctx["scope_label"]),
        (t.get("infoRows", "Rows per worksheet"), ctx["row_counts"]),
        (t.get("infoVersion", "Application version"),
         getattr(config, "APP_VERSION", "")),
    ]
    for label, value in rows:
        _value_cell(ws, row, 1, label, style, bold=True)
        cell = _value_cell(ws, row, 2, value, style)
        cell.alignment = Alignment(horizontal=style.text_align,
                                   vertical="top", wrap_text=True)
        row += 1
    row += 1
    notes = list(ctx["notes"])
    if not notes:
        notes = [t.get("noteProvider", "")]
    _value_cell(ws, row, 1, t.get("infoNotes", "Notes"), style, bold=True)
    row += 1
    for note in notes:
        if not note:
            continue
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=2)
        cell = ws.cell(row=row, column=1, value=note)
        cell.font = style.base
        cell.alignment = Alignment(horizontal=style.text_align, vertical="top",
                                   wrap_text=True)
        ws.row_dimensions[row].height = 30
        row += 1
    _set_widths(ws, [30, 90])
    return ws


# ---------------------------------------------------------------- main entry

def build_report(db, options: dict, lang: str, account, path: str) -> dict:
    """Create the configured Excel report at `path`. Returns a summary."""
    options = options or {}
    style = Style(lang)
    t = style.t
    scope_cfg = options.get("scope") or {}
    # Mixed-case keys from the dialog are normalized once, here.
    content = _norm_keys(options.get("content"))
    columns = _norm_keys(options.get("columns"))
    purpose = options.get("purpose") or "comprehensive"
    locale = load_locale(lang)

    addresses = own_addresses(account)
    scope = resolve_scope(scope_cfg)
    direction = scope_cfg.get("direction") or "both"
    include_drafts = bool(scope_cfg.get("include_drafts"))

    # ---- one filtered message set backs every worksheet of this report
    candidates = db.report_messages(scope, with_body=bool(content.get("body")))
    messages = filter_messages(candidates, direction, include_drafts,
                               addresses)
    ids = [m["id"] for m in messages]

    sent_ids = [m["id"] for m in messages
                if m.get("direction") == "outgoing"]
    contacts = contact_rows(db, ids, addresses, sent_ids,
                            bool(content.get("all_contacts"))) \
        if content.get("contacts") or content.get("summary") else []

    recipient_lists = {}
    for recipient in db.report_recipients_for(ids) if ids else []:
        group = recipient_lists.setdefault(recipient["message_id"],
                                           {"to": [], "cc": [], "bcc": []})
        kind = recipient["rtype"] if recipient["rtype"] in group else "to"
        text = readable_text(recipient.get("name") or "")
        address = readable_text(recipient.get("email") or "")
        if text and address:
            group[kind].append(f"{text} <{address}>")
        elif address:
            group[kind].append(address)
    for groups in recipient_lists.values():
        for key in groups:
            groups[key] = "; ".join(groups[key])

    attachments = db.report_attachments(ids) if ids else []
    attachment_counts, attachment_names, attachment_bytes = {}, {}, 0
    for att in attachments:
        mid = att["message_id"]
        attachment_counts[mid] = attachment_counts.get(mid, 0) + 1
        name = readable_text(att.get("filename") or att.get("filename_safe") or "")
        if name:
            names = attachment_names.setdefault(mid, [])
            names.append(name)
        attachment_bytes += att.get("bytes") or 0
    for mid, names in attachment_names.items():
        attachment_names[mid] = ", ".join(names)

    month_rows = monthly_activity(messages)
    months = [(month_label(key, style), total, inc, out)
              for key, total, inc, out in month_rows]
    dates = [parse_date(m.get("date_utc")) for m in messages]
    dates = [d for d in dates if d is not None]
    provider_label = t.get("providerPublic", "Public email provider")
    custom_label = t.get("providerCustom", "Custom domain")
    domains = db.report_domains(ids, addresses, sent_ids) if ids else []
    for domain in domains:
        domain["type"] = (provider_label
                          if domain.get("domain") in PUBLIC_PROVIDERS
                          else custom_label)
    top_domains = [
        {"domain": d.get("domain"), "messages": d.get("messages") or 0,
         "type": provider_label if d.get("domain") in PUBLIC_PROVIDERS
                 else custom_label}
        for d in sorted(domains, key=lambda x: x.get("messages") or 0,
                        reverse=True)[:10]
    ]
    top_contacts = [
        {"email": c.get("email"), "messages": c.get("messages") or 0,
         "display": c.get("display_name") or ""}
        for c in sorted(contacts, key=lambda x: x.get("messages") or 0,
                        reverse=True)[:10]
    ]

    folder_labels = locale.get("folders", {}).get("map", {})
    stats = {
        "total": len(messages),
        "incoming": sum(1 for m in messages if m.get("direction") == "incoming"),
        "outgoing": sum(1 for m in messages if m.get("direction") == "outgoing"),
        "drafts": sum(1 for m in messages if m.get("direction") == "draft"),
        "contacts": len(contacts),
        "domains": len(domains),
        "custom_domains": sum(1 for d in domains
                              if d.get("domain") not in PUBLIC_PROVIDERS),
        "public_providers": sum(1 for d in domains
                                if d.get("domain") in PUBLIC_PROVIDERS),
        "attachments": len(attachments),
        "attachment_bytes": attachment_bytes,
        "first": (min(dates) if dates else None),
        "latest": (max(dates) if dates else None),
    }
    # The first/last metrics are rendered as localized text. jalali_text
    # parses the full 'YYYY-MM-DD HH:MM:SS' form; minute precision would
    # fail to parse and leave the Persian metrics empty.
    date_fmt = "%Y-%m-%d %H:%M:%S" if style.fa else "%Y-%m-%d %H:%M"
    for key in ("first", "latest"):
        if stats[key] is None:
            stats[key] = "—"
        elif style.fa:
            stats[key] = jalali_text(stats[key].strftime(date_fmt))
        else:
            stats[key] = stats[key].strftime(date_fmt)

    def folder_names(message):
        names = []
        for key in ("folder_display", "folder_imap"):
            for name in str(message.get(key) or "").split(","):
                name = name.strip()
                if not name:
                    continue
                shown = folder_labels.get(name, name)
                if shown not in names:
                    names.append(shown)
        return ", ".join(names)

    ctx = {
        "purpose": purpose,
        "scope_cfg": scope_cfg,
        "stats": stats,
        "months": months,
        "top_contacts": top_contacts,
        "top_domains": top_domains,
        "account_label": (account or {}).get("display_name")
                         or (account or {}).get("email") or "",
        "scope_label": scope_description(scope_cfg, locale, account),
        "generated": (jalali_text(dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                      if style.fa else
                      dt.datetime.now().strftime("%Y-%m-%d %H:%M")),
        "messages": messages,
        "contacts": contacts,
        "domains": domains,
        "attachments": attachments,
        "content": content,
        "columns": columns,
        "recipient_lists": recipient_lists,
        "attachment_counts": attachment_counts,
        "attachment_names": attachment_names,
        "folder_names": folder_names,
        "notes": [],
        "row_counts": "",
    }

    notes = [t.get("noteProvider", ""),
             t.get("noteDraft", ""),
             t.get("duplicateNote", "")]
    if any(key is None for key, *_ in month_rows):
        notes.append(t.get("noteUndated", ""))
    if content.get("all_contacts"):
        notes.append(t.get("noteDirectory", ""))
    if content.get("body"):
        notes.append(t.get("noteBody", ""))
    ctx["notes"] = notes
    ctx["row_counts"] = (
        f"{t.get('sheetMessages', 'Messages')}: {stats['total']} • "
        f"{t.get('sheetContacts', 'Contacts')}: {stats['contacts']} • "
        f"{t.get('sheetDomains', 'Email Domains')}: {stats['domains']} • "
        f"{t.get('sheetAttachments', 'Attachments')}: {stats['attachments']}")

    wb = Workbook()
    wb.remove(wb.active)

    if content.get("summary"):
        _write_summary(wb, style, ctx, bool(content.get("charts", True)))
    if content.get("messages"):
        _write_messages(wb, style, ctx)
    if content.get("contacts"):
        _write_contacts(wb, style, ctx)
    if content.get("domains"):
        _write_domains(wb, style, ctx)
    if content.get("attachments"):
        _write_attachments(wb, style, ctx)
    _write_info(wb, style, ctx)

    if stats["total"] == 0:
        # Nothing matched: make the empty scope explicit instead of leaving
        # a set of blank worksheets.
        ws = wb.create_sheet(t.get("noData", "No data")[:31])
        ws.sheet_view.rightToLeft = style.rtl
        cell = ws.cell(row=1, column=1, value=t.get("noData", "No data"))
        cell.font = style.title
        cell.alignment = Alignment(horizontal=style.text_align)

    wb.save(path)
    return {
        "path": path,
        "messages": stats["total"],
        "contacts": stats["contacts"],
        "domains": stats["domains"],
        "attachments": stats["attachments"],
        "incoming": stats["incoming"],
        "outgoing": stats["outgoing"],
        "drafts": stats["drafts"],
        "sheets": [ws.title for ws in wb.worksheets],
    }


def _activity_label(key, granularity, style):
    """Localized label of one activity bucket key.

    Persian workbooks use Jalali labels while the rows stay sorted by the
    Gregorian key, exactly like the report's monthly activity table.
    """
    if key is None:
        return style.tr("undated", "Undated")
    if granularity == "year":
        if not style.fa:
            return key
        jy, _, _ = gregorian_to_jalali(int(key[:4]), 1, 1)
        return fa_digits(f"{jy:04d}")
    if granularity == "month":
        return month_label(key, style)
    if not style.fa:
        return key
    jy, jm, jd = gregorian_to_jalali(int(key[:4]), int(key[5:7]),
                                     int(key[8:10]))
    return fa_digits(f"{jy}/{jm:02d}/{jd:02d}")


def _write_analytics_summary(wb, style, payload, scope_label, account_label,
                             generated):
    """Summary sheet of the analytics workbook: key metrics, the period
    comparison and the notes the workspace shows."""
    t = style.t
    kpis = payload["kpis"]
    ws = wb.create_sheet(t.get("sheetSummary", "Executive Summary"))
    ws.sheet_view.showGridLines = False
    ws.sheet_view.rightToLeft = style.rtl
    ncols = 6
    row = _title_block(ws, style, [
        t.get("analyticsTitle", "MailDaan Correspondence Analytics"),
        t.get("subtitle", "Offline email archive analysis"),
        f"{t.get('account', 'Account')}: {account_label}",
        f"{t.get('generatedAt', 'Generated')}: {generated}",
        f"{t.get('scope', 'Scope')}: {scope_label}",
    ], ncols)

    attachments = payload["attachments"]
    meta_size, meta_unit, meta_fmt = human_size(
        attachments.get("metadata_bytes") or 0)
    stored_size, stored_unit, stored_fmt = human_size(
        attachments.get("stored_bytes") or 0)
    metrics = [
        (t.get("totalMessages", "Total matching messages"), kpis["total"], True),
        (t.get("incoming", "Incoming"), kpis["incoming"], True),
        (t.get("outgoing", "Outgoing"), kpis["outgoing"], True),
        (t.get("drafts", "Drafts"), kpis["drafts"], True),
        (t.get("undated", "Undated"), kpis["undated"], True),
        (t.get("uniqueCorrespondents", "Unique correspondents"),
         payload["unique_correspondents"], True),
        (t.get("uniqueDomains", "Relevant email domains"),
         payload["unique_domains"], True),
        (t.get("attachments", "Attachments"), attachments["attachments"], True),
        (t.get("attachmentMetadataVolume", "Known attachment metadata volume"),
         meta_size, True, meta_fmt),
        (t.get("attachmentDownloadedVolume",
               "Downloaded attachment payload volume"),
         stored_size, True, stored_fmt),
        (t.get("firstMessage", "First message"), kpis["first_date"] or "—",
         False),
        (t.get("latestMessage", "Latest message"), kpis["latest_date"] or "—",
         False),
    ]
    row = _section(ws, row, t.get("metricsTitle", "Key metrics"), style, ncols)
    for label, value, is_number, *fmt in metrics:
        row = _kv_row(ws, row, label, value, style, value_is_number=is_number,
                      num_fmt=(fmt[0] if fmt else "#,##0"))

    comparison = payload.get("comparison") or {}
    if comparison.get("enabled"):
        row += 1
        row = _section(ws, row,
                       t.get("comparisonTitle", "Period comparison"),
                       style, ncols)
        header_row = row
        _write_header(ws, row, [
            t.get("metric", "Metric"),
            t.get("periodCurrent", "Current period"),
            t.get("periodPrevious", "Previous period"),
            t.get("periodChange", "Change"),
            t.get("periodChangePct", "Change %"),
        ], style)
        row += 1
        labels = [
            ("total", t.get("totalMessages", "Messages")),
            ("incoming", t.get("incoming", "Incoming")),
            ("outgoing", t.get("outgoing", "Outgoing")),
            ("undated", t.get("undated", "Undated")),
            ("correspondents", t.get("uniqueCorrespondents",
                                     "Unique correspondents")),
            ("domains", t.get("uniqueDomains", "Relevant email domains")),
        ]
        current, previous = comparison["current"], comparison["previous"]
        changes = comparison["changes"]
        for key, label in labels:
            _value_cell(ws, row, 1, label, style, bold=True)
            _value_cell(ws, row, 2, current.get(key, 0), style,
                        num=True, center=True)
            _value_cell(ws, row, 3, previous.get(key, 0), style,
                        num=True, center=True)
            change = changes.get(key) or {}
            delta = change.get("delta", 0)
            _value_cell(ws, row, 4, f"{delta:+d}" if delta else "0",
                        style, center=True)
            percent = change.get("percent")
            _value_cell(ws, row, 5,
                        "—" if percent is None else f"{percent:+.1f}%",
                        style, center=True)
            row += 1
        _value_cell(ws, row, 1,
                    f"{t.get('periodCurrent', 'Current period')}: "
                    f"{comparison['current_period'][0]} – "
                    f"{comparison['current_period'][1]}    "
                    f"{t.get('periodPrevious', 'Previous period')}: "
                    f"{comparison['previous_period'][0]} – "
                    f"{comparison['previous_period'][1]}", style)
        row += 1
        del header_row

    row += 1
    row = _section(ws, row, t.get("infoNotes", "Notes"), style, ncols)
    notes = [t.get("duplicateNote", ""),
             t.get("noteDraft", "")]
    if kpis["undated"]:
        notes.append(t.get("noteUndated", ""))
    if kpis["incomplete"]:
        notes.append(t.get("noteIncomplete",
                           "Some messages of this scope were archived without "
                           "full metadata; their attachment data may be missing "
                           "even though the original email had attachments."))
    notes.append(t.get("noteProvider", ""))
    for note in notes:
        if not note:
            continue
        ws.merge_cells(start_row=row, start_column=1, end_row=row,
                       end_column=ncols)
        cell = ws.cell(row=row, column=1, value="• " + note)
        cell.font = style.base
        cell.alignment = Alignment(horizontal=style.text_align,
                                   vertical="top", wrap_text=True)
        ws.row_dimensions[row].height = 26
        row += 1
    ws.page_setup.orientation = "landscape"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    return ws


def _write_analytics_activity(wb, style, payload):
    """Activity sheet: one row per bucket, incoming/outgoing/drafts/total,
    plus a final undated row so the column totals reconcile."""
    t = style.t
    activity = payload["activity"]
    granularity = payload["granularity"]
    title = (t.get("activityDaily", "Daily activity")
             if granularity == "day" else
             t.get("activityMonthly", "Monthly activity")
             if granularity == "month" else
             t.get("activityYearly", "Yearly activity"))
    with_drafts = bool((payload.get("scope") or {}).get("include_drafts"))
    ws = wb.create_sheet(t.get("sheetActivity", "Activity"))
    headers = [title, t.get("monthIncoming", "Incoming"),
               t.get("monthOutgoing", "Outgoing")]
    if with_drafts:
        headers.append(t.get("drafts", "Drafts"))
    headers.append(t.get("messagesCol", "Messages"))
    row = 1
    _write_header(ws, row, headers, style)
    row += 1
    for entry in activity["rows"]:
        _value_cell(ws, row, 1,
                    _activity_label(entry["bucket"], granularity, style),
                    style, ltr=not style.fa)
        _value_cell(ws, row, 2, entry["incoming"], style, num=True, center=True)
        _value_cell(ws, row, 3, entry["outgoing"], style, num=True, center=True)
        col = 4
        if with_drafts:
            _value_cell(ws, row, 4, entry["drafts"], style, num=True,
                        center=True)
            col = 5
        _value_cell(ws, row, col, entry["total"], style, num=True, center=True)
        row += 1
    if activity["undated"]:
        _value_cell(ws, row, 1, style.tr("undated", "Undated"), style,
                    ltr=not style.fa)
        _value_cell(ws, row, 2, 0, style, num=True, center=True)
        _value_cell(ws, row, 3, 0, style, num=True, center=True)
        col = 4
        if with_drafts:
            _value_cell(ws, row, 4, 0, style, num=True, center=True)
            col = 5
        _value_cell(ws, row, col, activity["undated"], style, num=True,
                    center=True)
        row += 1
    widths = [28, 16, 16, 16, 16] if with_drafts else [28, 16, 16, 16]
    _finish_table(ws, row - 1, len(headers), style, widths)
    return ws


def _write_analytics_correspondents(wb, style, payload):
    """Correspondents sheet of the analytics workbook (report layout)."""
    t = style.t
    ws = wb.create_sheet(t.get("sheetContacts", "Contacts"))
    headers = [t.get("name", "Name"), t.get("email", "Email address"),
               t.get("domain", "Domain"), t.get("messagesCount", "Messages"),
               t.get("incomingCount", "Incoming"),
               t.get("outgoingCount", "Outgoing"),
               t.get("firstSeen", "First message"),
               t.get("lastSeen", "Last message")]
    widths = [28, 34, 24, 12, 12, 12, 20, 20]
    if style.fa:
        headers = [t.get("name", "Name"), t.get("email", "Email address"),
                   t.get("domain", "Domain"), t.get("messagesCount", "Messages"),
                   t.get("incomingCount", "Incoming"),
                   t.get("outgoingCount", "Outgoing"),
                   t.get("firstSeen", "First message"),
                   t.get("dateGreg", "Gregorian date"),
                   t.get("lastSeen", "Last message"),
                   t.get("dateGreg", "Gregorian date")]
        widths = [28, 34, 24, 12, 12, 12, 19, 18, 19, 18]
    row = 1
    _write_header(ws, row, headers, style)
    row += 1
    for contact in payload["correspondents"]:
        _value_cell(ws, row, 1, contact.get("display_name")
                    or t.get("noName", "(no display name)"), style)
        _value_cell(ws, row, 2, contact.get("email") or "", style, ltr=True)
        _value_cell(ws, row, 3, contact.get("domain") or "", style, ltr=True)
        _value_cell(ws, row, 4, contact.get("messages") or 0, style,
                    num=True, center=True)
        _value_cell(ws, row, 5, contact.get("incoming") or 0, style,
                    num=True, center=True)
        _value_cell(ws, row, 6, contact.get("outgoing") or 0, style,
                    num=True, center=True)
        if style.fa:
            _value_cell(ws, row, 7, jalali_text(contact.get("first_seen")),
                        style, ltr=True)
            _value_cell(ws, row, 8, contact.get("first_seen") or "", style,
                        date=True)
            _value_cell(ws, row, 9, jalali_text(contact.get("last_seen")),
                        style, ltr=True)
            _value_cell(ws, row, 10, contact.get("last_seen") or "", style,
                        date=True)
        else:
            _value_cell(ws, row, 7, contact.get("first_seen") or "", style,
                        date=True)
            _value_cell(ws, row, 8, contact.get("last_seen") or "", style,
                        date=True)
        row += 1
    _finish_table(ws, row - 1, len(headers), style, widths)
    if style.fa:
        for col_idx in (8, 10):
            ws.column_dimensions[get_column_letter(col_idx)].hidden = True
    return ws


def _write_analytics_domains(wb, style, payload):
    """Domains sheet of the analytics workbook (report layout, with the
    confirmed-organization classification)."""
    t = style.t
    ws = wb.create_sheet(t.get("sheetDomains", "Email Domains"))
    headers = [t.get("domain", "Domain"), t.get("domainType", "Domain type"),
               t.get("uniqueCorrespondents", "Contacts"),
               t.get("messagesCount", "Messages"),
               t.get("firstSeen", "First message"),
               t.get("lastSeen", "Last message")]
    widths = [30, 28, 14, 14, 20, 20]
    row = 1
    _write_header(ws, row, headers, style)
    row += 1
    provider_label = t.get("providerPublic", "Public email provider")
    custom_label = t.get("providerCustom", "Custom domain")
    org_label = t.get("confirmedOrg", "Organization domain (directory)")
    for domain in payload["domains"]:
        domain_type = (provider_label if domain.get("is_public_provider")
                       else org_label if domain.get("is_organization")
                       else custom_label)
        _value_cell(ws, row, 1, domain.get("domain") or "", style, ltr=True)
        _value_cell(ws, row, 2, domain_type, style)
        _value_cell(ws, row, 3, domain.get("contacts") or 0, style,
                    num=True, center=True)
        _value_cell(ws, row, 4, domain.get("messages") or 0, style,
                    num=True, center=True)
        if style.fa:
            _value_cell(ws, row, 5, jalali_text(domain.get("first_seen")),
                        style, ltr=True)
            _value_cell(ws, row, 6, jalali_text(domain.get("last_seen")),
                        style, ltr=True)
        else:
            _value_cell(ws, row, 5, domain.get("first_seen") or "", style,
                        date=True)
            _value_cell(ws, row, 6, domain.get("last_seen") or "", style,
                        date=True)
        row += 1
    _finish_table(ws, row - 1, len(headers), style, widths)
    return ws


def build_analytics_report(payload, lang, account, path) -> dict:
    """Create the analytics Excel workbook at `path`. Returns a summary.

    Reuses the report worksheet helpers, style system and scope wording;
    the numbers are the analytics payload itself — computed once by SQLite
    aggregation — so the workbook can never disagree with the workspace.
    """
    payload = payload or {}
    style = Style(lang)
    t = style.t
    cfg = payload.get("scope") or {}
    kpis = payload.get("kpis") or {}
    locale = load_locale(lang)
    scope_label = scope_description(cfg, locale, account)
    if cfg.get("party"):
        scope_label += f" • {t.get('party', 'Correspondent')}: {cfg['party']}"
    if cfg.get("domain"):
        scope_label += f" • {t.get('domain', 'Domain')}: {cfg['domain']}"

    wb = Workbook()
    wb.remove(wb.active)
    _write_analytics_summary(
        wb, style, payload, scope_label,
        (account or {}).get("display_name") or (account or {}).get("email")
        or "",
        (jalali_text(dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
         if style.fa else dt.datetime.now().strftime("%Y-%m-%d %H:%M")))
    _write_analytics_activity(wb, style, payload)
    _write_analytics_correspondents(wb, style, payload)
    _write_analytics_domains(wb, style, payload)

    if kpis.get("total") == 0:
        ws = wb.create_sheet(t.get("noData", "No data")[:31])
        ws.sheet_view.rightToLeft = style.rtl
        cell = ws.cell(row=1, column=1, value=t.get("noData", "No data"))
        cell.font = style.title
        cell.alignment = Alignment(horizontal=style.text_align)

    wb.save(path)
    return {
        "path": path,
        "messages": kpis.get("total") or 0,
        "contacts": payload.get("unique_correspondents") or 0,
        "domains": payload.get("unique_domains") or 0,
        "attachments": (payload.get("attachments") or {}).get("attachments") or 0,
        "incoming": kpis.get("incoming") or 0,
        "outgoing": kpis.get("outgoing") or 0,
        "drafts": kpis.get("drafts") or 0,
        "sheets": [ws.title for ws in wb.worksheets],
    }


# ------------------------------------------------------------------ health


def _health_pascal(value) -> str:
    """'invalid_path' -> 'InvalidPath': suffix of the cat*/status* keys."""
    return "".join(part[:1].upper() + part[1:] for part in
                   str(value or "").replace("-", "_").split("_") if part)


def _health_explanation(row, style):
    """Localized explanation of one finding from its explanation key."""
    key = row.get("explanation_key") or ""
    text = ""
    if key:
        # UI keys are "health.expX"; the workbook section keeps the same
        # explanations under flat "healthExcelExpX" keys.
        stem = key[len("health."):] if key.startswith("health.") else key
        excel_key = "healthExcel" + stem[:1].upper() + stem[1:]
        text = style.tr(excel_key, "")
    if not text:
        # Fall back to the plain status so a cell is never empty without
        # reason; the detail line carries anything dynamic.
        text = row.get("status") or ""
    detail = row.get("detail") or ""
    if detail:
        text += f" — {detail}" if text else detail
    return text


def _health_scan_label(summary, style):
    """One localized sentence describing the scan type and outcome."""
    t = style.t
    kind = (summary or {}).get("kind")
    kind_label = (t.get("fullCheck", "Full integrity check")
                  if kind == "full" else t.get("quickCheck", "Quick check"))
    status = {
        "completed": "statusCompleted", "partial": "statusPartial",
        "cancelled": "statusCancelled", "error": "statusError",
    }.get((summary or {}).get("status"), "statusUnknown")
    return f"{kind_label} — {t.get(status, status)}"


def _write_health_summary(wb, style, payload):
    """Summary sheet: overview, scan metadata, database verification and
    the explicit limitations of the report."""
    t = style.t
    h = payload["health"]
    overview = payload["overview"]
    summary = h.get("summary") or {}
    ws = wb.create_sheet(t.get("sheetSummary", "Summary"))
    ws.sheet_view.showGridLines = False
    ws.sheet_view.rightToLeft = style.rtl
    ncols = 6
    row = _title_block(ws, style, [
        t.get("healthTitle", "MailDaan Archive Health Report"),
        t.get("subtitle", "Offline email archive analysis"),
        f"{t.get('account', 'Account')}: {payload['account_label']}",
        f"{t.get('generatedAt', 'Generated')}: {payload['generated']}",
        _health_scan_label(summary, style)
        + (f"  ·  {t.get('scanStarted', 'Scan started')}: "
           f"{summary.get('started_at', '')}" if summary else ""),
    ], ncols)

    db_size, db_unit, db_fmt = human_size(payload.get("database_bytes") or 0)
    eml_size, eml_unit, eml_fmt = human_size(overview.get("eml_bytes") or 0)
    att_size, att_unit, att_fmt = human_size(
        overview.get("attachment_bytes") or 0)
    meta_size, meta_unit, meta_fmt = human_size(
        overview.get("attachment_metadata_bytes") or 0)
    metrics = [
        (t.get("healthTotalMessages", "Total archived messages"),
         overview.get("messages"), True),
        (t.get("completeMessages", "Complete messages"),
         overview.get("messages_complete"), True),
        (t.get("incompleteMessages", "Incomplete messages"),
         overview.get("messages_incomplete"), True),
        (t.get("folders", "Folders"), overview.get("folders"), True),
        (t.get("attachmentRecords", "Attachment records"),
         overview.get("attachment_records"), True),
        (t.get("attachmentsAvailable", "Locally available attachments"),
         overview.get("attachment_records_available"), True),
        (t.get("attachmentsNotDownloaded",
                "Attachments intentionally not downloaded"),
         overview.get("attachment_records_not_downloaded"), True),
        (t.get("uniqueEmlFiles", "Unique EML files on disk"),
         overview.get("unique_eml_files"), True),
        (t.get("uniqueAttachmentFiles", "Unique attachment files on disk"),
         overview.get("unique_attachment_files"), True),
        (t.get("databaseSize", "Database file size"),
         db_size, True, db_fmt),
        (t.get("emlStorage", "EML storage usage"), eml_size, True, eml_fmt),
        (t.get("attachmentStorage", "Attachment storage usage"),
         att_size, True, att_fmt),
        (t.get("healthAttachmentMetadataVolume",
                "Attachment metadata volume (logical)"),
         meta_size, True, meta_fmt),
        (t.get("lastSuccessfulSync", "Last successful synchronization"),
         overview.get("last_successful_sync") or "—", False),
        (t.get("lastHealthScan", "Last completed health scan"),
         overview.get("last_health_scan") or "—", False),
    ]
    row = _section(ws, row, t.get("metricsTitle", "Archive overview"),
                   style, ncols)
    for item in metrics:
        row = _kv_row(ws, row, item[0], item[1], style,
                      value_is_number=item[2],
                      num_fmt=(item[3] if len(item) > 3 else "#,##0"))

    if summary:
        row += 1
        row = _section(ws, row, t.get("scanCoverageTitle",
                                      "Scan type, time and coverage"),
                       style, ncols)
        coverage = [
            (t.get("scanType", "Scan type"),
             t.get("fullCheck", "Full integrity check")
             if summary.get("kind") == "full" else
             t.get("quickCheck", "Quick check"), False),
            (t.get("scanStarted", "Scan started"), summary.get("started_at"),
             False),
            (t.get("scanFinished", "Scan finished"),
             summary.get("finished_at"), False),
            (t.get("scanStatus", "Scan completion status"),
             t.get({
                 "completed": "statusCompleted",
                 "partial": "statusPartial",
                 "cancelled": "statusCancelled",
                 "error": "statusError"}.get(summary.get("status"),
                                             "statusUnknown"),
                 summary.get("status") or ""), False),
            (t.get("messagesChecked", "Messages checked"),
             summary.get("messages_total"), True),
            (t.get("emlFilesHashed", "EML files hashed"),
             summary.get("unique_eml_files_hashed"), True),
            (t.get("attachmentFilesHashed", "Attachment files hashed"),
             summary.get("attachment_files_observed"), True),
        ]
        for label, value, is_number in coverage:
            row = _kv_row(ws, row, label, value, style,
                          value_is_number=is_number)

        row += 1
        row = _section(ws, row, t.get("dbVerificationTitle",
                                      "Database verification"), style, ncols)
        if summary.get("kind") == "full":
            integrity = (summary.get("database_integrity_check")
                         or "not_run")
        else:
            integrity = "not_run"
        db = [
            (t.get("dbQuickCheck", "SQLite quick check"),
             summary.get("database_quick_check") or "—"),
            (t.get("dbIntegrityCheck", "SQLite integrity check"), integrity),
            (t.get("dbForeignKeyCheck", "Foreign-key consistency"),
             summary.get("database_foreign_key_check") or "—"),
        ]
        for label, value in db:
            row = _kv_row(ws, row, label, str(value).replace("\n", "; ")
                          [:300], style)

    row += 1
    row = _section(ws, row, t.get("limitationsTitle",
                                  "Limitations and unverified items"),
                   style, ncols)
    notes = [
        t.get("healthNoteReadonly",
              "Archive Health is read-only: no archived file was modified, "
              "repaired, moved or re-downloaded by any check."),
        t.get("healthNoteNoReference",
              "Attachment hashes computed by a full check are observations "
              "of the current file contents. No trusted attachment hash "
              "exists in the archive, so they must not be read as verified "
              "historical integrity."),
        t.get("healthNotePartial",
              "A partial message is stored without its attachment payloads: "
              "its EML file verifies only the stored representation, never "
              "the original server-side message."),
        t.get("healthNoteUnreferenced",
              "Unreferenced files are files inside the managed archive "
              "directories that no database record points to. They are "
              "reported as unreferenced only — not as corrupt, malicious "
              "or safe to delete."),
    ]
    if not summary:
        notes.insert(0, t.get("healthNoteNoScan",
                              "No health scan had been performed for this "
                              "account; only archive statistics are shown."))
    if summary and summary.get("status") != "completed":
        notes.insert(0, t.get("healthNoteIncompleteScan",
                              "This scan did not run to completion; results "
                              "cover only the stages that finished."))
    for note in notes:
        if not note:
            continue
        ws.merge_cells(start_row=row, start_column=1, end_row=row,
                       end_column=ncols)
        cell = ws.cell(row=row, column=1, value="• " + note)
        cell.font = style.base
        cell.alignment = Alignment(horizontal=style.text_align,
                                   vertical="top", wrap_text=True)
        ws.row_dimensions[row].height = 26
        row += 1
    ws.page_setup.orientation = "landscape"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    return ws


def _write_health_files(wb, style, payload):
    """File availability and integrity results.

    One row per file-related finding plus the observed attachment hashes
    (no expected hash exists for them — status 'observed').
    """
    t = style.t
    h = payload["health"]
    findings = [f for f in h.get("findings") or []
                if f.get("category") in ("eml", "attachment", "unreferenced")]
    observations = h.get("observations") or []
    ws = wb.create_sheet(t.get("sheetHealthFiles", "Files"))
    headers = [
        t.get("category", "Category"), t.get("status", "Status"),
        t.get("affectedItem", "Affected file"),
        t.get("typeCol", "Type"),
        t.get("explanation", "Explanation"),
        t.get("verifiedAt", "Verified at"),
        t.get("expectedHash", "Expected hash"),
        t.get("observedHash", "Observed hash"),
    ]
    widths = [16, 16, 46, 14, 56, 19, 20, 20]
    row = 1
    _write_header(ws, row, headers, style)
    row += 1
    for finding in findings:
        _value_cell(ws, row, 1, t.get(
            "cat" + _health_pascal(finding.get("category")),
            finding.get("category")), style, ltr=not style.fa)
        _value_cell(ws, row, 2, t.get(
            "status" + _health_pascal(finding.get("status")),
            finding.get("status")), style, ltr=not style.fa)
        _value_cell(ws, row, 3, finding.get("path") or "", style,
                    ltr=True)
        _value_cell(ws, row, 4, finding.get("category") or "", style,
                    center=True)
        _value_cell(ws, row, 5, _health_explanation(finding, style), style,
                    wrap=True)
        _value_cell(ws, row, 6, finding.get("verified_at") or "", style,
                    center=True)
        _value_cell(ws, row, 7, finding.get("expected_hash") or "", style,
                    ltr=True)
        _value_cell(ws, row, 8, finding.get("observed_hash") or "", style,
                    ltr=True)
        row += 1
    for relpath, digest in observations:
        _value_cell(ws, row, 1, t.get("catAttachment", "Attachment"),
                    style, ltr=not style.fa)
        _value_cell(ws, row, 2, t.get("statusObserved", "Observed"),
                    style, ltr=not style.fa)
        _value_cell(ws, row, 3, relpath, style, ltr=True)
        _value_cell(ws, row, 4, "attachment", style, center=True)
        _value_cell(ws, row, 5, t.get("healthExcelExpAttachmentObserved",
                                      "Current hash computed during the "
                                      "scan. No trusted reference hash "
                                      "exists, so this is an observation, "
                                      "not a verified integrity result."),
                    style, wrap=True)
        _value_cell(ws, row, 6, h.get("summary", {}).get("finished_at")
                    or "", style, center=True)
        _value_cell(ws, row, 7, "", style)
        _value_cell(ws, row, 8, digest, style, ltr=True)
        row += 1
    _finish_table(ws, row - 1, len(headers), style, widths)
    return ws


def _write_health_sync(wb, style, payload):
    """Synchronization health: recent runs, unresolved failures and
    folder error states."""
    t = style.t
    overview = payload["overview"]
    runs = payload["sync_runs"]
    failures = [f for f in payload["health"].get("findings") or []
                if f.get("category") == "sync"]
    ws = wb.create_sheet(t.get("sheetHealthSync", "Synchronization"))
    ncols = 8
    last_status = t.get("status" + (overview.get("last_sync_status")
                                    or "Unknown").title(),
                        overview.get("last_sync_status") or "—")
    row = _title_block(ws, style, [
        t.get("syncHealthTitle", "Synchronization health"),
        f"{t.get('lastSync', 'Last run')}: "
        f"{overview.get('last_sync_at') or '—'} ({last_status})",
    ], ncols)

    row = _section(ws, row, t.get("syncTotalsTitle",
                                  "Synchronization totals"), style, ncols)
    totals = [
        (t.get("syncRuns", "Completed runs in history"),
         overview.get("sync_runs"), True),
        (t.get("syncRunsSuccessful", "Successful runs"),
         overview.get("sync_runs_successful"), True),
        (t.get("syncRunsFailed", "Failed runs"),
         overview.get("sync_runs_failed"), True),
        (t.get("unresolvedFailures", "Unresolved message-fetch failures"),
         overview.get("sync_unresolved_failures"), True),
        (t.get("foldersWithError", "Folders in error state"),
         overview.get("folders_with_error"), True),
        (t.get("incompleteMessages", "Incomplete messages"),
         overview.get("messages_incomplete"), True),
    ]
    for label, value, is_number in totals:
        row = _kv_row(ws, row, label, value, style, value_is_number=is_number)
    row += 1
    row = _kv_row(ws, row, t.get("syncHistoryNote",
                                 "Historical failures of past runs are shown "
                                 "as run errors above; the table below lists "
                                 "only failures that are still unresolved. "
                                 "Messages you deleted locally are never "
                                 "counted as sync failures."),
                  "", style)

    row += 1
    row = _section(ws, row, t.get("syncHistoryTitle",
                                  "Recent synchronization runs"), style, ncols)
    headers = [t.get("startedAt", "Started"), t.get("finishedAt", "Finished"),
               t.get("status", "Status"), t.get("newMessages", "New"),
               t.get("deduped", "Duplicates"),
               t.get("errors", "Errors"),
               t.get("elapsed", "Seconds")]
    _write_header(ws, row, headers, style)
    row += 1
    for run in runs:
        _value_cell(ws, row, 1, run.get("started_at") or "", style,
                    center=True)
        _value_cell(ws, row, 2, run.get("finished_at") or "", style,
                    center=True)
        _value_cell(ws, row, 3, t.get(
            "status" + (run.get("status") or "").title(),
            run.get("status")), style, center=True)
        _value_cell(ws, row, 4, run.get("new_messages") or 0, style,
                    num=True, center=True)
        _value_cell(ws, row, 5, run.get("deduped") or 0, style, num=True,
                    center=True)
        _value_cell(ws, row, 6, run.get("errors") or 0, style, num=True,
                    center=True)
        _value_cell(ws, row, 7, round(run.get("elapsed_seconds") or 0, 1),
                    style, num=True, center=True)
        row += 1

    row += 1
    row = _section(ws, row, t.get("unresolvedFailuresTitle",
                                  "Unresolved failures"), style, ncols)
    headers = [t.get("folder", "Folder"), t.get("uid", "UID"),
               t.get("reason", "Reason"), t.get("attempts", "Attempts"),
               t.get("lastAttempt", "Last attempt")]
    _write_header(ws, row, headers, style)
    row += 1
    if not failures:
        _value_cell(ws, row, 1, t.get("noUnresolvedFailures",
                                      "No unresolved synchronization "
                                      "failures."), style)
        row += 1
    for finding in failures:
        _value_cell(ws, row, 1, finding.get("folder") or "", style)
        _value_cell(ws, row, 2, finding.get("uid") or "", style,
                    num=True, center=True)
        _value_cell(ws, row, 3, _health_explanation(finding, style),
                    style, wrap=True)
        _value_cell(ws, row, 4, finding.get("attempts") or "", style,
                    num=True, center=True)
        _value_cell(ws, row, 5, finding.get("last_attempt") or "", style,
                    center=True)
        row += 1
    _set_widths(ws, [19, 19, 15, 12, 12, 10, 11, 30])
    ws.freeze_panes = "A2"
    ws.sheet_view.rightToLeft = style.rtl
    ws.page_setup.orientation = "landscape"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    return ws


def _write_health_findings(wb, style, payload):
    """Detailed findings: one row per finding with its hashes."""
    t = style.t
    findings = payload["health"].get("findings") or []
    ws = wb.create_sheet(t.get("sheetHealthFindings", "Findings"))
    headers = [t.get("category", "Category"),
               t.get("status", "Status"),
               t.get("affectedItem", "Affected message or file"),
               t.get("folder", "Folder"),
               t.get("explanation", "Explanation"),
               t.get("verifiedAt", "Verified at"),
               t.get("expectedHash", "Expected hash"),
               t.get("observedHash", "Observed hash")]
    widths = [16, 16, 40, 22, 60, 19, 20, 20]
    row = 1
    _write_header(ws, row, headers, style)
    row += 1
    for finding in findings:
        _value_cell(ws, row, 1, t.get(
            "cat" + _health_pascal(finding.get("category")),
            finding.get("category")), style, ltr=not style.fa)
        _value_cell(ws, row, 2, t.get(
            "status" + _health_pascal(finding.get("status")),
            finding.get("status")), style, ltr=not style.fa)
        affected = finding.get("path") or finding.get("subject") or ""
        if finding.get("message_id"):
            affected = f"[#{finding['message_id']}] {affected}"
        _value_cell(ws, row, 3, affected, style, ltr=True, wrap=True)
        _value_cell(ws, row, 4, finding.get("folder") or "", style)
        _value_cell(ws, row, 5, _health_explanation(finding, style), style,
                    wrap=True)
        _value_cell(ws, row, 6, finding.get("verified_at") or "", style,
                    center=True)
        _value_cell(ws, row, 7, finding.get("expected_hash") or "", style,
                    ltr=True)
        _value_cell(ws, row, 8, finding.get("observed_hash") or "", style,
                    ltr=True)
        row += 1
    _finish_table(ws, max(row - 1, 1), len(headers), style, widths)
    return ws


def build_health_report(payload: dict, lang: str, account, path: str) -> dict:
    """Create the bilingual Archive Health Excel workbook at `path`.

    Reuses the report builder's worksheet helpers, style system and
    calendar conventions. The payload is the archive overview plus the
    last health scan result; nothing is recomputed, so the workbook can
    never disagree with the workspace. No message body or full EML
    content is ever written to the workbook.
    """
    payload = payload or {}
    style = Style(lang)
    t = style.t
    wb = Workbook()
    wb.remove(wb.active)
    ctx = {
        "health": payload.get("health") or {},
        "overview": payload.get("overview") or {},
        "account_label": (account or {}).get("display_name")
        or (account or {}).get("email") or "",
        "generated": (jalali_text(dt.datetime.now().strftime(
            "%Y-%m-%d %H:%M:%S")) if style.fa
            else dt.datetime.now().strftime("%Y-%m-%d %H:%M")),
        "sync_runs": payload.get("sync_runs") or [],
        "database_bytes": payload.get("database_bytes") or 0,
    }
    _write_health_summary(wb, style, ctx)
    _write_health_files(wb, style, ctx)
    _write_health_sync(wb, style, ctx)
    _write_health_findings(wb, style, ctx)

    summary = ctx["health"].get("summary") or {}
    if not (ctx["health"].get("findings") or
            ctx["health"].get("observations")):
        ws = wb.create_sheet(t.get("noData", "No data")[:31])
        ws.sheet_view.rightToLeft = style.rtl
        cell = ws.cell(row=1, column=1, value=t.get("healthNoFindings",
                                                    "No findings"))
        cell.font = style.title
        cell.alignment = Alignment(horizontal=style.text_align)

    wb.save(path)
    return {
        "path": path,
        "kind": summary.get("kind") or "",
        "status": summary.get("status") or "",
        "findings": len(ctx["health"].get("findings") or []),
        "observations": len(ctx["health"].get("observations") or []),
        "sheets": [ws.title for ws in wb.worksheets],
    }


# ------------------------------------------------------- message security report

def _sec_label(key, style, default=""):
    """Localized workbook label for one inspector key."""
    return style.t.get(key, default or key)


def _sec_category(key, style):
    """Localized name of one transparent evidence category."""
    return _sec_label("secCat" + _health_pascal(key), style, str(key))


def _sec_note(key, style):
    """Localized name of one stable filename/link note key."""
    return _sec_label("secNote" + _health_pascal(key), style, str(key))


def _sec_sheet(wb, style, key, default):
    ws = wb.create_sheet(_sec_label(key, style, default)[:31])
    ws.sheet_view.showGridLines = False
    ws.sheet_view.rightToLeft = style.rtl
    return ws


def _sec_empty(ws, row, style, ncols, text):
    _value_cell(ws, row, 1, text, style, wrap=True)
    ws.merge_cells(start_row=row, start_column=1, end_row=row,
                   end_column=ncols)
    return row + 1


def _sec_note_row(ws, row, style, ncols, text):
    """One wrapped explanatory line spanning the sheet (no merged band)."""
    cell = _value_cell(ws, row, 1, text, style, wrap=True)
    cell.font = style.subtitle
    ws.merge_cells(start_row=row, start_column=1, end_row=row,
                   end_column=ncols)
    return row + 1


def _write_security_overview(wb, style, inspection):
    t = style.t
    ws = _sec_sheet(wb, style, "secSheetOverview", "Overview")
    ncols = 4
    counts = inspection.get("counts") or {}
    no_subject = _sec_label("secNoSubject", style, "(no subject)")
    row = _title_block(ws, style, [
        _sec_label("secReportTitle", style,
                   "MailDaan Message Security Inspection"),
        _sec_label("secSubtitle", style,
                   "Offline inspection of one archived message: "
                   "observations, not verdicts"),
        f"{_sec_label('secSubject', style, 'Subject')}: "
        f"{inspection.get('subject') or no_subject}",
        f"{_sec_label('secGeneratedAt', style, 'Inspection time')}: "
        f"{inspection.get('generated_at') or ''} UTC",
    ], ncols)

    row = _section(ws, row, _sec_label("secFacts", style, "Message facts"),
                   style, ncols)
    facts = [
        (_sec_label("secSubject", style, "Subject"),
         inspection.get("subject") or no_subject),
        (_sec_label("secDate", style, "Date (UTC)"),
         inspection.get("date_utc") or ""),
        (_sec_label("secMessageId", style, "Archive message ID"),
         inspection.get("message_id")),
        (_sec_label("secArchivedComplete", style, "Archived complete"),
         _sec_label("secYes" if inspection.get("complete") else "secNo",
                    style, "yes" if inspection.get("complete") else "no")),
        (_sec_label("secReferenceHash", style, "Reference content hash"),
         inspection.get("content_hash") or ""),
    ]
    for label, value in facts:
        row = _kv_row(ws, row, label, value, style,
                      value_is_number=isinstance(value, int))

    row += 1
    row = _section(ws, row, _sec_label("secCategoryCounts", style,
                                       "Observation counts by evidence category"),
                   style, ncols)
    for category in ("observed_fact", "informational", "attention",
                     "auth_record", "hash_verified", "unavailable"):
        row = _kv_row(ws, row, _sec_category(category, style),
                      counts.get(category, 0), style, value_is_number=True)

    row += 1
    row = _section(ws, row, _sec_label("secObservations", style,
                                       "Observations"),
                   style, ncols)
    observations = inspection.get("observations") or []
    headers = [_sec_label("secColNumber", style, "#"),
               _sec_label("secColCategory", style, "Category"),
               _sec_label("secColTitle", style, "Observation"),
               _sec_label("secColDetail", style, "Detail")]
    _write_header(ws, row, headers, style)
    row += 1
    if not observations:
        row = _sec_empty(ws, row, style, ncols,
                         _sec_label("secNoObservations", style,
                                    "No observations were recorded."))
    for item in observations:
        _value_cell(ws, row, 1, item.get("id"), style, num=True, center=True)
        _value_cell(ws, row, 2, _sec_category(item.get("category"), style),
                    style)
        _value_cell(ws, row, 3, item.get("title") or "", style, wrap=True)
        _value_cell(ws, row, 4, item.get("detail") or "", style, wrap=True)
        row += 1
    _finish_table(ws, max(row - 1, 1), len(headers), style,
                  [6, 22, 40, 80])
    return ws


def _write_security_headers(wb, style, inspection):
    headers = (inspection.get("headers") or {})
    pairs = headers.get("pairs") or []
    ws = _sec_sheet(wb, style, "secSheetHeaders", "Headers")
    head = [_sec_label("secColHeaderName", style, "Header"),
            _sec_label("secColHeaderValue", style, "Decoded value")]
    row = 1
    _write_header(ws, row, head, style)
    row += 1
    if not pairs:
        row = _sec_empty(ws, row, style, len(head),
                         _sec_label("secHeadersUnavailable", style,
                                    "No header block could be decoded from "
                                    "the stored EML."))
    for pair in pairs:
        _value_cell(ws, row, 1, pair.get("name") or "", style, ltr=True)
        _value_cell(ws, row, 2, pair.get("value") or "", style, ltr=True,
                    wrap=True)
        row += 1
    _finish_table(ws, max(row - 1, 1), len(head), style, [28, 120])
    return ws


def _write_security_authentication(wb, style, inspection):
    auth = (inspection.get("authentication") or {})
    results = auth.get("auth_results") or []
    spfs = auth.get("received_spf") or []
    dkims = auth.get("dkim_signatures") or []
    ws = _sec_sheet(wb, style, "secSheetAuthentication", "Authentication")
    ncols = 6
    row = _title_block(ws, style, [
        _sec_label("secAuthTitle", style,
                   "Recorded authentication results"),
        _sec_label("secAuthNote", style,
                   "Recorded by the receiving server. MailDaan is offline "
                   "and never re-runs or verifies these checks."),
    ], ncols)

    row = _section(ws, row, _sec_label("secAuthResults", style,
                                       "Authentication-Results"),
                   style, ncols)
    head = [_sec_label("secColAuthserv", style, "Authserv ID"),
            _sec_label("secColMethod", style, "Method"),
            _sec_label("secColResult", style, "Result"),
            _sec_label("secColBucket", style, "Bucket"),
            _sec_label("secColReason", style, "Reason"),
            _sec_label("secColProps", style, "Properties")]
    _write_header(ws, row, head, style)
    header_row = row
    row += 1
    if not results:
        row = _sec_empty(ws, row, style, ncols,
                         _sec_label("secNone", style, "(none)"))
    for entry in results:
        props = ", ".join(f"{k}={v}" for k, v in
                          sorted((entry.get("props") or {}).items()))
        _value_cell(ws, row, 1, entry.get("authserv_id") or "", style,
                    ltr=True)
        _value_cell(ws, row, 2, entry.get("method") or "", style, ltr=True)
        _value_cell(ws, row, 3, entry.get("result") or "", style, ltr=True)
        _value_cell(ws, row, 4, _sec_category(entry.get("bucket"), style),
                    style)
        _value_cell(ws, row, 5, entry.get("reason") or "", style, wrap=True)
        _value_cell(ws, row, 6, props, style, ltr=True, wrap=True)
        row += 1
    _finish_table(ws, max(row - 1, header_row + 1), len(head), style,
                  [22, 12, 12, 14, 40, 44], first_row=header_row)

    row += 2
    row = _section(ws, row, _sec_label("secReceivedSpf", style, "Received-SPF"),
                   style, ncols)
    head = [_sec_label("secColResult", style, "Result"),
            _sec_label("secColBucket", style, "Bucket"),
            _sec_label("secColComment", style, "Comment"),
            _sec_label("secColProps", style, "Properties")]
    _write_header(ws, row, head, style)
    header_row = row
    row += 1
    if not spfs:
        row = _sec_empty(ws, row, style, len(head),
                         _sec_label("secNone", style, "(none)"))
    for spf in spfs:
        params = ", ".join(f"{k}={v}" for k, v in
                           sorted((spf.get("params") or {}).items()))
        _value_cell(ws, row, 1, spf.get("result") or "", style, ltr=True)
        _value_cell(ws, row, 2, _sec_category(spf.get("bucket"), style),
                    style)
        _value_cell(ws, row, 3, spf.get("comment") or "", style, wrap=True)
        _value_cell(ws, row, 4, params, style, ltr=True, wrap=True)
        row += 1
    _finish_table(ws, max(row - 1, header_row + 1), len(head), style,
                  [14, 14, 60, 50], first_row=header_row)

    row += 2
    row = _section(ws, row, _sec_label("secDkimSignatures", style,
                                       "DKIM-Signature"),
                   style, ncols)
    head = [_sec_label("secColSignature", style, "Signature"),
            _sec_label("secColTag", style, "Tag"),
            _sec_label("secColValue", style, "Declared value")]
    _write_header(ws, row, head, style)
    header_row = row
    row += 1
    if not dkims:
        row = _sec_empty(ws, row, style, len(head),
                         _sec_label("secNone", style, "(none)"))
    for index, tags in enumerate(dkims, start=1):
        for tag, value in sorted((tags or {}).items()):
            _value_cell(ws, row, 1, index, style, num=True, center=True)
            _value_cell(ws, row, 2, tag, style, ltr=True)
            _value_cell(ws, row, 3, value, style, ltr=True, wrap=True)
            row += 1
    _finish_table(ws, max(row - 1, header_row + 1), len(head), style,
                  [12, 10, 90], first_row=header_row)

    # ARC: every header is a claim recorded by one forwarding server.
    # The seal and signature that would bind the chain are declared tags
    # only; they are never verified offline.
    arc = auth.get("arc") or {}
    arc_sets = arc.get("authentication_results") or []
    arc_sigs = arc.get("message_signatures") or []
    arc_seals = arc.get("seals") or []
    if arc_sets or arc_sigs or arc_seals:
        row += 2
        row = _section(ws, row, _sec_label("secArcChain", style,
                                           "ARC chain (recorded, never verified)"),
                       style, ncols)
        row = _sec_note_row(ws, row, style, ncols,
                            _sec_label("secArcNote", style,
                                       "ARC headers are written by "
                                       "intermediate forwarding servers. "
                                       "MailDaan shows the recorded chain "
                                       "and never verifies its seals or "
                                       "signatures."))
        head = [_sec_label("secColInstance", style, "Instance"),
                _sec_label("secColAuthserv", style, "Authserv ID"),
                _sec_label("secColMethod", style, "Method"),
                _sec_label("secColResult", style, "Result"),
                _sec_label("secColBucket", style, "Bucket"),
                _sec_label("secColReason", style, "Reason"),
                _sec_label("secColProps", style, "Properties")]
        _write_header(ws, row, head, style)
        header_row = row
        row += 1
        if not arc_sets:
            row = _sec_empty(ws, row, style, len(head),
                             _sec_label("secNone", style, "(none)"))
        for arc_set in arc_sets:
            results_arc = arc_set.get("results") or []
            if not results_arc:
                _value_cell(ws, row, 1,
                            arc_set.get("instance") or "", style,
                            ltr=True)
                _value_cell(ws, row, 2,
                            arc_set.get("authserv_id") or "", style,
                            ltr=True)
                _value_cell(ws, row, 3, "", style)
                _value_cell(ws, row, 4, "", style)
                _value_cell(ws, row, 5, "", style)
                _value_cell(ws, row, 6, "", style)
                _value_cell(ws, row, 7, "", style)
                row += 1
            for entry in results_arc:
                props = ", ".join(f"{k}={v}" for k, v in
                                  sorted((entry.get("props") or {}).items()))
                _value_cell(ws, row, 1, arc_set.get("instance") or "",
                            style, ltr=True)
                _value_cell(ws, row, 2,
                            arc_set.get("authserv_id") or
                            entry.get("authserv_id") or "", style, ltr=True)
                _value_cell(ws, row, 3, entry.get("method") or "",
                            style, ltr=True)
                _value_cell(ws, row, 4, entry.get("result") or "",
                            style, ltr=True)
                _value_cell(ws, row, 5,
                            _sec_category(entry.get("bucket"), style),
                            style)
                _value_cell(ws, row, 6, entry.get("reason") or "",
                            style, wrap=True)
                _value_cell(ws, row, 7, props, style, ltr=True, wrap=True)
                row += 1
        _finish_table(ws, max(row - 1, header_row + 1), len(head), style,
                      [10, 22, 12, 12, 14, 40, 44], first_row=header_row)

        for tag_key, tag_label, items in (
                ("secArcMessageSignature", "ARC-Message-Signature",
                 arc_sigs),
                ("secArcSeal", "ARC-Seal", arc_seals)):
            row += 2
            row = _section(ws, row,
                           _sec_label(tag_key, style, tag_label) + " " +
                           _sec_label("secDeclaredTags", style,
                                      "(declared tags)"),
                           style, ncols)
            head = [_sec_label("secColSignature", style, "Signature"),
                    _sec_label("secColTag", style, "Tag"),
                    _sec_label("secColValue", style, "Declared value")]
            _write_header(ws, row, head, style)
            header_row = row
            row += 1
            if not items:
                row = _sec_empty(ws, row, style, len(head),
                                 _sec_label("secNone", style, "(none)"))
            for index, tags in enumerate(items, start=1):
                for tag, value in sorted((tags or {}).items()):
                    _value_cell(ws, row, 1, index, style, num=True,
                                center=True)
                    _value_cell(ws, row, 2, tag, style, ltr=True)
                    _value_cell(ws, row, 3, value, style, ltr=True,
                                wrap=True)
                    row += 1
            _finish_table(ws, max(row - 1, header_row + 1), len(head),
                          style, [12, 10, 90], first_row=header_row)
    return ws


def _sec_gap_text(seconds):
    """Short readable form of one hop interval ('3 s', '2 min 14 s',
    '1 h 5 min'), '—' for anything that is not a finite number."""
    try:
        value = round(float(seconds))
    except (TypeError, ValueError):
        return "—"
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value < 60:
        return f"{sign}{value} s"
    if value < 3600:
        return f"{sign}{value // 60} min {value % 60} s"
    return f"{sign}{value // 3600} h {(value % 3600) // 60} min"


def _write_security_transport(wb, style, inspection):
    transport = inspection.get("transport") or {}
    hops = transport.get("hops") or []
    ws = _sec_sheet(wb, style, "secSheetTransport", "Transport Path")
    head = [_sec_label("secColHop", style, "Hop"),
            _sec_label("secColFrom", style, "From"),
            _sec_label("secColBy", style, "By"),
            _sec_label("secColWith", style, "With"),
            _sec_label("secColFor", style, "For"),
            _sec_label("secColId", style, "Id"),
            _sec_label("secColDate", style, "Date"),
            _sec_label("secColDateUtc", style, "Date (UTC)"),
            _sec_label("secColInterval", style,
                       "Interval since newer hop"),
            _sec_label("secColComments", style, "Comments")]
    ncols = len(head)
    row = _title_block(ws, style, [
        _sec_label("secTransportTitle", style, "Transport path"),
        _sec_label("secTransportNote", style,
                   "Received headers are listed most-recent-first; read the "
                   "chain upwards to trace the message back. Only hops that "
                   "carry an explicit UTC offset are dated; a negative "
                   "interval means the two servers' clocks disagreed, which "
                   "is a recorded fact and never proof of tampering."),
    ], ncols)
    _write_header(ws, row, head, style)
    header_row = row
    row += 1
    if not hops:
        row = _sec_empty(ws, row, style, ncols,
                         _sec_label("secNoHops", style,
                                    "No Received headers were recorded."))
    for index, hop in enumerate(hops, start=1):
        _value_cell(ws, row, 1, index, style, num=True, center=True)
        _value_cell(ws, row, 2, hop.get("from") or "", style, ltr=True)
        _value_cell(ws, row, 3, hop.get("by") or "", style, ltr=True)
        _value_cell(ws, row, 4, hop.get("with") or "", style, ltr=True)
        _value_cell(ws, row, 5, hop.get("for") or "", style, ltr=True)
        _value_cell(ws, row, 6, hop.get("id") or "", style, ltr=True)
        _value_cell(ws, row, 7, hop.get("date") or "", style, ltr=True)
        _value_cell(ws, row, 8, hop.get("date_utc") or "", style, ltr=True)
        _value_cell(ws, row, 9, _sec_gap_text(hop.get("gap_seconds")),
                    style, ltr=True)
        _value_cell(ws, row, 10, "; ".join(hop.get("comments") or []),
                    style, ltr=True, wrap=True)
        row += 1
    _finish_table(ws, max(row - 1, header_row + 1), len(head), style,
                  [6, 20, 20, 12, 22, 12, 24, 20, 18, 40],
                  first_row=header_row)
    if hops:
        row += 1
        dated = sum(1 for h in hops if h.get("epoch") is not None)
        note = _sec_label("secTransportDated", style,
                          "Dated hops") + f": {dated} / {len(hops)}"
        span_text = transport.get("span_text") or ""
        if span_text and span_text != "—":
            note += "  ·  " + _sec_label("secTransportSpan", style,
                                         "Newest to oldest hop") + \
                f": {span_text}"
        row = _sec_note_row(ws, row, style, ncols, note)
    return ws


def _write_security_sender(wb, style, inspection):
    rows = (inspection.get("sender") or {}).get("rows") or []
    ws = _sec_sheet(wb, style, "secSheetSender", "Sender Analysis")
    head = [_sec_label("secColHeader", style, "Header"),
            _sec_label("secColRecordedValue", style, "Recorded value"),
            _sec_label("secColDisplayName", style, "Display name"),
            _sec_label("secColAddress", style, "Address"),
            _sec_label("secColDomain", style, "Domain")]
    row = 1
    _write_header(ws, row, head, style)
    row += 1
    if not rows:
        row = _sec_empty(ws, row, style, len(head),
                         _sec_label("secNone", style, "(none)"))
    for item in rows:
        _value_cell(ws, row, 1, item.get("header") or "", style, ltr=True)
        _value_cell(ws, row, 2, item.get("value") or "", style, ltr=True,
                    wrap=True)
        _value_cell(ws, row, 3, item.get("name") or "", style, wrap=True)
        _value_cell(ws, row, 4, item.get("address") or "", style, ltr=True)
        _value_cell(ws, row, 5, item.get("domain") or "", style, ltr=True)
        row += 1
    _finish_table(ws, max(row - 1, 1), len(head), style,
                  [14, 44, 28, 30, 24])
    return ws


def _write_security_links(wb, style, inspection):
    links = inspection.get("links") or {}
    anchors = links.get("anchors") or []
    plain_urls = links.get("plain_urls") or []
    ws = _sec_sheet(wb, style, "secSheetLinks", "Links and Domains")
    ncols = 3
    row = _title_block(ws, style, [
        _sec_label("secLinksTitle", style,
                   "Links extracted from the message bodies"),
        _sec_label("secLinksNote", style,
                   "Extracted offline. Destinations are written as plain "
                   "text and were never followed."),
    ], ncols)
    head = [_sec_label("secColVisibleText", style, "Visible text"),
            _sec_label("secColDestination", style, "Destination"),
            _sec_label("secColNotes", style, "Notes")]
    _write_header(ws, row, head, style)
    row += 1
    if not anchors:
        row = _sec_empty(ws, row, style, len(head),
                         _sec_label("secNoAnchors", style,
                                    "No link elements were found in the "
                                    "HTML body."))
    for anchor in anchors:
        notes = ", ".join(_sec_note(n, style)
                          for n in anchor.get("notes") or [])
        _value_cell(ws, row, 1, anchor.get("text") or "", style, wrap=True)
        _value_cell(ws, row, 2, anchor.get("href") or "", style, ltr=True,
                    wrap=True)
        _value_cell(ws, row, 3, notes, style, wrap=True)
        row += 1
    _finish_table(ws, max(row - 1, 1), len(head), style, [40, 60, 34])

    row += 2
    row = _section(ws, row, _sec_label("secPlainUrls", style,
                                       "Bare URLs in the plain-text body"),
                   style, ncols)
    if not plain_urls:
        row = _sec_empty(ws, row, style, ncols,
                         _sec_label("secNone", style, "(none)"))
    for url in plain_urls:
        _value_cell(ws, row, 1, url, style, ltr=True)
        ws.merge_cells(start_row=row, start_column=1, end_row=row,
                       end_column=ncols)
        row += 1
    return ws


def _write_security_attachments(wb, style, inspection):
    attachments = inspection.get("attachments") or []
    ws = _sec_sheet(wb, style, "secSheetAttachments", "Attachments")
    head = [_sec_label("secColFilename", style, "Filename"),
            _sec_label("secColMimeType", style, "MIME type"),
            _sec_label("secColSize", style, "Size"),
            _sec_label("secColStatus", style, "Status"),
            _sec_label("secColObservedHash", style, "Observed SHA-256"),
            _sec_label("secColNotes", style, "Notes")]
    row = 1
    _write_header(ws, row, head, style)
    row += 1
    if not attachments:
        row = _sec_empty(ws, row, style, len(head),
                         _sec_label("secNoAttachments", style,
                                    "The message carries no attachments."))
    for att in attachments:
        notes = ", ".join(_sec_note(n, style) for n in att.get("notes") or [])
        _value_cell(ws, row, 1, att.get("filename") or "", style, ltr=True)
        _value_cell(ws, row, 2, att.get("mime_type") or "", style, ltr=True)
        _value_cell(ws, row, 3, att.get("size"), style, num=True)
        _value_cell(ws, row, 4, att.get("status") or "", style, ltr=True)
        _value_cell(ws, row, 5, att.get("sha256") or "", style, ltr=True)
        _value_cell(ws, row, 6, notes, style, wrap=True)
        row += 1
    _finish_table(ws, max(row - 1, 1), len(head), style,
                  [30, 30, 12, 14, 40, 30])
    return ws


def _write_security_integrity(wb, style, inspection):
    integrity = inspection.get("integrity") or {}
    ws = _sec_sheet(wb, style, "secSheetIntegrity", "Integrity")
    ncols = 2
    row = _title_block(ws, style, [
        _sec_label("secIntegrityTitle", style,
                   "Stored EML integrity"),
        _sec_label("secIntegrityNote", style,
                   "Local SHA-256 comparison MailDaan performed itself: the "
                   "stored file against the reference hash recorded when "
                   "the message was archived."),
    ], ncols)
    labels = [
        (_sec_label("secEmlPath", style, "Archive path"), integrity.get("relpath") or ""),
        (_sec_label("secSize", style, "Size (bytes)"), integrity.get("size")),
        (_sec_label("secObservedHash", style, "Observed SHA-256"),
         integrity.get("sha256") or ""),
        (_sec_label("secReferenceHash", style, "Reference hash"),
         integrity.get("reference_hash") or ""),
        (_sec_label("secComparison", style, "Comparison"),
         _sec_category("hash_verified", style)
         if integrity.get("comparison") == "match"
         else (integrity.get("comparison") or
               _sec_category("unavailable", style))),
        (_sec_label("secStatus", style, "Status"),
         integrity.get("status") or ""),
    ]
    for label, value in labels:
        row = _kv_row(ws, row, label, value, style,
                      value_is_number=isinstance(value, int))
    if integrity.get("error"):
        row = _kv_row(ws, row, _sec_label("secPathError", style,
                                          "Path resolution"),
                      integrity.get("error"), style)
    if not inspection.get("complete"):
        row += 1
        row = _sec_empty(ws, row, style, ncols,
                         _sec_label("secIncompleteMessage", style,
                                    "The message was archived without all "
                                    "of its attachments."))
    return ws


def build_message_security_report(inspection: dict, path: str, lang: str) -> dict:
    """Create the bilingual Message Security Inspection workbook at `path`.

    One sheet per inspector tab, built from the inspection result held
    server-side. Every value is written as inert text - formulas are
    neutralized by the shared cell sanitizer and no cell is ever a
    hyperlink - so email-derived strings cannot act in Excel. The export
    adds nothing the inspector did not observe.
    """
    inspection = inspection or {}
    style = Style(lang)
    wb = Workbook()
    wb.remove(wb.active)
    _write_security_overview(wb, style, inspection)
    _write_security_headers(wb, style, inspection)
    _write_security_authentication(wb, style, inspection)
    _write_security_transport(wb, style, inspection)
    _write_security_sender(wb, style, inspection)
    _write_security_links(wb, style, inspection)
    _write_security_attachments(wb, style, inspection)
    _write_security_integrity(wb, style, inspection)
    wb.save(path)
    return {
        "path": path,
        "observations": len(inspection.get("observations") or []),
        "sheets": [ws.title for ws in wb.worksheets],
    }
