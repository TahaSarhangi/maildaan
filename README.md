# MailDaan

**MailDaan** (میل‌دان) is a free, open-source **local email archive and analysis
workstation** for Windows. It **supports Persian and English**, connects to **compatible
IMAP accounts**, downloads every accessible message and attachment into a fully local
archive, and then lets you browse, search, analyze, inspect and organize your email —
**completely offline**.

**Language:** [English](README.md) · [فارسی (Persian)](README.fa.md)

- **Developer:** Titanium — https://github.com/TahaSarhangi
- **Version:** 1.5.1
- **License:** MIT (see [LICENSE](LICENSE))

<p align="center">
  <img src="docs/screenshots/archive-en-light.png" width="860"
       alt="MailDaan archive workspace: folders, tags, message list and reading pane (English, light theme)" />
</p>
<sub><p align="center">The archive workspace — folders, tags, message list and the
reading pane — browsing a synthetic sample archive fully offline.</p></sub>

## Why MailDaan

Your email stays yours. MailDaan copies your messages into a **local archive on your own
machine** — after that, reading, searching and exporting your email needs **no internet
connection at all**. There is no cloud, no account on any third-party service.

An internet connection is required **only to download new email** from your IMAP server,
to check for application updates, and — only on machines where the Microsoft Edge WebView2
Evergreen Runtime is not yet installed — for the one-time runtime setup of the Standard
installer (the Full Offline Installer needs none). Browsing or searching an existing
archive never needs one.

## Main features

- **Complete IMAP archiving** — discovers every selectable folder (Inbox, Sent, Drafts,
  Spam, custom and nested folders) and downloads full message content, attachments and the
  original `.eml` files.
- **Multiple independent accounts** — archive several IMAP accounts side by side. Each
  account keeps its own separate archive: its own SQLite database, `.eml` files,
  attachments, folders, sync checkpoints and TLS trust settings.
- **Incremental synchronization** — IMAP `UID` + `UIDVALIDITY` checkpoints make every sync
  download only what is new. An interrupted sync resumes exactly where it stopped, and a
  failed batch never advances the checkpoint.
- **Sync with or without attachments** — download a folder's messages first and fetch their
  attachments later, on demand for one message or a whole selection at a time. MailDaan
  never auto-downloads attachments you did not ask for.
- **Built-in update manager** — the small update icon in the sidebar checks GitHub for new
  releases, lights up a badge when one is available, shows the download as a circular
  progress ring with a live percentage, verifies the installer against its published
  SHA-256 checksum, and then asks explicitly before installing: **Install now** or
  **Remind me later**. The moment you choose **Install now**, a progress card appears
  immediately — naming the version being installed and explaining that MailDaan will
  close and reopen by itself — before the installer is ever launched, and the action can
  never be triggered twice at once. The installer then runs unattended with its native
  progress window (no wizard pages to click through, Windows still asks for its normal
  permission) and MailDaan relaunches by itself as the same, non-elevated user; on
  restart it verifies the actually installed version and reports success or a clear
  failure. It never installs while a synchronization is running
  and never cancels one without your consent.
- **Clear bilingual errors** — every failure (connection, IMAP, certificate, export, …)
  is reported as a concrete, human-readable message in Persian or English instead of a
  raw technical error.
- **Intelligent offline search** — a fast SQLite FTS5 index across senders, recipients,
  subjects and bodies, with Persian character normalization (ی/ي, ک/ك, diacritics, ZWNJ),
  keyboard-layout correction (typing a Persian word on an English layout still finds it,
  and vice versa) and typo-tolerant *"Did you mean …?"* suggestions, plus date, folder and
  participant filters.
- **Bilingual dates** — message dates are shown in the **Persian Jalali** calendar with
  Persian digits in the Persian interface, and in the **Gregorian** calendar in English.
- **Professional desktop interface** — persistent sidebar, three-pane archive explorer
  (folders / message list / message detail), light and dark themes, bundled Vazirmatn font
  for the Persian UI, switchable between Persian (RTL) and English (LTR) at any time.
- **Selectable, copyable message text** — the subject, correspondents, date and body of an
  open message are ordinary selectable text: drag to select and copy with Ctrl+C (or the
  context menu) in both Persian (RTL) and English (LTR) layouts, for plain-text and
  HTML messages alike.
- **Single-message PDF/PNG export** — any open message can be saved from its toolbar as a
  **PDF** document or a **PNG** image, laid out for reading with the subject, date,
  sender, recipients (To/Cc when present) and body, including Persian, English and mixed
  right-to-left/left-to-right content. The suggested filename is built from the subject
  and date; everything renders locally, and the original `.eml` export stays available
  alongside it.
- **Customizable Excel reports** — a dedicated report dialog lets you choose the
  purpose (comprehensive, activity, contacts, domains or messages), the exact
  scope (date range, folders, direction, drafts handling and an optional
  keyword), which worksheets and columns to include, and the report language.
  Each report is a formatted workbook with an executive summary, an
  activity-by-month chart, a detailed message list, contact and email-domain
  statistics, and an attachment listing — every sheet derived from that same
  filtered scope, with Persian Jalali dates and a right-to-left layout in the
  Persian report. Reports are never generated automatically — only when you
  ask for one.
- **Interactive analytics dashboard** — a dedicated Analytics workspace turns
  the same archive into five explorations: an **Overview** of volumes and
  correspondents, **Activity &amp; Time** patterns (hourly, weekday and monthly
  rhythms), the **Communication network** (who corresponds with whom), **Conversations
  &amp; response** times (needs one resumable read of the archived conversation
  threading headers), and **Attachments** statistics. Every view shares one
  filter scope (date range, folders, direction, sender/recipient, domain,
  keyword), renders charts you can save as PNG images, and can be exported as
  a formatted Excel workbook. Every figure is computed locally from your own
  archive.
- **Local organization tools** — arrange the messages you already have: color
  **tags**, **stars**, per-message private **notes**, named **collections**, and
  **saved searches** that re-run a complete filter set in one click. All of it
  is stored in your local archive only.
- **Archive Health** — read-only diagnostics of the archive itself: overview
  counts and sizes, file availability, a reference-hash integrity check of the
  stored `.eml` files, synchronization health, a findings list with an optional
  Excel report. Nothing is ever modified — the workspace only inspects.
- **Email Security Inspector** — an offline, read-only inspection of one
  archived message: its unfolded and decoded headers, the recorded
  authentication results (**SPF**, **DKIM**, **DMARC** as the receiving server
  reported them), the transport path, a comparison of the sender headers
  (display name against the envelope), the links found in the bodies (as plain
  text, never clickable), the attachment files, and a reference-hash integrity
  check of the stored `.eml`. The result can be exported as an Excel report.
  The inspector analyzes what the message itself says — it does **not** connect
  to the internet and does **not** detect malware.
- **Contacts &amp; Organizations** — a directory of everyone you correspond with,
  with per-contact profiles (volumes, response behavior, tags, notes), and a
  hand-maintained directory of **organizations** built from their own domains
  and explicitly associated contact addresses. A shared public email provider
  (Gmail and the like) never expands an organization to that provider's other
  users — only the addresses you explicitly associate are members.
- **Topic &amp; Market Insights** — define your own **topics** (keyword sets with
  ANY/ALL matching over subjects and bodies, included and excluded keywords),
  then read exact per-topic statistics: message counts, timelines, direction,
  top contacts, top domains and the explicitly associated organizations, with
  an exact drill-down into the matching messages. A one-time, resumable
  **term-index** build (clearly stated when pending) then powers **Word &amp;
  Phrase Frequency** rankings that drill into the exact messages carrying each
  term, and a **Compare** view of the overlap between two or more topics. Topic
  statistics and term rankings can be exported as an Excel workbook.
- **Optional application password** — protect entry into MailDaan with a password stored
  as an **Argon2id hash** (never in plaintext). This is an application-level access lock
  only — it does **not** encrypt the archive, and there is deliberately no password-reset
  bypass.
- **Private by design** — your archive lives in `%LOCALAPPDATA%\MailDaan`, never inside the
  application folder. Your IMAP password is kept in memory **only** for the active
  synchronization and is never written to disk. Every analysis, report and
  inspection runs locally on your own machine; nothing about your email ever
  leaves it.

## Windows compatibility

- **Windows 10 (version 1809 or later)** or **Windows 11**, **64-bit (x64) only**
- The **Microsoft Edge WebView2 Evergreen Runtime** (free, from Microsoft) must be
  available. It is preinstalled on Windows 11 and delivered to Windows 10 through
  Windows Update, so most machines already have it. When it is missing, setup
  installs it automatically — either from the embedded official Microsoft
  bootstrapper (Standard installer, one-time download) or from the embedded official
  Microsoft Standalone Installer (Full Offline installer, no download at all).
- The Microsoft .NET Framework 4.6.2 runtime used by the desktop window is already part of
  every supported Windows 10/11 build; the installer verifies this and reports a clear
  error if it is ever genuinely missing.

## Two installers: Standard and Full Offline

MailDaan 1.5.1 ships as **two variants of the same installer**, both signed by the
same App ID and installing to the same location, so both are interchangeable updates
of each other:

### Standard installer (recommended) — `MailDaan-Setup-1.5.1.exe`

- About **17 MB** — the application itself, plus the tiny official Microsoft Edge
  WebView2 Evergreen Bootstrapper (~2 MB) embedded for the one-time runtime install.
- Downloads nothing and needs **no internet connection at all** when the Evergreen
  Runtime is already present (which is the case on Windows 11 and most Windows 10
  machines, or after any previous MailDaan 1.4.4+ setup).
- Only when the runtime is genuinely missing, setup runs the embedded Microsoft
  bootstrapper with your permission and it downloads the matching Evergreen Runtime
  from Microsoft. If you have no internet connection at all, it says so clearly,
  changes nothing, and points you to the Full Offline Installer below.

### Full Offline Installer — `MailDaan-Setup-1.5.1-offline.zip`

- A ZIP archive (~296 MB) containing `MailDaan-Setup-1.5.1-offline.exe`, its
  `MailDaan-Setup-1.5.1-offline.exe.sha256` checksum and `OFFLINE-INSTALL.txt`
  with short instructions.
- For machines with **no internet connection or a restricted network**: it embeds
  the official Microsoft Edge WebView2 Evergreen Standalone Installer (~280 MB),
  so it installs the runtime and the application with **no download whatsoever**.

Both variants contain the complete application: Python runtime, all native
dependencies, UI assets, Vazirmatn fonts, icons and localizations; both install to
`Program Files`, create Start Menu shortcuts, offer an optional desktop shortcut,
register a standard uninstaller, and **never touch** your archive data. The Evergreen
Runtime installed by setup is a *shared* Microsoft component (like the one Windows
Update delivers) and is deliberately **not** removed by MailDaan's uninstaller.

## Screenshots

All screens show MailDaan 1.5.1 live, browsing a **synthetic sample archive** (fictional
sample data — no real messages, accounts or people). The same workspaces in the Persian
(RTL) interface are shown in [README.fa.md](README.fa.md).

<table>
  <tr>
    <td width="33%" align="center" valign="bottom">
      <a href="docs/screenshots/message-en-light.png"><img src="docs/screenshots/message-en-light.png" width="100%" alt="Message detail"/></a>
      <sub>Message detail</sub>
    </td>
    <td width="33%" align="center" valign="bottom">
      <a href="docs/screenshots/security-en-light.png"><img src="docs/screenshots/security-en-light.png" width="100%" alt="Email Security Inspector"/></a>
      <sub>Email Security Inspector</sub>
    </td>
    <td width="33%" align="center" valign="bottom">
      <a href="docs/screenshots/analytics-activity-en-light.png"><img src="docs/screenshots/analytics-activity-en-light.png" width="100%" alt="Analytics — activity and time"/></a>
      <sub>Analytics — activity &amp; time</sub>
    </td>
  </tr>
  <tr>
    <td width="33%" align="center" valign="bottom">
      <a href="docs/screenshots/analytics-network-en-light.png"><img src="docs/screenshots/analytics-network-en-light.png" width="100%" alt="Analytics — communication network"/></a>
      <sub>Analytics — network</sub>
    </td>
    <td width="33%" align="center" valign="bottom">
      <a href="docs/screenshots/topics-en-light.png"><img src="docs/screenshots/topics-en-light.png" width="100%" alt="Topic &amp; Market Insights"/></a>
      <sub>Topic &amp; Market Insights</sub>
    </td>
    <td width="33%" align="center" valign="bottom">
      <a href="docs/screenshots/contacts-en-light.png"><img src="docs/screenshots/contacts-en-light.png" width="100%" alt="Contacts &amp; Organizations"/></a>
      <sub>Contacts &amp; Organizations</sub>
    </td>
  </tr>
  <tr>
    <td width="33%" align="center" valign="bottom">
      <a href="docs/screenshots/health-en-light.png"><img src="docs/screenshots/health-en-light.png" width="100%" alt="Archive Health diagnostics"/></a>
      <sub>Archive Health</sub>
    </td>
    <td width="33%" align="center" valign="bottom">
      <a href="docs/screenshots/archive-en-dark.png"><img src="docs/screenshots/archive-en-dark.png" width="100%" alt="Archive workspace in the dark theme"/></a>
      <sub>Archive — dark theme</sub>
    </td>
    <td width="33%"></td>
  </tr>
</table>


## Download and install

1. Download **`MailDaan-Setup-1.5.1.exe`** (Standard, recommended) from the
   [Releases](https://github.com/TahaSarhangi/maildaan/releases) page — or, for a machine
   with no internet connection, **`MailDaan-Setup-1.5.1-offline.zip`** (Full Offline
   Installer) and unpack it. Verify the download anytime against the published
   `MailDaan-Setup-1.5.1.exe.sha256` checksum file (the offline archive carries its own
   checksum inside).
2. Run it. On a machine where the Microsoft Edge WebView2 Evergreen Runtime is not yet
   installed, setup installs it for you: the Standard variant downloads it from Microsoft
   once, the Full Offline variant installs it from its embedded Microsoft installer.
3. Launch **MailDaan** from the Start Menu (an optional desktop shortcut is offered).

Your archive is stored separately in `%LOCALAPPDATA%\MailDaan` and survives updates and
uninstallations.

## Basic usage

1. **Choose your language** on first launch (Persian or English; switchable later at any
   time from the sidebar).
2. **Add your email account** — IMAP server (for example `imap.gmail.com`), port
   (default `993`, IMAP over TLS), email address and password. The password is used only
   for that synchronization and is never stored.
   *(For Gmail: if your account uses 2-Step Verification, generate an app password in your
   Google Account security settings. If IMAP access is not enabled, you may need to turn it
   on in Gmail settings.)*
3. **Synchronize** — the first sync downloads every accessible folder. Progress, speed and
   estimated time are shown in the application window. You can cancel at any time;
   completed downloads are kept and the next sync resumes from the checkpoint.
4. **Browse offline** — open folders, read messages, view and save attachments, or save the
   original `.eml` file.
5. **Search** — type a name, subject or any text. Persian/English keyboard-layout mistakes
   and most typos are still found, with *"Did you mean …?"* suggestions.
6. **Explore the archive** (optional) — the sidebar workspaces all work offline on what
   you have already archived: **Analytics** volumes and conversation patterns,
   **Contacts &amp; Organizations** directories and profiles, **Topic &amp; Market Insights**
   with your own topic definitions and word/phrase rankings, and **Archive Health**
   diagnostics. From an open message, the toolbar also opens the **Email Security
   Inspector** for an offline inspection of that one message.
7. **Organize** (optional) — tag, star or note any message, group messages into
   collections, and save a filter set as a saved search that re-runs in one click.
8. **Create an Excel report** (optional) — open the report dialog, pick the purpose and
   scope (dates, folders, direction, drafts, keyword) and the sheets you want, and
   generate a formatted bilingual workbook with summaries, charts and statistics.

## What's new in 1.5.1

MailDaan 1.5.1 is a quality release for the 1.5.0 analysis workstation: all
workspaces and features stay exactly as they are, while the calendar, the
communication network graph, the Persian interface and the term-index storage
get measured corrections.

- **A shared bilingual date picker** — every date range in the application (the
  archive filter, the analytics and topics filters, the contact and
  conversation reports, the export dialogs) now uses one MailDaan calendar
  control instead of the browser's native date input. In Persian it is a real
  **Jalali** calendar (Persian month names, Persian digits, Saturday-first
  week); in English it is a Gregorian one. The chosen date always travels to
  the archive as the same unambiguous ISO value, and the analytics timeline
  aggregates by the real Jalali calendar in Persian and by the Gregorian
  calendar in English, so a month bucket is the month you actually see.
- **A deterministic communication network** — the *who corresponds with whom*
  graph now uses a fixed radial layout with readable vertex spacing and a
  zoom that fits the panel (the previous graph could clip its outer ring), and
  it stays laid out the same way every time it is opened.
- **Complete Persian and English localization** — 27 interface strings that
  still fell back to English inside the Persian interface (period-comparison
  headers, the contacts and organization editor, parts of the topics and
  security tables and more) are now translated, and the term-index dialogs no
  longer mix English words into a Persian sentence.
- **Honest term-index storage** — building the term index asks first and shows
  the storage it will need, estimated from this account's own pending text
  (about 8 KB per KB of archived text; the exact figure depends on the
  archive). The workspace reports the exact row count of the index, and a
  **Remove index data** action removes the derived index and reports the real
  database file size before and after. Archives from 1.5.0 keep working: their
  index is moved to the compact layout once, automatically, the first time the
  Topics workspace opens it, with identical ranking results.

Everything in 1.5.1 preserves your data: messages, `.eml` files, attachments,
accounts, topics, tags, notes, collections, saved searches and settings carry
over untouched, and the installer architecture is unchanged from 1.5.0 — the
Standard installer, the Full Offline variant and the built-in update manager
all work exactly as before.

## What's new in 1.5.0

MailDaan 1.5.0 grows from an offline archive into a complete offline analysis
workstation — six new workspaces, all of them running locally on the archive you
already have:

- **Interactive email analytics dashboard** — a new **Analytics** workspace with five
  explorations sharing one filter scope (date range, folders, direction,
  sender/recipient, domain, keyword): **Overview** (volumes, correspondents, an
  activity timeline with a selectable bucket size), **Activity &amp; Time** (hourly,
  weekday and monthly rhythms, with a period comparison), the **Communication
  network** of who corresponds with whom, **Conversations &amp; response** times, and
  **Attachments** statistics. Charts can be saved as PNG images and every view can be
  exported as a formatted Excel workbook. The conversation figures need one
  resumable read of the archived threading headers — the workspace says so openly
  while it is pending, and an interrupted read continues exactly where it stopped.
- **Local email organization tools** — color **tags**, **stars**, per-message private
  **notes**, named **collections** and **saved searches** for the whole archive.
- **Archive Health** — read-only diagnostics of the archive itself: overview counts
  and sizes, file availability, reference-hash integrity verification of the stored
  `.eml` files, synchronization health and a detailed findings list, with an
  optional Excel report. The workspace inspects — it never modifies anything.
- **Email Security Inspector** — an offline inspection of a single archived message:
  unfolded and decoded headers, the recorded **SPF**, **DKIM** and **DMARC** results
  exactly as the receiving server recorded them, the transport path, a comparison of
  the sender headers, the links found in the bodies shown as plain text (never
  clickable), the attachments, and an integrity check of the stored `.eml` against
  its reference hash — exportable as an Excel report. The inspector is an offline
  reading aid; it does **not** connect to the internet and does **not** detect
  malware.
- **Contacts &amp; Organization intelligence** — a contacts directory with per-contact
  profiles (volumes, response behavior, tags, notes, first/last contact), plus a
  hand-maintained directory of **organizations** built from their own domains and
  explicitly associated addresses. A shared public provider (Gmail and the like)
  never expands an organization to that provider's unrelated users: only the
  addresses you explicitly associate are members through it.
- **Topic &amp; Market Insights** — define your own **topics** with keyword sets
  (ANY/ALL matching over subject and body, included and excluded keywords) and read
  exact per-topic statistics (counts, timeline, direction, top contacts, top
  domains, the associated organization) with exact drill-downs into the matching
  messages. A one-time, resumable **term index** powers the **Word &amp; Phrase
  Frequency** rankings and a **Compare** view of the exact overlap between topics;
  both are exportable as an Excel workbook. The workspace always states honestly
  when the index does not yet cover the whole archive, so a figure is never shown
  as complete when it is not.

Everything in 1.5.0 is additive: your messages, `.eml` files, attachments, accounts,
sync checkpoints and settings carry over untouched, and browsing, searching and
exporting stay completely offline. The installer architecture is unchanged from
1.4.4 — the small Standard installer, the Full Offline variant, and the built-in
update manager all work exactly as before.

## What's new in 1.4.4

- **A dramatically smaller installer** — MailDaan 1.4.3 shipped one 324 MB setup file
  because it embedded a complete private copy of the Microsoft Edge WebView2 Runtime
  inside the application folder. MailDaan 1.4.4 instead runs on the **Microsoft Edge
  WebView2 Evergreen Runtime**: the free, Microsoft-maintained runtime already
  preinstalled on Windows 11 and delivered to Windows 10 through Windows Update. The
  Standard installer is now **about 17 MB — 95% smaller** — and your installed
  MailDaan now takes up about 35 MB of disk space instead of over 1 GB.
- **Two installers instead of one** — the **Standard installer** (`MailDaan-Setup-1.4.4.exe`,
  recommended) works offline whenever the Evergreen Runtime is already present and, when it
  is missing, downloads it once from Microsoft using the embedded official bootstrapper.
  The **Full Offline Installer** (`MailDaan-Setup-1.4.4-offline.zip`) is for machines with
  no internet connection or a restricted network: it embeds Microsoft's official Standalone
  Installer and needs no download at any point. Both install to the same location with the
  same settings and user data, a missing runtime is always reported with clear guidance,
  and an interrupted or failed setup never damages an existing installation. Existing
  users update through the same built-in update manager as before.
- **No legacy engine fallback** — if no usable WebView2 runtime can be found, MailDaan now
  refuses to start and says so in Persian and English, instead of silently opening a
  broken window on the deprecated MSHTML (Internet Explorer) engine. The Evergreen
  Runtime is a shared Microsoft component; uninstalling MailDaan intentionally leaves it
  in place for other applications, exactly as Microsoft's own products do.

## What's new in 1.4.3

- **Seamless in-app updates** — after approving an update, the installation could not
  complete itself without further clicks: MailDaan handed the verified installer to
  Windows without arguments, so Inno Setup always showed its full wizard and the update
  could never finish without clicking *Next*, *Install* and *Finish*, then launching
  MailDaan again by hand. The hand-off now starts the installer unattended (`/SILENT`,
  `/SUPPRESSMSGBOXES`, `/SP-`, `/NORESTART`), so only the native progress window appears
  and no interaction is needed; Windows still asks for its normal permission and nothing
  security-relevant is bypassed. The installer is started through the shell's plain *open*
  verb rather than an explicit *run as administrator*, so Windows elevates it the same way
  a double-click does and the installer can relaunch MailDaan as the ordinary desktop
  user — never elevated, never pointed at another account's data. MailDaan now refuses to
  run a second time in the same session, so the relaunch can never open a duplicate
  window. On restart, the actually installed version is verified first: success is
  announced only on an exact match, and a cancelled, declined or failed install is now
  reported as a clear localized error instead of silence, with the verified installer
  kept ready for a retry.
- **Fixed the language-selection flash at startup** — on an installation where a language
  had already been chosen, the first-run language screen was still painted for about a
  second on every launch, because it was the only screen in the interface not hidden by
  default and nothing removed it until the startup sequence finished loading settings.
  The screen and the surrounding window frame are now hidden until startup has applied
  the saved language and theme, so a returning user goes straight into the prepared
  interface in one step; a genuine first run still shows the language selection exactly
  as before. *(Upgrading from 1.4.2 to 1.4.3 itself still runs the old, interactive
  updater one last time, because 1.4.2 cannot pass the new unattended parameters —
  updates from 1.4.3 onward are designed to install without further interaction.)*

## What's new in 1.4.2

- **Correct PDF image export** — the file produced by *Save as PDF* was severely
  distorted in every PDF reader. The embedded image declared the PNG row predictor,
  but its rows were written unfiltered, so readers applied an inverse PNG-Sub
  transform to already-correct pixels and smeared every page — horizontal
  distortion, repeated gray gradients and wrong colors, in Persian, English and
  mixed content alike. The image data is now written as plain, tightly packed RGB
  rows compressed with Flate and no predictor at all, so every page renders
  exactly as MailDaan drew it, on single-page and multi-page exports.
- **Language preference is preserved** — on some installations the
  language-selection dialog reappeared on every start even though a language had
  already been chosen. The application writes its settings with a
  load → modify → save sequence, and several interface actions (the background
  update check, adding or selecting an account, …) can run that same sequence at
  the very moment the language is chosen, each on its own thread; whichever
  writer finished last silently overwrote the other's change and the stored
  language disappeared, while accounts, archives and every other preference
  remained intact. Every settings change is now applied atomically from the
  file's current contents under a single lock, so a concurrent action can never
  revert another one — the chosen language survives restarts, Windows restarts
  and upgrades. Manual language switching is unchanged, and a valid stored
  preference is never overwritten with defaults.

## What's new in 1.4.1

- **Immediate feedback when installing an update** — after choosing **Install now**, a
  progress card appears instantly showing the version being installed and explaining that
  MailDaan closes and reopens by itself, instead of the window simply freezing until the
  Windows permission prompt appears. The install action can no longer be triggered twice
  at the same time, and if the installer cannot be started (or its permission prompt is
  declined) the application stays open, returns to a usable state, and reports the
  failure in Persian or English — never silently claiming success.
- **Selectable, copyable text in the message viewer** — the subject, sender and
  recipients, date and body of an open message are now ordinary selectable text. Drag to
  select and copy with Ctrl+C or the context menu, for plain-text and HTML messages, in
  Persian (right-to-left), English (left-to-right) and mixed content. This change does
  not affect message-list selection (click, Ctrl-click, Shift-click, checkbox mode) or
  any other control.
- **Save a single message as PDF or PNG** — the open message view now offers **Save as
  PDF** and **Save as PNG** next to the existing `.eml` export. Both produce a readable
  rendering of that one message — subject, date, sender, recipients (To/Cc when present)
  and body — including Persian, English and mixed right-to-left/left-to-right text, with
  a suggested filename built from the subject and date. Everything is rendered locally on
  your own machine.

## What's new in 1.4.0

- **Flexible account removal** — removing an account now offers two clear options. *Remove
  Account* unregisters the account while keeping its local archive (database, `.eml` files,
  attachments) on your computer; the archive is reattached automatically when you add the
  same mailbox again. *Remove Account and All Local Data* additionally deletes the
  account's archive directory from this computer after a second confirmation — the mail
  server is never touched. Removal is blocked while the account is synchronizing.
- **Confirmation before cancelling a synchronization** — cancelling a running
  synchronization now asks first ("Are you sure you want to cancel email synchronization?"
  / "آیا مطمئن هستید که می‌خواهید فرایند همگام‌سازی ایمیل‌ها را لغو کنید؟"), so an
  accidental click never interrupts a long download. Downloaded messages are still kept
  and the next sync resumes from the checkpoint.
- **Close button on the update dialog** — the "you are running the latest version" dialog
  now has its own **Close** button next to *Check Again*, so it no longer has to be
  dismissed through the window.
- **Delete messages from the local archive** — select one or more emails (checkbox mode,
  Ctrl-click, Shift-click for a range, *Select all* / *Clear selection*) and delete them
  from the local archive with a single confirmation. The copies on the mail server are
  never affected, and removed messages are not silently downloaded again by an ordinary
  synchronization. Deleting from a folder view removes only that folder's copy; a message
  that also exists in another folder stays there untouched.
- **More reliable synchronization** — a single broken message can no longer stall or
  partially fail a whole synchronization: failing messages are isolated, retried once in
  the same run when the problem is transient, and otherwise recorded for the next sync
  while all remaining messages keep downloading. The resume checkpoint now advances over
  every message actually completed, so the next synchronization never re-downloads
  successful messages and never skips failed ones.
- **Fixed very long or Persian attachment filenames** — some senders embed a raw
  percent-encoded filename (for example `%D8%A7%DB%8C...`) instead of a properly encoded
  one; the archive kept the unreadable text and, with very long names, could exceed the
  Windows path limit and fail the whole message. Attachment payloads are now stored under
  short deterministic names while the original readable name is kept and used when you
  save the file, and an unreadable single attachment no longer discards the message or the
  other attachments.
- **Clearer end-of-sync report** — the synchronization report now distinguishes new
  messages, already-archived (deduplicated) messages, failed or incomplete messages,
  failed or pending attachments, and messages skipped because they were deleted locally —
  together with a capped, sanitized per-message list of what still needs another
  synchronization.

## What's new in 1.3.1

- **Fixed the updater's installer launch and application relaunch** — the update manager
  now uses the Windows shell to start the verified installer with proper UAC elevation
  (`ShellExecuteW("runas")`). The previous `subprocess.Popen` call could not trigger the
  elevation prompt, causing the application to close without installing anything. MailDaan
  now closes cleanly, the installer runs elevated and detached from the shell, and the
  application restarts automatically after installation completes.
- **One-time bilingual update-success confirmation** — after the restarted application
  verifies that its installed version matches the version handed to the installer, it
  displays a single confirmation dialog ("Update Complete" / "بروزرسانی کامل شد") in the
  active UI language. The record is cleared immediately so the notice can never appear
  more than once. A cancelled or failed installation, or a restart into a different
  version, stays silent — the application never claims success falsely.
- **Application version in the footer** — the current version number now appears in the
  window footer ("Version 1.3.1" / "نسخه ۱.۳.۱"), using Latin digits in the English UI
  and Persian digits in the Persian UI.

## What's new in 1.3.0

- **Professional configurable Excel reports** — purpose presets, exact scope
  selection (date range, folders, direction, drafts, keyword), per-worksheet and
  per-column toggles, and a live scope summary with the matching message count.
- **Management summaries and correspondence analysis** — executive-summary
  metrics (totals, incoming/outgoing/drafts, unique correspondents and domains,
  attachment volume, first/last message), activity-by-month charts, and most
  active contacts and domains.
- **Contact and email-domain statistics** — per-contact incoming/outgoing counts,
  activity dates, and separate reporting of custom domains and public email
  providers.
- **Corrected incoming/outgoing metrics** — direction is derived from the
  account's own addresses and aliases, drafts are their own category, and the
  account itself is excluded from correspondent and domain rankings while
  colleagues on the same domain remain included.
- **Jalali dates in Persian reports** — Persian month labels, localized chart
  legends and right-to-left worksheets; English reports stay Gregorian and
  left-to-right.
- **Professional spreadsheet layouts** — frozen header rows with working
  autofilters, locale-aware fonts, and human-readable attachment sizes.
- **Improved placeholders and localized progress timers** — every form
  placeholder and hint now follows the active language, and sync progress,
  elapsed and remaining time are displayed with locale-aware formatting and
  Persian digits in the Persian interface.

## Run from source

```bat
git clone https://github.com/TahaSarhangi/maildaan.git
cd maildaan
python -m pip install -r requirements.txt
run-dev.bat
```

Requires Python 3.11+ on Windows. To build the executable and the Standard installer,
run `build.bat` then `build-installer.bat` (or `build-installer.bat -Variant offline`
for the Full Offline Installer; see [the two installer variants](#two-installers-standard-and-full-offline)
above and `installer/prerequisites/README.txt`).

## Voluntary support

MailDaan is free and open-source software, and it stays free. Voluntary
contributions help support ongoing development, maintenance and improvement.

- **Tether (USDT)** — network **TRON (TRC20)**:
  `TCHvoBFzDT2wCZPoCwQ5bHzUUXXXye57sp`

Send USDT **only** through the TRON (TRC20) network. Transfers sent through any
other network cannot be received and may be permanently lost.

The full funding page — with a copy-address button and a QR code — lives at
<https://tahasarhangi.github.io/projects/maildaan/#funding-heading>.

## Third-party licenses and attribution

MailDaan is licensed under the **MIT License** — see [LICENSE](LICENSE).

- **Vazirmatn font** — Copyright © 2015 Saber Rastikerdar and contributors, licensed under
  the SIL Open Font License 1.1 (see [third-party-licenses](third-party-licenses)).
- **IMAPClient** — BSD 3-Clause · **openpyxl** — MIT · **pywebview** — BSD 3-Clause ·
  **argon2-cffi** — MIT · **RapidFuzz** — MIT.
- **Microsoft Edge WebView2 Evergreen Runtime** — a free Microsoft redistributable. Setup
  embeds Microsoft's official Evergreen Bootstrapper and/or Standalone Installer and runs
  them to install the shared system runtime when it is missing, under Microsoft's license
  terms (<https://learn.microsoft.com/microsoft-edge/webview2/>). The official .NET Framework
  offline redistributable may also be embedded; see `installer/PREREQUISITES.txt`.

---

**MailDaan** — free, open-source bilingual offline email archiving and exploration for
Windows. **Developed by Titanium** — https://github.com/TahaSarhangi