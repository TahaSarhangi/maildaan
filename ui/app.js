/* MailDaan — bilingual desktop frontend controller (vanilla JS) */

const PAGE_SIZE = 50;

const FOLDER_ICONS = {
  Inbox: "inbox", Sent: "send", Drafts: "edit", Trash: "trash",
  Junk: "spam", Spam: "spam", Archive: "archive", "All Mail": "mail",
  Important: "star", Starred: "star", Flagged: "star", Outbox: "send",
};

const state = {
  lang: "en",
  locale: {},
  theme: "light",
  accounts: [],
  activeAccountId: null,
  view: "language",
  accountMode: "add",          // 'first' (wizard) | 'add'
  syncRunning: false,
  syncAccountId: null,
  syncReport: null,
  pendingReport: null,
  pendingSwitchId: null,
  attachMode: "with",
  filters: { search: "", folder_id: null, date_from: null, date_to: null, party: "" },
  sort: "newest",
  page: 1,
  total: 0,
  folderDisplay: {},
  busy: false,
  lockEnabled: false,
  appPwMode: "enable",         // 'enable' | 'change'
  languageChosen: false,
  searchSeq: 0,
  openMessageId: null,
  // Multi-selection in the message list. `ids` are the selected message ids
  // of the current filter scope; `mode` shows the checkboxes. Selection is
  // reset whenever the account, folder, search or filters change so it can
  // never silently follow the user into another scope.
  selection: { mode: false, ids: new Set(), lastAnchor: null, scope: "" },
  update: {
    status: "idle",        // idle | checking | uptodate | available | downloading | ready | error
    version: "",
    notes: "",
    percent: 0,
    error: "",
    popoverOpen: false,
    installPrompted: false, // one "install now / later" prompt per completed download
    installing: false,     // a hand-off to the installer is in progress
  },
  pendingUpdateVersion: null, // version recorded when the installer was started
  analytics: null,            // analytics workspace state (see anState())
  contacts: null,             // Contacts & Organizations workspace state (coState())
  // Local organization (tags, starred, notes, saved searches, collections).
  // Per account: reset wholesale on every account switch. `filter` is the
  // organization filter that combines with the archive filters; `searchOverride`
  // holds the part of an executed saved search that the archive controls
  // cannot express (multi-folder, direction, drafts).
  org: freshOrgState(),
  // Archive Health workspace state (see freshHealthState()). Per account:
  // reset wholesale on every account switch, and a running scan is
  // cancelled by the backend before the switch completes.
  health: freshHealthState(),
};

/* ------------------------------------------------------------------ helpers */

function esc(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#039;");
}

function icon(name) {
  return '<svg class="ic"><use href="#i-' + name + '"/></svg>';
}

function toDigits(text) {
  if (state.lang !== "fa") return String(text);
  const map = "۰۱۲۳۴۵۶۷۸۹";
  return String(text).replace(/[0-9]/g, (d) => map[+d]);
}

function t(path, fallback) {
  const parts = path.split(".");
  let node = state.locale;
  for (const p of parts) {
    if (node && Object.prototype.hasOwnProperty.call(node, p)) node = node[p];
    else return fallback != null ? fallback : path;
  }
  return node;
}

function parseUtcDate(value) {
  // storage.py keeps email dates as 'YYYY-MM-DD HH:MM:SS' in UTC; make the
  // offset explicit so the string is never read as local time.
  const s = String(value).trim().replace(" ", "T");
  const date = new Date(/[Zz]|[+-]\d{2}:?\d{2}$/.test(s) ? s : s + "Z");
  return isNaN(date.getTime()) ? null : date;
}

let _dateFormatter = null;
let _dateFormatterLang = null;

function formatDate(value) {
  if (!value) return "—";
  const date = parseUtcDate(value);
  if (!date) return toDigits(value);   // unknown format: show the raw value
  try {
    if (_dateFormatterLang !== state.lang) {
      _dateFormatterLang = state.lang;
      _dateFormatter = state.lang === "fa"
        ? new Intl.DateTimeFormat("fa-IR", {
            calendar: "persian", numberingSystem: "arabext",
            year: "numeric", month: "long", day: "numeric",
            hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "UTC",
          })
        : new Intl.DateTimeFormat("en-CA", {
            calendar: "gregory", numberingSystem: "latn",
            year: "numeric", month: "2-digit", day: "2-digit",
            hour: "2-digit", minute: "2-digit", second: "2-digit",
            hour12: false, timeZone: "UTC",
          });
    }
    return _dateFormatter.format(date);
  } catch (e) {
    return toDigits(value);
  }
}

/* Centralized locale-aware duration rendering. Durations are always shown
   as MM:SS (HH:MM:SS once an hour has elapsed); Latin or Persian digits
   follow the active interface language. The numeric value is never altered
   — this is display formatting only. */
function formatDuration(seconds) {
  seconds = Math.max(0, Math.round(seconds || 0));
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  const pad = (n) => String(n).padStart(2, "0");
  const text = h > 0
    ? pad(h) + ":" + pad(m) + ":" + pad(s)
    : pad(m) + ":" + pad(s);
  return toDigits(text);
}

function api() {
  return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
}

function $(id) { return document.getElementById(id); }

function activeAccount() {
  return state.accounts.find((a) => a.id === state.activeAccountId) || null;
}

/* ------------------------------------------------------------------ routing */

const VIEW_TITLES = {
  archive: "nav.archive", sync: "nav.syncEmails", settings: "nav.settings",
  analytics: "nav.analytics", account: "accounts.add", language: "appName",
  health: "nav.health", messageSecurity: "security.screenTitle",
  contacts: "nav.contacts", topics: "nav.topics",
};

function show(view, opts) {
  opts = opts || {};
  // Leaving a charting view retires its charts: the instances are
  // disposed (no hidden canvases or resize listeners) and rebuilt from the
  // stored payload on return.
  if (state.view === "analytics" && view !== "analytics")
    disposeAnalyticsCharts();
  if (state.view === "contacts" && view !== "contacts") {
    disposeContactsCharts();
    const co = state.contacts;
    if (co && co.threadsPoll) { clearTimeout(co.threadsPoll); co.threadsPoll = null; }
  }
  if (state.view === "topics" && view !== "topics") {
    disposeTopicsCharts();
    const tp = state.topics;
    if (tp && tp.poll) { clearTimeout(tp.poll); tp.poll = null; }
  }
  state.view = view;
  for (const el of document.querySelectorAll("#content > section")) el.classList.add("hidden");
  const target = $("screen" + view.charAt(0).toUpperCase() + view.slice(1));
  if (target) target.classList.remove("hidden");
  const chrome = view !== "language" && opts.chrome !== false;
  $("sidebar").classList.toggle("hidden", !chrome);
  $("topbar").classList.toggle("hidden", !chrome);
  $("appFooter").classList.toggle("hidden", !chrome);
  updateNav();
  updateTopbar();
}

function updateNav() {
  $("navArchive").classList.toggle("active", state.view === "archive");
  $("navAnalytics").classList.toggle("active", state.view === "analytics");
  $("navContacts").classList.toggle("active", state.view === "contacts");
  $("navTopics").classList.toggle("active", state.view === "topics");
  $("navSync").classList.toggle("active", state.view === "sync");
  $("navHealth").classList.toggle("active", state.view === "health");
  $("navSettings").classList.toggle("active", state.view === "settings");
}

function updateTopbar() {
  const key = VIEW_TITLES[state.view] || "appName";
  $("pageTitle").textContent = t(key, "MailDaan");
  const account = activeAccount();
  $("topbarAccount").classList.toggle("hidden", !account);
  $("topbarAccountName").textContent = account ? (account.display_name || account.email) : "";
  $("btnExport").classList.toggle("hidden", state.view !== "archive");
}

function goArchive() {
  show("archive");
  loadFolders();
  loadOrganization();
  loadMessages();
  renderDetailEmpty();
  renderDrillBar();
}

// Reset the archive's own filter controls without touching the analytics
// state. Used when a drill-down takes over the message list.
function resetArchiveControls() {
  state.filters = { search: "", folder_id: null, date_from: null, date_to: null, party: "" };
  const ff = $("filterFrom"), ft = $("filterTo"), fp = $("filterParty"), fl = $("filterFolder");
  if (ff) ff.value = "";
  if (ft) ft.value = "";
  if (fp) fp.value = "";
  if (fl) fl.value = "";
  const box = $("searchBox");
  if (box) box.value = "";
  const panel = $("filterPanel");
  if (panel) panel.classList.add("hidden");
  state.page = 1;
  resetSelection();
  // An analytics drill-down replaces the filter set entirely, so the
  // organization filter and any executed saved search are retired too.
  state.org.filter = null;
  state.org.searchOverride = null;
  state.org.activeSearchId = null;
  renderOrgSidebar();
  renderOrgFilterBar();
}

/* ------------------------------------------------------------------ language */

async function loadLocale(lang) {
  try {
    const resp = await fetch("locales/" + lang + ".json", { cache: "no-store" });
    state.locale = await resp.json();
  } catch (e) {
    state.locale = {};
  }
  // The shared date picker is a separate module without access to this
  // closure: push the active language and locale to it so its calendar
  // (Persian or Gregorian) always follows the interface language, not the
  // operating system or WebView2 locale.
  if (window.MDPicker) MDPicker.setLocale(state.lang, state.locale);
}

function applyTranslations() {
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const key = el.getAttribute("data-i18n");
    el.textContent = t(key, el.textContent);
  });
  document.querySelectorAll("[data-i18n-ph]").forEach((el) => {
    const key = el.getAttribute("data-i18n-ph");
    el.placeholder = t(key, el.placeholder);
  });
  document.querySelectorAll("[data-i18n-title]").forEach((el) => {
    const key = el.getAttribute("data-i18n-title");
    el.title = t(key, el.title);
  });
  document.documentElement.lang = state.lang;
  document.body.dir = state.lang === "fa" ? "rtl" : "ltr";
  document.title = t("appName", "MailDaan");
  renderFooterVersion();
}

/* The footer shows the running application version next to the copyright:
   Latin digits in English, Persian digits in Persian. It stays empty until
   the backend reports the version during bootstrap. */
function renderFooterVersion() {
  const el = $("footerVersion");
  if (!el) return;
  const version = appVersionDisplay();
  el.textContent = version
    ? t("version", "Version") + " " + toDigits(version)
    : "";
}

function updateThemeButton() {
  const isDark = state.theme === "dark";
  $("themeIcon").setAttribute("href", isDark ? "#i-sun" : "#i-moon");
  $("themeLabel").textContent = t(isDark ? "theme.light" : "theme.dark", isDark ? "Light" : "Dark");
}

function updateLangButton() {
  $("langLabel").textContent = state.lang === "fa" ? "English" : "فارسی";
}

async function applyLanguage(lang) {
  state.lang = lang;
  await loadLocale(lang);
  state.folderDisplay = (state.locale.folders && state.locale.folders.map) || {};
  applyTranslations();
  // Date fields re-render in the new calendar while keeping the same
  // underlying ISO value, so a selected date survives a language switch.
  if (window.MDPicker) MDPicker.refreshAll();
  updateThemeButton();
  updateLangButton();
  renderAccounts();
  if (state.view === "archive") {
    loadFolders();
    loadMessages();
    // Re-render an already-open message so its date follows the new calendar.
    if (state.openMessageId != null) openMessage(state.openMessageId);
    renderDrillBar();
  }
  if (state.view === "sync") renderSyncScreen();
  if (state.view === "health") {
    // The workspace keeps its scan results; only the labels re-render.
    loadHealthOverview();
    loadHealthFindings();
  }
  if (state.view === "messageSecurity" && securityInspecting) {
    // The inspection is kept; only the labels and tables re-render.
    renderSecurityTabs();
    renderSecurityPane();
  }
  if (state.view === "settings") loadSettingsForms();
  if (state.view === "analytics") {
    const an = state.analytics;
    if (an && an.payload) renderAnalytics(an.payload);
    else if (an) loadAnalytics();
    else loadAnalyticsFolders();
    syncMoreFiltersLabel();
  }
  if (state.view === "contacts") {
    // Labels re-render from the cached payloads; charts keep their data.
    const co = state.contacts;
    if (co && co.payload) renderContactsProfile(co.payload);
    else if (co && co.dirPayload) renderContactsDirectory(co.dirPayload);
    else if (co) loadContactsDirectory();
    else goContacts();
  }
  if (state.view === "topics") {
    // Same contract as the other workspaces: the cached payloads stay
    // valid (figures are language-independent), only their labels are
    // rendered again in the new language.
    const tp = state.topics;
    if (tp) {
      renderTopicBar();
      if (tp.tab === "terms") {
        if (tp.terms) renderTopicTerms(tp.terms);
      } else if (tp.tab === "compare") {
        renderComparePick();
        if (tp.compare) renderTopicsCompare(tp.compare);
      } else if (tp.payload) {
        renderTopicStats(tp.payload);
      }
    }
  }
  if (reportState && reportState.open) renderReportDialog();
  if (state.update.popoverOpen) renderUpdatePopover();
  updateTopbar();
}

function applyTheme(theme) {
  state.theme = theme;
  document.documentElement.dataset.theme = theme;
  updateThemeButton();
  // Charts read the CSS variables once per render, so a theme change while
  // the analytics workspace is open re-renders them in the new palette.
  if (state.view === "analytics" && state.analytics && state.analytics.payload)
    renderAnalytics(state.analytics.payload);
  if (state.view === "contacts" && state.contacts && state.contacts.payload)
    renderContactsProfile(state.contacts.payload);
  if (state.view === "topics" && state.topics && state.topics.tab === "topics" &&
      state.topics.payload)
    // The charts read the CSS variables once per render, so a theme change
    // re-renders them in the new palette like the other workspaces.
    renderTopicStats(state.topics.payload);
}

async function toggleTheme() {
  const next = state.theme === "dark" ? "light" : "dark";
  applyTheme(next);
  await api().setTheme(next);
}

async function toggleLanguage() {
  const next = state.lang === "fa" ? "en" : "fa";
  await api().setLanguage(next);
  await applyLanguage(next);
}

/* ------------------------------------------------------------------- modals */

function showModal(title, bodyHtml, buttons) {
  const overlay = $("modalOverlay");
  $("modalCard").innerHTML =
    '<h3 class="modal-title">' + title + '</h3>' +
    '<div class="modal-body">' + bodyHtml + "</div>" +
    '<div class="modal-actions"></div>';
  const actions = $("modalCard").querySelector(".modal-actions");
  buttons.forEach((btn) => {
    const node = document.createElement("button");
    node.textContent = btn.label;
    node.className = btn.primary ? "btn btn-primary" : "btn";
    if (btn.danger) { node.classList.remove("btn-primary"); node.classList.add("btn-danger"); }
    node.addEventListener("click", () => {
      if (!btn.keepOpen) hideModal();
      if (btn.onClick) btn.onClick();
    });
    actions.appendChild(node);
  });
  overlay.classList.remove("hidden");
}

function hideModal() { $("modalOverlay").classList.add("hidden"); }

function infoModal(title, message) {
  showModal(title, esc(message), [{ label: t("common.ok", "OK"), primary: true }]);
}

function errorModal(res) {
  const key = res && res.error_key ? res.error_key : "common.error";
  infoModal(t("common.error", "Error"), t(key, key));
}

/* One reusable user-facing failure report. A failed bridge call carries
   either an error_key (translated here) or a raw `error` string shown as a
   secondary detail. Tracebacks, tokens and credentials never reach this
   layer. `opts.toast` uses the non-blocking toast instead of the modal. */
function errorResultHtml(res) {
  if (!res) return null;
  const key = res.error_key;
  const detail = res.error_detail || (!key ? (res.error || "") : "");
  if (!key && !res.error) return null;
  const html = "<div>" + esc(t(key || "common.error", key || "common.error")) + "</div>" +
    (detail ? '<div class="err-detail">' + esc(detail) + "</div>" : "");
  return html;
}

function reportError(res, opts) {
  const html = errorResultHtml(res);
  if (html === null) return false;
  if (opts && opts.toast) toast(html, "error");
  else showModal(t("common.error", "Error"), html,
    [{ label: t("common.close", "Close"), primary: true }]);
  return true;
}

/* Small, non-intrusive notification for harmless events; errors stay
   longer and are always dismissible. */
function toast(html, kind) {
  const root = $("toastRoot");
  if (!root || html === null || html === undefined) return;
  const el = document.createElement("div");
  el.className = "toast " + (kind || "info");
  el.innerHTML = '<span class="toast-text">' + html + "</span>" +
    '<button class="toast-close" aria-label="' +
      esc(t("common.close", "Close")) + '">' + icon("x") + "</button>";
  root.appendChild(el);
  const close = () => {
    el.classList.add("hide");
    setTimeout(() => { if (el.parentNode) el.remove(); }, 200);
  };
  el.querySelector(".toast-close").addEventListener("click", close);
  setTimeout(close, kind === "error" ? 9000 : 4500);
  return close;
}

function askPassword(title, body, onSubmit) {
  showModal(title, body +
    '<input type="password" id="modalPassword" class="modal-input" placeholder="' +
    esc(t("config.password", "Password")) + '">',
    [
      { label: t("common.cancel", "Cancel") },
      {
        label: t("sync.start", "Start Synchronization"), primary: true, onClick: () => {
          const node = $("modalPassword");
          onSubmit(node ? node.value : "");
        }
      }
    ]);
  const node = $("modalPassword");
  if (node) {
    node.focus();
    node.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        const pw = node.value;
        hideModal();
        onSubmit(pw);
      }
    });
  }
}

/* ----------------------------------------------------------------- accounts */

function renderAccounts() {
  const list = $("accountList");
  let html = "";
  for (const a of state.accounts) {
    const name = a.display_name || a.email || "—";
    const syncing = state.syncRunning && state.syncAccountId === a.id;
    html +=
      '<button class="account-item' + (a.id === state.activeAccountId ? " active" : "") +
      '" data-id="' + a.id + '" title="' + esc(a.email || a.imap_host) + '">' +
      icon("mail") +
      '<span class="acc-name">' + esc(name) + "</span>" +
      (syncing ? '<span class="att-badge">' + esc(t("accounts.running", "Syncing")) + "</span>" : "") +
      "</button>";
  }
  list.innerHTML = html;
  list.querySelectorAll(".account-item").forEach((item) => {
    item.addEventListener("click", () => switchAccount(item.getAttribute("data-id")));
  });
  updateTopbar();
}

async function switchAccount(id) {
  if (id === state.activeAccountId) return;
  if (state.syncRunning && id !== state.syncAccountId) {
    const syncing = state.accounts.find((a) => a.id === state.syncAccountId);
    showModal(
      t("sync.switchBlocked", "Sync running"),
      esc(t("sync.switchBlockedBody", "A synchronization is running for another account."))
        .replace("{account}", "<b>" + esc((syncing && (syncing.display_name || syncing.email)) || "") + "</b>"),
      [
        { label: t("sync.stayHere", "Stay"), primary: true },
        {
          label: t("sync.cancelAndSwitch", "Cancel Sync & Switch"), danger: true, onClick: async () => {
            state.pendingSwitchId = id;
            await api().cancelSync();
            infoModal(t("sync.cancel", "Cancel"), t("sync.cancelling", "Cancelling…"));
          }
        }
      ]);
    return;
  }
  await doSwitch(id);
}

async function doSwitch(id) {
  const res = await api().selectAccount(id);
  if (res && res.error_key) { errorModal(res); return; }
  state.activeAccountId = id;
  state.filters.folder_id = null;
  state.page = 1;
  state.selectedMessage = null;
  resetSelection();
  // Strict account isolation: no analytics payload of the previous account
  // may survive the switch, not even as stale figures.
  state.analytics = null;
  // Same for the Contacts & Organizations workspace: its directory and
  // profiles are computed from the other account's archive.
  state.contacts = null;
  // Same for the Topic & Market Insights workspace: its term index, topic
  // definitions and computed figures live in the other account's archive.
  state.topics = null;
  // Same for organization data: tags, stars, notes and collections live in
  // the other account's archive and must never leak across.
  state.org = freshOrgState();
  // And the same for Archive Health: the backend cancels an ongoing scan
  // on switch, so the partial results of the previous account must go.
  state.health = freshHealthState();
  renderAccounts();
  if (state.view === "archive") goArchive();
  if (state.view === "sync") renderSyncScreen();
  if (state.view === "analytics") goAnalytics();
  if (state.view === "contacts") goContacts();
  if (state.view === "topics") goTopics();
  if (state.view === "health") goHealth();
}

/* ------------------------------------------------------- account form (add) */

function openAccountForm(mode) {
  state.accountMode = mode;
  $("accountFormTitle").textContent =
    t(mode === "first" ? "accounts.firstTitle" : "accounts.add", "Add Account");
  $("accountForm").reset();
  $("accPort").value = 993;
  $("accError").classList.add("hidden");
  $("accPasswordField").classList.toggle("hidden", mode !== "first");
  $("accSubmit").textContent =
    t(mode === "first" ? "accounts.createAndSync" : "accounts.create", "Add Account");
  $("accCancel").classList.toggle("hidden", mode === "first");
  show("account", { chrome: mode !== "first" });
}

function bindAccountForm() {
  $("accountForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $("accError");
    const fail = (msg) => { err.textContent = msg; err.classList.remove("hidden"); };
    const display = $("accDisplayName").value.trim();
    const email = $("accEmail").value.trim();
    const host = $("accHost").value.trim();
    const port = Number($("accPort").value);
    const pass = $("accPassword").value;
    if (!email || !host) return fail(t("config.fillAllFields", "Fill all fields"));
    if (!(port >= 1 && port <= 65535)) return fail(t("config.invalidPort", "Invalid port"));
    if (state.accountMode === "first" && !pass)
      return fail(t("config.fillAllFields", "Fill all fields"));
    err.classList.add("hidden");
    const res = await api().addAccount(display, email, host, port);
    if (res && res.error_key)
      return fail(t(res.error_key, res.error_key) +
        (res.error_detail ? " — " + res.error_detail : ""));
    if (res && res.error) return fail(res.error);
    if (!res || !res.account) return fail(t("common.error", "Error"));
    state.accounts = await api().getAccounts();
    state.activeAccountId = res.account.id;
    renderAccounts();
    if (state.accountMode === "first" && pass) {
      show("sync");
      renderSyncScreen();
      askAttachmentMode(res.account, (withAttachments) =>
        startSync(res.account.id, pass, withAttachments));
      return;
    }
    goArchive();
  });
  $("accCancel").addEventListener("click", () => goArchive());
  $("btnAddAccount").addEventListener("click", () => openAccountForm("add"));
}

/* ------------------------------------------------------------------ folders */

async function loadFolders() {
  const folders = await api().listFolders();
  const stats = await api().getStats();
  if (folders && folders.error_key) toast(errorResultHtml(folders), "error");
  if (stats && stats.error_key) toast(errorResultHtml(stats), "error");
  const folderList = Array.isArray(folders) ? folders : [];
  // Kept in state so saved-search references can be validated against the
  // folders that actually exist in this account's archive.
  state.folders = folderList;
  const stat = stats && !stats.error_key ? stats : { messages: 0 };
  const allName = t("folders.allEmails", "All Emails");
  const activeId = state.filters.folder_id;
  let html =
    '<li class="folder-item' + (activeId == null ? " active" : "") + '" data-id="">' +
    icon("mail") +
    '<span class="folder-name">' + esc(allName) + "</span>" +
    '<span class="folder-count">' + toDigits(stat.messages || 0) + "</span></li>";
  for (const f of folderList) {
    const name = state.folderDisplay[f.display_name] || f.display_name;
    const ic = FOLDER_ICONS[f.display_name] || "folder";
    html +=
      '<li class="folder-item' + (activeId === f.id ? " active" : "") +
      (f.has_error ? " has-error" : "") + '" data-id="' + f.id + '" title="' + esc(f.imap_name) + '">' +
      icon(ic) +
      '<span class="folder-name">' + esc(name) + "</span>" +
      '<span class="folder-count">' + toDigits(f.count || 0) + "</span></li>";
  }
  const list = $("folderList");
  list.innerHTML = html;
  list.querySelectorAll(".folder-item").forEach((item) => {
    item.addEventListener("click", () => {
      const id = item.getAttribute("data-id");
      state.filters.folder_id = id ? Number(id) : null;
      state.page = 1;
      resetSelection();
      loadFolders();
      loadMessages();
    });
  });
  const sel = $("filterFolder");
  if (sel) {
    sel.innerHTML = '<option value="">' + esc(t("filters.anyFolder", "All folders")) + "</option>";
    for (const f of folderList) {
      const opt = document.createElement("option");
      opt.value = f.id;
      opt.textContent = state.folderDisplay[f.display_name] || f.display_name;
      sel.appendChild(opt);
    }
  }
}

/* ------------------------------------------------------------------ messages */

function emptyStateHtml(kind) {
  const box = (iconName, title, text, action) =>
    '<div class="state-box">' + icon(iconName) +
    '<p class="state-title">' + esc(title) + "</p>" +
    '<p class="state-text">' + esc(text) + "</p>" +
    (action || "") + "</div>";
  if (kind === "noAccount") {
    return box("user", t("empty.noAccountsTitle", "No accounts"),
      t("empty.noAccountsBody", "Add an IMAP account to start archiving."),
      '<button class="btn btn-primary" id="emptyAddAccount">' +
        esc(t("accounts.add", "Add Account")) + "</button>");
  }
  if (kind === "notSynced") {
    return box("sync", t("empty.notSyncedTitle", "Not synchronized"),
      t("empty.notSyncedBody", "Run a synchronization to download messages."),
      '<button class="btn btn-primary" id="emptySyncNow">' +
        esc(t("empty.syncCTA", "Sync Now")) + "</button>");
  }
  if (kind === "noResults") {
    return box("search", t("empty.noResultsTitle", "No results"),
      t("empty.noResultsBody", "No messages match your search or filters."), "");
  }
  return box("folder", t("empty.emptyFolderTitle", "Empty folder"),
    t("empty.emptyFolderBody", "This folder does not contain any messages."), "");
}

function highlight(text, query) {
  const escaped = esc(text);
  // Escape the query the same way so it matches entities literally and
  // never matches *inside* an entity (which would corrupt the markup).
  const q = esc((query || "").trim());
  if (!q) return escaped;
  const pattern = q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  try {
    return escaped.replace(new RegExp("(" + pattern + ")", "gi"), "<mark>$1</mark>");
  } catch (e) { return escaped; }
}

function renderSearchSuggestion(suggestion) {
  const box = $("searchSuggestion");
  if (!suggestion || !suggestion.text) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const quote = state.lang === "fa" ? "«" : "“";
  const closeQuote = state.lang === "fa" ? "»" : "”";
  box.classList.remove("hidden");
  box.innerHTML =
    '<span>' + esc(t("search.didYouMean", "Did you mean")) + "</span>" +
    '<button type="button" id="suggestionBtn">' +
      quote + esc(suggestion.text) + closeQuote + "</button>" +
    '<span>' + esc(t("search.was", "?")) + "</span>";
  $("suggestionBtn").addEventListener("click", () => {
    $("searchBox").value = suggestion.text;
    state.filters.search = suggestion.text;
    state.page = 1;
    if (state.view === "archive") loadMessages();
  });
}

async function loadMessages() {
  if (!state.accounts.length) {
    $("messageList").innerHTML = emptyStateHtml("noAccount");
    bindEmptyActions();
    $("pagination").innerHTML = "";
    renderSearchSuggestion(null);
    return;
  }
  const seq = ++state.searchSeq;
  const filters = currentFilters();
  const result = await api().queryMessages(JSON.stringify(filters), state.sort, state.page, PAGE_SIZE);
  // Ignore stale asynchronous results when the user changed the query.
  if (seq !== state.searchSeq) return;
  if (!result || result.error_key) {
    if (result && result.error_key) toast(errorResultHtml(result), "error");
    state.total = 0;
    $("messageList").innerHTML = emptyStateHtml("noResults");
    bindEmptyActions();
    renderSearchSuggestion(null);
    renderPagination();
    return;
  }
  state.total = result.total;
  renderSearchSuggestion(result.suggestion || null);
  const list = $("messageList");
  if (!result.rows.length) {
    const stats = await api().getStats();
    const hasFilters = filters.search || filters.party || filters.folder_id ||
      filters.date_from || filters.date_to || filters.starred ||
      filters.tag_ids || filters.collection_id ||
      (state.analytics && state.analytics.drill);
    const kind = stats.messages === 0 ? "notSynced"
      : hasFilters ? "noResults" : "emptyFolder";
    list.innerHTML = emptyStateHtml(kind);
    bindEmptyActions();
    renderSelectionBar();
    renderPagination();
    return;
  }
  const query = filters.search || "";
  const selecting = state.selection.mode || state.selection.ids.size > 0;
  let html = "";
  for (const m of result.rows) {
    const sender = m.sender_name || m.sender_email || "—";
    const subject = m.subject || t("viewer.noSubject", "(No subject)");
    const att = m.att_count
      ? '<span class="att-badge">' + icon("paperclip") + toDigits(m.att_count) + "</span>"
      : "";
    // Quick star toggle and a note-exists marker. Both stop propagation so
    // they never trigger the row's open/click-select behavior.
    const starred = !!m.starred;
    const starTitle = t(starred ? "org.unstar" : "org.star",
      starred ? "Unstar" : "Star");
    const starBtn =
      '<button type="button" class="msg-star' + (starred ? " on" : "") +
      '" data-star="' + m.id + '" title="' + esc(starTitle) +
      '" aria-label="' + esc(starTitle) + '" aria-pressed="' + starred + '">' +
      icon("star") + "</button>";
    const noteBtn = m.has_note
      ? '<button type="button" class="msg-note-mark on" data-note-open="' + m.id +
        '" title="' + esc(t("org.hasNote", "Has a note — open to read")) +
        '" aria-label="' + esc(t("org.note", "Note")) + '">' + icon("note") + "</button>"
      : "";
    const checked = state.selection.ids.has(m.id);
    html +=
      '<div class="message-row' + (selecting ? " selecting" : "") +
      (checked ? " selected" : "") +
      '" data-id="' + m.id + '">' +
      (selecting
        ? '<button class="msg-check' + (checked ? " on" : "") + '" data-check="' + m.id +
          '" aria-label="' + esc(t("list.select", "Select")) + '">' +
          (checked ? icon("check") : "") + "</button>"
        : "") +
      '<div class="msg-sender">' + highlight(sender, query) + "</div>" +
      '<div class="msg-date">' + formatDate(m.date_utc) + "</div>" +
      '<div class="msg-subject">' + highlight(subject, query) + "</div>" +
      '<div class="msg-meta">' + starBtn + noteBtn + att + "</div>" +
      '<div class="msg-preview">' + highlight(m.preview || m.plain_body || "", query) + "</div>" +
      "</div>";
  }
  list.innerHTML = html;
  list.querySelectorAll(".message-row").forEach((row) => {
    row.addEventListener("click", (e) => onMessageRowClick(e, row));
  });
  list.querySelectorAll("[data-star]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleStar([Number(btn.getAttribute("data-star"))],
        !btn.classList.contains("on"));
    });
  });
  list.querySelectorAll("[data-note-open]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openMessage(Number(btn.getAttribute("data-note-open")));
    });
  });
  renderSelectionBar();
  renderPagination();
}

/* Row click: ordinary click opens the message as before. While selection
   mode is on — or when Ctrl/Shift are used — the click selects instead.
   Shift-click extends the selection from the last anchor row. */
function onMessageRowClick(e, row) {
  const id = Number(row.getAttribute("data-id"));
  if (e.shiftKey && (state.selection.mode || state.selection.ids.size)) {
    e.preventDefault();
    const list = $("messageList");
    const rows = Array.from(list.querySelectorAll(".message-row"));
    const anchorRow = rows.find((r) => Number(r.getAttribute("data-id")) === state.selection.lastAnchor)
      || row;
    const from = rows.indexOf(anchorRow);
    const to = rows.indexOf(row);
    if (from < 0 || to < 0) return;
    for (let i = Math.min(from, to); i <= Math.max(from, to); i++) {
      state.selection.ids.add(Number(rows[i].getAttribute("data-id")));
    }
    state.selection.mode = true;
    loadMessages();
    return;
  }
  if (e.ctrlKey || e.metaKey || state.selection.mode) {
    e.preventDefault();
    state.selection.mode = true;
    if (state.selection.ids.has(id)) state.selection.ids.delete(id);
    else state.selection.ids.add(id);
    state.selection.lastAnchor = id;
    loadMessages();
    return;
  }
  openMessage(id);
}

function selectionScopeKey() {
  const f = state.filters;
  return [state.activeAccountId, f.folder_id, f.search, f.party, f.date_from, f.date_to].join("|");
}

function resetSelection() {
  state.selection.mode = false;
  state.selection.ids = new Set();
  state.selection.lastAnchor = null;
  state.selection.scope = selectionScopeKey();
  renderSelectionBar();
}

function renderSelectionBar() {
  const bar = $("selectionBar");
  if (!bar) return;
  const n = state.selection.ids.size;
  if (!state.selection.mode && n === 0) {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }
  bar.classList.remove("hidden");
  const ids = () => Array.from(state.selection.ids);
  bar.innerHTML =
    '<span class="sel-count">' + icon("check-square") +
      toDigits(n) + " " + esc(t("list.selected", "selected")) + "</span>" +
    '<button class="btn small" id="btnSelectAll">' + esc(t("list.selectAll", "Select all")) + "</button>" +
    '<button class="btn small" id="btnClearSelection">' +
      esc(t("list.clearSelection", "Clear selection")) + "</button>" +
    // Local organization bulk actions. Each one works on the selected
    // message ids of the current scope only (never IMAP, never files).
    '<button class="btn small" id="btnStarSelected"' + (n ? "" : " disabled") + ' title="' +
      esc(t("org.star", "Star")) + '">' + icon("star") +
      esc(t("org.star", "Star")) + "</button>" +
    '<button class="btn small" id="btnUnstarSelected"' + (n ? "" : " disabled") + ' title="' +
      esc(t("org.unstar", "Unstar")) + '">' + icon("star") +
      esc(t("org.unstar", "Unstar")) + "</button>" +
    '<button class="btn small" id="btnTagSelected"' + (n ? "" : " disabled") + ' title="' +
      esc(t("org.tags", "Tags")) + '">' + icon("tag") +
      esc(t("org.tags", "Tags")) + "</button>" +
    '<button class="btn small" id="btnCollectSelected"' + (n ? "" : " disabled") + ' title="' +
      esc(t("org.collections", "Collections")) + '">' + icon("bookmark") +
      esc(t("org.collections", "Collections")) + "</button>" +
    '<button class="btn small btn-danger" id="btnDeleteSelected"' +
      (n ? "" : " disabled") + ">" + icon("trash") +
      esc(t("list.deleteSelected", "Delete selected")) +
      (n ? " (" + toDigits(n) + ")" : "") + "</button>";
  $("btnSelectAll").addEventListener("click", selectAllMessages);
  $("btnClearSelection").addEventListener("click", () => { resetSelection(); loadMessages(); });
  if (n) {
    $("btnStarSelected").addEventListener("click", () => toggleStar(ids(), true));
    $("btnUnstarSelected").addEventListener("click", () => toggleStar(ids(), false));
    $("btnTagSelected").addEventListener("click", () => openTagPickerModal(ids()));
    $("btnCollectSelected").addEventListener("click", () => openCollectionPickerModal(ids()));
  }
  const del = $("btnDeleteSelected");
  if (del && n) del.addEventListener("click", deleteSelectedMessages);
}

async function selectAllMessages() {
  const filters = currentFilters();
  const ids = await api().queryMessageIds(JSON.stringify(filters), state.sort);
  if (!ids || ids.error_key) {
    if (ids && ids.error_key) reportError(ids, { toast: true });
    return;
  }
  // Select-all scope: the currently displayed (filtered) message set.
  state.selection.ids = new Set(ids.map(Number));
  state.selection.mode = true;
  loadMessages();
}

async function deleteSelectedMessages() {
  const ids = Array.from(state.selection.ids);
  await deleteMessagesFromArchive(ids, !!state.filters.folder_id);
}

/* One confirmation, then a local-only deletion. No IMAP deletion command is
   ever issued; tombstones keep the messages from coming back. */
async function deleteMessagesFromArchive(ids, scopedToFolder) {
  if (!ids || !ids.length) {
    infoModal(t("viewer.deleteTitle", "Delete"),
      t("viewer.deleteNoneSelected", "No message selected."));
    return;
  }
  const n = ids.length;
  showModal(
    t("viewer.deleteTitle", "Delete"),
    (n === 1
      ? esc(t("viewer.deleteConfirm",
            "Delete this message from the local archive? The copy on the mail server is not affected."))
      : esc(t("viewer.deleteSelectedConfirm",
            "Delete {n} selected messages from the local archive? The copies on the mail server are not affected."))
        .replace("{n}", "<b>" + toDigits(n) + "</b>")) +
    (scopedToFolder
      ? '<div class="err-detail" style="margin-top:8px">' +
        esc(t("viewer.deleteFolderScope",
          "Only the copy in the current folder is removed; copies in other folders stay.")) + "</div>"
      : ""),
    [
      { label: t("common.cancel", "Cancel"), primary: true },
      {
        label: t("viewer.delete", "Delete"), danger: true, onClick: async () => {
          const res = await api().deleteMessages(JSON.stringify(ids),
            state.filters.folder_id || null);
          if (res && res.error_key) { reportError(res); return; }
          const removed = res ? (res.messages || 0) : 0;
          resetSelection();
          state.openMessageId = null;
          // Deleting messages invalidates the analytics figures for the same
          // reason a completed sync does.
          markAnalyticsStale();
          markContactsStale();
          markTopicsStale();
          if (state.view === "archive") {
            loadFolders();
            loadOrganization();   // starred/collected/tagged counts change too
            loadMessages();
            renderDetailEmpty();
          }
          toast(esc(t("viewer.deleted", "{n} message(s) deleted from the local archive."))
            .replace("{n}", "<b>" + toDigits(removed || n) + "</b>"), "success");
        }
      }
    ]);
}

function bindEmptyActions() {
  const addBtn = $("emptyAddAccount");
  if (addBtn) addBtn.addEventListener("click", () => openAccountForm("add"));
  const syncBtn = $("emptySyncNow");
  if (syncBtn) syncBtn.addEventListener("click", () => { show("sync"); renderSyncScreen(); });
}

function currentFilters() {
  const f = $("filterFrom"), tt = $("filterTo");
  const filters = {
    search: state.filters.search,
    folder_id: state.filters.folder_id,
    date_from: f && f.value ? Math.floor(new Date(f.value + "T00:00:00").getTime() / 1000) : null,
    date_to: tt && tt.value ? Math.floor(new Date(tt.value + "T23:59:59").getTime() / 1000) : null,
    party: state.filters.party,
  };
  // A drill-down from analytics replaces the ordinary filter values with the
  // exact message set behind one analytics figure (the chip bar states it).
  const drill = state.analytics && state.analytics.drill;
  if (drill) {
    Object.keys(filters).forEach((k) => {
      if (filters[k] === null || filters[k] === "") delete filters[k];
    });
    Object.assign(filters, drill.filters);
    return filters;
  }
  // Local organization filters combine with the archive filters (AND). They
  // never apply inside an analytics drill scope, and the drill never applies
  // while an organization filter is active — the two take over the list in
  // turn, each stated by its own chip bar.
  const org = state.org.filter;
  if (org) {
    if (org.type === "starred") filters.starred = true;
    else if (org.type === "tag" && org.ids && org.ids.length) filters.tag_ids = org.ids.slice();
    else if (org.type === "collection") filters.collection_id = org.id;
  }
  if (state.org.searchOverride && state.org.searchOverride.filters)
    Object.assign(filters, state.org.searchOverride.filters);
  return filters;
}

function renderPagination() {
  const pages = Math.max(1, Math.ceil(state.total / PAGE_SIZE));
  const cur = Math.min(state.page, pages);
  // Outward-pointing arrows: Previous points back (left in LTR, right in
  // RTL) with the arrow on the outer side of its label; Next mirrors it.
  // SVG icons are used because the angle-quote characters get mirrored by
  // the bidirectional algorithm.
  const prevArrow = state.lang === "fa" ? "arrow-right" : "arrow-left";
  const nextArrow = state.lang === "fa" ? "arrow-left" : "arrow-right";
  const prevLabel = esc(t("list.prev", "Previous"));
  const nextLabel = esc(t("list.next", "Next"));
  $("pagination").innerHTML =
    '<button id="pgPrev" ' + (cur <= 1 ? "disabled" : "") + ">" +
      icon(prevArrow) + "<span>" + prevLabel + "</span></button>" +
    "<span>" + esc(t("list.page", "Page")) + " " + toDigits(cur) + " " +
      esc(t("list.of", "of")) + " " + toDigits(pages) + " — " +
      toDigits(state.total) + " " + esc(t("folders.messages", "messages")) + "</span>" +
    '<button id="pgNext" ' + (cur >= pages ? "disabled" : "") + ">" +
      "<span>" + nextLabel + "</span>" + icon(nextArrow) + "</button>";
  const prev = $("pgPrev"), next = $("pgNext");
  if (prev) prev.addEventListener("click", () => { state.page = cur - 1; loadMessages(); });
  if (next) next.addEventListener("click", () => { state.page = cur + 1; loadMessages(); });
}

/* ------------------------------------------------------------- message detail */

function renderDetailEmpty() {
  state.openMessageId = null;
  $("detailEmpty").classList.remove("hidden");
  $("detailContent").classList.add("hidden");
  $("detailContent").innerHTML = "";
}

async function openMessage(id) {
  state.openMessageId = id;
  const m = await api().getMessage(id);
  if (!m || m.error_key) {
    if (m && m.error_key) reportError(m, { toast: true });
    else infoModal(t("common.error", "Error"), t("viewer.notFound", "Message not found."));
    renderDetailEmpty();
    return;
  }
  const subject = m.subject || t("viewer.noSubject", "(No subject)");
  let meta = "";
  // One metadata row for From/To/Cc/Bcc. Every participant carries a small
  // inline control that opens its Contacts & Organizations profile — the
  // entry point of the workspace from an open message.
  const participant = (text, email) =>
    '<span class="dd-participant">' + esc(text) +
      '<button type="button" class="dd-co" data-co-open="' + esc(email || "") +
        '" title="' + esc(coKey("openFromMessage", "Open contact profile")) +
        '" aria-label="' + esc(coKey("openFromMessage", "Open contact profile")) +
        '">' + icon("user") + "</button></span>";
  const addRow = (label, value, email) => {
    if (!value) return;
    meta += "<dt>" + esc(label) + '</dt><dd dir="auto">' + esc(value) +
      (email ? '<button type="button" class="dd-co dd-co-single" data-co-open="' +
        esc(email) + '" title="' +
        esc(coKey("openFromMessage", "Open contact profile")) +
        '" aria-label="' + esc(coKey("openFromMessage", "Open contact profile")) +
        '">' + icon("user") + "</button>" : "") + "</dd>";
  };
  addRow(t("viewer.from", "From"), (m.sender_name ? m.sender_name + " " : "") + "<" + (m.sender_email || "") + ">", m.sender_email);
  ["to", "cc", "bcc"].forEach((kind) => {
    const label = kind === "to" ? t("viewer.to", "To")
      : kind === "cc" ? t("viewer.cc", "CC") : t("viewer.bcc", "BCC");
    const group = (m.recipients || []).filter((r) => r.rtype === kind);
    if (!group.length) return;
    meta += "<dt>" + esc(label) + '</dt><dd dir="auto">' +
      group.map((r) =>
        participant((r.name ? r.name + " " : "") + "<" + r.email + ">", r.email))
        .join("; ") + "</dd>";
  });
  addRow(t("viewer.date", "Date"), formatDate(m.date_utc));
  addRow(t("viewer.folders", "Folders"), m.folder_names);

  let bodyHtml = "";
  if (m.plain_body && m.plain_body.trim()) {
    bodyHtml = '<div class="detail-body" dir="auto">' + esc(m.plain_body) + "</div>";
  } else if (m.html_body && m.html_body.trim()) {
    bodyHtml =
      '<p class="html-notice">' + esc(t("viewer.htmlNotice", "HTML only")) + "</p>" +
      '<iframe class="html-frame" sandbox="" srcdoc="' + esc(sanitizeHtml(m.html_body)) + '"></iframe>';
  } else {
    bodyHtml = '<div class="detail-body" dir="auto"></div>';
  }

  let attHtml = "";
  if (m.attachments && m.attachments.length) {
    attHtml = '<div class="detail-label">' + esc(t("viewer.attachments", "Attachments")) + "</div>" +
      '<div class="attachment-list">' +
      m.attachments.map((a) =>
        '<div class="attachment-chip">' + icon("paperclip") +
        '<span>' + esc(a.filename || a.filename_safe) + " (" + toDigits(a.size || 0) + ' B)</span>' +
        '<button data-att="' + a.id + '">' + esc(t("viewer.saveAttachment", "Save")) + "</button></div>"
      ).join("") +
      '<div class="attachment-chip"><button id="btnSaveAllAtt">' +
      esc(t("viewer.saveAllAttachments", "Save All")) + "</button></div></div>";
  }

  $("detailEmpty").classList.add("hidden");
  const content = $("detailContent");
  content.classList.remove("hidden");
  const isStarred = !!m.starred;
  const starLabel = t(isStarred ? "org.unstar" : "org.star", isStarred ? "Unstar" : "Star");
  // Tag chips for this message, each removable in place, plus the add-tag
  // affordance. Color is never the only cue: the name always renders next
  // to the dot.
  const tagRow =
    '<div class="detail-tags" dir="auto">' +
      (m.tags || []).map((tg) =>
        '<span class="tag-chip" title="' + esc(tg.name) + '">' +
          '<span class="tag-dot" data-color="' + esc(tg.color || "gray") + '"></span>' +
          '<span class="tag-chip-name">' + esc(tg.name) + "</span>" +
          '<button type="button" class="tag-chip-x" data-tag-remove="' + tg.id +
            '" title="' + esc(t("common.remove", "Remove")) +
            '" aria-label="' + esc(t("org.removeTag", "Remove tag")) + '">' + icon("x") +
          "</button></span>").join("") +
      '<button type="button" class="btn small tag-chip-add" id="btnAddTag" title="' +
        esc(t("org.addTag", "Add tag")) + '">' + icon("plus") +
        esc(t("org.addTag", "Add tag")) + "</button>" +
    "</div>";
  // Private plain-text note: rendered escaped with preserved line breaks,
  // never rich text. The card is always present so a note can be started
  // from the detail view at any time.
  const noteBody = (m.note || "").trim()
    ? '<div class="note-text">' + esc(m.note) + "</div>"
    : '<div class="note-empty">' +
        esc(t("org.noteEmpty", "No note yet — click Edit to add a private note.")) + "</div>";
  const noteCard =
    '<div class="note-card" dir="auto">' +
      '<div class="note-head">' + icon("note") +
        "<span>" + esc(t("org.note", "Note")) + "</span>" +
        '<span class="note-actions">' +
          '<button type="button" class="btn small" id="btnEditNote">' +
            esc(t("common.edit", "Edit")) + "</button>" +
          ((m.note || "").trim()
            ? '<button type="button" class="btn small btn-danger" id="btnDeleteNote">' +
                esc(t("common.delete", "Delete")) + "</button>"
            : "") +
        "</span></div>" + noteBody + "</div>";
  let actionsHtml =
    '<div class="detail-actions">' +
    '<button class="btn small" id="btnSecurityInspect" title="' +
      esc(secT("inspect", "Security inspection")) + '">' + icon("shield") +
      esc(secT("inspect", "Security inspection")) + "</button>" +
    '<button class="btn small detail-star' + (isStarred ? " on" : "") + '" id="btnStar" title="' +
      esc(starLabel) + '" aria-pressed="' + isStarred + '">' + icon("star") +
      esc(starLabel) + "</button>" +
    '<button class="btn btn-primary small" id="btnSaveEml">' + icon("file") +
      esc(t("viewer.saveEml", "Save original message (.eml)")) + "</button>" +
    '<button class="btn small" id="btnExportPdf">' + icon("file") +
      esc(t("viewer.exportPdf", "Save as PDF")) + "</button>" +
    '<button class="btn small" id="btnExportPng">' + icon("download") +
      esc(t("viewer.exportPng", "Save as PNG")) + "</button>" +
    '<button class="btn btn-danger small" id="btnDeleteMessage" title="' +
      esc(t("viewer.deleteTitle", "Delete from the local archive")) + '">' + icon("trash") +
      esc(t("viewer.delete", "Delete")) + "</button>" +
    "</div>";
  if (m.attachments && m.attachments.length && m.complete === false) {
    // Only partial rows (complete=0) that actually carry identified,
    // undownloaded attachment metadata show the button; never complete
    // rows and never messages without attachments.
    actionsHtml +=
      '<div class="detail-actions">' +
      '<button class="btn small" id="btnDownloadMissingAtt">' + icon("download") +
        esc(t("viewer.downloadAttachments", "Download Attachments")) + "</button>" +
      "</div>";
  }
  content.innerHTML =
    '<div class="detail-card">' +
    actionsHtml +
    '<h2 class="detail-subject" dir="auto">' + esc(subject) + "</h2>" +
    '<dl class="detail-meta">' + meta + "</dl>" + tagRow + noteCard + bodyHtml + attHtml +
    "</div>";
  content.querySelectorAll("[data-att]").forEach((btn) => {
    btn.addEventListener("click", () => saveAttachment(id, Number(btn.getAttribute("data-att"))));
  });
  content.querySelectorAll("[data-co-open]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const email = btn.getAttribute("data-co-open");
      if (email) { goContacts(); openContactProfile("contact", email); }
    });
  });
  const saveAll = $("btnSaveAllAtt");
  if (saveAll) saveAll.addEventListener("click", () =>
    api().saveAllAttachments(id).then((r) => fileResult(r)));
  const dlMissing = $("btnDownloadMissingAtt");
  if (dlMissing) dlMissing.addEventListener("click", () => downloadMissingAttachments([id]));
  $("btnSaveEml").addEventListener("click", () => api().saveEml(id).then((r) => fileResult(r)));
  $("btnSecurityInspect").addEventListener("click", () => openMessageSecurity(id));
  const exportPdf = $("btnExportPdf");
  if (exportPdf) exportPdf.addEventListener("click", () =>
    api().exportMessage(id, "pdf").then((r) => fileResult(r)));
  const exportPng = $("btnExportPng");
  if (exportPng) exportPng.addEventListener("click", () =>
    api().exportMessage(id, "png").then((r) => fileResult(r)));
  const delBtn = $("btnDeleteMessage");
  if (delBtn) delBtn.addEventListener("click", () =>
    deleteMessagesFromArchive([id], !!state.filters.folder_id));
  const starBtn = $("btnStar");
  if (starBtn) starBtn.addEventListener("click", () => toggleStar([id], !isStarred));
  const addTag = $("btnAddTag");
  if (addTag) addTag.addEventListener("click", () => openTagPickerModal([id]));
  content.querySelectorAll("[data-tag-remove]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const tid = Number(btn.getAttribute("data-tag-remove"));
      const res = await api().tagMessages(JSON.stringify([id]), "[]", JSON.stringify([tid]));
      if (res && res.error_key) { reportError(res, { toast: true }); return; }
      await afterOrgChange();
      if (state.openMessageId === id) openMessage(id);
    });
  });
  const editNote = $("btnEditNote");
  if (editNote) editNote.addEventListener("click", () => openNoteModal(id, m.note || ""));
  const delNote = $("btnDeleteNote");
  if (delNote) delNote.addEventListener("click", () => {
    showModal(t("org.note", "Note"),
      esc(t("org.noteDeleteConfirm", "Delete this note? The message itself is not affected.")), [
        { label: t("common.cancel", "Cancel"), primary: true },
        {
          label: t("common.delete", "Delete"), danger: true, onClick: async () => {
            const res = await api().saveNote(id, "");
            if (res && res.error_key) { reportError(res); return; }
            await afterOrgChange();
            if (state.openMessageId === id) openMessage(id);
          }
        }
      ]);
  });
}

function sanitizeHtml(html) {
  let out = String(html || "");
  out = out.replace(/<\s*(script|style|iframe|object|embed|link|meta|base|form)\b[\s\S]*?<\/\s*\1\s*>/gi, "");
  out = out.replace(/<\s*(script|style|iframe|object|embed|link|meta|base|form)\b[^>]*>/gi, "");
  out = out.replace(/<!--[\s\S]*?-->/g, "");
  out = out.replace(/\son[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi, "");
  out = out.replace(/\s(src|href|srcdoc|background|data|poster)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi,
    (match, attr, val) => {
      const v = val.replace(/^["']|["']$/g, "").trim();
      if (/^(cid:|data:image\/)/i.test(v)) return match;
      return " " + attr + '="#"';
    });
  return out;
}

async function saveAttachment(messageId, attachmentId) {
  fileResult(await api().saveAttachment(messageId, attachmentId));
}

async function downloadMissingAttachments(messageIds) {
  const s = state;
  if (s.syncRunning) {
    errorModal({error_key: "sync.statusRunning"});
    return;
  }
  const account = activeAccount();
  if (!account) return;
  await askPassword(
    t("sync.title", "Synchronization"),
    esc(t("config.password", "Password")) + " — <b>" + esc(account.email) + "</b>",
    async (pw) => {
      let res = null;
      try {
        res = await api().downloadMissingAttachments(messageIds, pw);
      } catch (e) {
        reportError({ error_key: "common.internalError" });
        return;
      }
      if (reportError(res)) return;
      toast(esc(t("viewer.missingDownloaded",
        "Downloaded attachments for {n} message(s).")).replace("{n}", toDigits(res.completed || 0)), "success");
      if (state.openMessageId != null) {
        // Refresh the open message from its stored state: the row is now
        // complete, so the button disappears immediately — no restart.
        // (A partial row merged into an existing complete copy is dropped,
        // in which case the detail pane simply returns to its empty state.)
        const refreshed = await api().getMessage(state.openMessageId);
        if (refreshed && !refreshed.error_key) openMessage(state.openMessageId);
        else renderDetailEmpty();
      }
    });
}

function fileResult(r) {
  if (!r) return;
  if (r.error_key || r.error) { reportError(r); return; }
  toast(esc(t("common.savedToFile", "Saved to:")) + "<br>" + esc(r.path), "success");
}

/* ------------------------------------------------- email security inspector
 *
 * Read-only, offline inspection of ONE archived message, entered from the
 * message detail toolbar. Everything shown is an observation labelled with
 * a transparent evidence category - never a verdict, never a severity.
 * Email-derived strings are always escaped; link destinations are plain
 * text, never anchors, so nothing extracted from the message can act.
 */

const SECURITY_TABS = [
  { id: "overview", key: "tabOverview" },
  { id: "headers", key: "tabHeaders" },
  { id: "authentication", key: "tabAuthentication" },
  { id: "transport", key: "tabTransport" },
  { id: "sender", key: "tabSender" },
  { id: "links", key: "tabLinks" },
  { id: "attachments", key: "tabAttachments" },
  { id: "integrity", key: "tabIntegrity" },
  { id: "export", key: "tabExport" },
];

const SECURITY_CATEGORIES = ["observed_fact", "informational", "attention",
  "auth_record", "hash_verified", "unavailable"];

const SECURITY_NOTES = {
  double_extension: "noteDoubleExtension",
  dangerous_type: "noteDangerousType",
  masked_name: "noteMaskedName",
  macro_format: "noteMacroFormat",
  no_href: "noteNoHref",
  scheme: "noteScheme",
  ip_host: "noteIpHost",
  credentials: "noteCredentials",
  script_host: "noteScriptHost",
  text_destination_mismatch: "noteTextDestinationMismatch",
};

let securityInspecting = null;   // {messageId, inspection, tab}
let securityPollTimer = null;   // progress poll of the running inspection
let securityCancelling = false; // user asked to cancel; keep the button disabled

function secPascal(key) {
  return String(key || "").split("_").filter(Boolean)
    .map((p) => p[0].toUpperCase() + p.slice(1)).join("");
}

function secT(key, fallback) {
  return t("security." + key, fallback);
}

/* Localized label of one transparent evidence category (never a severity). */
function secCatLabel(category) {
  return secT("cat" + secPascal(category), category);
}

/* Localized label of one stable note key (attachment filename / link). */
function secNoteLabel(key) {
  return secT(SECURITY_NOTES[key] || key, key);
}

function secTable(headers, rows, ltr) {
  if (!rows.length) return "";
  const dir = ltr ? ' dir="ltr"' : "";
  let out = '<div class="security-table-wrap"><table class="security-table"' + dir + ">";
  out += "<thead><tr>" + headers.map((h) => "<th>" + h + "</th>").join("") + "</tr></thead>";
  out += "<tbody>" + rows.map((r) => "<tr>" + r.map((c) => "<td>" + c + "</td>").join("") + "</tr>").join("") + "</tbody>";
  return out + "</table></div>";
}

function secEmpty(key) {
  return '<p class="security-empty">' + esc(secT(key, key)) + "</p>";
}

function secNote(key, fallback) {
  return '<p class="security-note">' + esc(secT(key, fallback)) + "</p>";
}

function secBadge(category) {
  return '<span class="sec-cat sec-cat-' + esc(category) + '">' +
    esc(secCatLabel(category)) + "</span>";
}

function secPropList(props) {
  const entries = Object.entries(props || {});
  if (!entries.length) return "";
  return '<div class="sec-props">' + entries.map(([k, v]) =>
    '<span class="sec-prop"><b>' + esc(k) + "</b>=" + esc(v) + "</span>").join("") + "</div>";
}

function secHash(value) {
  if (!value) return '<span class="sec-na">' + esc(secT("notComputed", "—")) + "</span>";
  return '<code class="sec-hash" dir="ltr">' + esc(value) + "</code>";
}

async function openMessageSecurity(messageId) {
  state.openMessageId = messageId;
  securityInspecting = null;
  securityCancelling = false;
  show("messageSecurity");
  $("securitySubject").textContent = "";
  const status = $("securityStatus");
  const content = $("securityContent");
  content.classList.add("hidden");
  status.className = "security-status security-loading";
  status.innerHTML = '<span class="sec-spinner"></span>' +
    esc(secT("loading", "Inspecting the message…"));
  const res = await api().inspectMessage(messageId);
  const err = errorResultHtml(res);
  if (!res || res.error_key || err) {
    status.className = "security-status security-error";
    status.innerHTML = err || esc(secT("notFound", "Message not found."));
    return;
  }
  // The inspection itself runs in the background: hashing a large
  // attachment set can take seconds, so the user must see live progress
  // and be able to cancel at any time. Only a completed inspection is
  // ever rendered.
  securityPollInspection(messageId);
}

/* Poll the running inspection until it completes, is cancelled, or is
 * invalidated by an account switch — never rendering a partial result. */
function securityPollInspection(messageId) {
  securityStopPolling();
  const status = $("securityStatus");
  const tick = async () => {
    securityPollTimer = null;
    // The user may have left the workspace mid-inspection: stop polling
    // and never render a result into a screen that is no longer shown.
    if (state.view !== "messageSecurity") return;
    let snap = null;
    try { snap = await api().getInspectionProgress(); }
    catch (exc) { snap = null; }
    // Locked application (or transport hiccup): keep waiting; the
    // inspection aborts itself at the next stage boundary.
    if (!snap || snap.error_key === "lock.locked") {
      securityPollTimer = setTimeout(tick, 400);
      return;
    }
    if (securityInspecting && securityInspecting.messageId !== messageId) return;
    // An inspection whose account is no longer active is void.
    if (snap.account_id != null && state.activeAccountId != null &&
        String(snap.account_id) !== String(state.activeAccountId)) {
      securityShowCancelled(messageId, status);
      return;
    }
    if (snap.status === "completed" && snap.result) {
      securityShowResult(messageId, snap.result);
      return;
    }
    if (snap.status === "cancelled") {
      securityShowCancelled(messageId, status);
      return;
    }
    if (snap.status === "error") {
      $("securityContent").classList.add("hidden");
      status.className = "security-status security-error";
      status.innerHTML = '<p>' + esc(snap.error_key
        ? t(snap.error_key, snap.error_key)
        : secT("inspectionFailed", "The inspection could not be completed.")) +
        "</p>";
      return;
    }
    securityShowProgress(status, snap);
    securityPollTimer = setTimeout(tick, 200);
  };
  securityPollTimer = setTimeout(tick, 200);
}

function securityStopPolling() {
  if (securityPollTimer) { clearTimeout(securityPollTimer); securityPollTimer = null; }
}

function securityShowProgress(status, snap) {
  const pct = Math.max(0, Math.min(100, Math.round(snap.percent || 0)));
  status.className = "security-status security-loading";
  status.innerHTML = '<div class="security-progress">' +
    '<div class="security-progress-head"><span class="sec-spinner"></span>' +
      '<span class="security-stage">' +
        esc(t(snap.stage_key || "security.loading",
              secT("loading", "Inspecting the message…"))) + "</span>" +
      '<b class="security-pct">' + toDigits(pct) + "%</b></div>" +
    '<div class="progress-track"><div class="progress-fill" style="width:' +
      pct + '%"></div></div>' +
    '<div class="security-progress-foot">' +
      '<span class="security-elapsed">' + esc(secT("elapsed", "Elapsed")) + ": " +
        esc(formatDuration(snap.elapsed_seconds || 0)) + "</span>" +
      '<button class="btn btn-danger" id="btnSecurityCancel">' +
        esc(secT("cancel", "Cancel")) + "</button></div></div>";
  const btn = $("btnSecurityCancel");
  if (btn) {
    btn.addEventListener("click", () => {
      securityCancelling = true;
      api().cancelInspection();
      btn.disabled = true;
    });
    if (securityCancelling) btn.disabled = true;
  }
}

function securityShowResult(messageId, insp) {
  securityStopPolling();
  securityCancelling = false;
  securityInspecting = { messageId, inspection: insp, tab: "overview" };
  const status = $("securityStatus");
  status.className = "security-status hidden";
  status.innerHTML = "";
  $("securitySubject").textContent = insp.subject ||
    t("viewer.noSubject", "(No subject)");
  $("securityContent").classList.remove("hidden");
  renderSecurityTabs();
  renderSecurityPane();
}

function securityShowCancelled(messageId, status) {
  securityStopPolling();
  securityCancelling = false;
  securityInspecting = null;
  $("securityContent").classList.add("hidden");
  status.className = "security-status security-error";
  status.innerHTML = '<p>' + esc(secT("cancelled",
    "The inspection was cancelled. No partial result is shown.")) + "</p>" +
    '<button class="btn" id="btnSecurityRetry">' +
      esc(secT("retry", "Inspect again")) + "</button>";
  const btn = $("btnSecurityRetry");
  if (btn) btn.addEventListener("click", () => openMessageSecurity(messageId));
}

function securityBackToMessage() {
  securityStopPolling();
  const id = securityInspecting ? securityInspecting.messageId : state.openMessageId;
  securityInspecting = null;
  if (id != null) { goArchive(); openMessage(id); }
  else goArchive();
}

function renderSecurityTabs() {
  const bar = $("securityTabs");
  if (!securityInspecting) return;
  bar.innerHTML = SECURITY_TABS.map((tab) => {
    const on = securityInspecting.tab === tab.id;
    return '<button type="button" class="security-tab' + (on ? " on" : "") +
      '" data-sec-tab="' + tab.id + '" role="tab" aria-selected="' + on + '">' +
      esc(secT(tab.key, tab.id)) + "</button>";
  }).join("");
  bar.querySelectorAll("[data-sec-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      securityInspecting.tab = btn.getAttribute("data-sec-tab");
      renderSecurityTabs();
      renderSecurityPane();
    });
  });
}

function renderSecurityPane() {
  if (!securityInspecting) return;
  const insp = securityInspecting.inspection;
  const pane = $("securityPanes");
  const fn = {
    overview: securityPaneOverview, headers: securityPaneHeaders,
    authentication: securityPaneAuthentication, transport: securityPaneTransport,
    sender: securityPaneSender, links: securityPaneLinks,
    attachments: securityPaneAttachments, integrity: securityPaneIntegrity,
    export: securityPaneExport,
  }[securityInspecting.tab] || securityPaneOverview;
  pane.innerHTML = '<div class="security-pane card">' + fn(insp) + "</div>";
  if (securityInspecting.tab === "headers") wireSecurityHeadersTools(insp);
  const exportBtn = $("btnSecurityExport");
  if (exportBtn) exportBtn.addEventListener("click", onSecurityExport);
}

/* ---- Overview: message facts, category counts, every observation ------- */
function securityPaneOverview(insp) {
  const label = (key, fallback) => "<b>" + esc(secT(key, fallback)) + "</b>";
  const facts = [
    ["subject", "Subject", insp.subject || t("viewer.noSubject", "(No subject)")],
    ["dateUtc", "Date (UTC)", insp.date_utc || "—"],
    ["messageId", "Archive ID", toDigits(insp.message_id)],
    ["archivedComplete", "Archived complete", secT(insp.complete ? "yes" : "no", insp.complete ? "yes" : "no")],
    ["referenceHash", "Reference content hash", insp.content_hash],
    ["generatedAt", "Inspection time", toDigits(insp.generated_at) + " UTC"],
  ];
  let out = '<h3 class="sec-pane-title">' + esc(secT("messageFacts", "Message facts")) + "</h3>";
  out += '<div class="sec-facts">';
  facts.forEach(([key, fallback, value]) => {
    out += '<div class="sec-kv"><span>' + esc(secT(key, fallback)) +
      '</span><span dir="auto">' + esc(value) + "</span></div>";
  });
  out += "</div>";
  out += '<h3 class="sec-pane-title">' + esc(secT("categoryCounts", "Observation counts by evidence category")) + "</h3>";
  out += '<div class="sec-counts">';
  SECURITY_CATEGORIES.forEach((cat) => {
    out += '<div class="sec-count">' + secBadge(cat) +
      '<b>' + toDigits((insp.counts || {})[cat] || 0) + "</b></div>";
  });
  out += "</div>";
  out += '<h3 class="sec-pane-title">' + esc(secT("observationsTitle", "Observations")) + "</h3>";
  const rows = (insp.observations || []).map((o) => [
    toDigits(o.id), secBadge(o.category), esc(o.title), esc(o.detail),
  ]);
  if (!rows.length) out += secEmpty("noObservations");
  else out += secTable(
    [esc(secT("colNumber", "#")), esc(secT("colCategory", "Category")),
     esc(secT("colTitle", "Observation")), esc(secT("colDetail", "Detail"))],
    rows);
  return out;
}

/* ---- Headers: raw byte-exact block + decoded pairs -------------------- */
function securityPaneHeaders(insp) {
  const headers = insp.headers || {};
  let out = secNote("headersNote", "");
  // User-accessible affordances over the decoded table: a live filter and
  // a copy of the raw block (no re-render, so focus is never lost).
  out += '<div class="sec-headers-tools">';
  out += '<input type="search" id="secHeaderSearch" class="form-input"' +
    ' placeholder="' + esc(secT("searchHeaders", "Search headers…")) +
    '" autocomplete="off">';
  out += '<button class="btn" id="btnSecCopyHeaders">' +
    esc(secT("copyHeaders", "Copy raw header block")) + "</button>";
  out += '<span class="sec-search-count" id="secHeaderCount"></span>';
  out += "</div>";
  out += '<details class="sec-raw"><summary>' + esc(secT("rawHeaders", "Raw header block")) +
    "</summary><pre dir=\"ltr\">" + esc(headers.raw || "") + "</pre></details>";
  if (!headers.pairs || !headers.pairs.length) {
    out += secEmpty(headers.raw ? "noHeaders" : "emlUnavailable");
    return out;
  }
  out += '<h3 class="sec-pane-title">' + esc(secT("decodedHeaders", "Decoded headers")) +
    " (" + toDigits(headers.count || headers.pairs.length) + ")</h3>";
  out += secTable(
    [esc(secT("colHeaderName", "Header")), esc(secT("colHeaderValue", "Decoded value"))],
    headers.pairs.map((p) => [esc(p.name), esc(p.value)]),
    true);
  return out;
}

/* Wire the header filter (row hiding, never a re-render) and the raw
 * block copy of one rendered headers pane. */
function wireSecurityHeadersTools(insp) {
  const search = $("secHeaderSearch");
  const count = $("secHeaderCount");
  const rows = document.querySelectorAll(
    "#securityPanes .security-table tbody tr");
  const total = rows.length;
  const apply = (q) => {
    const needle = (q || "").trim().toLowerCase();
    let shown = 0;
    rows.forEach((tr) => {
      const hit = !needle ||
        tr.textContent.toLowerCase().indexOf(needle) !== -1;
      tr.style.display = hit ? "" : "none";
      if (hit) shown++;
    });
    if (count) count.textContent = !needle ? "" :
      toDigits(shown) + " / " + toDigits(total);
  };
  if (search) search.addEventListener("input", () => apply(search.value));
  const copy = $("btnSecCopyHeaders");
  if (copy) copy.addEventListener("click", async () => {
    const raw = ((insp.headers || {}).raw || "");
    try {
      await navigator.clipboard.writeText(raw);
      toast(esc(secT("copyDone", "Header block copied.")), "success");
    } catch (exc) {
      toast(esc(secT("copyFailed",
        "Copying is not available in this window.")), "error");
    }
  });
}

/* ---- Authentication: recorded results, never verified here ------------- */
function securityPaneAuthentication(insp) {
  const auth = insp.authentication || {};
  let out = secNote("authNote", "");
  const results = auth.auth_results || [];
  const spfs = auth.received_spf || [];
  const dkims = auth.dkim_signatures || [];
  const arc = auth.arc || {};
  const arcSets = arc.authentication_results || [];
  const arcSigs = arc.message_signatures || [];
  const arcSeals = arc.seals || [];
  if (!results.length && !spfs.length && !dkims.length &&
      !arcSets.length && !arcSigs.length && !arcSeals.length) {
    out += secEmpty("noAuth");
    return out;
  }
  out += '<h3 class="sec-pane-title">' + esc(secT("authResults", "Authentication-Results")) + "</h3>";
  if (results.length) {
    out += secTable(
      [esc(secT("colAuthserv", "Authserv ID")), esc(secT("colMethod", "Method")),
       esc(secT("colResult", "Result")), esc(secT("colReason", "Reason")),
       esc(secT("colProps", "Properties"))],
      results.map((e) => [esc(e.authserv_id), esc(e.method), esc(e.result),
        esc(e.reason), secPropList(e.props)]),
      true);
  } else out += secEmpty("noAuth");
  out += '<h3 class="sec-pane-title">' + esc(secT("receivedSpf", "Received-SPF")) + "</h3>";
  if (spfs.length) {
    out += secTable(
      [esc(secT("colResult", "Result")), esc(secT("colComment", "Comment")),
       esc(secT("colProps", "Properties"))],
      spfs.map((s) => [esc(s.result), esc(s.comment), secPropList(s.params)]),
      true);
  } else out += secEmpty("noAuth");
  out += '<h3 class="sec-pane-title">' + esc(secT("dkimSignatures", "DKIM-Signature")) + "</h3>";
  if (dkims.length) {
    out += secNote("dkimNote", "");
    const dkimRows = [];
    dkims.forEach((tags, i) => {
      Object.keys(tags || {}).sort().forEach((tag) => {
        dkimRows.push([toDigits(i + 1), esc(tag), esc(tags[tag])]);
      });
    });
    out += secTable(
      [esc(secT("colSignature", "Signature")), esc(secT("colTag", "Tag")),
       esc(secT("colValue", "Declared value"))],
      dkimRows, true);
  } else out += secEmpty("noAuth");
  // ARC: every header is a claim written by one forwarding server. The
  // chain is displayed exactly as recorded; the seal and signature that
  // would bind it are declared tags only and are never verified offline.
  if (arcSets.length || arcSigs.length || arcSeals.length) {
    out += '<h3 class="sec-pane-title">' +
      esc(secT("arcChain", "ARC chain (recorded, never verified)")) + "</h3>";
    out += secNote("arcNote", "");
    if (arcSets.length) {
      arcSets.forEach((set) => {
        out += '<h4 class="sec-subtitle">' +
          esc(secT("arcInstance", "ARC-Authentication-Results — instance")) +
          " " + toDigits(set.instance == null ? 0 : set.instance) +
          (set.authserv_id ? " (" + esc(set.authserv_id) + ")" : "") + "</h4>";
        if ((set.results || []).length) {
          out += secTable(
            [esc(secT("colMethod", "Method")), esc(secT("colResult", "Result")),
             esc(secT("colReason", "Reason")), esc(secT("colProps", "Properties"))],
            set.results.map((e) => [esc(e.method), esc(e.result),
              esc(e.reason), secPropList(e.props)]),
            true);
        } else out += secEmpty("noAuth");
      });
    } else out += secEmpty("noArcResults");
    out += '<h4 class="sec-subtitle">' +
      esc(secT("arcMessageSignature", "ARC-Message-Signature (declared tags)")) + "</h4>";
    if (arcSigs.length) {
      const sigRows = [];
      arcSigs.forEach((tags, i) => {
        Object.keys(tags || {}).sort().forEach((tag) => {
          sigRows.push([toDigits(i + 1), esc(tag), esc(tags[tag])]);
        });
      });
      out += secTable(
        [esc(secT("colSignature", "Signature")), esc(secT("colTag", "Tag")),
         esc(secT("colValue", "Declared value"))],
        sigRows, true);
    } else out += secEmpty("noArcSignature");
    out += '<h4 class="sec-subtitle">' +
      esc(secT("arcSeal", "ARC-Seal (declared tags)")) + "</h4>";
    if (arcSeals.length) {
      const sealRows = [];
      arcSeals.forEach((tags, i) => {
        Object.keys(tags || {}).sort().forEach((tag) => {
          sealRows.push([toDigits(i + 1), esc(tag), esc(tags[tag])]);
        });
      });
      out += secTable(
        [esc(secT("colSignature", "Signature")), esc(secT("colTag", "Tag")),
         esc(secT("colValue", "Declared value"))],
        sealRows, true);
    } else out += secEmpty("noArcSeal");
  }
  return out;
}

/* ---- Transport path: the Recorded chain, read bottom-up --------------- */
function secGapText(seconds) {
  if (seconds == null || isNaN(seconds)) return "—";
  let v = Math.round(Math.abs(seconds));
  const body = v < 60 ? (v + " s")
    : v < 3600 ? (Math.floor(v / 60) + " min " + (v % 60) + " s")
    : (Math.floor(v / 3600) + " h " + Math.floor((v % 3600) / 60) + " min");
  return seconds < 0 ? "−" + body : body;
}

function securityPaneTransport(insp) {
  const transport = insp.transport || {};
  const hops = transport.hops || [];
  let out = secNote("transportNote", "");
  if (!hops.length) {
    out += secEmpty("noHops");
    return out;
  }
  // Total elapsed time between the newest and the oldest dated hop.
  // Hops without an explicit UTC offset cannot be placed on a timeline
  // and never count towards it.
  if (transport.dated_count != null) {
    out += '<p class="sec-result">' +
      esc(secT("transportDated", "Dated hops")) + ": <b>" +
      toDigits(transport.dated_count) + " / " + toDigits(hops.length) + "</b>";
    if (transport.span_text && transport.span_text !== "—") {
      out += '<span class="sec-span"> · ' +
        esc(secT("transportSpan", "Newest to oldest hop")) + ": <b>" +
        esc(transport.span_text) + "</b></span>";
    }
    out += "</p>";
  }
  out += secTable(
    [esc(secT("colHop", "Hop")), esc(secT("colFrom", "From")),
     esc(secT("colBy", "By")), esc(secT("colWith", "With")),
     esc(secT("colFor", "For")), esc(secT("colId", "Id")),
     esc(secT("colDate", "Date")), esc(secT("colDateUtc", "Date (UTC)")),
     esc(secT("colInterval", "Interval since newer hop")),
     esc(secT("colComments", "Comments"))],
    hops.map((h, i) => [toDigits(i + 1), esc(h.from), esc(h.by), esc(h.with),
      esc(h.for), esc(h.id), esc(h.date), esc(h.date_utc || "—"),
      // A negative interval only means the two servers' clocks disagreed.
      secGapText(h.gap_seconds),
      esc((h.comments || []).join("; "))]),
    true);
  return out;
}

/* ---- Sender analysis: From/Sender/Reply-To/Return-Path compared -------- */
function securityPaneSender(insp) {
  const rows = (insp.sender || {}).rows || [];
  let out = secNote("senderNote", "");
  if (!rows.length) {
    out += secEmpty("noSender");
    return out;
  }
  out += secTable(
    [esc(secT("colHeader", "Header")), esc(secT("colRecordedValue", "Recorded value")),
     esc(secT("colDisplayName", "Display name")), esc(secT("colAddress", "Address")),
     esc(secT("colDomain", "Domain"))],
    rows.map((r) => [esc(r.header), esc(r.value), esc(r.name), esc(r.address),
      esc(r.domain)]),
    true);
  return out;
}

/* ---- Links and domains: destinations as inert text -------------------- */
function securityPaneLinks(insp) {
  const links = insp.links || {};
  const anchors = links.anchors || [];
  const plain = links.plain_urls || [];
  let out = secNote("linksNote", "");
  if (!anchors.length && !plain.length) {
    out += secEmpty("noLinks");
    return out;
  }
  if (anchors.length) {
    out += '<h3 class="sec-pane-title">' + esc(secT("tabLinks", "Links and Domains")) + "</h3>";
    out += secTable(
      [esc(secT("colVisibleText", "Visible text")),
       esc(secT("colDestination", "Destination")),
       esc(secT("colNotes", "Notes"))],
      anchors.map((a) => [esc(a.text),
        // Inert by construction: plain text, never an anchor element.
        esc(a.href),
        (a.notes || []).map((n) => esc(secNoteLabel(n))).join(", ")]),
      true);
  } else out += secEmpty("noAnchors");
  out += '<h3 class="sec-pane-title">' + esc(secT("plainUrls", "Bare URLs in the plain-text body")) + "</h3>";
  if (plain.length) {
    out += '<ul class="sec-plain-list" dir="ltr">' +
      plain.map((u) => "<li>" + esc(u) + "</li>").join("") + "</ul>";
  } else out += secEmpty("noLinks");
  return out;
}

/* ---- Attachments: filename observations and observed hashes ----------- */
function securityPaneAttachments(insp) {
  const attachments = insp.attachments || [];
  let out = secNote("attachmentsNote", "");
  if (!attachments.length) {
    out += secEmpty("noAttachments");
    return out;
  }
  out += secTable(
    [esc(secT("colFilename", "Filename")), esc(secT("colMimeType", "Type")),
     esc(secT("colSize", "Size")), esc(secT("colStatus", "Status")),
     esc(secT("colObservedHash", "Observed SHA-256")),
     esc(secT("colNotes", "Notes"))],
    attachments.map((a) => [esc(a.filename), esc(a.mime_type),
      toDigits(a.size == null ? "—" : a.size), esc(a.status), secHash(a.sha256),
      (a.notes || []).map((n) => esc(secNoteLabel(n))).join(", ")]),
    true);
  return out;
}

/* ---- Integrity: the stored EML against its reference hash ------------- */
function securityPaneIntegrity(insp) {
  const integ = insp.integrity || {};
  const comparison = integ.comparison === "match"
    ? '<span class="sec-compare sec-match">' + esc(secT("statusMatch", "match")) + "</span>"
    : integ.comparison === "mismatch"
      ? '<span class="sec-compare sec-mismatch">' + esc(secT("statusMismatch", "mismatch")) + "</span>"
      : '<span class="sec-compare sec-na">' + esc(secCatLabel("unavailable")) + "</span>";
  let out = secNote("integrityNote", "");
  if (integ.comparison === "match") out += '<p class="sec-result">' + esc(secT("integrityMatch", "")) + "</p>";
  if (integ.comparison === "mismatch") out += '<p class="sec-result">' + esc(secT("integrityMismatch", "")) + "</p>";
  const facts = [
    ["colEmlPath", "Archive path", integ.relpath || "—"],
    ["colSize", "Size (bytes)", integ.size == null ? "—" : toDigits(integ.size)],
    ["colObservedHash", "Observed SHA-256", integ.sha256],
    ["secReferenceHash", "Reference hash", integ.reference_hash],
    ["colComparison", "Comparison", comparison],
    ["colStatus", "Status", integ.status],
  ];
  out += '<div class="sec-facts">';
  facts.forEach(([key, fallback, value]) => {
    out += '<div class="sec-kv"><span>' + esc(secT(key, fallback)) +
      '</span><span dir="auto">' + (typeof value === "string" && value.startsWith("<")
        ? value : esc(value)) + "</span></div>";
  });
  out += "</div>";
  if (integ.error) {
    out += '<p class="sec-result sec-na">' + esc(secT("colStatus", "Status")) + ": " +
      esc(integ.error) + "</p>";
  }
  if (!insp.complete) out += '<p class="sec-result sec-na">' + esc(secT("incompleteMessage", "")) + "</p>";
  return out;
}

/* ---- Security report export ------------------------------------------- */
function securityPaneExport(insp) {
  let out = '<h3 class="sec-pane-title">' + esc(secT("exportSection", "Security report export")) + "</h3>";
  out += secNote("exportNote", "");
  out += '<button class="btn btn-primary" id="btnSecurityExport">' + icon("sheet") +
    esc(secT("exportReport", "Export Excel report")) + "</button>";
  out += '<div id="securityExportResult" class="security-export-result"></div>';
  out += '<p class="security-empty">' + esc(toDigits((insp.observations || []).length) + " " +
    secT("observationsTitle", "Observations")) + "</p>";
  return out;
}

async function onSecurityExport() {
  const btn = $("btnSecurityExport");
  if (!btn || !securityInspecting) return;
  btn.disabled = true;
  const id = securityInspecting.messageId;
  try {
    const res = await api().exportMessageSecurityReport(
      id, JSON.stringify({ lang: state.lang }));
    const box = $("securityExportResult");
    const err = errorResultHtml(res);
    if (!res) { /* user cancelled the Save As dialog: silent */ }
    else if (err && box) box.innerHTML = err;
    else if (err) reportError(res);
    else {
      if (box) box.innerHTML = '<p class="security-export-ok">' +
        esc(secT("exportDone", "Security report saved.")) + "</p>";
      toast(esc(secT("exportDone", "Security report saved.")), "success");
    }
  } finally {
    btn.disabled = false;
  }
}

/* --------------------------------------------------------------------- sync */

function renderSyncScreen() {
  const account = activeAccount();
  const box = $("syncAccountBox");
  box.innerHTML = account
    ? icon("user") + "<span>" + esc(account.display_name || account.email) + "</span>"
    : esc(t("accounts.none", "No account"));
  renderSyncControls();
  renderSyncStatus();
  if (state.syncReport) { renderReport(state.syncReport); return; }
  if (state.syncRunning) { renderProgress(null); return; }
  renderSyncIdle();
}

function renderSyncControls() {
  const box = $("syncControls");
  if (state.syncRunning) {
    box.innerHTML =
      '<button class="btn btn-danger" id="btnCancelSync">' + icon("x") +
      esc(t("sync.cancel", "Cancel")) + "</button>" +
      '<button class="btn" id="btnSyncBack">' + icon("archive") +
      esc(t("sync.backToArchive", "Back to Archive")) + "</button>";
    $("btnCancelSync").addEventListener("click", () => {
      showModal(t("sync.cancelTitle", "Cancel Synchronization"),
        esc(t("sync.cancelConfirm",
          "Are you sure you want to cancel email synchronization?")), [
        { label: t("common.no", "No"), primary: true },
        { label: t("common.yes", "Yes"), danger: true, onClick: () => api().cancelSync() },
      ]);
    });
  } else {
    box.innerHTML =
      '<button class="btn btn-primary" id="btnStartSync">' + icon("sync") +
      esc(t("sync.start", "Start Synchronization")) + "</button>" +
      '<button class="btn" id="btnSyncBack">' + icon("archive") +
      esc(t("sync.backToArchive", "Back to Archive")) + "</button>";
    $("btnStartSync").addEventListener("click", onStartSync);
  }
  $("btnSyncBack").addEventListener("click", () => goArchive());
}

async function onStartSync() {
  const account = activeAccount();
  if (!account) { openAccountForm("add"); return; }
  askAttachmentMode(account, (withAttachments) =>
    askPassword(
      t("sync.title", "Synchronization"),
      esc(t("config.password", "Password")) + " — <b>" + esc(account.email) + "</b>",
      (pw) => startSync(account.id, pw, withAttachments)));
}

function renderSyncStatus(s) {
  s = s || {};
  const box = $("syncStatusBox");
  const conn = s.connected
    ? '<b style="color: var(--success)">' + esc(t("sync.connected", "Connected")) + "</b>"
    : '<b>' + esc(t("sync.disconnected", "Not connected")) + "</b>";
  box.innerHTML =
    "<div>" + esc(t("sync.connection", "Connection")) + ": " + conn + "</div>" +
    "<div>" + esc(t("sync.errors", "Errors")) + ": <b>" + toDigits(s.error_count || 0) + "</b></div>" +
    (s.last_error ? '<div class="sync-error" style="margin:8px 0 0">' + esc(s.last_error) + "</div>" : "");
}

function renderSyncIdle() {
  const card = $("syncCard");
  card.innerHTML =
    '<h2 class="card-title">' + esc(t("sync.ready", "Ready")) + "</h2>" +
    '<p class="form-subtitle">' +
      esc(t("sync.idleBody", "Synchronization downloads all messages from every IMAP folder into the local archive. It resumes from the last checkpoint when interrupted.")) +
    "</p>" +
    '<p class="form-subtitle">' +
      esc(t("sync.attachModeHint", "When you start the synchronization, you choose whether attachments are downloaded.")) +
    "</p>" +
    '<div class="progress-block">' +
      '<div class="progress-head"><span>' + esc(t("sync.title", "Synchronization")) + '</span><span class="pct">0%</span></div>' +
      '<div class="progress-track"><div class="progress-fill" style="width:0%"></div></div>' +
    '</div>' +
    '<div class="progress-block">' +
      '<div class="progress-head"><span>' + esc(t("sync.currentFolder", "Current folder")) + '</span><span class="pct">0%</span></div>' +
      '<div class="progress-track"><div class="progress-fill secondary" style="width:0%"></div></div>' +
    '</div>';
}

/* The attachment-mode dialog shown before every synchronization. The mode
   always defaults to "with attachments"; cancelling terminates the flow
   before any IMAP connection is made. */
function askAttachmentMode(account, onStart) {
  let mode = "with";
  const option = (value, label, desc) =>
    '<div class="attach-opt" data-mode="' + value + '" role="radio" ' +
      'aria-checked="false" tabindex="0">' +
      '<span class="attach-opt-radio"></span>' +
      '<span class="attach-opt-text">' +
        '<span class="attach-opt-label">' + esc(label) + "</span>" +
        '<span class="attach-opt-desc">' + esc(desc) + "</span>" +
      "</span>" +
    "</div>";
  const name = esc(account.display_name || account.email);
  showModal(
    t("sync.attachModeTitle", "Synchronization Settings"),
    '<p style="margin:0 0 14px">' +
      esc(t("sync.attachModeBody", "Choose how to synchronize."))
        .replace("{account}", "<b>" + name + "</b>") +
    "</p>" +
    '<div class="attach-opts" role="radiogroup">' +
      option("with", t("sync.attachModeWith", "Download emails with attachments"),
             t("sync.attachModeWithDesc", "With attachments")) +
      option("without", t("sync.attachModeWithout", "Download emails without attachments"),
             t("sync.attachModeWithoutDesc", "Without attachments")) +
    "</div>",
    [
      { label: t("sync.attachModeCancel", "Cancel") },
      {
        label: t("sync.start", "Start Synchronization"), primary: true,
        onClick: () => onStart(mode === "with")
      }
    ]);
  const card = $("modalCard");
  const opts = card.querySelectorAll(".attach-opt");
  const select = (el) => {
    mode = el.getAttribute("data-mode");
    opts.forEach((x) => {
      const on = x === el;
      x.classList.toggle("selected", on);
      x.setAttribute("aria-checked", on ? "true" : "false");
    });
  };
  opts.forEach((el) => {
    el.addEventListener("click", () => select(el));
    el.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(el); }
    });
  });
  if (opts.length) select(opts[0]);
}

async function startSync(accountId, password, withAttachments) {
  state.syncReport = null;
  state.pendingReport = null;
  if (!password) { renderSyncScreen(); return; }
  state.attachMode = withAttachments === false ? "without" : "with";
  state.syncRunning = true;
  state.syncAccountId = accountId;
  renderAccounts();
  renderSyncScreen();
  const res = await api().startSync(accountId, password, withAttachments !== false);
  if (res && res.error_key) {
    state.syncRunning = false;
    state.syncAccountId = null;
    errorModal(res);
    renderSyncScreen();
    return;
  }
  pollProgress();
}

let pollTimer = null;
let pollErrorShown = false;
async function pollProgress() {
  if (pollTimer) clearTimeout(pollTimer);
  const s = await api().getSyncProgress();
  if (!s || s.error_key) {
    // The progress endpoint itself failed. Report it once and keep
    // watching: the sync thread may still be running fine, and the
    // progress view must never freeze on a spinner.
    if (s && s.error_key && !pollErrorShown) {
      reportError(s, { toast: true });
      pollErrorShown = true;
    }
    pollTimer = setTimeout(pollProgress, 2000);
    return;
  }
  pollErrorShown = false;
  if (s.sync_account_id && s.sync_account_id !== state.syncAccountId) {
    state.syncAccountId = s.sync_account_id;
    renderAccounts();
  }
  if (state.view === "sync") {
    if (state.syncReport) renderReport(state.syncReport);
    else if (s.running) renderProgress(s);
    renderSyncStatus(s);
  }
  if (s.running) {
    pollTimer = setTimeout(pollProgress, 500);
  } else {
    state.syncRunning = false;
    const report = state.pendingReport || (s.status && s.status !== "idle" ? s : null);
    state.pendingReport = null;
    // A completed sync changed the archive: analytics results computed from
    // the previous state are obsolete and refresh on next visit (or now).
    if (report) markAnalyticsStale();
    if (report) markContactsStale();
    if (report) markTopicsStale();
    if (report) {
      state.syncReport = report;
      state.accounts = await api().getAccounts();
      renderAccounts();
      if (state.pendingSwitchId) {
        const nextId = state.pendingSwitchId;
        state.pendingSwitchId = null;
        hideModal();
        await doSwitch(nextId);
        return;
      }
      if (state.view === "sync") renderSyncScreen();
    } else if (state.view === "sync") {
      renderSyncScreen();
    }
  }
}

function renderProgress(s) {
  const card = $("syncCard");
  if (!s) {
    card.innerHTML =
      '<h2 class="card-title">' + esc(t("sync.title", "Synchronization")) + "</h2>" +
      '<p class="form-subtitle">' + esc(t("sync.preparing", "Preparing…")) + "</p>" +
      '<div class="progress-track"><div class="progress-fill" style="width:0%"></div></div>';
    return;
  }
  const folderName = state.folderDisplay[s.current_folder] || s.current_folder || "—";
  card.innerHTML =
    '<h2 class="card-title">' + esc(t("sync.statusRunning", "Running")) + "</h2>" +
    '<p class="form-subtitle">' + esc(s.running
      ? t("sync.preparing", "Preparing…")
      : t("sync.statusRunning", "Running")) + "</p>" +
    makeProgress(t("sync.overall", "Overall progress"), s.total_processed, s.total_pending,
                 s.overall_percent) +
    makeProgress(folderName, s.folder_processed, s.folder_pending, s.folder_percent, true) +
    '<div class="progress-grid">' +
    '<div>' + esc(t("sync.foldersProgress", "Folders")) + ': <b>' + toDigits(s.folders_done) + "/" +
      toDigits(s.folders_total) + "</b></div>" +
    '<div>' + esc(t("sync.processed", "Processed")) + ': <b>' + toDigits(s.total_processed) +
      " / " + toDigits(s.total_pending) + "</b></div>" +
    '<div>' + esc(t("sync.speed", "Speed")) + ': <b>' + toDigits(s.speed) + " " +
      esc(t("common.messagesPerSecond", "msg/s")) + "</b></div>" +
    '<div>' + esc(t("sync.eta", "ETA")) + ': <b>' + formatDuration(s.eta_seconds) + "</b></div>" +
    '<div>' + esc(t("sync.elapsed", "Elapsed")) + ': <b>' + formatDuration(s.elapsed_seconds) + "</b></div>" +
    '<div>' + esc(t("sync.errors", "Errors")) + ': <b>' + toDigits((s.error_folders || []).length) + "</b></div>" +
    "</div>" +
    (s.last_error ? '<div class="sync-error">' + esc(s.last_error) + "</div>" : "");
}

function makeProgress(label, done, total, percent, secondary) {
  return '<div class="progress-block">' +
    '<div class="progress-head"><span class="plabel">' + esc(label) + "</span>" +
    '<span class="pct">' + toDigits(percent || 0) + "%</span></div>" +
    '<div class="progress-track"><div class="progress-fill' +
    (secondary ? " secondary" : "") + '" style="width:' + (percent || 0) + '%"></div></div>' +
    '<div class="progress-count">' + toDigits(done) + " / " + toDigits(total) + "</div></div>";
}

function renderReport(r) {
  if (r && r.tls_error) {
    // Untrusted certificate chain: render the error report, then put the
    // bilingual certificate dialog on top so the user can decide.
    openTlsTrustDialog(r);
  }
  const statusKey = {
    completed: "statusCompleted", incomplete: "statusIncomplete",
    cancelled: "statusCancelled", error: "statusError", running: "statusRunning",
  }[r.status] || "statusCompleted";
  const account = state.accounts.find((a) => a.id === (r.account_id || state.syncAccountId));
  const accountName = account ? (account.display_name || account.email) : (r.account_email || "");
  // A classified failure carries a translated error key; the raw server
  // text is kept out of the user-facing report.
  const errorBlock = r.error_key
    ? '<div class="sync-error">' + esc(t(r.error_key, r.error_key)) +
        (r.error_detail ? '<div class="err-detail">' + esc(r.error_detail) + "</div>" : "") +
      "</div>"
    : (r.last_error ? '<div class="sync-error">' + esc(r.last_error) + "</div>" : "");
  const card = $("syncCard");
  card.innerHTML =
    '<h2 class="card-title">' + esc(t("report.title", "Report")) + "</h2>" +
    '<p style="margin:0 0 12px"><span class="status-pill ' + (r.status || "completed") + '">' +
      esc(t("sync." + statusKey, r.status)) + "</span></p>" +
    (accountName
      ? '<div class="sync-account" style="margin-bottom:14px">' + icon("user") +
        "<span>" + esc(accountName) + "</span></div>" : "") +
    '<div class="report-list">' +
    reportRow(t("report.foldersProcessed", "Folders"), r.folders_processed || 0) +
    reportRow(t("report.newMessages", "New"), r.new_messages || 0) +
    reportRow(t("report.deduped", "Already archived (deduplicated)"), r.deduped || 0) +
    reportRow(t("report.archived", "Archived"), r.total_messages || 0) +
    reportRow(t("report.contacts", "Contacts"), r.total_contacts || 0) +
    reportRow(t("report.attachments", "Attachments"), r.total_attachments || 0) +
    reportRow(t("report.failedMessages", "Failed or incomplete messages"),
      r.failed_messages || (r.errors || 0)) +
    reportRow(t("report.attachmentsFailed", "Failed or pending attachments"),
      r.attachments_failed || 0) +
    reportRow(t("report.skippedDeleted", "Skipped (locally deleted)"),
      r.skipped_deleted || 0) +
    reportRow(t("report.elapsed", "Elapsed"), formatDuration(r.elapsed || 0)) +
    "</div>" +
    (r.error_folders && r.error_folders.length
      ? '<div class="sync-error">' + esc(t("report.errorFolders", "Error folders")) + ": " +
        esc(r.error_folders.join(", ")) + "</div>" : "") +
    failedItemsBlock(r) +
    errorBlock +
    '<div class="sync-actions">' +
    '<button class="btn btn-primary" id="btnOpenViewer">' + icon("archive") +
      esc(t("report.openViewer", "Open Archived Emails")) + "</button>" +
    '<button class="btn" id="btnSyncAgain">' + icon("sync") +
      esc(t("report.syncAgain", "Sync Again")) + "</button>" +
    "</div>";
  $("btnOpenViewer").addEventListener("click", () => {
    state.syncReport = null;
    state.syncAccountId = null;
    goArchive();
  });
  $("btnSyncAgain").addEventListener("click", onStartSync);
}

function reportRow(label, value) {
  return '<div class="report-row"><span>' + esc(label) + '</span><b>' +
    (typeof value === "number" ? toDigits(value) : esc(value)) + "</b></div>";
}

/* Optional per-item details of a partial synchronization: the affected
   folder, UID and the sanitized reason, never credentials or raw protocol
   text. Capped so a very bad mailbox cannot flood the report. */
function failedItemsBlock(r) {
  const items = r && r.failed_items ? r.failed_items : [];
  if (!items.length) return "";
  const rows = items.map((it) =>
    '<div class="failed-item"><span class="failed-folder">' + esc(it.folder || "—") +
    '</span><span class="failed-uid">UID ' + toDigits(it.uid || 0) + "</span>" +
    '<span class="failed-reason" dir="auto">' + esc(it.reason || it.stage || "") +
    "</span></div>").join("");
  return '<div class="failed-items-block">' +
    '<div class="failed-items-title">' +
      esc(t("report.failedItems", "Messages needing another synchronization")) +
      " (" + toDigits(items.length) +
      (r.failed_messages > items.length
        ? " " + esc(t("report.of", "of")) + " " + toDigits(r.failed_messages) : "") +
    ")</div>" + rows + "</div>";
}

/* ---------------------------------------------------------- archive health */

/* Read-only Archive Health workspace: archive overview, file availability,
   integrity verification, synchronization health, detailed findings and
   report export. Nothing here can modify an archived file. */

const HEALTH_FINDINGS_PAGE = 25;

const HEALTH_CATEGORIES = ["eml", "attachment", "message", "sync", "folder",
  "database", "unreferenced"];

const HEALTH_STATUSES = ["missing", "inaccessible", "invalid_path",
  "incomplete", "mismatch", "unreferenced", "inconclusive", "unresolved",
  "error", "observed"];

function freshHealthState() {
  return {
    overview: null,       // archive statistics (no scan needed)
    summary: null,        // summary of the last completed scan
    scanStatus: "idle",   // idle | running | completed | partial | cancelled | error
    findings: { rows: [], total: 0, emptyReason: "no_scan" },
    category: "", status: "", page: 1,
    pollTimer: null,
  };
}

function pascalCase(value) {
  // "invalid_path" -> "InvalidPath": builds the suffix of one of the
  // health.* category/status locale keys.
  return String(value || "").split(/[_\s]+/)
    .map((part) => part ? part.charAt(0).toUpperCase() + part.slice(1) : "")
    .join("");
}

function healthCatLabel(cat) {
  return t("health.cat" + pascalCase(cat), cat || "—");
}

function healthStatusLabel(status) {
  return t("health.status" + pascalCase(status), status || "—");
}

/* Status → pill class for consistent severity coloring across the cards
   and the findings table. Verified/healthy states are deliberately not
   invented: only classifications the backend actually produced. */
function healthStatusClass(status) {
  if (["missing", "mismatch", "error", "invalid_path"].indexOf(status) >= 0)
    return "danger";
  if (["inaccessible", "inconclusive", "unresolved", "unreferenced",
       "incomplete"].indexOf(status) >= 0)
    return "warn";
  if (status === "observed") return "info";
  return "";
}

function healthStatusPill(status) {
  return '<span class="status-pill ' + (healthStatusClass(status) || "muted") +
    '">' + esc(healthStatusLabel(status)) + "</span>";
}

function formatBytes(value) {
  const n = Number(value);
  if (value === null || value === undefined || isNaN(n)) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = n, i = 0;
  while (size >= 1024 && i < units.length - 1) { size /= 1024; i++; }
  return toDigits(i === 0 ? size : (Math.round(size * 10) / 10)) + " " + units[i];
}

function healthNumber(value) {
  // Unknown is shown as unknown — never as a reassuring zero.
  if (value === null || value === undefined) return "—";
  return toDigits(value);
}

function goHealth() {
  show("health");
  state.health = state.health || freshHealthState();
  loadHealthOverview();
  loadHealthFindings();
}

async function loadHealthOverview() {
  const h = state.health || (state.health = freshHealthState());
  const res = await api().healthOverview();
  if (!res || res.error_key) {
    if (res) reportError(res);
    $("healthKpis").innerHTML = "";
    $("healthEmpty").classList.remove("hidden");
    $("healthEmpty").innerHTML = res
      ? '<p class="state-text">' + esc(t(res.error_key, "Archive Health is unavailable.")) + "</p>"
      : "";
    return;
  }
  h.overview = res;
  $("healthEmpty").classList.add("hidden");
  renderHealthKpis(res);
  renderHealthSyncCard(res);
  renderHealthScanMeta();
}

function kpiCard(label, value, sub, hint) {
  return '<div class="an-kpi">' +
    '<div class="an-kpi-label">' + esc(label) + "</div>" +
    '<div class="an-kpi-value">' + (value === "—" ? "—" : value) + "</div>" +
    (sub ? '<div class="an-kpi-sub">' + sub + "</div>" : "") +
    (hint ? '<div class="an-kpi-hint">' + esc(hint) + "</div>" : "") +
    "</div>";
}

function renderHealthKpis(o) {
  const k = $("healthKpis");
  const sub = (label, value) =>
    '<div>' + esc(label) + ": <b>" + healthNumber(value) + "</b></div>";
  k.innerHTML =
    kpiCard(t("health.totalMessages", "Archived messages"),
      healthNumber(o.messages),
      '<div>' + healthNumber(o.messages_complete) + " " +
        esc(t("health.complete", "complete")) + " · " +
        healthNumber(o.messages_incomplete) + " " +
        esc(t("health.incomplete", "incomplete")) + "</div>") +
    kpiCard(t("health.attachmentRecords", "Attachment records"),
      healthNumber(o.attachment_records),
      sub(t("health.available", "locally available"), o.attachment_records_available) +
      sub(t("health.notDownloaded", "intentionally not downloaded"),
          o.attachment_records_not_downloaded),
      t("health.recordsVsFiles",
        "Records are metadata rows — not the same as files on disk.")) +
    kpiCard(t("health.folders", "Folders"),
      healthNumber(o.folders),
      sub(t("health.foldersWithError", "folders with error state"),
          o.folders_with_error)) +
    kpiCard(t("health.databaseSize", "Database size"),
      formatBytes(o.database_bytes)) +
    kpiCard(t("health.emlStorage", "EML files on disk"),
      healthNumber(o.unique_eml_files),
      sub(t("health.storageUsage", "storage used"),
          formatBytes(o.eml_bytes))) +
    kpiCard(t("health.attachmentStorage", "Attachment files on disk"),
      healthNumber(o.unique_attachment_files),
      sub(t("health.storageUsage", "storage used"),
          formatBytes(o.attachment_bytes)),
      t("health.metadataIsNotDisk",
        "Metadata volume is a logical sum and never equals disk usage.")) +
    kpiCard(t("health.lastSuccessfulSync", "Last successful synchronization"),
      o.last_successful_sync ? formatDate(o.last_successful_sync) : "—",
      sub(t("health.syncRuns", "runs in history"), o.sync_runs)) +
    kpiCard(t("health.lastHealthScan", "Last completed health scan"),
      o.last_health_scan ? formatDate(o.last_health_scan) : "—");
}

function healthSection(title, rowsHtml, note) {
  return '<h2 class="card-title">' + esc(title) + "</h2>" +
    '<div class="an-compare-table-wrap"><table class="an-compare-table">' +
    rowsHtml + "</table></div>" +
    (note ? '<p class="an-chart-sub">' + esc(note) + "</p>" : "");
}

function kvRowHtml(label, value, num) {
  return '<tr><td>' + esc(label) + '</td><td' +
    (num ? ' class="num"' : "") + ">" + (num !== false ? value : esc(value)) +
    "</td></tr>";
}

function renderHealthSyncCard(o) {
  const card = $("healthSyncCard");
  const runs = o.sync_runs || [];
  const syncStatusKey = {
    completed: "statusCompleted", incomplete: "statusIncomplete",
    cancelled: "statusCancelled", error: "statusError", running: "statusRunning",
  };
  const runRow = (r) => {
    const statusKey = "sync." + (syncStatusKey[r.status] || "statusCompleted");
    return "<tr><td>" + esc(formatDate(r.finished_at || r.started_at)) +
      "</td><td>" + esc(t(statusKey, r.status)) + "</td><td class='num'>" +
      healthNumber(r.new_messages) + " " +
      esc(t("health.newAbbr", "new")) + "</td><td class='num'>" +
      healthNumber(r.errors) + " " + esc(t("health.errorsAbbr", "errors")) +
      "</td></tr>";
  };
  const rows = runs.length ? runs.map(runRow).join("") :
    kvRowHtml(t("health.noSyncHistory", "No synchronization recorded yet"), "—", false);
  card.innerHTML = healthSection(
    t("health.syncHealthTitle", "Synchronization health"),
    kvRowHtml(t("health.lastSyncStatus", "Last synchronization"),
      t("sync." + (syncStatusKey[o.last_sync_status] || "statusCompleted"),
        o.last_sync_status || "—"), false) +
    kvRowHtml(t("health.unresolvedFailures", "Unresolved message-fetch failures"),
      healthNumber(o.sync_unresolved_failures)) +
    rows,
    t("health.syncNote",
      "Historical failures belong to the runs above; unresolved failures still need another synchronization. Locally deleted messages are never counted as failures."));
}

function renderHealthScanMeta() {
  const h = state.health;
  const box = $("healthScanMeta");
  const s = h ? h.summary : null;
  if (!s) {
    box.innerHTML = '<span class="an-note">' + icon("info") +
      esc(t("health.noScanYet",
        "Run a Quick Check or Full Check to verify this archive.")) + "</span>";
    return;
  }
  const kind = s.kind === "full"
    ? t("health.fullCheck", "Full Check") : t("health.quickCheck", "Quick Check");
  const statusKey = {
    completed: "health.statusCompleted", partial: "health.statusPartial",
    cancelled: "health.statusCancelled", error: "health.statusError",
  }[s.status] || "health.statusUnknown";
  const cancelNote = h.scanNote ? '<span class="an-note warn">' +
    esc(h.scanNote) + "</span>" : "";
  box.innerHTML =
    '<span class="an-note">' + esc(kind) + " · " +
      esc(t(statusKey, s.status)) + "</span>" +
    "<span>" + esc(t("health.scanTime", "Scan time")) + ": <b>" +
      (s.started_at ? formatDate(s.started_at) : "—") + "</b></span>" +
    "<span>" + esc(t("health.findings", "Findings")) + ": <b>" +
      toDigits(s.findings_total || 0) + "</b></span>" +
    (s.elapsed ? "<span>" + esc(t("health.elapsed", "Elapsed")) + ": <b>" +
      formatDuration(s.elapsed || 0) + "</b></span>" : "") +
    cancelNote;
  $("btnHealthExport").disabled = false;
}

function bindHealthButtons() {
  $("btnHealthQuick").addEventListener("click", () => startHealthScan("quick"));
  $("btnHealthFull").addEventListener("click", () => startHealthScan("full"));
  $("btnHealthCancel").addEventListener("click", () => {
    showModal(t("health.cancelTitle", "Cancel health scan"),
      esc(t("health.cancelConfirm",
        "Are you sure you want to cancel the health scan? Partial results are kept.")), [
      { label: t("common.no", "No"), primary: true },
      { label: t("common.yes", "Yes"), danger: true, onClick: () => api().cancelHealthScan() },
    ]);
  });
  $("btnHealthExport").addEventListener("click", onHealthExport);
  $("btnSecurityBack").addEventListener("click", securityBackToMessage);
  $("healthFilterCategory").addEventListener("change", () => {
    state.health.category = $("healthFilterCategory").value;
    state.health.page = 1;
    loadHealthFindings();
  });
  $("healthFilterStatus").addEventListener("change", () => {
    state.health.status = $("healthFilterStatus").value;
    state.health.page = 1;
    loadHealthFindings();
  });
}

function fillHealthFilters() {
  const cat = $("healthFilterCategory");
  const st = $("healthFilterStatus");
  const h = state.health;
  cat.innerHTML = '<option value="">' +
    esc(t("health.allCategories", "All categories")) + "</option>" +
    HEALTH_CATEGORIES.map((c) =>
      '<option value="' + c + '">' + esc(healthCatLabel(c)) + "</option>").join("");
  st.innerHTML = '<option value="">' +
    esc(t("health.allStatuses", "All statuses")) + "</option>" +
    HEALTH_STATUSES.map((s) =>
      '<option value="' + s + '">' + esc(healthStatusLabel(s)) + "</option>").join("");
  cat.value = h.category;
  st.value = h.status;
}

async function startHealthScan(kind) {
  const res = await api().startHealthScan(kind);
  if (!res || res.error_key) { if (res) reportError(res); return; }
  state.health = state.health || freshHealthState();
  state.health.summary = null;
  state.health.scanStatus = "running";
  state.health.scanNote = "";
  $("healthEmpty").classList.add("hidden");
  pollHealth();
}

let healthPollErrorShown = false;
async function pollHealth() {
  const h = state.health || (state.health = freshHealthState());
  if (h.pollTimer) clearTimeout(h.pollTimer);
  const s = await api().getHealthProgress();
  if (!s || s.error_key) {
    if (s && s.error_key && !healthPollErrorShown) {
      reportError(s, { toast: true });
      healthPollErrorShown = true;
    }
    h.pollTimer = setTimeout(pollHealth, 2000);
    return;
  }
  healthPollErrorShown = false;
  if (state.view === "health") renderHealthProgress(s);
  if (s.running) {
    h.pollTimer = setTimeout(pollHealth, 500);
    return;
  }
  h.pollTimer = null;
  h.scanStatus = s.status;
  h.summary = s.summary || null;
  // A scan that was cancelled, failed, or produced partial results keeps
  // its exact status — never displayed as completed.
  if (s.status === "cancelled")
    h.scanNote = t("health.cancelledNote",
      "Cancelled: partial results only — some stages did not run.");
  else if (s.status === "error")
    h.scanNote = t("health.errorNote", "The scan failed before finishing.");
  else if (s.status === "partial")
    h.scanNote = t("health.partialNote",
      "The database check failed; the file checks still ran with what the database could give.");
  else h.scanNote = "";
  if (state.view === "health") {
    renderHealthScanMeta();
    loadHealthOverview();
    loadHealthFindings();
  }
}

function renderHealthProgress(s) {
  const box = $("healthProgress");
  $("btnHealthCancel").classList.toggle("hidden", !s.running);
  if (!s.running) {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");
  const stage = t(s.stage_key || "health.stageRunning",
    s.stage_key || "Running");
  box.innerHTML =
    '<div class="progress-head"><span class="plabel">' +
      esc(t("health.scanRunning", "Health scan running")) + " — " + esc(stage) +
      "</span><span class='pct'>" + toDigits(s.percent || 0) + "%</span></div>" +
    '<div class="progress-track"><div class="progress-fill" style="width:' +
      (s.percent || 0) + '%"></div></div>' +
    '<div class="progress-count">' + toDigits(s.processed || 0) + " / " +
      toDigits(s.total || 0) + " · " + esc(t("health.elapsed", "Elapsed")) +
      " " + formatDuration(s.elapsed_seconds || 0) + "</div>";
}

function renderHealthSummaryCards() {
  const h = state.health;
  const s = h ? h.summary : null;
  // Database card: shows the last scan's database verification results.
  const db = $("healthDbCard");
  if (!s) {
    db.innerHTML = healthSection(
      t("health.dbVerificationTitle", "Database verification"),
      kvRowHtml(t("health.dbQuickCheck", "SQLite quick check"), "—", false),
      t("health.noScanYetShort", "Run a check to verify the database."));
  } else {
    const integrity = s.kind === "full"
      ? (s.database_integrity_check === "ok"
        ? t("health.ok", "OK") : t("health.problemsFound", "Problems found"))
      : t("health.notRunInQuick", "Not run in a Quick Check");
    const fkRaw = s.database_foreign_key_check;
    const fk = fkRaw === "ok" ? t("health.ok", "OK")
      : (fkRaw === "not_run"
        ? t("health.notRunInQuick", "Not run in a Quick Check")
        : (s.kind === "full" ? t("health.problemsFound", "Problems found")
           : t("health.notRunInQuick", "Not run in a Quick Check")));
    const quickOk = s.database_quick_check === "ok";
    db.innerHTML = healthSection(
      t("health.dbVerificationTitle", "Database verification"),
      kvRowHtml(t("health.dbQuickCheck", "SQLite quick check"),
        quickOk ? t("health.ok", "OK")
          : t("health.problemsFound", "Problems found"), false) +
      kvRowHtml(t("health.dbIntegrityCheck", "SQLite integrity check"),
        integrity, false) +
      kvRowHtml(t("health.dbForeignKeyCheck", "Foreign-key consistency"),
        fk, false) +
      kvRowHtml(t("health.orphanRecords", "Orphan record checks"),
        (s.database_orphans && Object.keys(s.database_orphans).length)
          ? t("health.problemsFound", "Problems found")
          : t("health.ok", "OK"), false));
  }

  // File availability card.
  const files = $("healthFilesCard");
  const availability = (label, present, missing, inaccessible, invalid) =>
    kvRowHtml(label,
      '<span>' + healthNumber(present) + " " + esc(t("health.present", "present")) +
      (missing ? ' · <b class="danger-text">' + toDigits(missing) + " " +
        esc(t("health.missing", "missing")) + "</b>" : "") +
      (inaccessible ? " · " + toDigits(inaccessible) + " " +
        esc(t("health.inaccessible", "inaccessible")) : "") +
      (invalid ? " · " + toDigits(invalid) + " " +
        esc(t("health.invalid", "invalid paths")) : "") + "</span>", false);
  if (!s) {
    files.innerHTML = healthSection(
      t("health.fileAvailabilityTitle", "File availability"),
      kvRowHtml(t("health.emlFiles", "Referenced EML files"), "—", false) +
      kvRowHtml(t("health.attachmentFiles", "Referenced attachment files"),
        "—", false),
      t("health.noScanYetShort", "Run a check to verify file availability."));
  } else {
    files.innerHTML = healthSection(
      t("health.fileAvailabilityTitle", "File availability"),
      availability(t("health.emlFiles", "Referenced EML files"),
        s.eml_present, s.eml_missing, s.eml_inaccessible, s.eml_invalid_path) +
      availability(t("health.attachmentFiles", "Referenced attachment files"),
        s.attachments_present, s.attachments_missing,
        s.attachments_inaccessible, s.attachments_invalid_path) +
      kvRowHtml(t("health.notDownloaded", "Attachments intentionally not downloaded"),
        healthNumber(s.attachments_not_downloaded)) +
      kvRowHtml(t("health.incompleteMessages", "Incomplete messages"),
        healthNumber(s.messages_incomplete)));
  }

  // Integrity card — hashing is only meaningful after a full scan.
  const integrityCard = $("healthIntegrityCard");
  if (!s || s.kind !== "full") {
    integrityCard.innerHTML = healthSection(
      t("health.integrityTitle", "Integrity verification"),
      kvRowHtml(t("health.emlHashVerification", "EML hash verification"),
        s ? t("health.quickOnly", "Quick Check does not hash files.")
          : "—", false) +
      kvRowHtml(t("health.attachmentHashes", "Attachment hash observations"),
        t("health.fullCheckOnly", "Computed only by a Full Check."), false),
      t("health.integrityNote",
        "A stored message hash is a valid reference for the exact stored file, including the partial EML of a message archived without attachments."));
  } else {
    const verified = (s.eml_verified || 0) + (s.eml_verified_partial || 0);
    integrityCard.innerHTML = healthSection(
      t("health.integrityTitle", "Integrity verification"),
      kvRowHtml(t("health.emlHashVerification", "EML files verified against their reference hash"),
        healthNumber(verified) +
          (s.eml_verified_partial
            ? '<span class="an-kpi-sub">(' + toDigits(s.eml_verified) + " " +
              esc(t("health.complete", "complete")) + " · " +
              toDigits(s.eml_verified_partial) + " " +
              esc(t("health.partialFiles", "partial")) + ")</span>" : ""),
        false) +
      kvRowHtml(t("health.emlMismatch", "EML hash mismatches"),
        healthNumber(s.eml_mismatch)) +
      kvRowHtml(t("health.emlInconclusive", "Inconclusive (file changed during scan)"),
        healthNumber(s.eml_hash_inconclusive)) +
      kvRowHtml(t("health.attachmentHashes", "Attachment files hashed (observations)"),
        healthNumber(s.attachment_files_observed)) +
      kvRowHtml(t("health.unreferencedFiles", "Unreferenced files found"),
        healthNumber((s.unreferenced_eml || 0) + (s.unreferenced_attachments || 0))),
      t("health.observedNote",
        "Attachment hashes are observations of the current files — no trusted reference hash exists, so they are not verified integrity results."));
  }
}

async function loadHealthFindings() {
  const h = state.health || (state.health = freshHealthState());
  fillHealthFilters();
  renderHealthSummaryCards();
  const offset = (h.page - 1) * HEALTH_FINDINGS_PAGE;
  const res = await api().healthFindings(offset, HEALTH_FINDINGS_PAGE,
    h.category, h.status);
  if (!res || res.error_key) {
    if (res) reportError(res);
    $("healthFindings").innerHTML = "";
    return;
  }
  h.findings = res;
  renderHealthFindings();
}

function renderHealthFindings() {
  const h = state.health;
  const box = $("healthFindings");
  const res = h.findings;
  if (res.emptyReason === "no_scan") {
    box.innerHTML = '<div class="an-empty" style="padding:30px 16px">' +
      icon("shield") +
      '<p class="state-title">' + esc(t("health.noScanTitle", "No health scan yet")) + "</p>" +
      '<p class="state-text">' + esc(t("health.noScanBody",
        "Run a Quick Check or Full Check to see detailed findings.")) + "</p></div>";
    $("healthFindingsPager").innerHTML = "";
    return;
  }
  if (!res.rows.length) {
    box.innerHTML = '<div class="an-empty" style="padding:30px 16px">' +
      icon("check") +
      '<p class="state-title">' + esc(t("health.noFindingsTitle", "No findings")) + "</p>" +
      '<p class="state-text">' + esc(t("health.noFindingsBody",
        "No findings match the current filter.")) + "</p></div>";
    $("healthFindingsPager").innerHTML = "";
    return;
  }
  const hashCell = (value) =>
    value ? '<span class="health-hash" title="' + esc(value) + '">' +
      esc(value) + "</span>" : "—";
  const rows = res.rows.map((f) => {
    const affected = f.path || f.subject || "—";
    const actions = f.message_id
      ? '<button class="btn small" data-health-msg="' + f.message_id + '">' +
          esc(t("health.showMessage", "Show message")) + "</button>"
      : (f.folder_id
        ? '<button class="btn small" data-health-folder="' + f.folder_id + '">' +
            esc(t("health.showFolder", "Show folder")) + "</button>"
        : "");
    return "<tr>" +
      "<td>" + esc(healthCatLabel(f.category)) + "</td>" +
      "<td>" + healthStatusPill(f.status) + "</td>" +
      '<td class="health-affected" title="' + esc(affected) + '">' +
        (f.message_id ? "[#" + toDigits(f.message_id) + "] " : "") +
        esc(affected) + "</td>" +
      "<td>" + esc(f.folder || "—") + "</td>" +
      '<td class="health-expl" dir="auto">' +
        esc(t(f.explanation_key, f.explanation_key || "")) +
        (f.detail ? " — " + esc(f.detail) : "") + "</td>" +
      "<td>" + esc(f.verified_at ? formatDate(f.verified_at) : "—") + "</td>" +
      "<td>" + hashCell(f.expected_hash) + "</td>" +
      "<td>" + hashCell(f.observed_hash) + "</td>" +
      '<td class="health-actions">' + actions + "</td>" +
    "</tr>";
  }).join("");
  box.innerHTML = '<div class="health-table-wrap"><table class="health-table">' +
    "<thead><tr>" +
    "<th>" + esc(t("health.colCategory", "Category")) + "</th>" +
    "<th>" + esc(t("health.colStatus", "Status")) + "</th>" +
    "<th>" + esc(t("health.colAffected", "Affected message or file")) + "</th>" +
    "<th>" + esc(t("health.colFolder", "Folder")) + "</th>" +
    "<th>" + esc(t("health.colExplanation", "Explanation")) + "</th>" +
    "<th>" + esc(t("health.colVerifiedAt", "Verified at")) + "</th>" +
    "<th>" + esc(t("health.colExpectedHash", "Expected hash")) + "</th>" +
    "<th>" + esc(t("health.colObservedHash", "Observed hash")) + "</th>" +
    "<th></th>" +
    "</tr></thead><tbody>" + rows + "</tbody></table></div>";
  box.querySelectorAll("[data-health-msg]").forEach((btn) =>
    btn.addEventListener("click", () =>
      openMessageFromHealth(Number(btn.getAttribute("data-health-msg")))));
  box.querySelectorAll("[data-health-folder]").forEach((btn) =>
    btn.addEventListener("click", () =>
      openFolderFromHealth(Number(btn.getAttribute("data-health-folder")))));
  renderHealthPager();
}

function renderHealthPager() {
  const h = state.health;
  const res = h.findings;
  const pages = Math.max(1, Math.ceil(res.total / HEALTH_FINDINGS_PAGE));
  const cur = Math.min(h.page, pages);
  const from = (cur - 1) * HEALTH_FINDINGS_PAGE + 1;
  const to = Math.min(res.total, cur * HEALTH_FINDINGS_PAGE);
  $("healthFindingsPager").innerHTML =
    "<span>" + esc(t("health.showing", "Showing")) + " " +
      toDigits(from) + "–" + toDigits(to) + " " +
      esc(t("health.of", "of")) + " " + toDigits(res.total) + "</span>" +
    '<span class="health-pager-btns">' +
    '<button class="btn small" id="healthPgPrev" ' +
      (cur <= 1 ? "disabled" : "") + ">" +
      esc(t("list.prev", "Previous")) + "</button>" +
    '<button class="btn small" id="healthPgNext" ' +
      (cur >= pages ? "disabled" : "") + ">" +
      esc(t("list.next", "Next")) + "</button>" +
    "</span>";
  const prev = $("healthPgPrev"), next = $("healthPgNext");
  if (prev) prev.addEventListener("click", () => {
    h.page = Math.max(1, cur - 1); loadHealthFindings();
  });
  if (next) next.addEventListener("click", () => {
    h.page = Math.min(pages, cur + 1); loadHealthFindings();
  });
}

function openMessageFromHealth(messageId) {
  goArchive();
  openMessage(messageId);
}

function openFolderFromHealth(folderId) {
  state.filters.folder_id = folderId;
  state.page = 1;
  goArchive();
  const sel = $("filterFolder");
  if (sel) sel.value = folderId;
}

async function onHealthExport() {
  const btn = $("btnHealthExport");
  btn.disabled = true;
  try {
    const res = await api().exportHealthReport(JSON.stringify({}));
    if (!res) { /* user cancelled the save dialog: silent */ }
    else if (res.error_key) reportError(res);
    else toast(t("health.exportDone",
      "Health report saved."), "success");
  } finally {
    btn.disabled = false;
  }
}

/* ---------------------------------------------------- certificate trust */

function openTlsTrustDialog(r) {
  const cert = r.tls_error || {};
  const accountId = r.account_id || state.syncAccountId;
  const account = state.accounts.find((a) => a.id === accountId);
  const serverLine = esc(cert.host || "") + (cert.port ? ":" + toDigits(cert.port) : "");
  const pairs = (cert.sha256 || "").match(/.{2}/g);
  const fingerprint = pairs ? pairs.join(":") : esc(cert.sha256 || "");
  const accountName = account ? (account.email || account.imap_host || "") : "";
  const row = (label, value) =>
    '<div class="cert-row"><span>' + esc(label) + "</span><b>" + esc(value || "—") + "</b></div>";
  const body =
    (cert.pin_mismatch
      ? '<div class="sync-error" style="margin:0 0 12px">' +
        esc(t("tls.pinMismatch", "The certificate no longer matches the certificate you previously trusted for this account.")) + "</div>"
      : '<p style="margin:0 0 12px">' +
        esc(t("tls.body", "The IMAP server's TLS certificate could not be verified.")) + "</p>") +
    '<div class="cert-card">' +
    row(t("tls.server", "Server"), (accountName ? accountName + " · " : "") + serverLine) +
    row(t("tls.subject", "Subject"), cert.subject) +
    row(t("tls.issuer", "Issuer"), cert.issuer) +
    row(t("tls.validFrom", "Valid from"), cert.valid_from) +
    row(t("tls.validTo", "Valid until"), cert.valid_to) +
    "</div>" +
    '<div class="cert-fp-label">' + esc(t("tls.fingerprint", "SHA-256 fingerprint")) + "</div>" +
    '<div class="cert-fingerprint">' + fingerprint + "</div>" +
    '<p class="cert-hint">' +
      esc(t("tls.trustHint", "Trusting remembers this certificate for this account only; MailDaan refuses to connect when it changes.")) +
    "</p>";
  showModal(t("tls.title", "Untrusted certificate"), body, [
    { label: t("common.cancel", "Cancel") },
    {
      label: t("tls.importCa", "Import CA certificate"), primary: true, keepOpen: false,
      onClick: () => onImportCa(r)
    },
    {
      label: t("tls.trust", "Trust this certificate"), danger: true,
      onClick: () => onTrustCertificate(r, cert)
    }
  ]);
}

async function onTrustCertificate(r, cert) {
  const accountId = r.account_id || state.syncAccountId;
  const res = await api().trustServerCertificate(accountId, cert.sha256 || "");
  if (!res) return;
  if (res.error_key) { errorModal(res); return; }
  if (res.error) { infoModal(t("common.error", "Error"), res.error); return; }
  restartSyncAfterTrust(accountId);
}

async function onImportCa(r) {
  const accountId = r.account_id || state.syncAccountId;
  const res = await api().importCaCertificate(accountId);
  if (!res) return;  // file picker cancelled
  if (res.error_key || res.error) { reportError(res); return; }
  restartSyncAfterTrust(accountId);
}

function restartSyncAfterTrust(accountId) {
  const account = state.accounts.find((a) => a.id === accountId);
  if (!account) return;
  state.syncReport = null;
  askPassword(
    t("sync.title", "Synchronization"),
    esc(t("config.password", "Password")) + " — <b>" + esc(account.email) + "</b>",
    (pw) => startSync(account.id, pw, state.attachMode !== "without"));
}

/* ------------------------------------------------- local organization */

// Mirrors storage.NOTE_MAX: the backend rejects longer notes, and the field
// caps the input so the user never types past the limit silently.
const NOTE_MAX_CHARS = 8000;

function freshOrgState() {
  return {
    starred: 0,
    tags: [],           // [{id, name, color, count}]
    collections: [],    // [{id, name, count}]
    searches: [],       // [{id, name, filters, updated_at}]
    collapsed: {},      // sidebar group collapse state, in-session only
    activeSearchId: null, // saved search whose filters are currently loaded
    searchOverride: null, // {filters} — saved-search parts the controls can't show
    filter: null,       // {type:"starred"} | {type:"tag",ids:[..]} | {type:"collection",id}
  };
}

// Sidebar data for the active account: starred count, tags and collections
// with per-item message counts, and saved searches. Re-fetched after every
// organization change so counts stay exact.
async function loadOrganization() {
  const data = await api().listOrganization();
  if (!data || data.error_key) {
    if (data && data.error_key && state.view === "archive")
      toast(errorResultHtml(data), "error");
    return;
  }
  state.org.starred = data.starred || 0;
  state.org.tags = data.tags || [];
  state.org.collections = data.collections || [];
  state.org.searches = data.searches || [];
  renderOrgSidebar();
  renderOrgFilterBar();
}

function tagName(id) {
  const tg = state.org.tags.find((x) => x.id === id);
  return tg ? tg.name : null;
}
function collectionName(id) {
  const c = state.org.collections.find((x) => x.id === id);
  return c ? c.name : null;
}

function renderOrgSidebar() {
  const list = $("orgList");
  if (!list) return;
  const f = state.org.filter || {};
  const activeSearch = state.org.activeSearchId != null
    && state.org.searches.find((s) => s.id === state.org.activeSearchId);
  let html = "";
  // Starred: the dedicated view of starred messages.
  html +=
    '<li class="org-item' + (f.type === "starred" ? " active" : "") +
    '" data-org-starred="1" title="' + esc(t("org.starredTitle", "Starred messages")) + '">' +
      icon("star") +
      '<span class="org-name">' + esc(t("org.starred", "Starred")) + "</span>" +
      '<span class="org-count">' + toDigits(state.org.starred || 0) + "</span></li>";
  // Collapsible groups: tags, collections, saved searches. Each head shows
  // its item count; a group with a create affordance carries a plus button.
  const group = (key, label, count, body, create) => {
    const collapsed = !!state.org.collapsed[key];
    return "<li>" +
      '<div class="org-group">' +
        '<button type="button" class="org-group-head" data-group="' + key +
          '" data-collapsed="' + (collapsed ? 1 : 0) +
          '" aria-expanded="' + (!collapsed) + '">' +
          icon("chevron") +
          '<span class="org-group-name">' + esc(label) + "</span>" +
          '<span class="org-count">' + toDigits(count) + "</span>" +
        "</button>" +
        (create ? '<button type="button" class="org-group-add" data-group-add="' + key +
          '" title="' + esc(t("org.create" + (key === "tags" ? "Tag" : "Collection"),
            key === "tags" ? "New tag" : "New collection")) +
          '" aria-label="' + esc(t("common.create", "Create")) + '">' + icon("plus") + "</button>" : "") +
      "</div>" +
      '<ul class="org-group-body"' + (collapsed ? ' style="display:none"' : "") + ">" +
      body + "</ul></li>";
  };
  // Tags
  let tagsBody = "";
  for (const tg of state.org.tags) {
    const active = f.type === "tag" && f.ids && f.ids.indexOf(tg.id) >= 0;
    tagsBody +=
      '<li class="org-item' + (active ? " active" : "") + '" data-org-tag="' + tg.id +
      '" title="' + esc(tg.name) + '">' +
        '<span class="tag-dot" data-color="' + esc(tg.color || "gray") + '"></span>' +
        '<span class="org-name">' + esc(tg.name) + "</span>" +
        '<span class="org-count">' + toDigits(tg.count || 0) + "</span>" +
        '<button type="button" class="org-edit" data-tag-edit="' + tg.id +
          '" title="' + esc(t("common.edit", "Edit")) +
          '" aria-label="' + esc(t("org.editTag", "Edit tag")) + '">' + icon("edit") + "</button>" +
      "</li>";
  }
  if (!state.org.tags.length)
    tagsBody += '<li class="org-empty">' +
      esc(t("org.noTags", "No tags yet.")) + "</li>";
  html += group("tags", t("org.tags", "Tags"), state.org.tags.length, tagsBody, true);
  // Collections
  let colsBody = "";
  for (const c of state.org.collections) {
    const active = f.type === "collection" && f.id === c.id;
    colsBody +=
      '<li class="org-item' + (active ? " active" : "") + '" data-org-collection="' + c.id +
      '" title="' + esc(c.name) + '">' +
        icon("bookmark") +
        '<span class="org-name">' + esc(c.name) + "</span>" +
        '<span class="org-count">' + toDigits(c.count || 0) + "</span>" +
        '<button type="button" class="org-edit" data-collection-edit="' + c.id +
          '" title="' + esc(t("common.edit", "Edit")) +
          '" aria-label="' + esc(t("org.editCollection", "Edit collection")) + '">' + icon("edit") + "</button>" +
      "</li>";
  }
  if (!state.org.collections.length)
    colsBody += '<li class="org-empty">' +
      esc(t("org.noCollections", "No collections yet.")) + "</li>";
  html += group("collections", t("org.collections", "Collections"),
    state.org.collections.length, colsBody, true);
  // Saved searches
  let srchBody = "";
  for (const s of state.org.searches) {
    const active = activeSearch && activeSearch.id === s.id;
    srchBody +=
      '<li class="org-item' + (active ? " active" : "") + '" data-org-search="' + s.id +
      '" title="' + esc(s.name) + '">' +
        icon("search") +
        '<span class="org-name">' + esc(s.name) + "</span>" +
        '<button type="button" class="org-edit" data-search-edit="' + s.id +
          '" title="' + esc(t("common.edit", "Edit")) +
          '" aria-label="' + esc(t("org.editSearch", "Edit saved search")) + '">' + icon("edit") + "</button>" +
      "</li>";
  }
  if (!state.org.searches.length)
    srchBody += '<li class="org-empty">' +
      esc(t("org.noSearches", "No saved searches yet.")) + "</li>";
  html += group("searches", t("org.savedSearches", "Saved searches"),
    state.org.searches.length, srchBody, false);
  list.innerHTML = html;
  bindOrgSidebar();
}

function bindOrgSidebar() {
  const list = $("orgList");
  if (!list) return;
  list.querySelectorAll(".org-group-head").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.getAttribute("data-group");
      state.org.collapsed[key] = !state.org.collapsed[key];
      renderOrgSidebar();
    });
  });
  list.querySelectorAll("[data-group-add]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const key = btn.getAttribute("data-group-add");
      if (key === "tags") openTagEditModal(null);
      else if (key === "collections") openCollectionEditModal(null);
    });
  });
  const starredItem = list.querySelector("[data-org-starred]");
  if (starredItem) starredItem.addEventListener("click",
    () => toggleOrgFilter({ type: "starred" }));
  list.querySelectorAll("[data-org-tag]").forEach((el) => {
    el.addEventListener("click", (e) => {
      if (e.target.closest("[data-tag-edit]")) return;
      toggleOrgFilter({ type: "tag", id: Number(el.getAttribute("data-org-tag")) });
    });
  });
  list.querySelectorAll("[data-tag-edit]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openTagEditModal(Number(btn.getAttribute("data-tag-edit")));
    });
  });
  list.querySelectorAll("[data-org-collection]").forEach((el) => {
    el.addEventListener("click", (e) => {
      if (e.target.closest("[data-collection-edit]")) return;
      toggleOrgFilter({ type: "collection", id: Number(el.getAttribute("data-org-collection")) });
    });
  });
  list.querySelectorAll("[data-collection-edit]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openCollectionEditModal(Number(btn.getAttribute("data-collection-edit")));
    });
  });
  list.querySelectorAll("[data-org-search]").forEach((el) => {
    el.addEventListener("click", (e) => {
      if (e.target.closest("[data-search-edit]")) return;
      const s = state.org.searches.find((x) => x.id === Number(el.getAttribute("data-org-search")));
      if (s) executeSavedSearch(s);
    });
  });
  list.querySelectorAll("[data-search-edit]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const s = state.org.searches.find((x) => x.id === Number(btn.getAttribute("data-search-edit")));
      if (s) openSearchEditModal(s);
    });
  });
}

/* The organization filter is a set of removable chips above the message
   list, never a hidden panel state. Removing a chip removes exactly that
   one constraint. */
function renderOrgFilterBar() {
  const bar = $("orgFilterBar");
  if (!bar) return;
  const f = state.org.filter;
  const activeSearch = state.org.activeSearchId != null
    && state.org.searches.find((s) => s.id === state.org.activeSearchId);
  if (!f && !activeSearch) {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }
  bar.classList.remove("hidden");
  const chip = (key, label, title) =>
    '<span class="org-chip" title="' + esc(title || label) + '">' +
      '<span class="org-chip-name">' + esc(label) + "</span>" +
      '<button type="button" class="org-chip-x" data-chip="' + key + '" title="' +
        esc(t("common.remove", "Remove")) +
        '" aria-label="' + esc(t("common.remove", "Remove")) + '">' + icon("x") +
      "</button></span>";
  let html = '<span class="org-filter-label">' + icon("tag") +
    esc(t("org.filtering", "Organizing")) + "</span>";
  if (activeSearch)
    html += chip("search", activeSearch.name,
      t("org.activeSearch", "Saved search") + ": " + activeSearch.name);
  if (f && f.type === "starred")
    html += chip("starred", t("org.starred", "Starred"), t("org.starredTitle", "Starred messages"));
  if (f && f.type === "tag") {
    for (const id of f.ids) {
      const name = tagName(id);
      html += chip("tag:" + id, name || t("org.deletedTag", "Deleted tag"),
        (name || t("org.deletedTag", "Deleted tag")) +
          " — " + t("org.tagFilter", "Tag filter"));
    }
  }
  if (f && f.type === "collection") {
    const name = collectionName(f.id);
    html += chip("collection:" + f.id, name || t("org.deletedCollection", "Deleted collection"),
      (name || t("org.deletedCollection", "Deleted collection")));
  }
  html += '<button type="button" class="btn small" id="orgClearFilters">' +
    esc(t("filters.clear", "Clear")) + "</button>";
  bar.innerHTML = html;
  bar.querySelectorAll("[data-chip]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.getAttribute("data-chip");
      if (key === "starred") toggleOrgFilter({ type: "starred" });
      else if (key.indexOf("tag:") === 0)
        toggleOrgFilter({ type: "tag", id: Number(key.slice(4)) });
      else if (key.indexOf("collection:") === 0)
        toggleOrgFilter({ type: "collection", id: Number(key.slice(11)) });
      else if (key === "search") clearActiveSearch();
    });
  });
  const clear = $("orgClearFilters");
  if (clear) clear.addEventListener("click", clearOrgFilter);
}

function clearActiveSearch() {
  state.org.activeSearchId = null;
  state.org.searchOverride = null;
  state.page = 1;
  resetSelection();
  renderOrgSidebar();
  renderOrgFilterBar();
  loadMessages();
}

function clearOrgFilter() {
  state.org.filter = null;
  state.org.activeSearchId = null;
  state.org.searchOverride = null;
  state.page = 1;
  resetSelection();
  renderOrgSidebar();
  renderOrgFilterBar();
  loadMessages();
}

// Toggle one organization constraint: starred, one tag (tags accumulate,
// OR within the set), or a collection. Each re-renders the sidebar, the
// chip bar and the message list.
function toggleOrgFilter(candidate) {
  const f = state.org.filter;
  let next = null;
  if (candidate.type === "starred")
    next = (f && f.type === "starred") ? null : { type: "starred" };
  else if (candidate.type === "tag") {
    const ids = (f && f.type === "tag") ? f.ids.slice() : [];
    const i = ids.indexOf(candidate.id);
    if (i >= 0) ids.splice(i, 1);
    else ids.push(candidate.id);
    next = ids.length ? { type: "tag", ids } : null;
  } else if (candidate.type === "collection")
    next = (f && f.type === "collection" && f.id === candidate.id)
      ? null : { type: "collection", id: candidate.id };
  state.org.filter = next;
  state.page = 1;
  resetSelection();
  renderOrgSidebar();
  renderOrgFilterBar();
  loadMessages();
}

/* Common tail of every organization mutation: refresh sidebar counts and
   the message list. */
async function afterOrgChange() {
  await loadOrganization();
  if (state.view === "archive") loadMessages();
}

/* Star/unstar. The list row and detail toolbar toggles pass the desired
   state; the selection bar passes it for the whole selection. */
async function toggleStar(ids, starred) {
  if (!ids || !ids.length) return;
  const res = await api().setStarred(JSON.stringify(ids), !!starred);
  if (res && res.error_key) { reportError(res, { toast: true }); return; }
  await afterOrgChange();
  // Refresh the open detail too, so its star and note stay in sync.
  if (state.openMessageId != null && ids.indexOf(state.openMessageId) >= 0)
    openMessage(state.openMessageId);
  // A quick toggle of one message stays quiet; a bulk change is reported.
  if (ids.length > 1)
    toast(esc(t("org.starApplied", "{n} message(s) updated."))
      .replace("{n}", "<b>" + toDigits((res && res.applied) || ids.length) + "</b>"), "success");
}

/* ----------------------------------------------------------------- tags */

const TAG_COLOR_ORDER = ["gray", "red", "orange", "amber", "green", "teal", "blue", "purple"];

// Create or edit a tag: name plus a restrained color palette. Deleting a
// tag only ever removes the tag and its associations, never any message.
function openTagEditModal(tagId) {
  const tg = tagId != null ? state.org.tags.find((x) => x.id === tagId) : null;
  const palette = TAG_COLOR_ORDER.map((c) =>
    '<button type="button" class="tag-dot-btn" data-color="' + c +
      '" aria-pressed="' + (((tg && tg.color) || "gray") === c) +
      '" title="' + esc(t("org.color." + c, c)) +
      '" aria-label="' + esc(t("org.color." + c, c)) + '"></button>').join("");
  showModal(
    t(tg ? "org.editTag" : "org.newTag", tg ? "Edit tag" : "New tag"),
    '<label class="org-modal-label" for="tagName">' + esc(t("org.name", "Name")) + "</label>" +
    '<input type="text" id="tagName" class="org-modal-input" maxlength="60" value="' +
      esc(tg ? tg.name : "") + '" placeholder="' +
      esc(t("org.tagNamePlaceholder", "e.g. Work")) + '">' +
    '<label class="org-modal-label">' + esc(t("org.color", "Color")) + "</label>" +
    '<div id="tagPalette" class="org-palette">' + palette + "</div>" +
    '<div class="err-detail hidden" id="orgNameError"></div>',
    [].concat(
      [{ label: t("common.cancel", "Cancel"), primary: true }],
      tg ? [{ label: t("common.delete", "Delete"), danger: true, onClick: () =>
        confirmDeleteTag(tagId) }] : [],
      [{ label: t("common.save", "Save"), keepOpen: true, onClick: async () => {
        const name = $("tagName").value.trim();
        const colorBtn = $("tagPalette").querySelector('[aria-pressed="true"]');
        const color = colorBtn ? colorBtn.getAttribute("data-color") : "gray";
        if (!name) { showOrgNameError("org.nameRequired"); return; }
        const res = tg != null
          ? await api().updateTag(tagId, name, color)
          : await api().saveTag(name, color);
        if (res && res.error_key) { showOrgNameError(res.error_key); return; }
        hideModal();
        await afterOrgChange();
      } }]
    )
  );
  $("tagPalette").querySelectorAll("[data-color]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("tagPalette").querySelectorAll("[data-color]").forEach((b) =>
        b.setAttribute("aria-pressed", "false"));
      btn.setAttribute("aria-pressed", "true");
    });
  });
  const field = $("tagName");
  field.focus();
  field.setSelectionRange(field.value.length, field.value.length);
}

function showOrgNameError(key) {
  const box = $("orgNameError");
  if (!box) return;
  box.textContent = key === "org.nameRequired"
    ? t("org.nameRequired", "Please enter a name.")
    : t("org.nameEmptyOrTaken", "This name is empty or already used.");
  box.classList.remove("hidden");
}

function confirmDeleteTag(tagId) {
  const tg = state.org.tags.find((x) => x.id === tagId);
  showModal(
    t("org.deleteTag", "Delete tag"),
    esc(t("org.deleteTagConfirm",
        "Delete this tag? The tag is removed from all messages; no message is deleted."))
      .replace("{name}", "<b>" + esc(tg ? tg.name : "") + "</b>"),
    [
      { label: t("common.cancel", "Cancel"), primary: true },
      {
        label: t("common.delete", "Delete"), danger: true, onClick: async () => {
          const res = await api().deleteTag(tagId);
          if (res && res.error_key) { reportError(res); return; }
          // A filter on the deleted tag now matches nothing; drop it so the
          // list never silently empties behind a stale constraint the chip
          // bar can no longer name.
          if (state.org.filter && state.org.filter.type === "tag") {
            state.org.filter.ids = state.org.filter.ids.filter((x) => x !== tagId);
            if (!state.org.filter.ids.length) state.org.filter = null;
          }
          await afterOrgChange();
        }
      }
    ]
  );
}

// Tag picker for one message or a selection: check tags to add, check tags
// to remove, one apply per direction. New tags can be created inline.
function openTagPickerModal(messageIds) {
  if (!messageIds || !messageIds.length) return;
  showModal(
    t("org.tags", "Tags"),
    '<label class="org-modal-label" for="newTagName">' +
      esc(t("org.newTagName", "New tag")) + "</label>" +
    '<div class="org-inline-create">' +
      '<input type="text" id="newTagName" class="org-modal-input" maxlength="60" placeholder="' +
        esc(t("org.tagNamePlaceholder", "e.g. Work")) + '">' +
      '<button type="button" class="btn small" id="btnInlineNewTag">' +
        esc(t("common.create", "Create")) + "</button>" +
    "</div>" +
    '<label class="org-modal-label">' +
      esc(t("org.pickTags", "Tags (check to add, then Apply)")) + "</label>" +
    '<ul class="org-check-list" id="tagPickList">' + tagPickListHtml() + "</ul>",
    [
      { label: t("common.cancel", "Cancel"), primary: true },
      {
        label: t("org.removeSelected", "Remove selected"), danger: true, onClick: async () => {
          const ids = checkedTagIds();
          if (!ids.length) { infoModal(t("org.tags", "Tags"), t("org.noneChecked", "No tag checked.")); return; }
          const res = await api().tagMessages(JSON.stringify(messageIds), "[]", JSON.stringify(ids));
          if (res && res.error_key) { reportError(res); return; }
          hideModal();
          await afterTagPickerApply(messageIds);
        }
      },
      {
        label: t("org.applySelected", "Apply selected"), keepOpen: false, onClick: async () => {
          const ids = checkedTagIds();
          if (!ids.length) { infoModal(t("org.tags", "Tags"), t("org.noneChecked", "No tag checked.")); return; }
          const res = await api().tagMessages(JSON.stringify(messageIds), JSON.stringify(ids), "[]");
          if (res && res.error_key) { reportError(res); return; }
          hideModal();
          await afterTagPickerApply(messageIds);
        }
      }
    ]
  );
  const createBtn = $("btnInlineNewTag");
  if (createBtn) createBtn.addEventListener("click", async () => {
    const name = $("newTagName").value.trim();
    if (!name) return;
    const res = await api().saveTag(name, "gray");
    if (res && res.error_key) { reportError(res, { toast: true }); return; }
    await loadOrganization();
    $("newTagName").value = "";
    $("tagPickList").innerHTML = tagPickListHtml();
  });
}

function tagPickListHtml() {
  if (!state.org.tags.length)
    return '<li class="org-empty">' +
      esc(t("org.noTagsCreate", "No tags yet — create one above.")) + "</li>";
  return state.org.tags.map((tg) =>
    '<li><label><input type="checkbox" data-pick-tag="' + tg.id + '">' +
      '<span class="tag-dot" data-color="' + esc(tg.color || "gray") + '"></span>' +
      '<span class="org-name">' + esc(tg.name) + "</span>" +
      '<span class="org-count">' + toDigits(tg.count || 0) + "</span></label></li>").join("");
}

function checkedTagIds() {
  return Array.from(document.querySelectorAll("[data-pick-tag]:checked"))
    .map((cb) => Number(cb.getAttribute("data-pick-tag")));
}

async function afterTagPickerApply(messageIds) {
  await afterOrgChange();
  if (state.openMessageId != null && messageIds.indexOf(state.openMessageId) >= 0)
    openMessage(state.openMessageId);
}

/* ------------------------------------------------------------ collections */

function openCollectionEditModal(collectionId) {
  const c = collectionId != null
    ? state.org.collections.find((x) => x.id === collectionId) : null;
  showModal(
    t(c ? "org.editCollection" : "org.newCollection", c ? "Edit collection" : "New collection"),
    '<label class="org-modal-label" for="collectionName">' + esc(t("org.name", "Name")) + "</label>" +
    '<input type="text" id="collectionName" class="org-modal-input" maxlength="60" value="' +
      esc(c ? c.name : "") + '" placeholder="' +
      esc(t("org.collectionNamePlaceholder", "e.g. Project Apollo")) + '">' +
    '<div class="err-detail hidden" id="orgNameError"></div>',
    [].concat(
      [{ label: t("common.cancel", "Cancel"), primary: true }],
      c ? [{ label: t("common.delete", "Delete"), danger: true, onClick: () =>
        confirmDeleteCollection(collectionId) }] : [],
      [{ label: t("common.save", "Save"), keepOpen: true, onClick: async () => {
        const name = $("collectionName").value.trim();
        if (!name) { showOrgNameError("org.nameRequired"); return; }
        const res = c != null
          ? await api().updateCollection(collectionId, name)
          : await api().saveCollection(name);
        if (res && res.error_key) { showOrgNameError(res.error_key); return; }
        hideModal();
        await afterOrgChange();
      } }]
    )
  );
  const field = $("collectionName");
  field.focus();
  field.setSelectionRange(field.value.length, field.value.length);
}

function confirmDeleteCollection(collectionId) {
  const c = state.org.collections.find((x) => x.id === collectionId);
  showModal(
    t("org.deleteCollection", "Delete collection"),
    esc(t("org.deleteCollectionConfirm",
        "Delete this collection? Its members stay in the archive and in their folders; only the grouping is removed."))
      .replace("{name}", "<b>" + esc(c ? c.name : "") + "</b>"),
    [
      { label: t("common.cancel", "Cancel"), primary: true },
      {
        label: t("common.delete", "Delete"), danger: true, onClick: async () => {
          const res = await api().deleteCollection(collectionId);
          if (res && res.error_key) { reportError(res); return; }
          if (state.org.filter && state.org.filter.type === "collection" &&
              state.org.filter.id === collectionId) {
            state.org.filter = null;
          }
          await afterOrgChange();
        }
      }
    ]
  );
}

// Collection picker for one message or a selection: check collections to
// add to or remove from. A message may live in any number of collections.
function openCollectionPickerModal(messageIds) {
  if (!messageIds || !messageIds.length) return;
  showModal(
    t("org.collections", "Collections"),
    '<label class="org-modal-label" for="newCollectionName">' +
      esc(t("org.newCollection", "New collection")) + "</label>" +
    '<div class="org-inline-create">' +
      '<input type="text" id="newCollectionName" class="org-modal-input" maxlength="60" placeholder="' +
        esc(t("org.collectionNamePlaceholder", "e.g. Project Apollo")) + '">' +
      '<button type="button" class="btn small" id="btnInlineNewCollection">' +
        esc(t("common.create", "Create")) + "</button>" +
    "</div>" +
    '<label class="org-modal-label">' +
      esc(t("org.pickCollections", "Collections (check, then Add or Remove)")) + "</label>" +
    '<ul class="org-check-list" id="collectionPickList">' + collectionPickListHtml() + "</ul>",
    [
      { label: t("common.cancel", "Cancel"), primary: true },
      {
        label: t("org.removeSelected", "Remove selected"), danger: true, onClick: async () => {
          const ids = checkedCollectionIds();
          if (!ids.length) { infoModal(t("org.collections", "Collections"), t("org.noneChecked", "Nothing checked.")); return; }
          await applyCollectionMembership(messageIds, [], ids);
        }
      },
      {
        label: t("org.addSelected", "Add selected"), onClick: async () => {
          const ids = checkedCollectionIds();
          if (!ids.length) { infoModal(t("org.collections", "Collections"), t("org.noneChecked", "Nothing checked.")); return; }
          await applyCollectionMembership(messageIds, ids, []);
        }
      }
    ]
  );
  const createBtn = $("btnInlineNewCollection");
  if (createBtn) createBtn.addEventListener("click", async () => {
    const name = $("newCollectionName").value.trim();
    if (!name) return;
    const res = await api().saveCollection(name);
    if (res && res.error_key) { reportError(res, { toast: true }); return; }
    await loadOrganization();
    $("newCollectionName").value = "";
    $("collectionPickList").innerHTML = collectionPickListHtml();
  });
}

function collectionPickListHtml() {
  if (!state.org.collections.length)
    return '<li class="org-empty">' +
      esc(t("org.noCollectionsCreate", "No collections yet — create one above.")) + "</li>";
  return state.org.collections.map((c) =>
    '<li><label><input type="checkbox" data-pick-collection="' + c.id + '">' +
      icon("bookmark") +
      '<span class="org-name">' + esc(c.name) + "</span>" +
      '<span class="org-count">' + toDigits(c.count || 0) + "</span></label></li>").join("");
}

function checkedCollectionIds() {
  return Array.from(document.querySelectorAll("[data-pick-collection]:checked"))
    .map((cb) => Number(cb.getAttribute("data-pick-collection")));
}

async function applyCollectionMembership(messageIds, addIds, removeIds) {
  hideModal();
  for (const cid of addIds) {
    const res = await api().updateCollectionMembers(String(cid),
      JSON.stringify(messageIds), "[]");
    if (res && res.error_key) { reportError(res); return; }
  }
  for (const cid of removeIds) {
    const res = await api().updateCollectionMembers(String(cid),
      "[]", JSON.stringify(messageIds));
    if (res && res.error_key) { reportError(res); return; }
  }
  await afterOrgChange();
  if (state.openMessageId != null && messageIds.indexOf(state.openMessageId) >= 0)
    openMessage(state.openMessageId);
}

/* ----------------------------------------------------------------- notes */

// Plain-text only: a textarea never produces rich text. The text is stored
// raw and rendered escaped everywhere, with line breaks preserved.
function openNoteModal(messageId, current) {
  showModal(
    t("org.note", "Note"),
    '<label class="org-modal-label" for="noteArea">' +
      esc(t("org.noteLabel", "Private note (plain text, not synchronized)")) + "</label>" +
    '<textarea id="noteArea" class="note-input" rows="7" maxlength="' + NOTE_MAX_CHARS +
      '" placeholder="' + esc(t("org.notePlaceholder", "Write a private note…")) +
      '" dir="auto"></textarea>' +
    '<div class="org-modal-label" id="noteCounter"></div>',
    [
      { label: t("common.cancel", "Cancel"), primary: true },
      { label: t("common.save", "Save"), keepOpen: true, onClick: async () => {
        const text = $("noteArea").value;
        const res = await api().saveNote(messageId, text);
        if (res && res.error_key) { reportError(res); return; }
        hideModal();
        await afterOrgChange();
        if (state.openMessageId === messageId) openMessage(messageId);
      } }
    ]
  );
  const area = $("noteArea");
  area.value = current || "";
  const counter = $("noteCounter");
  const update = () => {
    counter.textContent = toDigits(area.value.length) + " / " + toDigits(NOTE_MAX_CHARS);
  };
  area.addEventListener("input", update);
  update();
  area.focus();
  area.setSelectionRange(area.value.length, area.value.length);
}

/* -------------------------------------------------------- saved searches */

function openSaveSearchModal() {
  const active = state.org.activeSearchId != null
    ? state.org.searches.find((s) => s.id === state.org.activeSearchId) : null;
  const scopeHint = t("org.saveSearchHint",
    "The current search, filters and organization view are saved together.");
  showModal(
    t("org.saveSearchTitle", "Save search"),
    '<p class="form-subtitle">' + esc(scopeHint) + "</p>" +
    '<label class="org-modal-label" for="searchName">' + esc(t("org.name", "Name")) + "</label>" +
    '<input type="text" id="searchName" class="org-modal-input" maxlength="60" value="' +
      esc(active ? active.name : "") + '" placeholder="' +
      esc(t("org.searchNamePlaceholder", "e.g. Invoices 2026")) + '">' +
    '<div class="err-detail hidden" id="orgNameError"></div>',
    [].concat(
      [{ label: t("common.cancel", "Cancel"), primary: true }],
      active ? [{ label: t("org.updateSearch", "Update"), keepOpen: true,
        onClick: async () => {
          const name = $("searchName").value.trim();
          if (!name) { showOrgNameError("org.nameRequired"); return; }
          const res = await api().updateSearch(active.id, name,
            JSON.stringify(savedSearchConfig()));
          if (res && res.error_key) { showOrgNameError(res.error_key); return; }
          hideModal();
          await loadOrganization();
        } }] : [],
      [{ label: t("org.saveAsNew", "Save as new"), keepOpen: true, onClick: async () => {
        const name = $("searchName").value.trim();
        if (!name) { showOrgNameError("org.nameRequired"); return; }
        const res = await api().saveSearch(name, JSON.stringify(savedSearchConfig()));
        if (res && res.error_key) { showOrgNameError(res.error_key); return; }
        hideModal();
        await loadOrganization();
      } }]
    )
  );
  const field = $("searchName");
  field.focus();
  field.setSelectionRange(field.value.length, field.value.length);
}

function openSearchEditModal(search) {
  showModal(
    t("org.editSearch", "Edit saved search"),
    '<label class="org-modal-label" for="searchName">' + esc(t("org.name", "Name")) + "</label>" +
    '<input type="text" id="searchName" class="org-modal-input" maxlength="60" value="' +
      esc(search.name) + '">' +
    '<div class="err-detail hidden" id="orgNameError"></div>' +
    '<p class="form-subtitle">' +
      esc(t("org.searchFiltersHint",
        "Filters are stored with the search. Re-run it and use “Save search” to change them.")) +
    "</p>",
    [
      { label: t("common.cancel", "Cancel"), primary: true },
      { label: t("common.delete", "Delete"), danger: true, onClick: async () => {
        const res = await api().deleteSearch(search.id);
        if (res && res.error_key) { reportError(res); return; }
        if (state.org.activeSearchId === search.id) {
          state.org.activeSearchId = null;
          state.org.searchOverride = null;
        }
        await afterOrgChange();
      } },
      { label: t("common.save", "Save"), keepOpen: true, onClick: async () => {
        const name = $("searchName").value.trim();
        if (!name) { showOrgNameError("org.nameRequired"); return; }
        const res = await api().updateSearch(search.id, name, search.filters || "{}");
        if (res && res.error_key) { showOrgNameError(res.error_key); return; }
        hideModal();
        await loadOrganization();
      } }
    ]
  );
  const field = $("searchName");
  field.focus();
  field.setSelectionRange(field.value.length, field.value.length);
}

// The stored configuration of a saved search: the current filter values of
// the archive plus the active organization filter. Plain structured values
// (never SQL), validated by the backend on execution.
function savedSearchConfig() {
  const cfg = currentFilters();
  // currentFilters returns null/"" for absent values; the backend treats
  // those as unset, so drop them to keep the stored search tidy.
  Object.keys(cfg).forEach((k) => {
    if (cfg[k] === null || cfg[k] === "") delete cfg[k];
  });
  return cfg;
}

// Run a saved search: its filter configuration takes over the archive
// controls where they can express it, and everything the controls cannot
// express (multi-folder, direction, drafts) is kept as an explicit
// override. References that no longer exist are kept too: an unknown
// tag or folder matches nothing, so the results can never silently broaden.
async function executeSavedSearch(search) {
  let cfg = {};
  try {
    const parsed = JSON.parse(search.filters || "{}");
    if (parsed && typeof parsed === "object") cfg = parsed;
  } catch (e) { cfg = {}; }
  resetArchiveControls();
  state.filters = {
    search: typeof cfg.search === "string" ? cfg.search : "",
    folder_id: cfg.folder_id ? Number(cfg.folder_id) : null,
    date_from: null, date_to: null,
    party: typeof cfg.party === "string" ? cfg.party : "",
  };
  // A single-element folder list is folded into the folder control; a
  // multi-folder scope stays in the override (the control is single-select).
  if (Array.isArray(cfg.folder_ids) && cfg.folder_ids.length === 1 && !cfg.folder_id)
    state.filters.folder_id = Number(cfg.folder_ids[0]);
  if (cfg.date_from) state.filters.date_from = Number(cfg.date_from);
  if (cfg.date_to) state.filters.date_to = Number(cfg.date_to);
  $("searchBox").value = state.filters.search;
  const fp = $("filterParty");
  if (fp) fp.value = state.filters.party;
  const ff = $("filterFrom"), ft = $("filterTo");
  if (ff) ff.value = state.filters.date_from ? isoFromDate(state.filters.date_from) : "";
  if (ft) ft.value = state.filters.date_to ? isoFromDate(state.filters.date_to) : "";
  // Organization filter from the stored configuration.
  if (cfg.starred) state.org.filter = { type: "starred" };
  else if (Array.isArray(cfg.tag_ids) && cfg.tag_ids.length)
    state.org.filter = { type: "tag", ids: cfg.tag_ids.map(Number) };
  else if (cfg.collection_id) state.org.filter = { type: "collection", id: Number(cfg.collection_id) };
  else state.org.filter = null;
  // Everything the archive controls cannot express stays as an override so
  // the executed search keeps its exact scope.
  const override = {};
  ["folder_ids", "direction", "exclude_drafts", "has_attachment",
   "contact_email", "external_participants", "participant_domain"].forEach((k) => {
    if (cfg[k] === undefined || cfg[k] === null || cfg[k] === "") return;
    if (k === "folder_ids") {
      const ids = cfg[k].filter((x) => x);
      if (ids.length !== 1) override[k] = ids;   // 0 → ignored, >1 → override
      return;
    }
    override[k] = cfg[k];
  });
  state.org.searchOverride = Object.keys(override).length ? { filters: override } : null;
  state.org.activeSearchId = search.id;
  state.page = 1;
  show("archive");
  await loadFolders();
  await loadOrganization();
  // Warn about references this account's archive can no longer resolve.
  // Runs after the folder/tag lists are loaded so the check is accurate,
  // and kept on purpose: an unknown reference matches nothing, so the
  // results can never silently broaden — but it must never be silent either.
  warnStaleReferences(cfg);
  loadMessages();
  renderDetailEmpty();
  renderDrillBar();
}

function warnStaleReferences(cfg) {
  const problems = [];
  if (cfg.folder_id && folderExists(cfg.folder_id) === false)
    problems.push(t("org.staleFolder", "a folder that no longer exists"));
  if (Array.isArray(cfg.tag_ids))
    for (const tid of cfg.tag_ids)
      if (tagName(Number(tid)) === null)
        problems.push(t("org.staleTag", "a tag that no longer exists"));
  if (cfg.collection_id && collectionName(Number(cfg.collection_id)) === null)
    problems.push(t("org.staleCollection", "a collection that no longer exists"));
  if (!problems.length) return;
  toast(esc(t("org.staleRefs",
      "This saved search references {items}; it currently matches no messages."))
    .replace("{items}", "<b>" + esc(Array.from(new Set(problems)).join(", ")) + "</b>"), "info");
}

function folderExists(folderId) {
  // Resolved against the folder list currently held in state; while folders
  // load this answers null (unknown) rather than a false negative.
  const folders = state.folders || [];
  if (!folders.length) return null;
  return folders.some((f) => f.id === folderId);
}

function isoFromDate(ts) {
  // Local-calendar date for a date <input>, mirroring the local-midnight
  // conversion currentFilters() performs in the other direction.
  const d = new Date(Number(ts) * 1000);
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return d.getFullYear() + "-" + m + "-" + day;
}

/* ------------------------------------------------------------------- export */

/* ------------------------------------------------------ report builder */

/* The Excel report is only produced through this configuration dialog:
   purpose, scope and output content are chosen before any file is
   generated. Nothing here touches the archive — a report is read-only. */
const REPORT_DRAFT = {
  purpose: "comprehensive",
  range: "all",
  dateFrom: "",
  dateTo: "",
  allFolders: true,
  folderIds: [],
  direction: "both",
  includeDrafts: false,
  keyword: "",
  content: {
    summary: true, messages: true, contacts: true, domains: true,
    attachments: false, body: false, emlPath: false, allContacts: false,
    charts: true,
  },
  columns: {
    date: true, direction: true, senderName: true, senderEmail: true,
    recipients: true, cc: false, bcc: false, subject: true, folders: true,
    size: true, attachments: true,
  },
};

/* Recommended output content per report purpose. The user can still change
   every checkbox afterwards. Full bodies stay off in every preset. */
const REPORT_PRESETS = {
  comprehensive: { summary: true, messages: false, contacts: true,
                   domains: true, attachments: false },
  activity: { summary: true, messages: true, contacts: false,
              domains: false, attachments: false },
  contacts: { summary: true, messages: false, contacts: true,
              domains: false, attachments: false },
  domains: { summary: true, messages: false, contacts: false,
             domains: true, attachments: false },
  messages: { summary: false, messages: true, contacts: false,
              domains: false, attachments: true },
};

let reportState = null;
let reportCountTimer = null;
let reportCountSeq = 0;

function rdKey(key, fallback) { return t("reportDialog." + key, fallback); }

function reportOptions() {
  const d = REPORT_DRAFT;
  return {
    purpose: d.purpose,
    lang: state.lang,
    scope: {
      range: d.range,
      date_from: d.dateFrom,
      date_to: d.dateTo,
      folder_ids: d.allFolders ? [] : d.folderIds.slice(),
      direction: d.direction,
      include_drafts: d.includeDrafts,
      keyword: d.keyword,
    },
    content: Object.assign({}, d.content),
    columns: Object.assign({}, d.columns),
  };
}

function reportSummaryText() {
  const d = REPORT_DRAFT;
  const account = activeAccount();
  const ranges = { all: rdKey("rangeAll", "All time"),
                   "30d": rdKey("range30", "Last 30 days"),
                   year: rdKey("rangeYear", "Last year"),
                   custom: rdKey("rangeCustom", "Custom dates") };
  const dirs = { both: rdKey("dirBoth", "Incoming and outgoing"),
                 incoming: rdKey("dirIncoming", "Incoming only"),
                 outgoing: rdKey("dirOutgoing", "Outgoing only") };
  const parts = [];
  if (account) parts.push(account.display_name || account.email);
  parts.push(ranges[d.range] || ranges.all);
  if (d.range === "custom")
    parts.push((d.dateFrom || "…") + " → " + (d.dateTo || "…"));
  parts.push((d.allFolders || !d.folderIds.length)
    ? rdKey("allFolders", "All folders")
    : toDigits(d.folderIds.length) + " " + rdKey("folders", "Mail folders"));
  parts.push(dirs[d.direction] || dirs.both);
  parts.push(rdKey(d.includeDrafts ? "draftsIncluded" : "draftsExcluded", "Drafts"));
  if (d.keyword.trim())
    parts.push(rdKey("keyword", "Keyword") + ": " + d.keyword.trim());
  return parts.join(" • ");
}

function renderReportDialog() {
  const d = REPORT_DRAFT;
  const purposes = [
    ["comprehensive", rdKey("purposeComprehensive", "Comprehensive / Management Report"),
     rdKey("purposeComprehensiveDesc", "")],
    ["activity", rdKey("purposeActivity", "Correspondence Activity"),
     rdKey("purposeActivityDesc", "")],
    ["contacts", rdKey("purposeContacts", "Contacts Analysis"),
     rdKey("purposeContactsDesc", "")],
    ["domains", rdKey("purposeDomains", "Email Domain Analysis"),
     rdKey("purposeDomainsDesc", "")],
    ["messages", rdKey("purposeMessages", "Detailed Message Export"),
     rdKey("purposeMessagesDesc", "")],
  ];
  const purposeRow = (value, label, desc) =>
    '<label class="rd-opt' + (d.purpose === value ? " selected" : "") + '">' +
      '<input type="radio" name="rdPurpose" value="' + value + '"' +
      (d.purpose === value ? " checked" : "") + ">" +
      '<span class="rd-opt-text"><span class="rd-opt-label">' + esc(label) + "</span>" +
      (desc ? '<span class="rd-opt-desc">' + esc(desc) + "</span>" : "") +
      "</span></label>";
  const ranges = [["all", rdKey("rangeAll", "All time")],
                  ["30d", rdKey("range30", "Last 30 days")],
                  ["year", rdKey("rangeYear", "Last year")],
                  ["custom", rdKey("rangeCustom", "Custom dates")]];
  const dirs = [["both", rdKey("dirBoth", "Incoming and outgoing")],
                ["incoming", rdKey("dirIncoming", "Incoming only")],
                ["outgoing", rdKey("dirOutgoing", "Outgoing only")]];
  const sel = (id, options, current) =>
    '<select id="' + id + '" class="select">' +
      options.map((o) => '<option value="' + o[0] + '"' +
        (o[0] === current ? " selected" : "") + ">" + esc(o[1]) + "</option>").join("") +
    "</select>";
  const folderList = reportState.folders.map((f) => {
    const name = state.folderDisplay[f.display_name] || f.display_name || f.imap_name;
    const on = d.folderIds.indexOf(f.id) >= 0;
    return '<label class="rd-check"><input type="checkbox" class="rdFolder" value="' +
      f.id + '"' + (on ? " checked" : "") + ">" + esc(name) + "</label>";
  }).join("");
  const c = d.content;
  const contentCheck = (key, label, hint) =>
    '<label class="rd-check' + (c[key] ? " on" : "") + '">' +
      '<input type="checkbox" class="rdContent" data-key="' + key + '"' +
      (c[key] ? " checked" : "") + "><span>" + esc(label) +
      (hint ? '<span class="rd-hint">' + esc(hint) + "</span>" : "") +
      "</span></label>";
  const colCheck = (key, label) =>
    '<label class="rd-check' + (d.columns[key] ? " on" : "") + '">' +
      '<input type="checkbox" class="rdColumn" data-key="' + key + '"' +
      (d.columns[key] ? " checked" : "") + ">" + esc(label) + "</label>";
  const body =
    '<div class="rd-section"><div class="rd-label">' +
      esc(rdKey("purposeTitle", "Report purpose")) + "</div>" +
      '<div class="rd-opts">' + purposes.map((p) => purposeRow(p[0], p[1], p[2])).join("") +
      "</div></div>" +
    '<div class="rd-section"><div class="rd-label">' +
      esc(rdKey("scopeTitle", "Reporting scope")) + "</div>" +
      '<div class="rd-row">' +
        '<label class="rd-field"><span>' + esc(rdKey("account", "Account")) + "</span>" +
          '<input type="text" class="select" dir="ltr" value="' +
          esc((activeAccount() || {}).email || "") + '" disabled></label>' +
        '<label class="rd-field"><span>' + esc(rdKey("dateRange", "Date range")) + "</span>" +
          sel("rdRange", ranges, d.range) + "</label>" +
        '<label class="rd-field rd-date' + (d.range === "custom" ? "" : " hidden") +
          '"><span>' + esc(rdKey("dateFrom", "From")) + "</span>" +
          '<input type="date" id="rdFrom" class="select" value="' + esc(d.dateFrom) + '"></label>' +
        '<label class="rd-field rd-date' + (d.range === "custom" ? "" : " hidden") +
          '"><span>' + esc(rdKey("dateTo", "To")) + "</span>" +
          '<input type="date" id="rdTo" class="select" value="' + esc(d.dateTo) + '"></label>' +
      "</div>" +
      '<div class="rd-row">' +
        '<div class="rd-field rd-folders"><span>' + esc(rdKey("folders", "Mail folders")) + "</span>" +
          '<label class="rd-check"><input type="checkbox" id="rdAllFolders"' +
            (d.allFolders ? " checked" : "") + ">" +
            esc(rdKey("allFolders", "All folders")) + "</label>" +
          '<div class="rd-folder-list' + (d.allFolders ? " hidden" : "") + '" id="rdFolderList">' +
            (folderList || '<div class="rd-hint">' + esc(rdKey("noFolders", "")) + "</div>") +
          "</div>" +
        "</div>" +
        '<label class="rd-field"><span>' + esc(rdKey("direction", "Direction")) + "</span>" +
          sel("rdDirection", dirs, d.direction) + "</label>" +
        '<div class="rd-field"><span>&nbsp;</span>' +
          '<label class="rd-check"><input type="checkbox" id="rdDrafts"' +
            (d.includeDrafts ? " checked" : "") + ">" +
            esc(rdKey("includeDrafts", "Include drafts")) + "</label>" +
          '<div class="rd-hint">' + esc(rdKey("draftsHint", "")) + "</div>" +
        "</div>" +
        '<label class="rd-field rd-keyword"><span>' + esc(rdKey("keyword", "Keyword (optional)")) + "</span>" +
          '<input type="text" id="rdKeyword" class="select" value="' + esc(d.keyword) +
          '" data-i18n-ph="reportDialog.keywordPlaceholder" placeholder="' +
          esc(rdKey("keywordPlaceholder", "")) + '"></label>' +
      "</div>" +
    "</div>" +
    '<div class="rd-section"><div class="rd-label">' +
      esc(rdKey("contentTitle", "Output content")) + "</div>" +
      '<div class="rd-checks">' +
        contentCheck("summary", rdKey("contentSummary", "Executive summary and charts"), "") +
        contentCheck("messages", rdKey("contentMessages", "Message details"), "") +
        contentCheck("contacts", rdKey("contentContacts", "Contacts"), "") +
        contentCheck("domains", rdKey("contentDomains", "Email domains"), "") +
        contentCheck("attachments", rdKey("contentAttachments", "Attachment metadata"), "") +
        contentCheck("body", rdKey("contentBody", "Include full message bodies"),
                     rdKey("contentBodyHint", "")) +
        contentCheck("allContacts", rdKey("contentAllContacts", "Complete directory"), "") +
        contentCheck("emlPath", rdKey("contentEmlPath", "Include original EML paths"), "") +
      "</div>" +
      '<div class="rd-columns' + (c.messages ? "" : " hidden") + '">' +
        '<div class="rd-label">' + esc(rdKey("contentColumns", "Message columns")) + "</div>" +
        '<div class="rd-checks">' +
          colCheck("date", rdKey("colDate", "Date")) +
          colCheck("direction", rdKey("colDirection", "Direction")) +
          colCheck("senderName", rdKey("colSenderName", "Sender name")) +
          colCheck("senderEmail", rdKey("colSenderEmail", "Sender email")) +
          colCheck("recipients", rdKey("colRecipients", "Recipients")) +
          colCheck("cc", rdKey("colCc", "CC")) +
          colCheck("bcc", rdKey("colBcc", "BCC")) +
          colCheck("subject", rdKey("colSubject", "Subject")) +
          colCheck("folders", rdKey("colFolders", "Folders")) +
          colCheck("size", rdKey("colSize", "Size")) +
          colCheck("attachments", rdKey("colAttachments", "Attachments")) +
        "</div>" +
      "</div>" +
    "</div>" +
    '<div class="rd-section"><div class="rd-label">' +
      esc(rdKey("summaryTitle", "Summary")) + "</div>" +
      '<div class="rd-summary" id="rdSummary"></div>' +
      '<div class="rd-count" id="rdCount"></div>' +
    "</div>";
  showModal(rdKey("title", "Create Report"), body, [
    { label: rdKey("cancel", "Cancel"),
      onClick: () => { closeReportDialog(); } },
    { label: rdKey("generate", "Create Report"), primary: true, keepOpen: true,
      onClick: onGenerateReport },
  ]);
  $("modalCard").classList.add("report-card");
  updateReportSummary();
  // The dialog's date fields are dynamically created, so the shared
  // bilingual date picker is attached after insertion (it replaces the
  // native input, which never serves the Persian calendar).
  if (window.MDPicker) MDPicker.enhanceAll($("modalCard"));
  bindReportDialog();
}

function updateReportSummary() {
  const summary = $("rdSummary");
  if (!summary) return;
  const content = REPORT_DRAFT.content;
  const chosen = [];
  if (content.summary) chosen.push(rdKey("contentSummary", "Summary"));
  if (content.messages) chosen.push(rdKey("contentMessages", "Messages"));
  if (content.contacts) chosen.push(rdKey("contentContacts", "Contacts"));
  if (content.domains) chosen.push(rdKey("contentDomains", "Domains"));
  if (content.attachments) chosen.push(rdKey("contentAttachments", "Attachments"));
  summary.innerHTML = esc(reportSummaryText()) +
    '<div class="rd-output">' + esc(chosen.join(" • ")) + "</div>";
}

function refreshReportCount() {
  if (!reportState || !reportState.open) return;
  if (reportCountTimer) clearTimeout(reportCountTimer);
  reportCountTimer = setTimeout(async () => {
    const seq = ++reportCountSeq;
    const box = $("rdCount");
    if (box) box.innerHTML = '<span class="rd-spinner"></span>' +
      esc(rdKey("matchingCounting", "Counting…"));
    const res = await api().previewReportCount(JSON.stringify(reportOptions()));
    if (seq !== reportCountSeq || !reportState || !reportState.open) return;
    if (!box) return;
    if (res && res.error_key) { box.textContent = ""; return; }
    const n = res ? res.count : 0;
    box.innerHTML = "<b>" + toDigits(n) + "</b> " +
      esc(rdKey("matching", "Matching messages")) +
      (n === 0 ? '<div class="rd-warn">' + esc(rdKey("matchingNone", "")) + "</div>" : "");
  }, 350);
}

function bindReportDialog() {
  const card = $("modalCard");
  card.querySelectorAll('input[name="rdPurpose"]').forEach((el) => {
    el.addEventListener("change", () => {
      REPORT_DRAFT.purpose = el.value;
      const preset = REPORT_PRESETS[el.value] || {};
      Object.keys(preset).forEach((k) => { REPORT_DRAFT.content[k] = preset[k]; });
      renderReportDialog();
      refreshReportCount();
    });
  });
  const range = $("rdRange");
  if (range) range.addEventListener("change", () => {
    REPORT_DRAFT.range = range.value;
    card.querySelectorAll(".rd-date").forEach((el) =>
      el.classList.toggle("hidden", range.value !== "custom"));
    refreshReportCount();
  });
  ["rdFrom", "rdTo"].forEach((id) => {
    const el = $(id);
    if (el) el.addEventListener("change", () => {
      REPORT_DRAFT[id === "rdFrom" ? "dateFrom" : "dateTo"] = el.value;
      refreshReportCount();
    });
  });
  const all = $("rdAllFolders");
  if (all) all.addEventListener("change", () => {
    REPORT_DRAFT.allFolders = all.checked;
    REPORT_DRAFT.folderIds = [];
    const list = $("rdFolderList");
    if (list) {
      list.classList.toggle("hidden", all.checked);
      list.querySelectorAll(".rdFolder").forEach((b) => { b.checked = false; });
    }
    refreshReportCount();
  });
  card.querySelectorAll(".rdFolder").forEach((box) => {
    box.addEventListener("change", () => {
      const id = Number(box.value);
      const ids = REPORT_DRAFT.folderIds;
      if (box.checked && ids.indexOf(id) < 0) ids.push(id);
      if (!box.checked) REPORT_DRAFT.folderIds = ids.filter((x) => x !== id);
      REPORT_DRAFT.allFolders = REPORT_DRAFT.folderIds.length === 0;
      if (all) all.checked = REPORT_DRAFT.allFolders;
      const list = $("rdFolderList");
      if (list) list.classList.toggle("hidden", REPORT_DRAFT.allFolders);
      refreshReportCount();
    });
  });
  const direction = $("rdDirection");
  if (direction) direction.addEventListener("change", () => {
    REPORT_DRAFT.direction = direction.value;
    refreshReportCount();
  });
  const drafts = $("rdDrafts");
  if (drafts) drafts.addEventListener("change", () => {
    REPORT_DRAFT.includeDrafts = drafts.checked;
    refreshReportCount();
  });
  const keyword = $("rdKeyword");
  if (keyword) keyword.addEventListener("input", () => {
    REPORT_DRAFT.keyword = keyword.value;
    refreshReportCount();
  });
  card.querySelectorAll(".rdContent").forEach((box) => {
    box.addEventListener("change", () => {
      REPORT_DRAFT.content[box.getAttribute("data-key")] = box.checked;
      const label = box.closest(".rd-check");
      if (label) label.classList.toggle("on", box.checked);
      const columns = card.querySelector(".rd-columns");
      if (columns) columns.classList.toggle("hidden", !REPORT_DRAFT.content.messages);
      updateReportSummary();
    });
  });
  card.querySelectorAll(".rdColumn").forEach((box) => {
    box.addEventListener("change", () => {
      REPORT_DRAFT.columns[box.getAttribute("data-key")] = box.checked;
      const label = box.closest(".rd-check");
      if (label) label.classList.toggle("on", box.checked);
    });
  });
}

function openReportDialog() {
  if (state.busy) return;
  const account = activeAccount();
  if (!account) { errorModal({ error_key: "accounts.none" }); return; }
  state.busy = true;
  api().reportFolders().then((folders) => {
    state.busy = false;
    reportState = {
      open: true,
      folders: Array.isArray(folders) && !folders.error_key ? folders : [],
    };
    renderReportDialog();
    refreshReportCount();
  });
}

// Closing the report dialog also drops the wider card layout so later
// modals keep their normal width.
function resetReportState() {
  reportState = { open: false, folders: [] };
  const card = $("modalCard");
  if (card) card.classList.remove("report-card");
}

function closeReportDialog() {
  resetReportState();
  hideModal();
}

async function onGenerateReport() {
  const content = REPORT_DRAFT.content;
  if (!(content.summary || content.messages || content.contacts ||
        content.domains || content.attachments)) {
    toast("<div>" + esc(rdKey("selectContent", "Select at least one output.")) + "</div>",
      "error");
    return;
  }
  if (REPORT_DRAFT.range === "custom" && !(REPORT_DRAFT.dateFrom && REPORT_DRAFT.dateTo)) {
    toast("<div>" + esc(rdKey("customRangeNeeded", "")) + "</div>", "error");
    return;
  }
  const card = $("modalCard");
  const buttons = card ? card.querySelectorAll(".modal-actions button") : [];
  buttons.forEach((b) => { b.disabled = true; });
  const last = buttons[buttons.length - 1];
  if (last) last.textContent = rdKey("generating", "Generating…");
  try {
    const res = await api().createReport(JSON.stringify(reportOptions()));
    if (!res) { closeReportDialog(); return; }
    if (res.error_key || res.error) {
      resetReportState();
      reportError(res);
      return;
    }
    closeReportDialog();
    toast(esc(t("export.created", "Report created.")) + "<br>" + esc(res.path), "success");
  } finally {
    buttons.forEach((b) => { b.disabled = false; });
    if (last) last.textContent = rdKey("generate", "Create Report");
  }
}

/* ----------------------------------------------------------------- analytics */

const AN_FONT = '"Vazirmatn", "Segoe UI", Arial, sans-serif';
const AN_CHARTS = {
  activity: { id: "chartActivity", name: "activity" },
  direction: { id: "chartDirection", name: "direction" },
  correspondents: { id: "chartCorrespondents", name: "correspondents" },
  domains: { id: "chartDomains", name: "domains" },
  conversations: { id: "chartConversations", name: "conversations" },
  responses: { id: "chartResponses", name: "responses" },
  heatmap: { id: "chartHeatmap", name: "heatmap" },
  weekdayPattern: { id: "chartWeekdayPattern", name: "weekday-pattern" },
  hourPattern: { id: "chartHourPattern", name: "hour-pattern" },
  network: { id: "chartNetwork", name: "network" },
  attTypes: { id: "chartAttTypes", name: "attachment-types" },
  attExtensions: { id: "chartAttExtensions", name: "attachment-extensions" },
  attTrend: { id: "chartAttTrend", name: "attachment-trend" },
  attByCorrespondent: { id: "chartAttByCorrespondent", name: "attachments-by-correspondent" },
  attByDomain: { id: "chartAttByDomain", name: "attachments-by-domain" },
};

// The five workspaces of the analytics view. Each tab owns its chart
// containers; the pane is rendered from the matching payload block, which
// compute() only produces when its section was requested (loaded on demand).
const AN_PANE_IDS = {
  overview: "anPaneOverview", activity: "anPaneActivity",
  network: "anPaneNetwork", conversations: "anPaneConversations",
  attachments: "anPaneAttachments",
};
const AN_PANE_CHARTS = {
  overview: ["chartActivity", "chartDirection", "chartCorrespondents", "chartDomains"],
  activity: ["chartHeatmap", "chartWeekdayPattern", "chartHourPattern"],
  network: ["chartNetwork"],
  conversations: ["chartConversations", "chartResponses"],
  attachments: ["chartAttTypes", "chartAttExtensions", "chartAttTrend",
                "chartAttByCorrespondent", "chartAttByDomain"],
};
// The payload block one section adds (overview is always present).
const AN_SECTION_BLOCK = {
  overview: null, activity: "heatmap", network: "network",
  conversations: "threads", attachments: "attachments_detail",
};

function anState() {
  if (!state.analytics) {
    state.analytics = {
      cfg: null,        // last requested toolbar configuration
      payload: null,    // last computed payload (null until first success)
      seq: 0,           // stale-response guard across filter changes
      loading: false,
      stale: false,     // archive changed (sync/deletion) since the payload
      section: "overview",  // active workspace tab
      charts: {},       // echarts instances by container id
      cardDrills: {},   // KPI card id -> { extra, labelKey, labelParam }
      attCardDrills: {},   // attachment KPI cards
      drill: null,      // active archive drill-down from one analytics figure
      threads: null,    // thread extraction snapshot (polling) or null
      threadsPoll: null, // polling timer handle for the extraction
    };
  }
  return state.analytics;
}

// One tab's data is present in a payload (the overview block is always
// computed; conversations need the threads figures, not just the coverage).
function anHasSection(p, section) {
  if (!p) return false;
  if (section === "overview") return true;
  if (section === "conversations")
    return !!(p.threads && p.threads.conversations);
  return !!p[AN_SECTION_BLOCK[section]];
}

function syncAnalyticsPane() {
  const an = anState();
  const key = an.section || "overview";
  document.querySelectorAll("[data-an-tab]").forEach((btn) => {
    const on = btn.getAttribute("data-an-tab") === key;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  });
  for (const pane of Object.keys(AN_PANE_IDS))
    $(AN_PANE_IDS[pane]).classList.toggle("hidden", pane !== key);
}

function setAnalyticsSection(key) {
  const an = anState();
  // Clicking the tab that is already active is a no-op only while its data
  // is in the payload: a section whose block is missing (a fetch that raced
  // the navigation, a payload replaced after an error) must reload on the
  // click, otherwise the workspace is stuck empty.
  if (!AN_PANE_IDS[key] ||
      (an.section === key && anHasSection(an.payload || {}, key))) return;
  an.section = key;
  syncAnalyticsPane();
  // Release the hidden panes' canvases: switching back reloads their data
  // (or re-renders from the cached block) and rebuilds the charts.
  for (const id of Object.keys(an.charts)) {
    const owner = Object.keys(AN_PANE_CHARTS)
      .find((p) => AN_PANE_CHARTS[p].indexOf(id) >= 0);
    if (owner && owner !== key) {
      const c = an.charts[id];
      if (c && !c.isDisposed()) c.dispose();
      delete an.charts[id];
    }
  }
  if (!an.payload || an.stale || !anHasSection(an.payload, key)) loadAnalytics();
  else renderAnalytics(an.payload);
}

function anKey(key, fallback) { return t("analytics." + key, fallback); }

/* Locale-aware integers and percentages: grouped Latin digits converted to
   Persian digits and separators when the interface language is Persian. */
function anNum(value) {
  const text = Number(value || 0).toLocaleString("en-US");
  return state.lang === "fa" ? toDigits(text).replace(/,/g, "٬") : text;
}
function anPercent(value, withSign) {
  const n = Number(value || 0);
  const text = String(Math.abs(n) >= 100 ? Math.round(n) : n);
  const core = state.lang === "fa"
    ? toDigits(text).replace(".", "٫") + "٪"
    : text + "%";
  if (!withSign) return core;
  return (n > 0 ? "+" : n < 0 ? "−" : "") + core;
}
function anBytes(total) {
  const units = anKey("byteUnits", ["B", "KB", "MB", "GB"]);
  const bytes = Number(total || 0);
  if (!bytes) return "0";
  const i = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
  return anNum((bytes / Math.pow(1024, i)).toFixed(i ? 1 : 0)) + " " + units[i];
}
// Numeric tick labels of the value axes keep Persian digits on the Persian
// interface, like every other figure of the workspace.
function anAxisNum(value) {
  return state.lang === "fa" ? toDigits(String(value)) : String(value);
}
// One response-time interval as a compact readable duration, mirroring the
// response labels of the Excel workbook ('3 s', '2 min', '1 h', '3 d').
function anDuration(seconds) {
  let value = Number(seconds);
  if (!isFinite(value) || value < 0) return "—";
  value = Math.round(value);
  if (value < 60) return anKey("durSeconds", "{n} s").replace("{n}", anNum(value));
  if (value < 3600) return anKey("durMinutes", "{n} min")
    .replace("{n}", anNum(Math.floor(value / 60)));
  if (value < 86400) return anKey("durHours", "{n} h")
    .replace("{n}", anNum(Math.round((value / 3600) * 10) / 10));
  return anKey("durDays", "{n} d")
    .replace("{n}", anNum(Math.round((value / 86400) * 10) / 10));
}

// Gregorian bucket keys rendered through the active calendar, mirroring the
// Jalali labels of the Excel reports on the Persian interface.
let _anFormatters = null;
function anFormatters() {
  if (_anFormatters && _anFormatters.lang === state.lang) return _anFormatters;
  const fa = state.lang === "fa";
  const make = (opts) => new Intl.DateTimeFormat(fa ? "fa-IR" : "en-US", Object.assign({
    calendar: fa ? "persian" : "gregory",
    numberingSystem: fa ? "arabext" : "latn",
    timeZone: "UTC",
  }, opts));
  _anFormatters = {
    lang: state.lang,
    day: make({ year: "numeric", month: "short", day: "numeric" }),
    month: make({ year: "numeric", month: "long" }),
    year: make({ year: "numeric" }),
  };
  return _anFormatters;
}
function anDate(value) {
  if (!value) return "—";
  const iso = String(value).slice(0, 10);
  const d = new Date(iso + "T00:00:00Z");
  if (isNaN(d)) return toDigits(String(value));
  try { return anFormatters().day.format(d); } catch (e) { return toDigits(String(value)); }
}
function bucketLabel(key, granularity) {
  if (key === null || key === undefined || key === "") return anKey("undated", "Undated");
  const k = String(key);
  // Jalali bucket keys ('jYYYY…') come from the Persian aggregation: label
  // them from the Jalali date itself, never by relabeling a Gregorian date.
  if (k.charAt(0) === "j") return jalaliBucketLabel(k, granularity);
  const iso = k.length === 4 ? k + "-01-01" : (k.length === 7 ? k + "-01" : k.slice(0, 10));
  const d = new Date(iso + "T00:00:00Z");
  const fmt = anFormatters();
  try {
    if (granularity === "year") return fmt.year.format(d);
    if (granularity === "month") return fmt.month.format(d);
    return fmt.day.format(d);
  } catch (e) { return toDigits(k); }
}

// Persian month names for Jalali bucket labels (the same list as the
// date picker and the Excel reports).
function anFaMonths() {
  if (window.MDPicker) {
    const names = MDPicker.cal.monthNames();
    if (names && names.length === 12) return names;
  }
  return ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
    "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"];
}

function jalaliBucketLabel(k, granularity) {
  const jy = Number(k.substr(1, 4)), jm = Number(k.substr(6, 2));
  const months = anFaMonths();
  if (granularity === "year") return toDigits(jy);
  if (granularity === "month") {
    if (jm >= 1 && jm <= 12) return months[jm - 1] + " " + toDigits(jy);
    return toDigits(jy + "/" + String(jm).padStart(2, "0"));
  }
  const jd = Number(k.substr(9, 2));
  return toDigits(jd) + " " + (months[jm - 1] || "") + " " + toDigits(jy);
}
// Inclusive [from, to] epoch bounds of one activity bucket in the LOCAL
// timezone. The bucket keys are local-day strings (SQLite 'localtime'), so
// the drill-down must cover exactly those local days: local Date
// construction uses the same operating-system timezone as Python's
// time.mktime and SQLite's 'localtime' modifier, so a bucket boundary
// always falls on local midnight — including across a DST transition,
// where a local day is 23 or 25 hours long. A Jalali bucket is first
// converted to its exact Gregorian day range, so the drill covers exactly
// the Jalali month/year it labels.
function bucketRange(key, granularity) {
  const k = String(key);
  if (k.charAt(0) === "j") {
    const jy = Number(k.substr(1, 4)), jm = Number(k.substr(6, 2));
    let startJ, endJ;
    if (granularity === "year") {
      startJ = [jy, 1, 1];
      endJ = [jy, 12, MDPicker.cal.jMonthLen(jy, 12)];
    } else if (granularity === "month") {
      startJ = [jy, jm, 1];
      endJ = [jy, jm, MDPicker.cal.jMonthLen(jy, jm)];
    } else {
      const jd = Number(k.substr(9, 2));
      startJ = [jy, jm, jd];
      endJ = [jy, jm, jd];
    }
    const s = MDPicker.cal.j2g(startJ[0], startJ[1], startJ[2]);
    const e = MDPicker.cal.j2g(endJ[0], endJ[1], endJ[2]);
    return [
      Math.floor(new Date(s[0], s[1] - 1, s[2], 0, 0, 0).getTime() / 1000),
      Math.floor(new Date(e[0], e[1] - 1, e[2], 23, 59, 59).getTime() / 1000),
    ];
  }
  let startISO = k.slice(0, 10), endISO = startISO;
  if (granularity === "year") {
    startISO = k + "-01-01"; endISO = k + "-12-31";
  } else if (granularity === "month") {
    const y = Number(k.slice(0, 4)), m = Number(k.slice(5, 7));
    const dim = new Date(y, m, 0).getDate();
    const mm = String(m).padStart(2, "0");
    startISO = y + "-" + mm + "-01";
    endISO = y + "-" + mm + "-" + String(dim).padStart(2, "0");
  }
  const parts = (iso) => iso.split("-").map(Number);
  const [sy, sm, sd] = parts(startISO);
  const [ey, em, ed] = parts(endISO);
  return [
    Math.floor(new Date(sy, sm - 1, sd, 0, 0, 0).getTime() / 1000),
    Math.floor(new Date(ey, em - 1, ed, 23, 59, 59).getTime() / 1000),
  ];
}

/* ------------------------------------------------------------- scope toolbar */

function analyticsOptions() {
  const folders = $("anFolders");
  const an = anState();
  const netLimit = $("anNetworkLimit");
  return {
    lang: state.lang,
    range: $("anRange").value,
    date_from: $("anFrom").value,
    date_to: $("anTo").value,
    folder_ids: Array.from(folders.selectedOptions || []).map((o) => Number(o.value)),
    direction: $("anDirection").value,
    include_drafts: $("anDrafts").value === "1",
    party: $("anParty").value.trim(),
    domain: $("anDomain").value.trim().toLowerCase(),
    keyword: $("anKeyword").value.trim(),
    granularity: $("anGranularity").value,
    limit: Number($("anLimit").value) || 10,
    // The active tab's section is computed on demand; the overview block is
    // always part of the payload. The network display limit bounds the
    // rendered graph only — the totals still count the whole scope.
    sections: [an.section || "overview"],
    network_limit: netLimit ? Number(netLimit.value) || 10 : 10,
    attachment_limit: Number($("anLimit").value) || 10,
  };
}

function applyAnalyticsCfg(cfg) {
  const c = cfg || {};
  $("anRange").value = c.range || "all";
  $("anFrom").value = c.date_from || "";
  $("anTo").value = c.date_to || "";
  $("anDirection").value = c.direction || "both";
  $("anDrafts").value = c.include_drafts ? "1" : "0";
  $("anGranularity").value = c.granularity || "auto";
  $("anLimit").value = String(c.limit || 10);
  $("anParty").value = c.party || "";
  $("anDomain").value = c.domain || "";
  $("anKeyword").value = c.keyword || "";
  const sel = $("anFolders");
  const ids = new Set((c.folder_ids || []).map(String));
  Array.from(sel.options).forEach((o) => { o.selected = ids.has(o.value); });
  updateAnalyticsDateFields();
}

function updateAnalyticsDateFields() {
  const custom = $("anRange").value === "custom";
  $("anFrom").disabled = !custom;
  $("anTo").disabled = !custom;
}

function syncMoreFiltersLabel() {
  const panel = $("anMorePanel");
  const open = panel && !panel.classList.contains("hidden");
  $("anMore").textContent = anKey(open ? "fewerFilters" : "moreFilters",
    open ? "Fewer filters" : "More filters");
}

async function loadAnalyticsFolders() {
  const sel = $("anFolders");
  if (!sel) return;
  const keep = new Set(Array.from(sel.selectedOptions || []).map((o) => o.value));
  const folders = await api().reportFolders();
  const list = Array.isArray(folders) && !folders.error_key ? folders : [];
  sel.innerHTML = list.map((f) => {
    const name = state.folderDisplay[f.display_name] || f.display_name || f.imap_name;
    return '<option value="' + f.id + '">' + esc(name) + "</option>";
  }).join("");
  Array.from(sel.options).forEach((o) => { o.selected = keep.has(o.value); });
}

/* ------------------------------------------------------- loading and states */

function goAnalytics() {
  const an = anState();
  show("analytics");
  loadAnalyticsFolders();
  pollThreadsStatus();
  syncAnalyticsPane();
  if (an.stale || !an.payload) loadAnalytics();
  else renderAnalytics(an.payload);
}

function markAnalyticsStale() {
  const an = state.analytics;
  if (!an) return;                       // analytics never opened: nothing cached
  an.stale = true;
  if (state.view === "analytics") loadAnalytics();
}

async function loadAnalytics() {
  const an = anState();
  if (!activeAccount()) { renderAnalyticsEmpty("noAccount"); return; }
  const seq = ++an.seq;
  an.cfg = analyticsOptions();
  an.loading = true;
  renderAnalyticsLoading();
  let res = null;
  try {
    res = await api().analyticsData(JSON.stringify(an.cfg));
  } catch (e) { res = { error_key: "analytics.failed" }; }
  if (seq !== an.seq) return;            // superseded by a newer scope request
  an.loading = false;
  if (!res || res.error_key) {
    if (res) reportError(res);
    renderAnalyticsError(res);
    return;
  }
  // A response carries the overview plus only the sections it asked for,
  // so a same-scope response is merged into the cached payload: the other
  // workspaces keep their already-computed blocks. Without this merge a
  // section switch that races its own fetch (the user clicks back before
  // the first section arrives) would replace the payload and empty the tab
  // the user returned to - and the tab's own click would not reload it.
  // A scope change replaces the payload wholesale, since every cached block
  // would describe the old scope.
  if (an.payload && an.payload.scope && res.scope
      && JSON.stringify(an.payload.scope) === JSON.stringify(res.scope)) {
    Object.keys(res).forEach((k) => {
      // The threads block is always present, but only carries the
      // conversation and response figures when that section was asked
      // for; a shallow coverage-only response must not evict the cached
      // figures of the same scope (which would force a needless reload
      // of the conversations tab on its next visit).
      if (k === "threads" && an.payload.threads && res.threads
          && typeof an.payload.threads === "object"
          && typeof res.threads === "object") {
        Object.keys(res.threads).forEach((sk) => {
          an.payload.threads[sk] = res.threads[sk];
        });
        return;
      }
      an.payload[k] = res[k];
    });
  } else {
    an.payload = res;
  }
  an.stale = false;
  // The extraction may have finished between the request and now: pick up
  // its latest snapshot so the panel state and the payload agree.
  if (an.threads && an.threads.running) {
    const s = await api().threadsStatus();
    if (s && !s.error_key) an.threads = s;
  }
  // Render the merged payload, not the bare response: a section fetch can
  // land after the user switched back to a tab whose block was already
  // cached (the request was never superseded - no scope change, so the
  // sequence guard keeps it). The response carries only the overview plus
  // the section it asked for, so rendering it raw would clear the active
  // tab's charts as if its block were missing. The merged payload holds
  // every cached block, so the render rebuilds the active workspace.
  renderAnalytics(an.payload);
}

// Poll the thread-metadata extraction while it runs, so the panel shows
// live progress; a completed (or cancelled) run reloads the analytics so
// the conversation figures appear (or stay withheld) exactly as the
// archive now stands.
let threadsPollErrorShown = false;
async function pollThreadsStatus() {
  const an = anState();
  if (an.threadsPoll) clearTimeout(an.threadsPoll);
  let s = null;
  try {
    s = await api().threadsStatus();
  } catch (e) { s = null; }
  if (!s || s.error_key) {
    if (s && s.error_key && !threadsPollErrorShown) {
      reportError(s, { toast: true });
      threadsPollErrorShown = true;
    }
    an.threadsPoll = setTimeout(pollThreadsStatus, 3000);
    return;
  }
  threadsPollErrorShown = false;
  const wasRunning = an.threads && an.threads.running;
  an.threads = s;
  if (s.running) {
    if (state.view === "analytics" && an.payload) renderThreadsPanel(an.payload);
    an.threadsPoll = setTimeout(pollThreadsStatus, 700);
    return;
  }
  an.threadsPoll = null;
  if (wasRunning && state.view === "analytics") {
    // The run just ended: recompute so the conversation section stops
    // being withheld — or, when cancelled, shows the remaining count.
    loadAnalytics();
  } else if (state.view === "analytics" && an.payload) {
    renderThreadsPanel(an.payload);
  }
}

async function startThreadsExtraction() {
  const res = await api().threadsExtract();
  if (!res || res.error_key) { if (res) reportError(res); return; }
  pollThreadsStatus();
}

function cancelThreadsExtraction() {
  api().threadsCancel();
}

function renderAnalyticsLoading() {
  const an = anState();
  renderAnalyticsStatus(null);
  if (an.payload) {
    $("anContent").classList.add("an-busy");
    return;
  }
  const box = $("anEmpty");
  box.innerHTML = '<div class="an-loading"><span class="upd-spinner"></span>' +
    esc(anKey("calculating", "Calculating…")) + "</div>";
  box.classList.remove("hidden");
  $("anContent").classList.add("hidden");
}

function renderAnalyticsError(res) {
  disposeAnalyticsCharts();
  const box = $("anEmpty");
  box.innerHTML = '<div class="an-error">' + icon("spam") +
    '<div class="an-error-text">' +
    (errorResultHtml(res) || esc(t("common.error", "Error"))) +
    "</div>" +
    '<button class="btn" id="anRetry">' + esc(t("common.retry", "Retry")) + "</button></div>";
  box.classList.remove("hidden");
  $("anContent").classList.add("hidden");
  const btn = $("anRetry");
  if (btn) btn.addEventListener("click", () => loadAnalytics());
}

// Empty-scope state: an archive without any message looks different from a
// scope that simply matches nothing. getStats tells them apart, as in the
// archive view.
function renderAnalyticsEmpty(kind) {
  disposeAnalyticsCharts();
  renderAnalyticsStatus({ notes: ["empty"], kpis: { total: 0, undated: 0, incomplete: 0 } });
  $("anContent").classList.add("hidden");
  const box = $("anEmpty");
  const fill = (inner) => { box.innerHTML = inner; bindEmptyActions(); box.classList.remove("hidden"); };
  if (kind === "noAccount") { fill(emptyStateHtml("noAccount")); return; }
  api().getStats().then((stats) => {
    const emptyArchive = stats && !stats.error_key && stats.messages === 0;
    fill(emptyStateHtml(emptyArchive ? "notSynced" : "noResults"));
  });
}

/* ---------------------------------------------------------------- rendering */

function renderAnalytics(p) {
  $("anContent").classList.remove("an-busy");
  syncMoreFiltersLabel();
  if (!p) return;
  const total = (p.kpis || {}).total || 0;
  const an = anState();
  renderAnalyticsStatus(p);
  renderThreadsPanel(p);
  if (!total) { renderAnalyticsEmpty("noResults"); return; }
  $("anEmpty").classList.add("hidden");
  $("anContent").classList.remove("hidden");
  // The overview header is always rendered: its figures belong to the
  // shared scope, and the pane is visible on the overview tab.
  renderAnalyticsKpis(p);
  renderAnalyticsComparison(p);
  renderActivityChart(p);
  renderDirectionChart(p);
  renderCorrespondentsChart(p);
  renderDomainsChart(p);
  // The on-demand sections render only when their block is present AND
  // their pane is the active one: a chart built into a hidden pane is
  // created at zero size (the force-layout graph's coordinate system is
  // degenerate there), and switching back re-renders from the cached
  // block anyway. An absent block on the active tab is the section's
  // 'not loaded yet' state, shown as an empty placeholder.
  if (p.heatmap && an.section === "activity") {
    renderHeatmapChart(p);
    renderWeekdayPatternChart(p);
    renderHourPatternChart(p);
  } else if (an.section === "activity") {
    anEmptyChart("chartHeatmap");
    anEmptyChart("chartWeekdayPattern");
    anEmptyChart("chartHourPattern");
  }
  if (p.network && an.section === "network") renderNetworkChart(p);
  else if (an.section === "network") anEmptyChart("chartNetwork");
  if (p.threads && p.threads.available && an.section === "conversations") {
    renderConversationsChart(p);
    renderResponsesChart(p);
  } else if (an.section === "conversations") {
    anEmptyChart("chartConversations");
    anEmptyChart("chartResponses");
  }
  if (p.attachments_detail && an.section === "attachments")
    renderAttachmentsDetail(p);
  else if (an.section === "attachments") clearAttachmentsDetail();
}

// Conversation (thread) figures are withheld while the metadata extraction
// is pending: the cards and charts render an explanatory state instead of
// half-true numbers, and the panel offers the one-time resumable read.
function renderThreadsPanel(p) {
  const an = anState();
  const panel = $("anThreadsPanel");
  if (!panel) return;
  const th = p.threads || {};
  const coverage = th.coverage || {};
  const pending = th.pending || 0;
  const total = (coverage.total || 0);
  const running = an.threads && an.threads.running;
  const show = running || pending > 0;
  panel.classList.toggle("hidden", !show);
  $("anThreadsRun").classList.toggle("hidden", !!running);
  $("anThreadsCancel").classList.toggle("hidden", !running);
  const prog = $("anThreadsProgress");
  if (running) {
    prog.classList.remove("hidden");
    const pct = Math.min(an.threads.percent || 0, 100);
    $("anThreadsFill").style.width = pct + "%";
    $("anThreadsCount").textContent =
      anKey("threadsCount", "{done} / {total} messages read · {percent}%")
        .replace("{done}", anNum(an.threads.done || 0))
        .replace("{total}", anNum(an.threads.total || 0))
        .replace("{percent}", toDigits(pct));
  } else if (pending > 0) {
    prog.classList.remove("hidden");
    $("anThreadsFill").style.width = "0%";
    $("anThreadsCount").textContent =
      anKey("threadsPendingCount", "{n} of {total} message(s) not read yet")
        .replace("{n}", anNum(pending))
        .replace("{total}", anNum(total));
  } else {
    prog.classList.add("hidden");
  }
}

function renderAnalyticsStatus(p) {
  const parts = [];
  if (p) {
    const k = p.kpis || {};
    if (k.undated)
      parts.push('<span class="an-note warn">' +
        esc(anKey("noteUndated", "{n} message(s) have no stored date; they count towards the totals but never towards the timeline or first/latest dates.")
          .replace("{n}", anNum(k.undated))) + "</span>");
    if (k.incomplete)
      parts.push('<span class="an-note warn">' +
        esc(anKey("noteIncomplete", "Some messages were archived without full metadata; their attachment figures are a lower bound, not a confirmed zero.")) +
        "</span>");
    if ((p.notes || []).indexOf("empty") >= 0)
      parts.push('<span class="an-note">' + esc(anKey("noteNoMatches", "No messages match this scope.")) + "</span>");
    if (!window.echarts)
      parts.push('<span class="an-note warn">' +
        esc(anKey("chartsUnavailable", "The chart component could not be loaded; the figures remain available.")) + "</span>");
    if (p.elapsed_ms != null)
      parts.push('<span class="an-elapsed">' +
        esc(anKey("elapsed", "Calculated in {ms} ms").replace("{ms}", toDigits(p.elapsed_ms))) +
        "</span>");
  }
  $("anStatus").innerHTML = parts.join("");
}

function renderAnalyticsKpis(p) {
  const an = anState();
  const k = p.kpis || {};
  const att = p.attachments || {};
  const includeDrafts = !!((p.scope || {}).include_drafts);
  const ak = anKey;
  // One drill-down per figure: the exact message set behind the number,
  // carrying the shared scope so the archive needs no second exploration.
  const cards = [
    { label: ak("kTotal", "Archived messages"), value: k.total,
      sub: ak(includeDrafts ? "kTotalSubIncluded" : "kTotalSubExcluded",
              includeDrafts ? "Drafts included" : "Drafts excluded"),
      drill: {}, drillKey: "drillTotal" },
    { label: ak("kIncoming", "Incoming"), value: k.incoming,
      drill: { direction: "incoming" }, drillKey: "drillIncoming" },
    { label: ak("kOutgoing", "Outgoing"), value: k.outgoing,
      drill: { direction: "outgoing" }, drillKey: "drillOutgoing" },
    { label: ak("kDrafts", "Drafts / other"), value: k.drafts,
      drill: { direction: "draft" }, drillKey: "drillDrafts" },
    { label: ak("kUndated", "Undated"), value: k.undated,
      sub: ak("kUndatedSub", "No stored date"),
      drill: { undated: true }, drillKey: "drillUndated" },
    { label: ak("kCorrespondents", "Unique correspondents"),
      value: p.unique_correspondents,
      sub: ak("kCorrespondentsSub", "External only — your own addresses excluded"),
      drill: { external_participants: true }, drillKey: "drillCorrespondents" },
    { label: ak("kDomains", "Unique email domains"), value: p.unique_domains,
      sub: ak("kDomainsSub", "External email domains"),
      drill: { external_participants: true }, drillKey: "drillCorrespondents" },
    { label: ak("kAttachments", "Attachments"), value: att.attachments,
      sub: ak("kAttachmentsSub", "Known metadata volume: {size}")
        .replace("{size}", anBytes(att.metadata_bytes || 0)),
      hint: ak("kAttachmentsHint", "Metadata volume is not the downloaded payload size; missing metadata means not archived, never confirmed zero."),
      drill: { has_attachment: true }, drillKey: "drillAttachments" },
    { label: ak("kSpan", "Correspondence span"), value: anDate(k.first_date),
      sub: ak("kLatest", "Latest:") + " " + anDate(k.latest_date) },
  ];
  const th = p.threads || {};
  if (th.available) {
    // Conversation KPI cards: the figures exist only once every scoped
    // message has been read by the extractor, and each drills into the
    // exact message set behind it.
    const conv = th.conversations || {};
    const rep = th.replies || {};
    cards.push(
      { label: ak("kConversations", "Conversations"),
        value: conv.conversations || 0,
        sub: ak("kConversationsSub", "2+ linked messages"),
        drill: { in_conversation: true }, drillKey: "drillConversations" },
      { label: ak("kConvMessages", "Messages in conversations"),
        value: conv.conv_messages || 0,
        drill: { in_conversation: true }, drillKey: "drillConversations" },
      { label: ak("kMedianReply", "Median response time"),
        value: anDuration((rep.median_seconds || {}).all),
        sub: ak("kMedianReplySub", "Your replies: {y} · theirs: {t}")
          .replace("{y}", anDuration(rep.your_median_seconds))
          .replace("{t}", anDuration(rep.their_median_seconds)) },
    );
  }
  an.cardDrills = {};
  let html = "";
  cards.forEach((c, i) => {
    // A figure of zero has an empty message set behind it: the card stays
    // informative but is not clickable (neither is the span card, whose
    // value is a date rather than a count).
    const clickable = c.drill && typeof c.value === "number" && c.value > 0;
    if (clickable) {
      const did = "anCard" + i;
      an.cardDrills[did] = { extra: c.drill, labelKey: c.drillKey };
      html += '<div class="an-kpi clickable" data-did="' + did + '" title="' +
        esc(anKey("drillHint", "Open these messages in the archive")) + '">';
    } else {
      html += '<div class="an-kpi">';
    }
    html += '<div class="an-kpi-label">' + esc(c.label) + "</div>" +
      '<div class="an-kpi-value">' +
      (typeof c.value === "number" ? esc(anNum(c.value)) : esc(c.value)) +
      "</div>" +
      (c.sub ? '<div class="an-kpi-sub">' + esc(c.sub) + "</div>" : "") +
      (c.hint ? '<div class="an-kpi-hint">' + esc(c.hint) + "</div>" : "") +
      "</div>";
  });
  $("anKpis").innerHTML = html;
}

function renderAnalyticsComparison(p) {
  const box = $("anComparison");
  const cmp = p.comparison || {};
  if (!cmp.enabled) { box.classList.add("hidden"); return; }
  box.classList.remove("hidden");
  const metrics = [
    ["total", anKey("cmpMessages", "Messages")],
    ["incoming", anKey("kIncoming", "Incoming")],
    ["outgoing", anKey("kOutgoing", "Outgoing")],
    ["undated", anKey("kUndated", "Undated")],
    ["correspondents", anKey("kCorrespondents", "Unique correspondents")],
    ["domains", anKey("kDomains", "Unique email domains")],
  ];
  const cur = cmp.current || {}, prev = cmp.previous || {}, ch = cmp.changes || {};
  let rows = "";
  for (const [key, label] of metrics) {
    const c = cur[key] || 0, pr = prev[key] || 0;
    const change = ch[key] || {};
    const delta = change.delta != null ? change.delta : c - pr;
    const pct = change.percent;
    const cls = delta > 0 ? "an-delta-up" : delta < 0 ? "an-delta-down" : "an-delta-zero";
    const sign = delta > 0 ? "+" : "";
    rows += "<tr><td>" + esc(label) + "</td>" +
      '<td class="num">' + esc(anNum(c)) + "</td>" +
      '<td class="num">' + esc(anNum(pr)) + "</td>" +
      '<td class="num ' + cls + '">' + esc(sign + anNum(delta)) + "</td>" +
      '<td class="num ' + cls + '">' +
      (pct == null ? "—" : esc(anPercent(pct, true))) + "</td></tr>";
  }
  box.innerHTML =
    '<div class="an-compare-head">' +
      '<h2 class="an-compare-title">' + esc(anKey("cmpTitle", "Period comparison")) + "</h2>" +
      '<span class="an-compare-periods">' +
        esc(anKey("cmpCurrent", "Current period")) + ": " +
        esc(anDate(cmp.current_period ? cmp.current_period[0] : "")) + " – " +
        esc(anDate(cmp.current_period ? cmp.current_period[1] : "")) +
        " &nbsp;•&nbsp; " +
        esc(anKey("cmpPrevious", "Previous period")) + ": " +
        esc(anDate(cmp.previous_period ? cmp.previous_period[0] : "")) + " – " +
        esc(anDate(cmp.previous_period ? cmp.previous_period[1] : "")) +
      "</span>" +
    "</div>" +
    '<table class="an-compare-table"><thead><tr>' +
      "<th>" + esc(anKey("cmpMetric", "Metric")) + "</th>" +
      '<th style="text-align:end">' + esc(anKey("cmpCurrentShort", "Current")) + "</th>" +
      '<th style="text-align:end">' + esc(anKey("cmpPreviousShort", "Previous")) + "</th>" +
      '<th style="text-align:end">' + esc(anKey("cmpChange", "Change")) + "</th>" +
      '<th style="text-align:end">' + esc(anKey("cmpChangePct", "Change %")) + "</th>" +
    "</tr></thead><tbody>" + rows + "</tbody></table>";
}

/* ------------------------------------------------------------------- charts */

function anPalette() {
  const css = getComputedStyle(document.documentElement);
  const v = (name, fallback) => (css.getPropertyValue(name) || "").trim() || fallback;
  return {
    text: v("--text", "#1e2a38"), muted: v("--muted", "#687589"),
    border: v("--border", "#dde3ec"), surface: v("--surface", "#ffffff"),
    primary: v("--primary", "#1f4e79"), success: v("--success", "#1e8e5a"),
    warning: v("--warning", "#a06a00"),
  };
}

function anChart(id) {
  const an = anState();
  const dom = $(id);
  if (!dom || !window.echarts) return null;
  let chart = an.charts[id];
  if (chart && chart.isDisposed()) { delete an.charts[id]; chart = null; }
  if (!chart) {
    dom.innerHTML = "";                 // drop any empty-state placeholder
    chart = window.echarts.init(dom, null, { renderer: "canvas" });
    an.charts[id] = chart;
  }
  return chart;
}

function disposeAnalyticsCharts() {
  const an = state.analytics;
  if (!an) return;
  for (const id of Object.keys(an.charts)) {
    const chart = an.charts[id];
    if (chart && !chart.isDisposed()) chart.dispose();
  }
  an.charts = {};
}

function anResizeCharts() {
  const an = state.analytics;
  if (!an) return;
  for (const id of Object.keys(an.charts)) {
    const chart = an.charts[id];
    if (chart && !chart.isDisposed()) chart.resize();
  }
}

function anEmptyChart(id) {
  const an = anState();
  const chart = an.charts[id];
  if (chart && !chart.isDisposed()) { chart.dispose(); delete an.charts[id]; }
  const el = $(id);
  if (el) el.innerHTML = '<div class="an-chart-empty">' +
    esc(anKey("noChartData", "No data in this scope")) + "</div>";
}

function anTooltip(pal) {
  return {
    backgroundColor: pal.surface, borderColor: pal.border, borderWidth: 1,
    padding: 8, extraCssText: "max-width:300px;box-shadow:0 4px 16px rgba(0,0,0,.2);",
    textStyle: { color: pal.text, fontFamily: AN_FONT, fontSize: 12 },
  };
}
function anAxisLabel(pal) {
  return { color: pal.muted, fontFamily: AN_FONT, fontSize: 11.5 };
}

function renderActivityChart(p) {
  const sub = $("anActivitySub");
  const activity = p.activity || {};
  const rows = activity.rows || [];
  const g = p.granularity || "month";
  const includeDrafts = !!((p.scope || {}).include_drafts);
  const chart = anChart("chartActivity");
  if (!chart) { if (sub) sub.textContent = ""; anEmptyChart("chartActivity"); return; }
  const undated = activity.undated || 0;
  const granWord = anKey(g === "day" ? "granDayWord" : g === "year" ? "granYearWord" : "granMonthWord",
    g === "day" ? "day" : g === "year" ? "year" : "month");
  // The buckets follow the interface calendar (Jalali in Persian), so the
  // subtitle says which calendar the bucket boundaries belong to.
  const calWord = anKey(p.calendar === "jalali" ? "subCalendarJalali"
                                                : "subCalendarGregorian",
    p.calendar === "jalali" ? "Solar Hijri calendar" : "Gregorian calendar");
  if (sub)
    sub.textContent = anKey("subGranularity", "Grouped by {granularity}").replace("{granularity}", granWord)
      + " • " + calWord +
      (undated ? " • " + anKey("subUndated", "{n} message(s) without a date are not shown in the timeline")
        .replace("{n}", anNum(undated)) : "");
  if (!rows.length) { anEmptyChart("chartActivity"); return; }
  const pal = anPalette();
  const names = {
    incoming: anKey("incoming", "Incoming"),
    outgoing: anKey("outgoing", "Outgoing"),
    draft: anKey("drafts", "Drafts"),
    total: anKey("total", "Total"),
  };
  const zoom = rows.length > 30;
  chart.setOption({
    color: [pal.primary, pal.success, pal.warning],
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "axis",
      formatter: (params) => {
        const row = rows[params[0].dataIndex];
        if (!row) return "";
        const lines = ['<div style="font-weight:700;margin-bottom:4px">' +
          esc(bucketLabel(row.bucket, g)) + "</div>"];
        lines.push(names.incoming + ": " + anNum(row.incoming));
        lines.push(names.outgoing + ": " + anNum(row.outgoing));
        if (includeDrafts) lines.push(names.draft + ": " + anNum(row.drafts || 0));
        lines.push("<b>" + names.total + ": " + anNum(row.total) + "</b>");
        return lines.join("<br>");
      } }, anTooltip(pal)),
    legend: { data: includeDrafts ? [names.incoming, names.outgoing, names.draft]
                               : [names.incoming, names.outgoing],
      top: 0, right: 6, itemWidth: 11, itemHeight: 11,
      textStyle: { color: pal.muted, fontFamily: AN_FONT, fontSize: 11.5 } },
    grid: { left: 12, right: 16, top: 30, bottom: zoom ? 42 : 14, containLabel: true },
    xAxis: { type: "category", data: rows.map((r) => bucketLabel(r.bucket, g)),
      axisLabel: Object.assign({ hideOverlap: true }, anAxisLabel(pal)),
      axisLine: { lineStyle: { color: pal.border } }, axisTick: { show: false } },
    yAxis: { type: "value", axisLabel: Object.assign({}, anAxisLabel(pal),
        { formatter: anAxisNum }),
      splitLine: { lineStyle: { color: pal.border } } },
    dataZoom: zoom ? [{
      type: "slider", bottom: 8, height: 16, start: 0, end: 100,
      borderColor: pal.border, fillerColor: pal.primary + "33",
      handleStyle: { color: pal.primary }, moveHandleSize: 14,
      labelFormatter: (value) => bucketLabel(rows[value] ? rows[value].bucket : "", g),
      textStyle: { color: pal.muted, fontFamily: AN_FONT, fontSize: 10 },
    }] : [],
    series: [
      { name: names.incoming, type: "bar", stack: "an", barMaxWidth: 34,
        emphasis: { focus: "series" },
        itemStyle: { color: pal.primary, borderRadius: zoom ? 0 : [3, 3, 0, 0] },
        data: rows.map((r) => r.incoming) },
      { name: names.outgoing, type: "bar", stack: "an", barMaxWidth: 34,
        emphasis: { focus: "series" },
        itemStyle: { color: pal.success, borderRadius: zoom ? 0 : [3, 3, 0, 0] },
        data: rows.map((r) => r.outgoing) },
      ...(includeDrafts ? [{
        name: names.draft, type: "bar", stack: "an", barMaxWidth: 34,
        emphasis: { focus: "series" }, itemStyle: { color: pal.warning },
        data: rows.map((r) => r.drafts || 0) }] : []),
    ],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    const row = rows[params.dataIndex];
    if (!row) return;
    const fromTo = bucketRange(row.bucket, g);
    analyticsDrill({ date_from: fromTo[0], date_to: fromTo[1] },
      "drillBucket", bucketLabel(row.bucket, g));
  });
}

function renderDirectionChart(p) {
  const chart = anChart("chartDirection");
  if (!chart) { anEmptyChart("chartDirection"); return; }
  const rows = (p.direction || []).filter((r) => r.count > 0);
  if (!rows.length) { anEmptyChart("chartDirection"); return; }
  const pal = anPalette();
  const labels = {
    incoming: anKey("incoming", "Incoming"),
    outgoing: anKey("outgoing", "Outgoing"),
    draft: anKey("drafts", "Drafts"),
  };
  const colors = { incoming: pal.primary, outgoing: pal.success, draft: pal.warning };
  const total = (p.kpis || {}).total || 0;
  chart.setOption({
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "item",
      formatter: (params) => {
        const name = params.data.drillKey === "draft" ? labels.draft
          : params.data.drillKey === "incoming" ? labels.incoming : labels.outgoing;
        const pct = total ? (params.value / total) * 100 : 0;
        return "<b>" + name + "</b><br>" +
          esc(anKey("messagesCol", "Messages")) + ": " + anNum(params.value) +
          " (" + anPercent(pct) + ")";
      } }, anTooltip(pal)),
    legend: { bottom: 4, itemWidth: 11, itemHeight: 11,
      data: rows.map((r) => labels[r.key]),
      textStyle: { color: pal.muted, fontFamily: AN_FONT, fontSize: 11.5 } },
    series: [{
      type: "pie", radius: ["46%", "70%"], center: ["50%", "46%"],
      avoidLabelOverlap: true,
      itemStyle: { borderColor: pal.surface, borderWidth: 2 },
      label: { show: true, color: pal.muted, fontFamily: AN_FONT, fontSize: 11.5,
        formatter: (params) => params.name + " " + anPercent(params.percent) },
      emphasis: { label: { show: true, fontWeight: "bold", color: pal.text } },
      data: rows.map((r) => ({ name: labels[r.key], value: r.count,
        drillKey: r.key, itemStyle: { color: colors[r.key] } })),
    }],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    const key = params.data && params.data.drillKey;
    if (key === "incoming") analyticsDrill({ direction: "incoming" }, "drillIncoming");
    else if (key === "outgoing") analyticsDrill({ direction: "outgoing" }, "drillOutgoing");
    else if (key === "draft") analyticsDrill({ direction: "draft" }, "drillDrafts");
  });
}

function renderCorrespondentsChart(p) {
  const chart = anChart("chartCorrespondents");
  if (!chart) { anEmptyChart("chartCorrespondents"); return; }
  const rows = (p.correspondents || []).slice().reverse();   // rank 1 on top
  if (!rows.length) { anEmptyChart("chartCorrespondents"); return; }
  const pal = anPalette();
  const fa = state.lang === "fa";
  const names = {
    incoming: anKey("incoming", "Incoming"),
    outgoing: anKey("outgoing", "Outgoing"),
    messages: anKey("messagesCol", "Messages"),
  };
  chart.setOption({
    color: [pal.primary],
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "item",
      formatter: (params) => {
        const c = params.data;
        return '<div style="max-width:280px"><b>' +
          esc(c.display_name && c.display_name !== c.email ? c.display_name + " &lt;" + c.email + "&gt;" : c.email) +
          "</b><br>" +
          names.messages + ": " + anNum(c.messages) + "<br>" +
          names.incoming + ": " + anNum(c.incoming || 0) + " • " +
          names.outgoing + ": " + anNum(c.outgoing || 0) +
          '<div style="margin-top:4px;color:' + pal.muted + '">' +
          esc(anKey("nonAdditive", "Incoming + outgoing can exceed the message count when one message lists this address more than once (for example as To and Cc).")) +
          "</div></div>";
      } }, anTooltip(pal)),
    grid: { left: 8, right: 24, top: 6, bottom: 6, containLabel: true },
    xAxis: { type: "value", inverse: fa, axisLabel: Object.assign({},
        anAxisLabel(pal), { formatter: anAxisNum }),
      splitLine: { lineStyle: { color: pal.border } } },
    yAxis: { type: "category", position: fa ? "right" : "left",
      data: rows.map((r) => r.display_name || r.email),
      axisLabel: Object.assign({ width: 170, overflow: "truncate", ellipsis: "…",
        color: pal.text }, anAxisLabel(pal)),
      axisLine: { lineStyle: { color: pal.border } }, axisTick: { show: false } },
    series: [{
      type: "bar", barMaxWidth: 22, itemStyle: { color: pal.primary, borderRadius: 3 },
      emphasis: { itemStyle: { color: pal.primary } },
      // ECharts sizes each bar from the item's `value`; the whole row rides
      // along so the drill-down handler can resolve the exact message set.
      data: rows.map((r) => Object.assign({}, r, { value: r.messages })),
    }],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    const c = params.data;
    if (!c || !c.email) return;
    analyticsDrill({ contact_email: c.email }, "drillCorrespondent",
      c.display_name || c.email);
  });
}

function renderDomainsChart(p) {
  const chart = anChart("chartDomains");
  if (!chart) { anEmptyChart("chartDomains"); return; }
  const rows = (p.domains || []).slice().reverse();
  if (!rows.length) { anEmptyChart("chartDomains"); return; }
  const pal = anPalette();
  const fa = state.lang === "fa";
  const typeOf = (d) => d.is_organization
    ? anKey("typeOrg", "Organization domain (directory)")
    : d.is_public_provider
      ? anKey("typeProvider", "Public email provider")
      : anKey("typeCustom", "Custom domain");
  chart.setOption({
    color: [pal.success],
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "item",
      formatter: (params) => {
        const d = params.data;
        return '<div style="max-width:280px"><b>' + esc(d.domain) + "</b><br>" +
          esc(anKey("messagesCol", "Messages")) + ": " + anNum(d.messages) + " • " +
          esc(anKey("domainContacts", "unique contacts")) + ": " + anNum(d.contacts || 0) +
          "<br>" + esc(typeOf(d)) +
          '<div style="margin-top:4px;color:' + pal.muted + '">' +
          esc(anKey("domainNote", "An email domain is not an organization by itself; a domain recorded in this account's directory (and not a public provider) is treated as an organization domain — a classification from this account's own archive, not independent verification.")) +
          "</div></div>";
      } }, anTooltip(pal)),
    grid: { left: 8, right: 24, top: 6, bottom: 6, containLabel: true },
    xAxis: { type: "value", inverse: fa, axisLabel: Object.assign({},
        anAxisLabel(pal), { formatter: anAxisNum }),
      splitLine: { lineStyle: { color: pal.border } } },
    yAxis: { type: "category", position: fa ? "right" : "left",
      data: rows.map((r) => r.domain),
      axisLabel: Object.assign({ width: 170, overflow: "truncate", ellipsis: "…",
        color: pal.text }, anAxisLabel(pal)),
      axisLine: { lineStyle: { color: pal.border } }, axisTick: { show: false } },
    series: [{
      type: "bar", barMaxWidth: 22, itemStyle: { color: pal.success, borderRadius: 3 },
      data: rows.map((r) => Object.assign({}, r, { value: r.messages })),
    }],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    const d = params.data;
    if (!d || !d.domain) return;
    analyticsDrill({ participant_domain: d.domain }, "drillDomain", d.domain);
  });
}

/* ------------------------------------------------------ conversation charts */

// Largest conversations of the scope: each bar is one reconstructed
// conversation (recorded thread root), clickable down to exactly its
// scoped messages. Withheld while the extraction is pending.
function renderConversationsChart(p) {
  const chart = anChart("chartConversations");
  const sub = $("anConversationsSub");
  const th = p.threads || {};
  if (!th.available) { if (sub) sub.textContent = ""; anEmptyChart("chartConversations"); return; }
  const rows = (th.top || []).slice().reverse();   // largest on top
  const conv = th.conversations || {};
  if (sub) {
    const note = anKey("threadsConservativeShort",
      "Reconstructed from recorded Message-ID, In-Reply-To and References headers; a subject line never joins messages.");
    sub.textContent = note;
  }
  if (!rows.length) { anEmptyChart("chartConversations"); return; }
  const pal = anPalette();
  const fa = state.lang === "fa";
  const names = { messages: anKey("messagesCol", "Messages") };
  chart.setOption({
    color: [pal.primary],
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "item",
      formatter: (params) => {
        const c = params.data;
        return '<div style="max-width:300px"><b>' +
          esc(c.subject || anKey("noSubject", "(no subject)")) + "</b><br>" +
          names.messages + ": " + anNum(c.messages) + "<br>" +
          esc(anDate(c.first_date)) + " – " + esc(anDate(c.last_date)) +
          "</div>";
      } }, anTooltip(pal)),
    grid: { left: 8, right: 24, top: 6, bottom: 6, containLabel: true },
    xAxis: { type: "value", inverse: fa, axisLabel: Object.assign({},
        anAxisLabel(pal), { formatter: anAxisNum }),
      splitLine: { lineStyle: { color: pal.border } } },
    yAxis: { type: "category", position: fa ? "right" : "left",
      data: rows.map((r) => truncateSubject(r.subject)),
      axisLabel: Object.assign({ width: 220, overflow: "truncate", ellipsis: "…",
        color: pal.text }, anAxisLabel(pal)),
      axisLine: { lineStyle: { color: pal.border } }, axisTick: { show: false } },
    series: [{
      type: "bar", barMaxWidth: 22,
      itemStyle: { color: pal.primary, borderRadius: 3 },
      emphasis: { itemStyle: { color: pal.primary } },
      data: rows.map((r) => Object.assign({}, r, { value: r.messages })),
    }],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    const c = params.data;
    if (!c || !c.root) return;
    analyticsDrill({ thread_root: c.root }, "drillConversation",
      c.subject || anKey("noSubject", "(no subject)"));
  });
}

function truncateSubject(subject) {
  const text = String(subject || "").trim();
  if (!text) return anKey("noSubject", "(no subject)");
  return text.length > 48 ? text.slice(0, 47) + "…" : text;
}

// Response-time distribution of the recorded pairs: three series (all
// pairs, your replies, correspondents' replies) over four fixed buckets.
function renderResponsesChart(p) {
  const chart = anChart("chartResponses");
  const th = p.threads || {};
  if (!th.available) { anEmptyChart("chartResponses"); return; }
  const rep = th.replies || {};
  const buckets = rep.buckets || { all: [0, 0, 0, 0], yours: [0, 0, 0, 0], theirs: [0, 0, 0, 0] };
  const hasData = ["all", "yours", "theirs"].some((k) =>
    (buckets[k] || []).some((v) => v > 0));
  if (!hasData) { anEmptyChart("chartResponses"); return; }
  const pal = anPalette();
  const cats = [anKey("respLt1h", "Under 1 h"), anKey("resp1to24h", "1–24 h"),
    anKey("resp1to7d", "1–7 days"), anKey("respGt7d", "Over 7 days")];
  const seriesOf = (key, label, color) => ({
    name: label, type: "bar", stack: "resp", barMaxWidth: 40,
    itemStyle: { color: color },
    emphasis: { focus: "series" },
    data: (buckets[key] || [0, 0, 0, 0]).slice(),
  });
  chart.setOption({
    color: [pal.primary, pal.success, pal.warning],
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "axis",
      formatter: (params) => {
        const lines = ['<div style="font-weight:700;margin-bottom:4px">' +
          esc(cats[params[0].dataIndex]) + "</div>"];
        params.forEach((pr) => {
          lines.push(pr.marker + " " + esc(pr.seriesName) + ": " + anNum(pr.value));
        });
        const median = (rep.median_seconds || {})[
          params[0].seriesIndex === 1 ? "yours" :
          params[0].seriesIndex === 2 ? "theirs" : "all"];
        lines.push('<span style="color:' + pal.muted + '">' +
          esc(anKey("threadsMedianShort", "Median")) + ": " +
          esc(anDuration(median)) + "</span>");
        return lines.join("<br>");
      } }, anTooltip(pal)),
    legend: { data: [anKey("respAllPairs", "All pairs"),
        anKey("respYours", "Your replies"),
        anKey("respTheirs", "Correspondents' replies")],
      top: 0, right: 6, itemWidth: 11, itemHeight: 11,
      textStyle: { color: pal.muted, fontFamily: AN_FONT, fontSize: 11.5 } },
    grid: { left: 12, right: 16, top: 30, bottom: 14, containLabel: true },
    xAxis: { type: "category", data: cats,
      axisLabel: Object.assign({ hideOverlap: true }, anAxisLabel(pal)),
      axisLine: { lineStyle: { color: pal.border } }, axisTick: { show: false } },
    yAxis: { type: "value", axisLabel: Object.assign({}, anAxisLabel(pal),
        { formatter: anAxisNum }),
      splitLine: { lineStyle: { color: pal.border } } },
    series: [
      seriesOf("all", anKey("respAllPairs", "All pairs"), pal.primary),
      seriesOf("yours", anKey("respYours", "Your replies"), pal.success),
      seriesOf("theirs", anKey("respTheirs", "Correspondents' replies"), pal.warning),
    ],
  }, true);
  chart.off("click");
  // Clicking one bucket opens the recorded replies of that latency class:
  // the predicate re-applies the shared scope, so the list is exactly the
  // pairs the bucket counted.
  chart.on("click", (params) => {
    if (!params || params.seriesName == null) return;
    const which = params.seriesIndex === 1 ? "yours"
      : params.seriesIndex === 2 ? "theirs" : "all";
    const bucket = ["lt1h", "1to24h", "1to7d", "gt7d"][params.dataIndex];
    analyticsDrill({ is_reply: true, reply_latency: bucket, reply_side: which },
      "drillReplyBucket", cats[params.dataIndex]);
  });
}

/* ------------------------------------------------------- activity & time */

// SQLite weekday convention (%w): 0 = Sunday ... 6 = Saturday. The Persian
// week starts on Saturday, so its display order rotates the same seven days.
const AN_DOW_KEYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
function anWeekdayOrder() {
  return state.lang === "fa" ? [6, 0, 1, 2, 3, 4, 5] : [0, 1, 2, 3, 4, 5, 6];
}
function anWeekdayName(dow) {
  return anKey("weekday_" + AN_DOW_KEYS[dow], AN_DOW_KEYS[dow]);
}

// 7x24 activity matrix: one cell per local weekday x local hour. Cells count
// the dated, non-draft messages of the scope, split into incoming and
// outgoing; clicking a cell opens exactly those messages.
function renderHeatmapChart(p) {
  const chart = anChart("chartHeatmap");
  const sub = $("anHeatmapSub");
  const hm = p.heatmap || {};
  const cells = hm.cells || [];
  if (!chart) { if (sub) sub.textContent = ""; return; }
  const order = anWeekdayOrder();
  const rowIndex = {};                       // dow -> display row
  order.forEach((dow, i) => { rowIndex[dow] = i; });
  const maxTotal = cells.reduce((m, c) => Math.max(m, c.total || 0), 0);
  const data = [];
  for (const cell of cells) {
    if (!cell.total) continue;
    data.push(Object.assign({}, cell, {
      value: [cell.hour, rowIndex[cell.dow], cell.total],
    }));
  }
  if (sub) {
    const parts = [];
    if (hm.peak && hm.peak.total)
      parts.push(anKey("heatmapPeak", "Peak: {weekday} {hour}:00 — {n} message(s)")
        .replace("{weekday}", anWeekdayName(hm.peak.dow))
        .replace("{hour}", toDigits(String(hm.peak.hour)))
        .replace("{n}", anNum(hm.peak.total)));
    if (hm.days_in_scope)
      parts.push(anKey("heatmapDenominators",
        "Averages: per weekday ÷ calendar days carrying that weekday, per hour ÷ {days} distinct day(s) with messages.")
        .replace("{days}", anNum(hm.days_in_scope)));
    const excluded = [];
    if (hm.undated) excluded.push(anKey("heatmapUndated", "{n} undated")
      .replace("{n}", anNum(hm.undated)));
    if (hm.drafts) excluded.push(anKey("heatmapDrafts", "{n} draft(s)")
      .replace("{n}", anNum(hm.drafts)));
    if (excluded.length)
      parts.push(anKey("heatmapExcluded", "Not in any cell: {items}.")
        .replace("{items}", excluded.join(" · ")));
    const inCells = cells.reduce((s, c) => s + (c.total || 0), 0);
    parts.push(anKey("heatmapReconciled",
      "Cell total: {n} — the dated, non-draft messages of the scope.")
      .replace("{n}", anNum(inCells)));
    sub.textContent = parts.join(" • ");
  }
  if (!data.length) { anEmptyChart("chartHeatmap"); return; }
  const pal = anPalette();
  const hourCats = [];
  for (let h = 0; h < 24; h++) hourCats.push(toDigits(String(h)).padStart(2, "0"));
  chart.setOption({
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "item",
      formatter: (params) => {
        const c = params.data;
        if (!c || c.dow == null) return "";
        return "<b>" + esc(anWeekdayName(c.dow)) + " " +
          toDigits(String(c.hour)).padStart(2, "0") + ":00</b><br>" +
          esc(anKey("incoming", "Incoming")) + ": " + anNum(c.incoming || 0) + "<br>" +
          esc(anKey("outgoing", "Outgoing")) + ": " + anNum(c.outgoing || 0) + "<br>" +
          "<b>" + esc(anKey("total", "Total")) + ": " + anNum(c.total || 0) + "</b>";
      } }, anTooltip(pal)),
    grid: { left: 8, right: 64, top: 18, bottom: 8, containLabel: true },
    xAxis: { type: "category", data: hourCats, splitArea: { show: true },
      axisLabel: Object.assign({}, anAxisLabel(pal)),
      axisLine: { lineStyle: { color: pal.border } }, axisTick: { show: false } },
    yAxis: { type: "category", data: order.map((dow) => anWeekdayName(dow)),
      axisLabel: Object.assign({ color: pal.text }, anAxisLabel(pal)),
      axisLine: { lineStyle: { color: pal.border } }, axisTick: { show: false } },
    visualMap: { min: 0, max: maxTotal, calculable: false, orient: "vertical",
      right: 4, top: "middle", itemWidth: 12, itemHeight: 170,
      textStyle: { color: pal.muted, fontFamily: AN_FONT, fontSize: 10.5 },
      inRange: { color: [pal.border, pal.primary] } },
    series: [{
      type: "heatmap", data: data,
      label: { show: false },
      emphasis: { itemStyle: { borderColor: pal.text, borderWidth: 1 } },
    }],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    const c = params.data;
    if (!c || c.dow == null || c.hour == null) return;
    analyticsDrill({ local_dow: c.dow, local_hour: c.hour },
      "drillHeatmapCell",
      anWeekdayName(c.dow) + " " + toDigits(String(c.hour)).padStart(2, "0") + ":00");
  });
}

// Weekday pattern: stacked incoming/outgoing per weekday, with the average
// over the calendar days carrying that weekday (the denominator travels in
// the tooltip so the average is never read as a raw count).
function renderWeekdayPatternChart(p) {
  const chart = anChart("chartWeekdayPattern");
  if (!chart) return;
  const hm = p.heatmap || {};
  const order = anWeekdayOrder();
  const hasData = (hm.weekday_total || []).some((v) => v > 0);
  if (!hasData) { anEmptyChart("chartWeekdayPattern"); return; }
  const pal = anPalette();
  const days = hm.weekday_days || [0, 0, 0, 0, 0, 0, 0];
  chart.setOption({
    color: [pal.primary, pal.success],
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "axis",
      formatter: (params) => {
        const dow = order[params[0].dataIndex];
        const total = (hm.weekday_total || [])[dow] || 0;
        const lines = ['<div style="font-weight:700">' + esc(anWeekdayName(dow)) + "</div>"];
        lines.push(esc(anKey("incoming", "Incoming")) + ": " + anNum((hm.weekday_incoming || [])[dow] || 0));
        lines.push(esc(anKey("outgoing", "Outgoing")) + ": " + anNum((hm.weekday_outgoing || [])[dow] || 0));
        lines.push("<b>" + esc(anKey("total", "Total")) + ": " + anNum(total) + "</b>");
        lines.push('<span style="color:' + pal.muted + '">' +
          esc(anKey("weekdayAverageTip", "Average per {days} calendar day(s) with this weekday: {avg}")
            .replace("{days}", anNum(days[dow] || 0))
            .replace("{avg}", anNum((hm.weekday_average || [])[dow] || 0))) + "</span>");
        return lines.join("<br>");
      } }, anTooltip(pal)),
    grid: { left: 8, right: 16, top: 8, bottom: 8, containLabel: true },
    xAxis: { type: "category", data: order.map((dow) => anWeekdayName(dow)),
      axisLabel: Object.assign({}, anAxisLabel(pal)),
      axisLine: { lineStyle: { color: pal.border } }, axisTick: { show: false } },
    yAxis: { type: "value", axisLabel: Object.assign({}, anAxisLabel(pal),
        { formatter: anAxisNum }),
      splitLine: { lineStyle: { color: pal.border } } },
    series: [
      { name: anKey("incoming", "Incoming"), type: "bar", stack: "wd",
        barMaxWidth: 46, itemStyle: { color: pal.primary },
        data: order.map((dow) => (hm.weekday_incoming || [])[dow] || 0) },
      { name: anKey("outgoing", "Outgoing"), type: "bar", stack: "wd",
        barMaxWidth: 46, itemStyle: { color: pal.success },
        data: order.map((dow) => (hm.weekday_outgoing || [])[dow] || 0) },
    ],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    const dow = order[params.dataIndex];
    if (dow == null) return;
    analyticsDrill({ local_dow: dow }, "drillWeekday", anWeekdayName(dow));
  });
}

// Hour-of-day pattern over all weekdays, averaged over the distinct days
// with messages (days_in_scope).
function renderHourPatternChart(p) {
  const chart = anChart("chartHourPattern");
  if (!chart) return;
  const hm = p.heatmap || {};
  const totals = hm.hour_total || [];
  if (!totals.some((v) => v > 0)) { anEmptyChart("chartHourPattern"); return; }
  const pal = anPalette();
  const days = hm.days_in_scope || 0;
  const cats = [];
  for (let h = 0; h < 24; h++) cats.push(toDigits(String(h)));
  chart.setOption({
    color: [pal.primary, pal.success],
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "axis",
      formatter: (params) => {
        const h = params[0].dataIndex;
        const lines = ['<div style="font-weight:700">' +
          toDigits(String(h)).padStart(2, "0") + ":00–" +
          toDigits(String(h)).padStart(2, "0") + ":59</div>"];
        lines.push(esc(anKey("incoming", "Incoming")) + ": " + anNum((hm.hour_incoming || [])[h] || 0));
        lines.push(esc(anKey("outgoing", "Outgoing")) + ": " + anNum((hm.hour_outgoing || [])[h] || 0));
        lines.push("<b>" + esc(anKey("total", "Total")) + ": " + anNum(totals[h] || 0) + "</b>");
        lines.push('<span style="color:' + pal.muted + '">' +
          esc(anKey("hourAverageTip", "Average per {days} day(s) with messages: {avg}")
            .replace("{days}", anNum(days))
            .replace("{avg}", anNum((hm.hour_average || [])[h] || 0))) + "</span>");
        return lines.join("<br>");
      } }, anTooltip(pal)),
    grid: { left: 8, right: 16, top: 8, bottom: 8, containLabel: true },
    xAxis: { type: "category", data: cats,
      axisLabel: Object.assign({}, anAxisLabel(pal)),
      axisLine: { lineStyle: { color: pal.border } }, axisTick: { show: false } },
    yAxis: { type: "value", axisLabel: Object.assign({}, anAxisLabel(pal),
        { formatter: anAxisNum }),
      splitLine: { lineStyle: { color: pal.border } } },
    series: [
      { name: anKey("incoming", "Incoming"), type: "bar", stack: "hr",
        barMaxWidth: 20, itemStyle: { color: pal.primary },
        data: (hm.hour_incoming || []).slice() },
      { name: anKey("outgoing", "Outgoing"), type: "bar", stack: "hr",
        barMaxWidth: 20, itemStyle: { color: pal.success },
        data: (hm.hour_outgoing || []).slice() },
    ],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    analyticsDrill({ local_hour: params.dataIndex },
      "drillHour", toDigits(String(params.dataIndex)).padStart(2, "0") + ":00");
  });
}

/* ----------------------------------------------------- communication network */

function renderNetworkChart(p) {
  const sub = $("anNetworkSub");
  const net = p.network || {};
  const nodes = net.nodes || [], edges = net.edges || [];
  const an = anState();
  const dom = $("chartNetwork");
  if (sub) {
    const totals = net.totals || {}, shown = net.shown || {};
    const parts = [anKey("networkShown",
      "Showing {sc} of {tc} correspondents and {sd} of {td} domains; the display limit bounds the graph only — the totals count the whole scope.")
      .replace("{sc}", anNum(shown.correspondents || 0))
      .replace("{tc}", anNum(totals.correspondents || 0))
      .replace("{sd}", anNum(shown.domains || 0))
      .replace("{td}", anNum(totals.domains || 0))];
    parts.push(anKey("networkNote",
      "Edges run only between the account and an observed correspondent or domain — never between two external participants, whose direct correspondence this archive cannot observe. A domain is a classification hint, not a verified organization."));
    sub.textContent = parts.join(" • ");
  }
  if (!dom || !window.echarts || dom.offsetWidth === 0 || dom.offsetHeight === 0) {
    // A hidden pane is a degenerate coordinate system for the graph chart
    // (zero-size container); the pane is shown before the section's data
    // arrives, so this only guards a re-render that races the pane switch.
    // The ranking table does not depend on the chart and still renders.
    renderNetworkTable({ view: (an.networkView || "correspondents"), selected: null });
    return;
  }
  const chart = anChart("chartNetwork");
  if (!chart) { renderNetworkTable({ view: "correspondents", selected: null }); return; }
  const viewSel = $("anNetworkView");
  // The view selector (correspondents / domains) is part of the workspace
  // state so a chart re-render after a language or theme change keeps the
  // same view; the ranking table below mirrors exactly the drawn nodes.
  if (viewSel && an.networkView && viewSel.value !== an.networkView
      && Array.from(viewSel.options).some((o) => o.value === an.networkView)) {
    viewSel.value = an.networkView;
  }
  const view = (viewSel && viewSel.value) || an.networkView || "correspondents";
  an.networkView = view;
  const keepSel = $("anNetworkLimit");
  if (keepSel && net.limit && String(keepSel.value) !== String(net.limit)) {
    const has = Array.from(keepSel.options).some((o) => o.value === String(net.limit));
    if (has) keepSel.value = String(net.limit);
  }
  // The shown view: only the account plus the selected ring. Each edge runs
  // account <-> external, so filtering the external nodes (and their edges)
  // is enough to build one consistent ring.
  const wantDomain = view === "domains";
  const ext = nodes.filter((n) => wantDomain ? n.type === "domain"
                                              : n.type === "correspondent");
  if (!ext.length) {
    anEmptyChart("chartNetwork");
    renderNetworkTable(null);
    return;
  }
  // Deterministic order: the payload is already ranked (messages desc,
  // then address asc), so the ring position depends only on the data.
  const byId = {};
  nodes.forEach((n) => { byId[n.id] = n; });
  const extEdges = edges.filter((e) => byId[e.target] && byId[e.target].type
    === (wantDomain ? "domain" : "correspondent"));
  const pal = anPalette();
  const typeNames = {
    account: anKey("nodeAccount", "This account"),
    correspondent: anKey("nodeCorrespondent", "Correspondent"),
    domain: anKey("nodeDomain", "Domain"),
  };
  const catOf = { account: 0, correspondent: 1, domain: 2 };
  const categories = [
    { name: typeNames.account }, { name: typeNames.correspondent },
    { name: typeNames.domain },
  ];
  const maxMsg = Math.max(1, ...ext.map((n) => n.messages || 0));
  const maxEdge = Math.max(1, ...extEdges.map((e) => e.total || 0));
  const sizeOf = (n) => n.type === "account" ? 46
    : Math.round(15 + 26 * Math.sqrt((n.messages || 0) / maxMsg));
  // Deterministic radial layout: the account sits at the center, the
  // external nodes on one circle at fixed angles (sorted by rank). No
  // force simulation, so a re-render paints the identical graph — the
  // coordinates are bounded and the labels never wander off-canvas.
  const ring = ext;
  const radius = Math.max(190, Math.min(420, 46 + ring.length * 21));
  const angle0 = -Math.PI / 2;
  const pos = {};
  pos["__account__"] = { x: 0, y: 0 };
  ring.forEach((n, i) => {
    const a = angle0 + (i / Math.max(1, ring.length)) * Math.PI * 2;
    pos[n.id] = { x: Math.round(Math.cos(a) * radius),
                  y: Math.round(Math.sin(a) * radius) };
  });
  const labelOf = (n) => {
    if (n.type === "account") return typeNames.account;
    if (n.type === "domain") return n.label || n.id.replace("__domain__", "");
    return (n.display_name || n.id || "").trim() || n.id;
  };
  const chartNodes = ring.map((n) => ({
    id: n.id, name: labelOf(n), x: pos[n.id].x, y: pos[n.id].y,
    category: catOf[n.type] || 1, symbolSize: sizeOf(n),
    value: n.messages || 0, fixed: true,
    itemStyle: { color: n.type === "domain" ? pal.success : pal.primary },
    label: { show: true, baseColor: pal.text,
      position: pos[n.id].y > 30 ? "bottom" : (pos[n.id].y < -30 ? "top" : "right"),
      color: pal.text, fontFamily: AN_FONT, fontSize: 11.5,
      formatter: () => truncMiddle(labelOf(n), 22) },
    _node: n,
  }));
  chartNodes.unshift({
    id: "__account__", name: typeNames.account, x: 0, y: 0,
    category: 0, symbolSize: 46, value: 0, fixed: true,
    itemStyle: { color: pal.warning },
    label: { show: true, position: "bottom", color: pal.text,
      fontFamily: AN_FONT, fontSize: 12, fontWeight: 700,
      formatter: () => typeNames.account },
  });
  const chartEdges = extEdges.map((e) => ({
    source: e.source, target: e.target, value: e.total || 0,
    lineStyle: { width: Math.max(1, Math.round(1 + 6 * (e.total / maxEdge))) },
    _edge: e, _baseWidth: Math.max(1, Math.round(1 + 6 * (e.total / maxEdge))),
  }));
  chart.setOption({
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    legend: { data: categories.map((c) => c.name), top: 0, right: 6,
      itemWidth: 11, itemHeight: 11,
      textStyle: { color: pal.muted, fontFamily: AN_FONT, fontSize: 11.5 } },
    tooltip: Object.assign({ trigger: "item",
      formatter: (params) => {
        if (params.dataType === "edge") {
          const e = params.data;
          const t = byId[e.target] || {};
          const who = t.type === "domain"
            ? (t.label || "")
            : ((t.display_name || "") + " ‹" + (t.id || "") + "›").trim();
          return "<b>" + esc(who || e.target) + "</b><br>" +
            "<b>" + esc(anKey("networkEdge", "Correspondence")) + "</b><br>" +
            esc(anKey("messagesCol", "Messages")) + ": " + anNum(e.total || 0) +
            " (" + esc(anKey("incoming", "Incoming")) + " " + anNum(e.incoming || 0) +
            " • " + esc(anKey("outgoing", "Outgoing")) + " " + anNum(e.outgoing || 0) + ")<br>" +
            (e.first_date ? esc(anKey("networkFirst", "First")) + ": " + esc(anDate(e.first_date)) : "") +
            (e.last_date ? "<br>" + esc(anKey("networkLatest", "Latest")) + ": " + esc(anDate(e.last_date)) : "");
        }
        const n = params.data && params.data._node;
        if (!n) return "";
        const lines = ["<b>" + esc(labelOf(n)) + "</b>"];
        if (n.type === "correspondent")
          lines.push(esc(n.id || ""));
        lines.push(typeNames[n.type] || n.type);
        lines.push(esc(anKey("messagesCol", "Messages")) + ": " + anNum(n.messages || 0) +
          " (" + esc(anKey("incoming", "Incoming")) + " " + anNum(n.incoming || 0) +
          " • " + esc(anKey("outgoing", "Outgoing")) + " " + anNum(n.outgoing || 0) + ")");
        if (n.contacts != null)
          lines.push(esc(anKey("domainContacts", "unique contacts")) + ": " + anNum(n.contacts));
        if (n.first_date)
          lines.push(esc(anKey("networkFirst", "First")) + ": " + esc(anDate(n.first_date)));
        if (n.last_date)
          lines.push(esc(anKey("networkLatest", "Latest")) + ": " + esc(anDate(n.last_date)));
        return lines.join("<br>");
      } }, anTooltip(pal)),
    series: [{
      type: "graph",
      // Fixed coordinates (layout 'none'): deterministic, bounded, no
      // force simulation, so zoom/pan and re-renders stay stable.
      layout: "none", roam: true, draggable: false,
      categories: categories,
      label: { show: true, color: pal.text, fontFamily: AN_FONT },
      lineStyle: { color: pal.muted, opacity: 0.45, curveness: 0.08 },
      emphasis: { focus: "adjacency",
        lineStyle: { width: 3, opacity: 0.9 },
        itemStyle: { shadowBlur: 10, shadowColor: "rgba(0,0,0,.25)" } },
      // Keep the whole ring visible on first paint whatever the container
      // size is; the user can zoom and pan with the roam controller. The fit
      // uses the container's smaller side (the ring spans the same diameter
      // in both axes), so a short pane never clips the top and bottom nodes.
      center: ["50%", "52%"],
      zoom: Math.max(0.45, Math.min(1,
        Math.min(dom.offsetWidth, dom.offsetHeight) / (radius * 2.4))),
      data: chartNodes,
      edges: chartEdges,
    }],
  }, true);
  // Selection highlighting independent of hover: the chosen node and its
  // edge light up, everything else dims, until another node is chosen.
  let selected = null;
  const highlight = (id) => {
    selected = id;
    chartNodes.forEach((n) => {
      const dim = selected && selected !== n.id && n.id !== "__account__";
      n.itemStyle = Object.assign({}, n.itemStyle, { opacity: dim ? 0.25 : 1 });
      n.label = Object.assign({}, n.label, {
        color: dim ? pal.muted : (n.label.baseColor || pal.text),
      });
    });
    chartEdges.forEach((e) => {
      const on = selected && e.target === selected;
      e.lineStyle = Object.assign({}, e.lineStyle, {
        opacity: selected && !on ? 0.12 : 0.45,
        color: on ? pal.primary : pal.muted,
        width: on ? Math.max(3, e._baseWidth || 1) : (e._baseWidth || 1),
      });
    });
    chart.setOption({ series: [{ data: chartNodes, edges: chartEdges }] });
  };
  chart.off("click");
  chart.on("click", (params) => {
    if (params.dataType === "edge") {
      // Every edge runs between the account and exactly one observed
      // correspondent or domain, so the edge's message set is that
      // endpoint's set: the edge drills into the same exact list as the
      // node it points at.
      const e = params.data && params.data._edge;
      const target = (e && e.target) || "";
      if (target.indexOf("__domain__") === 0) {
        const domain = target.replace("__domain__", "");
        analyticsDrill({ participant_domain: domain },
                       "drillDomain", domain);
      } else if (target) {
        analyticsDrill({ contact_email: target },
                       "drillCorrespondent", target);
      }
      return;
    }
    if (params.dataType !== "node") return;
    const n = params.data && params.data._node;
    if (!n) return;
    if (n.type === "account") return;
    highlight(n.id);
    renderNetworkTable({ view: view, selected: n.id });
  });
  renderNetworkTable({ view: view, selected: null });
}

// One middle-anchored truncation: keeps the local part of an address
// readable in the graph labels while the tooltip and the ranking table
// always carry the full name and address.
function truncMiddle(text, max) {
  const s = String(text || "");
  if (s.length <= max) return s;
  const keep = Math.max(4, Math.floor((max - 1) / 2));
  return s.slice(0, keep) + "…" + s.slice(s.length - keep);
}

// Ranking table beneath the network graph: exactly the drawn
// relationships (same order, same counts), click re-opens the drill-down.
function renderNetworkTable(st) {
  const box = $("anNetworkTable");
  if (!box) return;
  const an = anState();
  const payload = an.payload || {};
  const net = payload.network || {};
  const wantDomain = st && st.view === "domains";
  const rows = (net.nodes || []).filter((n) => wantDomain
    ? n.type === "domain" : n.type === "correspondent");
  const esc2 = (s) => esc(String(s == null ? "" : s));
  if (!rows.length) {
    box.innerHTML = '<div class="an-chart-empty">' +
      esc(anKey("noChartData", "No data in this scope")) + "</div>";
    return;
  }
  const head = ["networkRank", "networkColName", "networkColIncoming",
    "networkColOutgoing", "networkColMessages", "networkColFirst",
    "networkColLatest"];
  const html = ['<table class="co-table co-table-compact">',
    "<thead><tr>" + head.map((k) =>
      '<th class="' + (k === "networkColName" ? "" : "num") + '">' +
      esc(anKey(k, k)) + "</th>").join("") + "</tr></thead><tbody>"];
  rows.forEach((n, i) => {
    const name = n.type === "domain" ? (n.label || "")
      : (n.display_name || n.id || "");
    const sub = n.type === "domain"
      ? (n.is_public_provider
          ? anKey("typeProvider", "Public email provider")
          : n.contacts != null
            ? anNum(n.contacts) + " " + anKey("domainContacts", "unique contacts")
            : "")
      : n.id || "";
    const sel = st && st.selected === n.id ? ' class="an-net-row-sel"' : "";
    html.push('<tr data-net-id="' + esc2(n.id) + '" data-net-type="' +
      esc2(n.type) + '"' + sel + ">" +
      '<td class="an-network-rank num">' + toDigits(String(i + 1)) + "</td>" +
      '<td><div class="an-network-name">' + esc(name) + "</div>" +
      (sub ? '<div class="an-network-sub">' + esc(sub) + "</div>" : "") +
      "</td>" +
      '<td class="num">' + anNum(n.incoming || 0) + "</td>" +
      '<td class="num">' + anNum(n.outgoing || 0) + "</td>" +
      '<td class="num"><b>' + anNum(n.messages || 0) + "</b></td>" +
      '<td class="date">' + esc(n.first_date ? anDate(n.first_date) : "—") + "</td>" +
      '<td class="date">' + esc(n.last_date ? anDate(n.last_date) : "—") + "</td>" +
      "</tr>");
  });
  html.push("</tbody></table>");
  box.innerHTML = html.join("");
  box.querySelectorAll("tr[data-net-id]").forEach((tr) => {
    tr.addEventListener("click", () => {
      const id = tr.getAttribute("data-net-id");
      const type = tr.getAttribute("data-net-type");
      box.querySelectorAll("tr[data-net-id]").forEach((r) =>
        r.classList.remove("an-net-row-sel"));
      tr.classList.add("an-net-row-sel");
      if (type === "domain") {
        analyticsDrill({ participant_domain: id.replace("__domain__", "") },
          "drillDomain", id.replace("__domain__", ""));
      } else {
        analyticsDrill({ contact_email: id }, "drillCorrespondent", id);
      }
    });
  });
}

/* ------------------------------------------------------------ attachments */

function renderAttachmentsDetail(p) {
  const att = p.attachments_detail || {};
  renderAttachmentKpis(att);
  renderAttTypesChart(att);
  renderAttExtensionsChart(att);
  renderAttTrendChart(att);
  renderAttByCorrespondentChart(att);
  renderAttByDomainChart(att);
  renderAttLargestTable(att);
}

function clearAttachmentsDetail() {
  anEmptyChart("chartAttTypes");
  anEmptyChart("chartAttExtensions");
  anEmptyChart("chartAttTrend");
  anEmptyChart("chartAttByCorrespondent");
  anEmptyChart("chartAttByDomain");
  const box = $("anAttLargest");
  if (box) box.innerHTML = "";
  const kpis = $("anAttKpis");
  if (kpis) kpis.innerHTML = "";
}

function renderAttachmentKpis(att) {
  const an = anState();
  const ov = att.overview || {};
  const pv = att.physical_volume || null;
  const ak = anKey;
  const cards = [
    { label: ak("attRecords", "Attachment records"), value: ov.records,
      sub: ak("attRecordsSub", "One row per attachment of a scoped message"),
      drill: { has_attachment: true }, drillKey: "drillAttachments" },
    { label: ak("attMessages", "Messages with attachments"),
      value: ov.messages_with_attachments,
      drill: { has_attachment: true }, drillKey: "drillAttachments" },
    { label: ak("attUniqueFiles", "Unique physical files"),
      value: ov.unique_physical_files,
      sub: ak("attUniqueFilesSub", "Shared payload paths counted once"),
      drill: { has_attachment: true }, drillKey: "drillAttachments" },
    { label: ak("attKnownVolume", "Known metadata volume"),
      value: anBytes(ov.known_metadata_bytes || 0),
      sub: ak("attKnownVolumeSub", "Declared sizes; unknown sizes counted apart, never as zero") },
    { label: ak("attPayloadVolume", "Available payload volume"),
      value: pv ? anBytes(pv.available_bytes || 0) : "—",
      sub: pv ? ak("attPayloadSub", "{f} file(s) present · {m} recorded file(s) missing")
        .replace("{f}", anNum(pv.available_files || 0))
        .replace("{m}", anNum(pv.missing_files || 0))
        : ak("attPayloadUnknown", "Archive root not available"),
      hint: ak("attPayloadHint", "Metadata volume and downloaded payload volume are distinct figures; existence checks only, no content is read.") },
    { label: ak("attNotDownloaded", "Intentionally not downloaded"),
      value: ov.not_downloaded_records,
      sub: ak("attNotDownloadedSub", "Bodies first, attachments on demand") },
    { label: ak("attUnknownSize", "Unknown sizes"),
      value: ov.unknown_size_records,
      sub: ak("attUnknownSizeSub", "NULL or non-positive declared size") },
  ];
  an.attCardDrills = {};
  let html = "";
  cards.forEach((c, i) => {
    const clickable = c.drill && typeof c.value === "number" && c.value > 0;
    if (clickable) {
      const did = "anAttCard" + i;
      an.attCardDrills[did] = { extra: c.drill, labelKey: c.drillKey };
      html += '<div class="an-kpi clickable" data-did="' + did + '" title="' +
        esc(anKey("drillHint", "Open these messages in the archive")) + '">';
    } else {
      html += '<div class="an-kpi">';
    }
    html += '<div class="an-kpi-label">' + esc(c.label) + "</div>" +
      '<div class="an-kpi-value">' +
      (typeof c.value === "number" ? esc(anNum(c.value)) : esc(c.value)) +
      "</div>" +
      (c.sub ? '<div class="an-kpi-sub">' + esc(c.sub) + "</div>" : "") +
      (c.hint ? '<div class="an-kpi-hint">' + esc(c.hint) + "</div>" : "") +
      "</div>";
  });
  $("anAttKpis").innerHTML = html;
}

// Attachment types: horizontal bars of the logical records per MIME type.
function renderAttTypesChart(att) {
  const chart = anChart("chartAttTypes");
  if (!chart) return;
  const rows = (att.types || []).slice().reverse();
  if (!rows.length) { anEmptyChart("chartAttTypes"); return; }
  const pal = anPalette();
  const fa = state.lang === "fa";
  chart.setOption({
    color: [pal.primary],
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "item",
      formatter: (params) => {
        const d = params.data;
        return "<b>" + esc(d.mime_type) + "</b><br>" +
          esc(anKey("attRecords", "Attachment records")) + ": " + anNum(d.records) + "<br>" +
          esc(anKey("attUniqueFiles", "Unique physical files")) + ": " + anNum(d.unique_files || 0) + "<br>" +
          esc(anKey("attKnownVolume", "Known metadata volume")) + ": " + anBytes(d.known_bytes || 0);
      } }, anTooltip(pal)),
    grid: { left: 8, right: 24, top: 6, bottom: 6, containLabel: true },
    xAxis: { type: "value", inverse: fa, axisLabel: Object.assign({},
        anAxisLabel(pal), { formatter: anAxisNum }),
      splitLine: { lineStyle: { color: pal.border } } },
    yAxis: { type: "category", position: fa ? "right" : "left",
      data: rows.map((r) => r.mime_type),
      axisLabel: Object.assign({ width: 170, overflow: "truncate", ellipsis: "…",
        color: pal.text }, anAxisLabel(pal)),
      axisLine: { lineStyle: { color: pal.border } }, axisTick: { show: false } },
    series: [{
      type: "bar", barMaxWidth: 22, itemStyle: { color: pal.primary, borderRadius: 3 },
      data: rows.map((r) => Object.assign({}, r, { value: r.records })),
    }],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    const d = params.data;
    if (!d || !d.mime_type) return;
    analyticsDrill({ attachment_mime: d.mime_type }, "drillAttType", d.mime_type);
  });
}

// File extensions: a treemap of the logical records (area = records, tooltip
// carries the known metadata volume as well).
function renderAttExtensionsChart(att) {
  const chart = anChart("chartAttExtensions");
  if (!chart) return;
  const rows = att.extensions || [];
  if (!rows.length) { anEmptyChart("chartAttExtensions"); return; }
  const pal = anPalette();
  const total = Math.max(1, rows.reduce((s, r) => s + (r.records || 0), 0));
  const palette = [pal.primary, pal.success, pal.warning, pal.border];
  chart.setOption({
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "item",
      formatter: (params) => {
        const d = params.data;
        return "<b>." + esc(d.extension || "—") + "</b><br>" +
          esc(anKey("attRecords", "Attachment records")) + ": " + anNum(d.records) +
          " (" + anPercent(100 * (d.records || 0) / total) + ")<br>" +
          esc(anKey("attUniqueFiles", "Unique physical files")) + ": " + anNum(d.unique_files || 0) + "<br>" +
          esc(anKey("attKnownVolume", "Known metadata volume")) + ": " + anBytes(d.known_bytes || 0);
      } }, anTooltip(pal)),
    series: [{
      type: "treemap", roam: false, nodeClick: false,
      breadcrumb: { show: false },
      label: { show: true, color: pal.surface, fontFamily: AN_FONT, fontSize: 11.5,
        formatter: (p) => "." + (p.data.extension || "—") },
      upperLabel: { show: false },
      itemStyle: { borderColor: pal.surface, borderWidth: 2, gapWidth: 2 },
      data: rows.map((r, i) => ({
        extension: r.extension, records: r.records, unique_files: r.unique_files,
        known_bytes: r.known_bytes,
        value: r.records || 0,
        itemStyle: { color: palette[i % palette.length] },
      })),
    }],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    const d = params.data;
    if (!d || !d.extension) return;
    analyticsDrill({ attachment_ext: d.extension }, "drillAttExt", "." + d.extension);
  });
}

// Monthly attachment volume: records as bars, known metadata volume as a
// line over the same local-month buckets as the timeline.
function renderAttTrendChart(att) {
  const chart = anChart("chartAttTrend");
  if (!chart) return;
  const rows = att.trend || [];
  if (!rows.length) { anEmptyChart("chartAttTrend"); return; }
  const pal = anPalette();
  const fa = state.lang === "fa";
  chart.setOption({
    color: [pal.primary, pal.success],
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "axis",
      formatter: (params) => {
        const r = rows[params[0].dataIndex];
        if (!r) return "";
        return '<div style="font-weight:700">' + esc(bucketLabel(r.bucket, "month")) +
          "</div>" + esc(anKey("attRecords", "Attachment records")) + ": " +
          anNum(r.records) + "<br>" +
          esc(anKey("attKnownVolume", "Known metadata volume")) + ": " +
          anBytes(r.known_bytes || 0);
      } }, anTooltip(pal)),
    legend: { data: [anKey("attRecords", "Attachment records"),
        anKey("attKnownVolume", "Known metadata volume")],
      top: 0, right: 6, itemWidth: 11, itemHeight: 11,
      textStyle: { color: pal.muted, fontFamily: AN_FONT, fontSize: 11.5 } },
    grid: { left: 12, right: 16, top: 30, bottom: 14, containLabel: true },
    xAxis: { type: "category",
      data: rows.map((r) => bucketLabel(r.bucket, "month")),
      axisLabel: Object.assign({ hideOverlap: true }, anAxisLabel(pal)),
      axisLine: { lineStyle: { color: pal.border } }, axisTick: { show: false } },
    yAxis: [
      { type: "value", axisLabel: Object.assign({}, anAxisLabel(pal),
          { formatter: anAxisNum }),
        splitLine: { lineStyle: { color: pal.border } } },
      { type: "value", axisLabel: Object.assign({}, anAxisLabel(pal),
          { formatter: (v) => anBytes(v) }),
        splitLine: { show: false } },
    ],
    series: [
      { name: anKey("attRecords", "Attachment records"), type: "bar",
        barMaxWidth: 34, itemStyle: { color: pal.primary },
        data: rows.map((r) => r.records) },
      { name: anKey("attKnownVolume", "Known metadata volume"), type: "line",
        smooth: false, symbol: "circle", symbolSize: 5,
        lineStyle: { color: pal.success }, itemStyle: { color: pal.success },
        yAxisIndex: 1, data: rows.map((r) => r.known_bytes || 0) },
    ],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    const r = rows[params.dataIndex];
    if (!r) return;
    const fromTo = bucketRange(r.bucket, "month");
    analyticsDrill({ date_from: fromTo[0], date_to: fromTo[1] },
      "drillAttTrend", bucketLabel(r.bucket, "month"));
  });
}

function renderAttByCorrespondentChart(att) {
  const chart = anChart("chartAttByCorrespondent");
  if (!chart) return;
  const rows = (att.by_correspondent || []).slice().reverse();
  if (!rows.length) { anEmptyChart("chartAttByCorrespondent"); return; }
  const pal = anPalette();
  const fa = state.lang === "fa";
  chart.setOption({
    color: [pal.primary],
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "item",
      formatter: (params) => {
        const d = params.data;
        return "<b>" + esc(d.addr) + "</b><br>" +
          esc(anKey("attRecords", "Attachment records")) + ": " + anNum(d.records) + "<br>" +
          esc(anKey("attUniqueFiles", "Unique physical files")) + ": " + anNum(d.unique_files || 0) + "<br>" +
          esc(anKey("attKnownVolume", "Known metadata volume")) + ": " + anBytes(d.known_bytes || 0);
      } }, anTooltip(pal)),
    grid: { left: 8, right: 24, top: 6, bottom: 6, containLabel: true },
    xAxis: { type: "value", inverse: fa, axisLabel: Object.assign({},
        anAxisLabel(pal), { formatter: anAxisNum }),
      splitLine: { lineStyle: { color: pal.border } } },
    yAxis: { type: "category", position: fa ? "right" : "left",
      data: rows.map((r) => r.addr),
      axisLabel: Object.assign({ width: 170, overflow: "truncate", ellipsis: "…",
        color: pal.text }, anAxisLabel(pal)),
      axisLine: { lineStyle: { color: pal.border } }, axisTick: { show: false } },
    series: [{
      type: "bar", barMaxWidth: 22, itemStyle: { color: pal.primary, borderRadius: 3 },
      data: rows.map((r) => Object.assign({}, r, { value: r.records })),
    }],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    const d = params.data;
    if (!d || !d.addr) return;
    analyticsDrill({ contact_email: d.addr }, "drillCorrespondent", d.addr);
  });
}

function renderAttByDomainChart(att) {
  const chart = anChart("chartAttByDomain");
  if (!chart) return;
  const rows = (att.by_domain || []).slice().reverse();
  if (!rows.length) { anEmptyChart("chartAttByDomain"); return; }
  const pal = anPalette();
  const fa = state.lang === "fa";
  chart.setOption({
    color: [pal.success],
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "item",
      formatter: (params) => {
        const d = params.data;
        return "<b>" + esc(d.domain) + "</b><br>" +
          esc(anKey("attRecords", "Attachment records")) + ": " + anNum(d.records) + "<br>" +
          esc(anKey("attUniqueFiles", "Unique physical files")) + ": " + anNum(d.unique_files || 0) + "<br>" +
          esc(anKey("attKnownVolume", "Known metadata volume")) + ": " + anBytes(d.known_bytes || 0);
      } }, anTooltip(pal)),
    grid: { left: 8, right: 24, top: 6, bottom: 6, containLabel: true },
    xAxis: { type: "value", inverse: fa, axisLabel: Object.assign({},
        anAxisLabel(pal), { formatter: anAxisNum }),
      splitLine: { lineStyle: { color: pal.border } } },
    yAxis: { type: "category", position: fa ? "right" : "left",
      data: rows.map((r) => r.domain),
      axisLabel: Object.assign({ width: 170, overflow: "truncate", ellipsis: "…",
        color: pal.text }, anAxisLabel(pal)),
      axisLine: { lineStyle: { color: pal.border } }, axisTick: { show: false } },
    series: [{
      type: "bar", barMaxWidth: 22, itemStyle: { color: pal.success, borderRadius: 3 },
      data: rows.map((r) => Object.assign({}, r, { value: r.records })),
    }],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    const d = params.data;
    if (!d || !d.domain) return;
    analyticsDrill({ participant_domain: d.domain }, "drillDomain", d.domain);
  });
}

// Largest attachments table: one row per distinct physical file (or per
// undownloaded record); a row opens the message carrying it.
function renderAttLargestTable(att) {
  const box = $("anAttLargest");
  if (!box) return;
  const rows = att.largest || [];
  if (!rows.length) {
    box.innerHTML = '<div class="an-chart-empty">' +
      esc(anKey("attNoLargest", "No attachment records in this scope")) + "</div>";
    return;
  }
  const an = anState();
  an.attRowDrills = {};
  const head = ["attColFile", "attColSize", "attColType", "attColDate", "attColSubject"];
  let html = '<table class="an-table"><thead><tr>' +
    head.map((k) => "<th>" + esc(anKey(k, k)) + "</th>").join("") + "</tr></thead><tbody>";
  rows.forEach((r, i) => {
    const did = "anAttRow" + i;
    an.attRowDrills[did] = r.message_id;
    html += '<tr data-did="' + did + '">' +
      "<td>" + esc(r.filename || anKey("attNoFilename", "(no filename)")) + "</td>" +
      '<td class="num">' + esc(r.size == null ? "—" : anBytes(r.size)) + "</td>" +
      "<td>" + esc(r.mime_type || "—") + "</td>" +
      "<td>" + esc(anDate(r.local_date)) + "</td>" +
      "<td>" + esc(truncateSubject(r.subject)) + "</td></tr>";
  });
  box.innerHTML = html + "</tbody></table>";
}

/* ---------------------------------------------------------------- drill-down */

// Navigate the archive to the exact message set behind one analytics figure.
// The shared scope (folders, parties, keyword, drafts handling, date window)
// travels along, so the archive needs no second exploration and the chip bar
// can state the context in one line.
function analyticsDrill(extra, labelKey, labelParam) {
  const an = anState();
  const payload = an.payload || {};
  const cfg = payload.scope || an.cfg || {};
  const scopeWindow = payload.scope_window || {};
  const filters = {};
  if (cfg.folder_ids && cfg.folder_ids.length)
    filters.folder_ids = cfg.folder_ids.slice();
  if (cfg.keyword) filters.search = cfg.keyword;
  if (cfg.party) filters.party = cfg.party;
  if (cfg.direction && cfg.direction !== "both") filters.direction = cfg.direction;
  if (!cfg.include_drafts) filters.exclude_drafts = true;
  if (scopeWindow.date_from) filters.date_from = scopeWindow.date_from;
  if (scopeWindow.date_to) filters.date_to = scopeWindow.date_to;
  Object.keys(extra || {}).forEach((k) => { filters[k] = extra[k]; });
  an.drill = { filters, labelKey, labelParam: labelParam || "" };
  resetArchiveControls();
  show("archive");
  loadFolders();
  loadMessages();
  renderDetailEmpty();
  renderDrillBar();
}

function clearDrill(silent) {
  if (state.analytics) state.analytics.drill = null;
  renderDrillBar();
  if (!silent && state.view === "archive") loadMessages();
}

function renderDrillBar() {
  const bar = $("drillBar");
  const drill = state.analytics && state.analytics.drill;
  if (!bar) return;
  if (!drill) { bar.classList.add("hidden"); bar.innerHTML = ""; return; }
  bar.classList.remove("hidden");
  const label = anKey(drill.labelKey, drill.labelKey)
    .replace("{label}", drill.labelParam || "")
    .replace("{name}", drill.labelParam || "")
    .replace("{domain}", drill.labelParam || "");
  // A drill opened from the Contacts & Organizations or the Topic & Market
  // Insights workspace returns there instead of to the analytics view; the
  // same shared bar states it.
  const fromContacts = drill.back === "contacts";
  const fromTopics = drill.back === "topics";
  const backLabel = fromContacts
    ? coKey("backToContacts", "Back to contacts")
    : fromTopics
      ? tpKey("backToTopics", "Back to topics")
      : anKey("backToAnalytics", "Back to analytics");
  const backIcon = fromContacts ? "user" : fromTopics ? "chart" : "chart";
  // The profile entry point of the drilled entity (a correspondent or a
  // domain ranking of the analytics workspace, or a profile figure): the
  // filters of the drill itself identify the entity, so one click opens it.
  const f = drill.filters || {};
  const profile = f.contact_email
    ? { kind: "contact", key: f.contact_email }
    : f.entity_domains && f.entity_domains.length === 1
      ? { kind: "domain", key: f.entity_domains[0] }
      : f.participant_domain ? { kind: "domain", key: f.participant_domain } : null;
  bar.innerHTML =
    '<span class="drill-label">' + icon(fromContacts ? "user" : "chart") +
      esc(fromContacts ? coKey("drillFromContacts", "Contacts & Organizations")
                       : fromTopics ? tpKey("drillFromTopics", "Topic & Market Insights")
                                    : anKey("drillFrom", "Analytics scope")) + "</span>" +
    '<span class="drill-scope">' + esc(label) + "</span>" +
    (profile ? '<button class="btn drill-profile" id="drillProfile">' +
      icon("user") + esc(coKey("openProfile", "Open profile")) + "</button>" : "") +
    '<button class="btn" id="drillBack">' + icon(backIcon) +
      esc(backLabel) + "</button>" +
    '<button class="btn drill-clear" id="drillClear" title="' +
      esc(t("common.close", "Close")) + '">' + icon("x") + "</button>";
  $("drillBack").addEventListener("click", () =>
    fromContacts ? goContacts() : fromTopics ? goTopics() : goAnalytics());
  const prof = $("drillProfile");
  if (prof) prof.addEventListener("click", () => {
    clearDrill(true);
    goContacts();
    openContactProfile(profile.kind, profile.key);
  });
  $("drillClear").addEventListener("click", () => clearDrill(false));
}

/* --------------------------------------------------------------- export */

async function onAnalyticsExport() {
  if (state.busy) return;
  const account = activeAccount();
  if (!account) { errorModal({ error_key: "accounts.none" }); return; }
  state.busy = true;
  try {
    const res = await api().analyticsExport(JSON.stringify(analyticsOptions()));
    if (!res) return;                     // the save dialog was cancelled
    if (res.error_key || res.error) { reportError(res); return; }
    toast(esc(t("export.created", "Report created.")) + "<br>" + esc(res.path), "success");
  } finally { state.busy = false; }
}

async function saveAnalyticsImage(key) {
  const entry = AN_CHARTS[key];
  const chart = entry && anState().charts[entry.id];
  if (!chart || chart.isDisposed()) {
    toast("<div>" + esc(anKey("noChart", "Nothing to save yet.")) + "</div>", "error");
    return;
  }
  try {
    const dataUrl = chart.getDataURL({ type: "png", pixelRatio: 2,
      backgroundColor: anPalette().surface });
    const res = await api().saveChartDataUrl(dataUrl, entry.name);
    if (!res) return;
    if (res.error_key || res.error) { reportError(res); return; }
    toast(esc(t("common.savedToFile", "Saved to:")) + "<br>" + esc(res.path), "success");
  } catch (e) {
    toast("<div>" + esc(anKey("invalidImage", "The chart image could not be saved.")) + "</div>", "error");
  }
}

/* ------------------------------------------------- contacts & organizations
 *
 * One directory of contacts, email domains and explicitly stored
 * organizations, plus one profile per entity. Every figure is computed
 * backend-side over the analytics infrastructure (shared scope, shared
 * participant definition, verified response pairing, attachment
 * analytics): this layer presents those results and adds the local
 * organization directory edits — the only writable part, which never
 * touches a message, a contact or an attachment record.
 *
 * Presentation mirrors the analytics workspace on purpose: the same KPI
 * cards, the same drill-down channel (the archive drill bar is shared —
 * a drill opened here returns here), the same on-demand section tabs and
 * the same chart tooling, so a figure means the same thing in both.
 */

const CO_PANE_IDS = {
  overview: "coPaneOverview", timeline: "coPaneTimeline",
  subjects: "coPaneSubjects", conversations: "coPaneConversations",
  responses: "coPaneResponses", attachments: "coPaneAttachments",
};

function coState() {
  if (!state.contacts) {
    state.contacts = {
      entity: "contact", query: "", sort: "recent", orgId: "any",
      page: 1, pageSize: 25, total: 0,
      dirSeq: 0, proSeq: 0, loading: false, stale: false,
      dirPayload: null,       // last directory page
      organizations: [],      // org list of the association filter
      profile: null,          // {kind, key} of the open entity
      payload: null,          // profile payload (overview + cached sections)
      section: "overview",
      charts: {},             // echarts instances by container id
      threads: null, threadsPoll: null,
    };
  }
  return state.contacts;
}
function coKey(key, fallback) { return t("contacts." + key, fallback); }

// Org-action errors come back as snake_case keys; every presentation site
// maps them to the same camelCase locale key with the key itself as the
// last-resort text.
function coErrorText(res) {
  const key = String((res && res.error) || "");
  if (!key) return t("common.error", "Error");
  const camel = key.replace(/_([a-z])/g, (m, c) => c.toUpperCase());
  return t("contacts.err" + camel.charAt(0).toUpperCase() + camel.slice(1), key);
}

// Relationship-status badge. Inactivity is a statement about locally
// recorded correspondence only: neutral colors, never a warning hue, so
// 'inactive' can never be read as a verdict about a person or a customer.
function coStatusBadge(status) {
  const map = {
    active: ["co-active", "statusActive", "Active"],
    inactive: ["co-inactive", "statusInactive", "Inactive"],
    unknown: ["co-unknown", "statusUnknown", "Unknown"],
  };
  const m = map[status] || map.unknown;
  return '<span class="co-badge ' + m[0] + '">' + coKey(m[1], m[2]) + "</span>";
}

function goContacts() {
  const co = coState();
  // The analytics thread poller would keep polling with no analytics view
  // to refresh: it is stopped here and resumed by goAnalytics().
  const an = state.analytics;
  if (an && an.threadsPoll) { clearTimeout(an.threadsPoll); an.threadsPoll = null; }
  show("contacts");
  if (co.profile) {                 // returning mid-profile honors the open entity
    syncContactsToolbar();
    if (co.stale) loadContactsProfile(co.payload ? co.payload.sections : ["overview"]);
    else if (co.payload) renderContactsProfile(co.payload);
    else loadContactsProfile(["overview"]);
    return;
  }
  syncContactsToolbar();
  if (co.stale || !co.dirPayload) loadContactsDirectory();
  else renderContactsDirectory(co.dirPayload);
}

function markContactsStale() {
  const co = state.contacts;
  if (!co) return;                  // workspace never opened: nothing cached
  co.stale = true;
  if (state.view !== "contacts") return;
  if (co.profile) loadContactsProfile(co.payload ? co.payload.sections : ["overview"]);
  else loadContactsDirectory();
}

// The export button and the directory/profile views share one toolbar; it
// is re-synced after every directory response and after profile loads.
function syncContactsToolbar() {
  const co = coState();
  document.querySelectorAll("[data-co-entity]").forEach((btn) => {
    const on = btn.getAttribute("data-co-entity") === co.entity;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  });
  const orgSel = $("coOrg");
  if (orgSel) {
    const keep = String(co.orgId);
    orgSel.innerHTML = '<option value="any">' + esc(coKey("orgAny", "Any")) + "</option>" +
      (co.organizations || []).map((o) =>
        '<option value="' + o.id + '">' + esc(o.name) + "</option>").join("") +
      '<option value="none">' + esc(coKey("orgUnassociated", "Not associated")) + "</option>";
    const known = keep === "any" || keep === "none" ||
      (co.organizations || []).some((o) => String(o.id) === keep);
    orgSel.value = known ? keep : "any";
  }
  const q = $("coSearch");
  if (q && q.value !== co.query) q.value = co.query;
  const sortSel = $("coSort");
  if (sortSel) sortSel.value = co.sort;
  const pageSel = $("coPage");
  if (pageSel) pageSel.value = String(co.pageSize);
  const inact = $("coInactive");
  if (inact) {
    const days = co.inactive || state.contactInactiveDays || 90;
    const opt = Array.from(inact.options).find((o) => Number(o.value) === days);
    inact.value = opt ? opt.value : "90";
  }
  const exp = $("coExport");
  if (exp) exp.disabled = !co.profile;
}

/* -------------------------------------------------------------- directory */

function contactsOptions() {
  const co = coState();
  return {
    entity: co.entity, query: co.query, sort: co.sort,
    org_id: co.orgId, page: co.page, page_size: co.pageSize,
  };
}

async function loadContactsDirectory() {
  const co = coState();
  if (!activeAccount()) {
    $("coTable").innerHTML = emptyStateHtml("noAccount");
    bindEmptyActions();
    $("coPagination").innerHTML = "";
    renderContactsStatus(null);
    return;
  }
  const seq = ++co.dirSeq;
  co.loading = true;
  renderContactsStatus(null);
  $("coTable").innerHTML = '<div class="an-loading"><span class="upd-spinner"></span>' +
    esc(coKey("loading", "Loading…")) + "</div>";
  $("coPagination").innerHTML = "";
  let res = null;
  try {
    res = await api().contactsDirectory(JSON.stringify(contactsOptions()));
  } catch (e) { res = { error_key: "contacts.failed" }; }
  if (seq !== co.dirSeq) return;    // a newer directory request supersedes this one
  co.loading = false;
  if (!res || res.error_key) {
    if (res) reportError(res);
    $("coTable").innerHTML = '<div class="an-error">' + icon("spam") +
      '<div class="an-error-text">' +
      (errorResultHtml(res) || esc(t("common.error", "Error"))) + "</div>" +
      '<button class="btn" id="coRetry">' + esc(t("common.retry", "Retry")) + "</button></div>";
    const btn = $("coRetry");
    if (btn) btn.addEventListener("click", () => loadContactsDirectory());
    return;
  }
  co.stale = false;
  co.dirPayload = res;
  renderContactsDirectory(res);
}

function renderContactsStatus(res) {
  const box = $("coStatus");
  if (!box) return;
  if (!res) { box.innerHTML = ""; return; }
  const word = res.entity === "contact" ? coKey("entitiesContacts", "contacts")
    : res.entity === "domain" ? coKey("entitiesDomains", "email domains")
    : coKey("entitiesOrgs", "organizations");
  // The directory reports the shared participant definition and the
  // all-time basis of the status column, so the basis is never a guess.
  box.innerHTML = icon("info") + "<span>" +
    anNum(res.total || 0) + " " + esc(word) + " • " +
    esc(coKey("dirBasis", "All folders, all time; drafts excluded. Status, first and last message cover the entire local archive.")) +
    "</span>" +
    (res.elapsed_ms ? '<span class="co-ms">' +
      esc(coKey("computedIn", "computed in") + " " + anNum(res.elapsed_ms) + " ms") +
      "</span>" : "");
}

function renderContactsDirectory(res) {
  const co = coState();
  co.total = res.total || 0;
  co.organizations = res.organizations || [];
  co.entity = res.entity;
  co.page = res.page || 1;
  syncContactsToolbar();
  renderContactsStatus(res);
  // A directory response that lands while a profile is open only refreshes
  // the cached page behind it: it may never close the open profile. The
  // organization editor refreshes the directory right before opening the
  // new organization's profile, so the two responses can arrive in either
  // order — the profile must survive both.
  if (!co.profile) {
    $("coDirectoryPane").classList.remove("hidden");
    $("coProfilePane").classList.add("hidden");
  }
  const box = $("coTable");
  const rows = res.rows || [];
  if (!rows.length) {
    box.innerHTML = '<div class="state-box">' + icon("user") +
      '<p class="state-title">' + esc(coKey("dirEmptyTitle", "Nothing recorded")) + "</p>" +
      '<p class="state-text">' + esc(coKey("dirEmptyBody",
        "No entity of this kind matches the current search and filters.")) + "</p></div>";
    renderContactsPagination(res);
    return;
  }
  const num = (v) => '<td class="num">' + anNum(v || 0) + "</td>";
  const date = (v) => '<td class="date">' + anDate(v) + "</td>";
  // One status cell; the title attribute states the basis, so hover also
  // explains where the classification comes from.
  const status = (r) => '<td>' + coStatusBadge(r.status) + "</td>";
  const orgChips = (r) => {
    const names = String(r.org_names || "").split(",").map((x) => x.trim()).filter(Boolean);
    const ids = String(r.org_ids || "").split(",").map((x) => x.trim()).filter(Boolean);
    if (!names.length) return '<td class="muted">' + esc(coKey("noOrg", "—")) + "</td>";
    return '<td>' + names.map((n, i) =>
      '<button class="co-chip" data-co-org="' + esc(ids[i] || "") + '" title="' +
      esc(coKey("openOrg", "Open organization profile")) + '">' + esc(n) + "</button>")
      .join(" ") + "</td>";
  };
  let html = '<div class="co-table"><table dir="auto"><thead><tr>';
  const kind = res.entity;
  if (kind === "contact") {
    html += "<th>" + esc(coKey("colContact", "Contact")) + "</th>" +
      "<th>" + esc(anKey("messagesCol", "Messages")) + "</th>" +
      "<th>" + esc(anKey("incoming", "Incoming")) + "</th>" +
      "<th>" + esc(anKey("outgoing", "Outgoing")) + "</th>" +
      "<th>" + esc(anKey("attachments", "Attachments")) + "</th>" +
      "<th>" + esc(coKey("colFirst", "First recorded")) + "</th>" +
      "<th>" + esc(coKey("colLast", "Last recorded")) + "</th>" +
      "<th>" + esc(coKey("colStatus", "Status")) + "</th>" +
      "<th>" + esc(coKey("colOrgs", "Organizations")) + "</th></tr></thead><tbody>";
    for (const r of rows) {
      const name = (r.display_name && r.display_name !== r.email) ? r.display_name : "";
      html += '<tr data-co-row="contact" data-key="' + esc(r.email) + '" tabindex="0">' +
        '<td class="co-main"><div class="co-name">' + esc(name || r.email) + "</div>" +
        (name ? '<div class="co-sub" dir="ltr">' + esc(r.email) + "</div>" : "") +
        (name ? "" : '<div class="co-sub co-sub-note">' +
          esc(coKey("unnamedContact", "no display name recorded")) + "</div>") + "</td>" +
        num(r.messages) + num(r.incoming) + num(r.outgoing) + num(r.attachments) +
        date(r.first_seen) + date(r.last_seen) + status(r) + orgChips(r) + "</tr>";
    }
  } else if (kind === "domain") {
    html += "<th>" + esc(coKey("colDomain", "Email domain")) + "</th>" +
      "<th>" + esc(coKey("colContacts", "Contacts")) + "</th>" +
      "<th>" + esc(anKey("messagesCol", "Messages")) + "</th>" +
      "<th>" + esc(anKey("incoming", "Incoming")) + "</th>" +
      "<th>" + esc(anKey("outgoing", "Outgoing")) + "</th>" +
      "<th>" + esc(anKey("attachments", "Attachments")) + "</th>" +
      "<th>" + esc(coKey("colFirst", "First recorded")) + "</th>" +
      "<th>" + esc(coKey("colLast", "Last recorded")) + "</th>" +
      "<th>" + esc(coKey("colStatus", "Status")) + "</th>" +
      "<th>" + esc(coKey("colType", "Type")) + "</th></tr></thead><tbody>";
    for (const r of rows) {
      const type = r.is_public_provider
        ? '<span class="co-tag co-provider">' + esc(coKey("tagProvider", "Public provider")) + "</span>"
        : r.is_organization
          ? '<span class="co-tag co-org">' + esc(coKey("tagOrgDomain", "Organization domain")) + "</span>"
          : '<span class="co-tag co-custom">' + esc(coKey("tagCustom", "Custom domain")) + "</span>";
      html += '<tr data-co-row="domain" data-key="' + esc(r.domain) + '" tabindex="0">' +
        '<td class="co-main"><div class="co-name" dir="ltr">' + esc(r.domain) + "</div>" +
        '<div class="co-sub co-sub-note">' + type + "</div></td>" +
        num(r.contacts) + num(r.messages) + num(r.incoming) + num(r.outgoing) +
        num(r.attachments) + date(r.first_seen) + date(r.last_seen) + status(r) +
        orgChips(r) + "</tr>";
    }
  } else {
    html += "<th>" + esc(coKey("colOrg", "Organization")) + "</th>" +
      "<th>" + esc(coKey("colMembers", "Members")) + "</th>" +
      "<th>" + esc(anKey("messagesCol", "Messages")) + "</th>" +
      "<th>" + esc(anKey("incoming", "Incoming")) + "</th>" +
      "<th>" + esc(anKey("outgoing", "Outgoing")) + "</th>" +
      "<th>" + esc(anKey("attachments", "Attachments")) + "</th>" +
      "<th>" + esc(coKey("colFirst", "First recorded")) + "</th>" +
      "<th>" + esc(coKey("colLast", "Last recorded")) + "</th>" +
      "<th>" + esc(coKey("colStatus", "Status")) + "</th>" +
      "<th>" + esc(coKey("colActions", "Actions")) + "</th></tr></thead><tbody>";
    for (const r of rows) {
      const members = anNum(r.contact_count || 0) + " " + coKey("members", "addresses") +
        " • " + anNum(r.domain_count || 0) + " " + coKey("domains", "domains");
      html += '<tr data-co-row="org" data-key="' + r.id + '" tabindex="0">' +
        '<td class="co-main"><div class="co-name">' + esc(r.name) + "</div>" +
        '<div class="co-sub co-sub-note">' + esc(members) + "</div>" +
        (r.note ? '<div class="co-sub co-sub-note">' + esc(r.note) + "</div>" : "") +
        "</td>" +
        '<td class="num">' + anNum((r.contact_count || 0) + (r.domain_count || 0)) + "</td>" +
        num(r.messages) + num(r.incoming) + num(r.outgoing) + num(r.attachments) +
        date(r.first_seen) + date(r.last_seen) + status(r) +
        '<td class="co-actions"><button class="btn small" data-co-edit="' + r.id + '">' +
        esc(t("common.edit", "Edit")) + "</button> " +
        '<button class="btn small btn-danger" data-co-delete="' + r.id + '">' +
        esc(t("common.delete", "Delete")) + "</button></td></tr>";
    }
  }
  html += "</tbody></table></div>";
  box.innerHTML = html;
  renderContactsPagination(res);
}

function renderContactsPagination(res) {
  const box = $("coPagination");
  if (!box) return;
  const size = res.page_size || 25;
  const pages = Math.max(1, Math.ceil((res.total || 0) / size));
  const cur = Math.min(res.page || 1, pages);
  const prevArrow = state.lang === "fa" ? "arrow-right" : "arrow-left";
  const nextArrow = state.lang === "fa" ? "arrow-left" : "arrow-right";
  box.innerHTML =
    '<button class="btn small" data-co-page="prev"' + (cur <= 1 ? " disabled" : "") + '>' +
      icon(prevArrow) + '<span>' + esc(t("list.prev", "Previous")) + "</span></button>" +
    '<span class="co-page-label">' +
      esc(coKey("pageOf", "Page {n} of {m}")
        .replace("{n}", anNum(cur)).replace("{m}", anNum(pages))) +
      " • " + esc(coKey("entitiesTotal", "{n} entries").replace("{n}", anNum(res.total || 0))) +
    "</span>" +
    '<button class="btn small" data-co-page="next"' + (cur >= pages ? " disabled" : "") + '>' +
      '<span>' + esc(t("list.next", "Next")) + "</span>" + icon(nextArrow) + "</button>";
}

/* ---------------------------------------------------------------- profile */

// Opens one entity profile. Called from a directory row, the message
// viewer, an organization chip or the drill bar of the archive view.
function openContactProfile(kind, key) {
  const co = coState();
  co.profile = { kind: String(kind), key: String(key) };
  co.payload = null;
  co.section = "overview";
  disposeContactsCharts();
  // syncContactsToolbar also enables the toolbar's export button, which is
  // bound to the open profile — without it the button would stay disabled
  // when the profile is reached from a directory row.
  syncContactsToolbar();
  $("coDirectoryPane").classList.add("hidden");
  $("coProfilePane").classList.remove("hidden");
  $("coProfileEmpty").classList.add("hidden");
  $("coProfileContent").classList.add("hidden");
  loadContactsProfile(["overview"]);
}

function coProfileBody(sections) {
  const co = coState();
  const body = {
    kind: co.profile.kind, key: co.profile.key,
    limit: 10,
    // The calendar of the activity timeline follows the interface language
    // (Jalali buckets in Persian), exactly like the analytics workspace.
    lang: state.lang,
    // The workspace reports the all-time scope: the toolbar offers no
    // period/folder/direction choices, so the request stays untainted.
  };
  if (Array.isArray(sections) && sections.length) body.sections = sections.join(",");
  return body;
}

function coHasSection(p, section) {
  if (!p) return false;
  if (section === "overview") return true;
  if (section === "conversations") return !!(p.threads && p.threads.conversations);
  if (section === "responses") return !!(p.threads && p.threads.replies);
  return !!p[{ timeline: "activity", subjects: "subjects",
               attachments: "attachments_detail" }[section]];
}

async function loadContactsProfile(sections) {
  const co = coState();
  if (!co.profile) return;
  if (!activeAccount()) {
    renderContactsProfileEmpty("noAccount");
    return;
  }
  const seq = ++co.proSeq;
  $("coProfileEmpty").classList.add("hidden");
  $("coProfileContent").classList.add("hidden");
  $("coKpis").innerHTML = '<div class="an-loading"><span class="upd-spinner"></span>' +
    esc(coKey("loading", "Loading…")) + "</div>";
  let res = null;
  try {
    res = await api().contactsProfile(JSON.stringify(coProfileBody(sections)));
  } catch (e) { res = { error_key: "contacts.failed" }; }
  if (seq !== co.proSeq) return;    // superseded (another entity or section)
  if (!res || res.error_key) {
    if (res && res.error_key === "contacts.notFound") {
      co.payload = null;
      renderContactsProfileEmpty("notFound");
      return;
    }
    if (res) reportError(res);
    renderContactsProfileEmpty("error");
    return;
  }
  co.stale = false;
  // A same-entity response merges (sections are additive, the overview is
  // always present); a different entity replaces the payload wholesale.
  if (co.payload && co.payload.identity && res.identity &&
      co.payload.identity.kind === res.identity.kind &&
      String(co.payload.identity.key) === String(res.identity.key)) {
    Object.keys(res).forEach((k) => {
      if (k === "threads" && co.payload.threads && res.threads) {
        Object.keys(res.threads).forEach((sk) => {
          co.payload.threads[sk] = res.threads[sk];
        });
        return;
      }
      co.payload[k] = res[k];
    });
  } else {
    co.payload = res;
  }
  renderContactsProfile(co.payload);
}

function renderContactsProfileEmpty(kind) {
  $("coProfileContent").classList.add("hidden");
  $("coKpis").innerHTML = "";
  const box = $("coProfileEmpty");
  box.classList.remove("hidden");
  if (kind === "noAccount") { box.innerHTML = emptyStateHtml("noAccount"); bindEmptyActions(); return; }
  if (kind === "notFound") {
    box.innerHTML = '<div class="state-box">' + icon("user") +
      '<p class="state-title">' + esc(coKey("notFoundTitle", "Entity not found")) + "</p>" +
      '<p class="state-text">' + esc(coKey("notFoundBody",
        "This entity is not recorded in this account's archive (anymore).")) + "</p>" +
      '<button class="btn" id="coNotFoundBack">' +
      esc(coKey("back", "Directory")) + "</button></div>";
    const btn = $("coNotFoundBack");
    if (btn) btn.addEventListener("click", closeContactProfile);
    return;
  }
  box.innerHTML = '<div class="an-error">' + icon("spam") +
    '<div class="an-error-text">' + esc(t("common.error", "Error")) + "</div>" +
    '<button class="btn" id="coRetry">' + esc(t("common.retry", "Retry")) + "</button></div>";
  const btn = $("coRetry");
  if (btn) btn.addEventListener("click",
    () => loadContactsProfile(co.payload ? co.payload.sections : ["overview"]));
}

function closeContactProfile() {
  const co = coState();
  co.profile = null;
  co.payload = null;
  disposeContactsCharts();
  if (co.threadsPoll) { clearTimeout(co.threadsPoll); co.threadsPoll = null; }
  syncContactsToolbar();
  $("coProfilePane").classList.add("hidden");
  $("coDirectoryPane").classList.remove("hidden");
  loadContactsDirectory();
}

function syncContactsPanes() {
  const co = coState();
  const key = co.section || "overview";
  document.querySelectorAll("[data-co-tab]").forEach((btn) => {
    const on = btn.getAttribute("data-co-tab") === key;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  });
  for (const pane of Object.keys(CO_PANE_IDS))
    $(CO_PANE_IDS[pane]).classList.toggle("hidden", pane !== key);
}

function setContactsSection(key) {
  const co = coState();
  // Clicking the active tab is a no-op only while its block is present: a
  // section whose block is missing must reload, or the workspace sticks.
  if (!CO_PANE_IDS[key] ||
      (co.section === key && coHasSection(co.payload || {}, key))) return;
  co.section = key;
  syncContactsPanes();
  // Release the hidden panes' canvases: returning rebuilds them.
  if (key !== "timeline") disposeContactsCharts();
  if (!co.payload || co.stale || !coHasSection(co.payload, key))
    loadContactsProfile([key]);
  else renderContactsProfile(co.payload);
}

function coIdentityTitle(p) {
  const id = p.identity || {};
  if (id.kind === "contact") return id.display_name || id.email || id.key;
  if (id.kind === "domain") return id.domain || id.key;
  return id.name || coKey("untitledOrg", "(untitled organization)");
}

function renderContactsProfile(p) {
  const co = coState();
  $("coProfileEmpty").classList.add("hidden");
  $("coProfileContent").classList.remove("hidden");
  renderCoIdentity(p);
  renderCoKpis(p);
  renderCoOverview(p);
  renderCoThreadsPanel(p);
  syncContactsPanes();
  // The on-demand sections render only when their block is present AND
  // their pane is the active one — the same rule as the analytics
  // workspace: a chart built into a hidden pane is created at zero size,
  // and switching back re-renders from the cached block anyway. An absent
  // block on the active tab is the section's 'not loaded yet' state,
  // shown as an empty placeholder while its load is in flight.
  const active = co.section || "overview";
  const empty = (box) => {
    if (box) box.innerHTML = '<div class="an-chart-empty">' +
      esc(coKey("sectionLoading", "Loading this section…")) + "</div>";
  };
  if (active === "timeline") {
    if (coHasSection(p, "timeline")) renderCoTimeline(p);
    else empty($("coChartTimeline"));
  }
  if (active === "subjects") {
    if (coHasSection(p, "subjects")) renderCoSubjects(p);
    else empty($("coSubjects"));
  }
  if (active === "conversations") {
    if (coHasSection(p, "conversations")) renderCoConversations(p);
    else empty($("coConversations"));
  }
  if (active === "responses") {
    if (coHasSection(p, "responses")) renderCoResponses(p);
    else empty($("coResponses"));
  }
  if (active === "attachments") {
    if (coHasSection(p, "attachments")) renderCoAttachments(p);
    else empty($("coAttachments"));
  }
}

function renderCoIdentity(p) {
  const id = p.identity || {};
  const box = $("coIdentity");
  const kindLabel = id.kind === "contact" ? coKey("kindContact", "Contact")
    : id.kind === "domain" ? coKey("kindDomain", "Email domain")
    : coKey("kindOrg", "Organization");
  const main = coIdentityTitle(p);
  let sub = "";
  if (id.kind === "contact") {
    sub = '<div class="co-id-sub" dir="ltr">' + esc(id.email || "") + "</div>";
  } else if (id.kind === "domain") {
    sub = '<div class="co-id-sub" dir="ltr">' + esc(id.domain || "") + "</div>";
  } else {
    const counts = anNum(id.member_count || 0) + " " + coKey("memberAddresses", "member addresses") +
      " • " + anNum(id.member_domain_count || 0) + " " + coKey("memberDomains", "member domains");
    sub = '<div class="co-id-sub">' + esc(counts) + "</div>";
    if (id.note) sub += '<div class="co-id-sub co-sub-note">' + esc(id.note) + "</div>";
  }
  const rec = p.recorded || {};
  box.innerHTML =
    '<div class="co-id-kind">' + esc(kindLabel) + "</div>" +
    '<div class="co-id-name" dir="auto">' + esc(main) + "</div>" + sub +
    '<div class="co-id-meta">' +
      coStatusBadge(p.status) +
      '<span class="co-id-dates">' +
        esc(coKey("recordedAll", "Recorded: {first} – {last} • {n} messages (entire local archive)")
          .replace("{first}", anDate(rec.first_seen))
          .replace("{last}", anDate(rec.last_seen))
          .replace("{n}", anNum(rec.messages || 0))) +
      "</span>" +
      '<span class="co-id-threshold">' +
        esc(coKey("thresholdLabel", "inactive after {n} days")
          .replace("{n}", anNum(p.inactive_days || 90))) + "</span>" +
    "</div>";
  // Head actions: the drill-down into the archive, the workbook export and
  // (for an organization) the directory editor.
  const act = $("coHeadActions");
  const exportBtn = '<button class="btn small" id="coHeadExport">' + icon("sheet") +
    '<span>' + esc(coKey("export", "Export profile")) + "</span></button>";
  const editBtn = id.kind === "org"
    ? '<button class="btn small" id="coHeadEdit">' + icon("edit") +
      '<span>' + esc(t("common.edit", "Edit")) + "</span></button>"
    : "";
  act.innerHTML = '<button class="btn small" id="coHeadDrill">' + icon("search") +
      '<span>' + esc(coKey("showMessages", "Show messages")) + "</span></button>" +
    editBtn + exportBtn;
  $("coHeadDrill").addEventListener("click", () =>
    contactsDrill({}, "drillEntity", coIdentityTitle(p)));
  const headEdit = $("coHeadEdit");
  if (headEdit) headEdit.addEventListener("click", () => openOrgEditor(p));
  $("coHeadExport").addEventListener("click", onContactsExport);
}

function renderCoKpis(p) {
  const k = p.kpis || {};
  const att = p.attachments || {};
  const id = p.identity || {};
  const card = (label, value, kpiId) =>
    '<div class="an-kpi' + (kpiId ? " an-kpi-click" : "") + '"' +
      (kpiId ? ' data-co-kpi="' + kpiId + '"' : "") + '>' +
      '<div class="an-kpi-label">' + esc(label) + "</div>" +
      '<div class="an-kpi-value">' + value + "</div></div>";
  const bytes = anBytes(att.metadata_bytes || 0);
  $("coKpis").innerHTML =
    card(coKey("kpiTotal", "Messages in scope"), anNum(k.total || 0), "total") +
    card(anKey("incoming", "Incoming"), anNum(k.incoming || 0), "incoming") +
    card(anKey("outgoing", "Outgoing"), anNum(k.outgoing || 0), "outgoing") +
    card(anKey("drafts", "Drafts"), anNum(k.drafts || 0), "") +
    card(anKey("undated", "Undated"), anNum(k.undated || 0), "undated") +
    card(anKey("attachments", "Attachments"), anNum(att.attachments || 0), "attachments") +
    card(coKey("kpiAttVolume", "Known attachment volume"), bytes, "") +
    (id.kind !== "contact"
      ? card(coKey("kpiMembers", "Member addresses"), anNum(id.member_count || 0), "")
      : card(coKey("kpiDomains", "Member domains"), anNum(id.member_domain_count || 0), ""));
}

function renderCoOverview(p) {
  const id = p.identity || {};
  const rec = p.recorded || {};
  const box = $("coPaneOverview");
  // The notes the profile carries are the caveats every figure of this
  // profile needs stated next to it: non-additivity, the status basis,
  // undated messages, incomplete rows, public-provider domains and empty
  // organizations.
  const noteTexts = {
    undated: anKey("noteUndated", "Undated messages are counted but never placed in time."),
    incomplete: anKey("noteIncomplete",
      "Some messages of this scope were archived without full metadata; their attachment data may be missing even though the original email had attachments."),
    public_provider: coKey("notePublicProvider",
      "This domain is a public email provider shared by unrelated users; it is never an organization by itself, and it was never auto-associated."),
    no_members: coKey("noteNoMembers",
      "This organization currently has no stored domain or contact association, so no message belongs to it yet."),
    shared_provider_domain: coKey("noteSharedProviderDomain",
      "One or more stored domains of this organization are shared public email providers. Such a domain never expands the membership to its unrelated users: only the explicitly associated contact addresses are members through it."),
  };
  const notes = (p.notes || []).filter((n) => noteTexts[n]).map((n) => noteTexts[n]);
  notes.unshift(coKey("noteNonAdditive",
    "Incoming and outgoing are per entity and NOT additive across entities: one message can be incoming for one entity and outgoing for another. Never sum entity figures into an archive-wide total."));
  notes.push(coKey("noteStatus",
    "Active / inactive / unknown describes locally recorded correspondence only — never customers, relationships or commercial intent. The status covers the entire local archive, not the selected period."));

  let html = '<div class="an-charts">';
  // Recorded correspondence card: the all-time basis of the status.
  html += '<div class="card an-chart-card"><div class="an-chart-head"><h2 class="an-chart-title">' +
    esc(coKey("cardRecorded", "Recorded correspondence (all time)")) + "</h2></div>" +
    '<div class="co-kv">' +
    '<div><span class="co-kv-label">' + esc(coKey("recordedMessages", "Messages")) +
      '</span><span class="co-kv-value">' + anNum(rec.messages || 0) + "</span></div>" +
    '<div><span class="co-kv-label">' + esc(coKey("recordedFirst", "First recorded")) +
      '</span><span class="co-kv-value">' + anDate(rec.first_seen) + "</span></div>" +
    '<div><span class="co-kv-label">' + esc(coKey("recordedLast", "Last recorded")) +
      '</span><span class="co-kv-value">' + anDate(rec.last_seen) + "</span></div>" +
    '<div><span class="co-kv-label">' + esc(coKey("statusBasis", "Status")) +
      '</span><span class="co-kv-value">' + coStatusBadge(p.status) + "</span></div>" +
    "</div></div>";

  // Names recorded for one contact address (contacts only).
  if (id.kind === "contact" && (p.names || []).length) {
    html += '<div class="card an-chart-card"><div class="an-chart-head"><h2 class="an-chart-title">' +
      esc(coKey("cardNames", "Recorded names")) + "</h2></div>" +
      '<div class="co-table co-table-compact"><table><thead><tr><th>' +
      esc(coKey("colName", "Name")) + "</th><th>" + esc(anKey("messagesCol", "Messages")) +
      "</th><th>" + esc(coKey("colFirst", "First recorded")) + "</th><th>" +
      esc(coKey("colLast", "Last recorded")) + "</th></tr></thead><tbody>" +
      (p.names || []).map((n) =>
        "<tr><td dir=\"auto\">" + esc(n.name || "(" + coKey("unnamed", "unnamed") + ")") +
          "</td><td class=\"num\">" + anNum(n.messages || 0) + "</td>" +
          '<td class="date">' + anDate(n.first_seen) + "</td>" +
          '<td class="date">' + anDate(n.last_seen) + "</td></tr>").join("") +
      "</tbody></table></div></div>";
  }

  // Associations: explicitly stored organizations (or, for an organization,
  // its stored domains and addresses with the editor's remove buttons).
  html += renderCoAssociationsCard(p);

  // Period comparison: present only for a bounded scope (hidden for the
  // all-time default, exactly as the analytics workspace).
  const cmp = p.comparison || {};
  if (cmp.enabled) {
    const labels = [
      ["total", anKey("totalMessages", "Messages")],
      ["incoming", anKey("incoming", "Incoming")],
      ["outgoing", anKey("outgoing", "Outgoing")],
      ["undated", anKey("undated", "Undated")],
      ["correspondents", anKey("uniqueCorrespondents", "Unique correspondents")],
      ["domains", anKey("uniqueDomains", "Relevant email domains")],
    ];
    html += '<div class="card an-chart-card"><div class="an-chart-head"><h2 class="an-chart-title">' +
      esc(anKey("comparisonTitle", "Period comparison")) + "</h2></div>" +
      '<div class="co-table co-table-compact"><table><thead><tr><th>' +
      esc(anKey("metric", "Metric")) + "</th><th>" +
      esc(anKey("periodCurrent", "Current period")) + "</th><th>" +
      esc(anKey("periodPrevious", "Previous period")) + "</th><th>" +
      esc(anKey("periodChange", "Change")) + "</th><th>" +
      esc(anKey("periodChangePct", "Change %")) + "</th></tr></thead><tbody>" +
      labels.map((pair) => {
        const ch = (cmp.changes || {})[pair[0]] || {};
        const pct = ch.percent;
        return "<tr><td>" + esc(pair[1]) + "</td>" +
          '<td class="num">' + anNum((cmp.current || {})[pair[0]] || 0) + "</td>" +
          '<td class="num">' + anNum((cmp.previous || {})[pair[0]] || 0) + "</td>" +
          '<td class="num">' + ((ch.delta || 0) > 0 ? "+" : "") + anNum(ch.delta || 0) + "</td>" +
          '<td class="num">' + (pct === null || pct === undefined ? "—" : anPercent(pct, true)) +
          "</td></tr>";
      }).join("") +
      "</tbody></table></div>" +
      '<div class="co-sub-note">' +
        esc(anKey("periodCurrent", "Current period") + ": " +
          (cmp.current_period || []).join(" – ") + " • " +
          anKey("periodPrevious", "Previous period") + ": " +
          (cmp.previous_period || []).join(" – ")) + "</div></div>";
  }
  html += "</div>";

  // Caveat notes, each in its own line: a figure without its basis is a
  // figure that invites the wrong conclusion.
  html += '<div class="card an-chart-card an-chart-wide"><div class="an-chart-head"><h2 class="an-chart-title">' +
    esc(coKey("cardNotes", "Basis and limitations")) + "</h2></div>" +
    '<div class="co-notes">' +
    notes.map((n) => '<div class="co-note">' + icon("info") + "<span>" + esc(n) + "</span></div>")
      .join("") + "</div></div>";
  box.innerHTML = html;

  // Member removal buttons of an open organization profile.
  box.querySelectorAll("[data-co-remove-member]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const orgId = Number(btn.getAttribute("data-co-org"));
      const kind = btn.getAttribute("data-co-kind");
      const value = btn.getAttribute("data-co-value");
      const res = await api().orgDirectoryDissociate(orgId, kind, value);
      if (res && res.error_key) { reportError(res); return; }
      if (res && res.error) { toast(esc(coErrorText(res)), "error"); return; }
      markContactsStale();
    });
  });
  // The add-member form of an open organization profile.
  const addBtn = box.querySelector("[data-co-add-member]");
  if (addBtn) {
    addBtn.addEventListener("click", async () => {
      const form = addBtn.closest("[data-co-add-form]");
      const kindSel = form.querySelector("[data-co-add-kind]");
      const input = form.querySelector("[data-co-add-value]");
      const errBox = form.querySelector("[data-co-add-error]");
      const value = (input.value || "").trim();
      if (!value) return;
      const res = await api().orgDirectoryAssociate(
        Number(addBtn.getAttribute("data-co-org")), kindSel.value, value);
      if (res && res.error_key) { reportError(res); return; }
      if (res && res.error) {
        errBox.textContent = coErrorText(res);
        errBox.classList.remove("hidden");
        return;
      }
      errBox.classList.add("hidden");
      markContactsStale();
    });
  }
}

function renderCoAssociationsCard(p) {
  const id = p.identity || {};
  const title = id.kind === "org"
    ? coKey("cardMembers", "Stored members")
    : coKey("cardAssociations", "Explicitly stored organizations");
  let html = '<div class="card an-chart-card"><div class="an-chart-head"><h2 class="an-chart-title">' +
    esc(title) + "</h2></div>";
  const rows = (p.associations || []).slice();
  if (!rows.length) {
    html += '<div class="co-sub-note">' +
      esc(id.kind === "org"
        ? coKey("noMembersNote",
            "No domain or contact is stored for this organization yet. Add one below — nothing is inferred from a domain or a name.")
        : coKey("noAssociationsNote",
            "No organization association is stored for this entity. Associations are made by hand in the organization directory; nothing is ever inferred.")) +
      "</div>";
  } else {
    html += '<div class="co-chips">';
    for (const a of rows) {
      const label = a.kind === "domain"
        ? '<span dir="ltr">' + esc(a.value) + "</span>"
        : '<span dir="ltr">' + esc(a.value) + "</span>";
      if (id.kind === "org") {
        const prov = a.is_public_provider
          ? '<span class="co-badge co-public">' + esc(coKey("sharedProvider", "Shared provider")) + "</span>"
          : "";
        html += '<span class="co-member">' + icon(a.kind === "domain" ? "globe" : "user") +
          label + prov + '<button class="co-chip-x" data-co-remove-member="1"' +
          ' data-co-org="' + (a.org_id || id.key) + '" data-co-kind="' + a.kind +
          '" data-co-value="' + esc(a.value) + '" title="' +
          esc(t("common.remove", "Remove")) + '">' + icon("x") + "</button></span>";
      } else {
        html += '<button class="co-chip" data-co-org="' + (a.org_id || "") + '" title="' +
          esc(coKey("openOrg", "Open organization profile")) + '">' + esc(a.org_name || "") +
          "</button>";
      }
    }
    html += "</div>";
    if (id.kind !== "org") {
      html += '<div class="co-sub-note">' +
        esc(coKey("associationsNote",
          "An association may exist through this address or this address's email domain; both are listed once per organization. Only stored associations appear — never an inference from a domain or a name.")) +
        "</div>";
    }
  }
  if (id.kind === "org") {
    html += '<div class="co-add-member" data-co-add-form>' +
      '<select class="select" data-co-add-kind>' +
        '<option value="contact">' + esc(coKey("kindContact", "Contact")) + "</option>" +
        '<option value="domain">' + esc(coKey("kindDomain", "Email domain")) + "</option>" +
      "</select>" +
      '<input type="text" class="select" data-co-add-value dir="ltr" placeholder="' +
        esc(coKey("addMemberPlaceholder", "address@example.com or example.com")) + '">' +
      '<button class="btn btn-primary small" data-co-add-member data-co-org="' + id.key + '">' +
        esc(t("common.add", "Add")) + "</button>" +
      '<div class="form-error hidden" data-co-add-error></div>' +
      '<div class="co-sub-note">' +
        esc(coKey("addMemberNote",
          "The account's own addresses and registered aliases can never become members. Removing a member or deleting this organization never deletes a message, a contact or an attachment.")) +
      "</div></div>";
  }
  return html + "</div>";
}

/* --------------------------------------------------- on-demand sections */

// The timeline reuses the activity payload shape of the analytics workspace
// (granularity, in/out/drafts buckets, one undated row), drawn with the
// same chart tooling so a bucket means the same thing in both workspaces.
function renderCoTimeline(p) {
  const activity = p.activity || {};
  const rows = activity.rows || [];
  const g = p.granularity || "month";
  const includeDrafts = !!((p.scope || {}).include_drafts);
  const chart = coChart("coChartTimeline");
  if (!chart) {
    $("coChartTimeline").innerHTML = '<div class="an-chart-empty">' +
      esc(anKey("noChartData", "No data in this scope")) + "</div>";
    return;
  }
  if (!rows.length) {
    disposeContactsCharts();
    $("coChartTimeline").innerHTML = '<div class="an-chart-empty">' +
      esc(anKey("noChartData", "No data in this scope")) + "</div>";
    return;
  }
  const pal = anPalette();
  const fa = state.lang === "fa";
  chart.setOption({
    color: [pal.primary, pal.success, pal.warning],
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "axis",
      axisPointer: { type: "shadow" },
      formatter: (params) => {
        const label = bucketLabel(rows[params[0].dataIndex] ? rows[params[0].dataIndex].bucket : "", g);
        let out = '<div style="max-width:280px"><b>' + esc(label) + "</b>";
        params.forEach((pr) => {
          out += "<br>" + pr.marker + esc(pr.seriesName) + ": " + anNum(pr.value || 0);
        });
        const undated = activity.undated || 0;
        if (undated) out += '<div style="margin-top:4px;color:' + pal.muted + '">' +
          esc(anKey("undated", "Undated")) + ": " + anNum(undated) + "</div>";
        return out + "</div>";
      } }, anTooltip(pal)),
    legend: { show: true, top: 0, right: fa ? 8 : "auto", left: fa ? "auto" : 8,
      textStyle: { color: pal.muted, fontFamily: AN_FONT, fontSize: 11.5 } },
    grid: { left: 8, right: 16, top: 34, bottom: 8, containLabel: true },
    xAxis: { type: "category", inverse: fa, boundaryGap: true,
      data: rows.map((r) => bucketLabel(r.bucket, g)),
      axisLabel: Object.assign({}, anAxisLabel(pal), { hideOverlap: true }),
      axisLine: { lineStyle: { color: pal.border } } },
    yAxis: [{ type: "value", inverse: fa, position: fa ? "right" : "left",
      axisLabel: Object.assign({}, anAxisLabel(pal), { formatter: anAxisNum }),
      splitLine: { lineStyle: { color: pal.border } } }],
    series: [
      { name: anKey("incoming", "Incoming"), type: "bar", stack: "co", barMaxWidth: 34,
        itemStyle: { color: pal.primary, borderRadius: 2 },
        data: rows.map((r) => r.incoming || 0) },
      { name: anKey("outgoing", "Outgoing"), type: "bar", stack: "co", barMaxWidth: 34,
        itemStyle: { color: pal.success, borderRadius: 2 },
        data: rows.map((r) => r.outgoing || 0) },
    ].concat(includeDrafts ? [{ name: anKey("drafts", "Drafts"), type: "bar", stack: "co",
      barMaxWidth: 34, itemStyle: { color: pal.warning, borderRadius: 2 },
      data: rows.map((r) => r.drafts || 0) }] : []),
  }, true);
}

function renderCoSubjects(p) {
  const rows = p.subjects || [];
  const box = $("coSubjects");
  if (!rows.length) {
    box.innerHTML = '<div class="an-chart-empty">' +
      esc(coKey("noSubjects", "No recorded subject in this scope.")) + "</div>";
    return;
  }
  box.innerHTML = '<div class="co-table"><table><thead><tr><th>' +
    esc(coKey("colSubjectLiteral", "Subject (first recorded literal)")) + "</th><th>" +
    esc(coKey("colSubjectKey", "Subject (normalized key)")) + "</th><th>" +
    esc(anKey("messagesCol", "Messages")) + "</th></tr></thead><tbody>" +
    rows.map((r) =>
      '<tr data-co-subject="' + esc(r.subject_key || "") + '" tabindex="0">' +
      '<td dir="auto">' + esc(r.subject || "") + "</td>" +
      '<td class="muted" dir="ltr">' + esc(r.subject_key || "") + "</td>" +
      '<td class="num">' + anNum(r.messages || 0) + "</td></tr>").join("") +
    "</tbody></table></div>" +
    '<div class="co-sub-note">' +
      esc(coKey("subjectsNote",
        "Ranked by the normalized subject (lower-cased, trimmed); the shown text is the alphabetically first recorded literal. Subject similarity never forms a conversation — click a row to list its messages.")) +
    "</div>";
}

function renderCoConversations(p) {
  const threads = p.threads || {};
  const conv = threads.conversations || {};
  const top = threads.top || [];
  const box = $("coConversations");
  const kv = (label, value) =>
    '<div><span class="co-kv-label">' + esc(label) +
    '</span><span class="co-kv-value">' + value + "</span></div>";
  let html = '<div class="an-charts">' +
    '<div class="card an-chart-card"><div class="an-chart-head"><h2 class="an-chart-title">' +
    esc(anKey("conversationsTitle", "Conversations")) + "</h2></div>" +
    '<div class="co-kv">' +
    kv(coKey("convLinked", "Messages with recorded linkage"), anNum(conv.linked || 0)) +
    kv(coKey("convConversations", "Conversations"), anNum(conv.conversations || 0)) +
    kv(coKey("convSingletons", "Single-message threads"), anNum(conv.singletons || 0)) +
    kv(coKey("convAvgSize", "Average size"), anNum(conv.avg_size || 0)) +
    kv(coKey("convAvgParticipants", "Average participants"), anNum(conv.avg_participants || 0)) +
    kv(coKey("convIncomingOnly", "No outgoing participation"), anNum(conv.incoming_only || 0)) +
    "</div></div>";
  if (top.length) {
    html += '<div class="card an-chart-card an-chart-wide"><div class="an-chart-head">' +
      '<h2 class="an-chart-title">' + esc(coKey("topConversations", "Largest conversations")) +
      "</h2></div>" +
      '<div class="co-table"><table><thead><tr><th>' +
      esc(coKey("colSubject", "Subject")) + "</th><th>" +
      esc(anKey("messagesCol", "Messages")) + "</th><th>" +
      esc(coKey("colSpan", "Span")) + "</th><th>" +
      esc(coKey("colConvFirst", "First")) + "</th><th>" +
      esc(coKey("colConvLast", "Last")) + "</th></tr></thead><tbody>" +
      top.map((c) =>
        '<tr data-co-thread="' + esc(c.root || "") + '" tabindex="0">' +
        '<td dir="auto">' + esc(c.subject || "(" + coKey("noSubject", "no subject") + ")") +
          "</td><td class=\"num\">" + anNum(c.messages || 0) + "</td>" +
        '<td class="date">' + esc(anDate(c.first_date) + " – " + anDate(c.last_date)) + "</td>" +
        '<td class="date">' + anDate(c.first_date) + "</td>" +
        '<td class="date">' + anDate(c.last_date) + "</td></tr>").join("") +
      "</tbody></table></div></div>";
  }
  html += "</div>" +
    '<div class="card an-chart-card an-chart-wide"><div class="an-chart-head"><h2 class="an-chart-title">' +
    esc(coKey("cardBasis", "Basis")) + "</h2></div>" +
    '<div class="co-notes"><div class="co-note">' + icon("info") + "<span>" +
    esc(coKey("convNote",
      "Conversations are reconstructed only from the recorded Message-ID, In-Reply-To and References headers — never from subject similarity. A contested identifier forms no conversation; messages without recorded linkage are reported apart.")) +
    "</span></div></div></div>";
  box.innerHTML = html;
}

function renderCoResponses(p) {
  const replies = (p.threads || {}).replies || {};
  const box = $("coResponses");
  const kv = (label, value) =>
    '<div><span class="co-kv-label">' + esc(label) +
    '</span><span class="co-kv-value">' + value + "</span></div>";
  const dur = (v) => v === null || v === undefined ? "—" : anDuration(v);
  const statRow = (label, stat) =>
    "<tr><td>" + esc(label) + "</td>" +
    '<td class="num">' + anNum(stat.sample || 0) + "</td>" +
    '<td class="num">' + dur(stat.median_seconds) + "</td>" +
    '<td class="num">' + dur(stat.mean_seconds) + "</td>" +
    '<td class="num">' + dur(stat.p90_seconds) + "</td></tr>";
  // The pairing is the analytics pairing over this entity's scope, with the
  // responder attributed to the entity; a reply from any other participant
  // is counted apart and never adopted as the entity's response time.
  const excl = replies.exclusions || {};
  const outside = excl.responder_outside_entity || 0;
  let html = '<div class="an-charts">' +
    '<div class="card an-chart-card"><div class="an-chart-head"><h2 class="an-chart-title">' +
    esc(anKey("responseTimesTitle", "Response times")) + "</h2></div>" +
    '<div class="co-kv">' +
    kv(coKey("respPairs", "Verified response pairs"), anNum(replies.pairs || 0)) +
    kv(coKey("respYours", "Your replies"), anNum(replies.your_pairs || 0)) +
    kv(coKey("respTheirs", "Entity replies"), anNum(replies.their_pairs || 0)) +
    kv(coKey("respOutside", "Replies from outside the entity"),
      anNum(outside) + (outside ? " " + esc(coKey("respOutsideNote", "(counted apart)")) : "")) +
    "</div></div>" +
    '<div class="card an-chart-card"><div class="an-chart-head"><h2 class="an-chart-title">' +
    esc(coKey("respBySide", "Response times by side")) + "</h2></div>" +
    '<div class="co-table co-table-compact"><table><thead><tr><th>' +
    esc(anKey("metric", "Metric")) + "</th><th>" +
    esc(coKey("colSample", "Sample")) + "</th><th>" +
    esc(coKey("colMedian", "Median")) + "</th><th>" +
    esc(coKey("colMean", "Mean")) + "</th><th>" +
    esc(coKey("colP90", "90th percentile")) + "</th></tr></thead><tbody>" +
    statRow(coKey("respAll", "All pairs"),
      { sample: (replies.samples || {}).all || 0,
        median_seconds: (replies.median_seconds || {}).all,
        mean_seconds: replies.mean_seconds, p90_seconds: (replies.p90_seconds || {}).all }) +
    statRow(coKey("respYours", "Your replies"),
      { sample: (replies.samples || {}).yours || 0,
        median_seconds: (replies.median_seconds || {}).yours,
        mean_seconds: replies.your_mean_seconds,
        p90_seconds: (replies.p90_seconds || {}).yours }) +
    statRow(coKey("respTheirs", "Entity replies"),
      { sample: (replies.samples || {}).theirs || 0,
        median_seconds: (replies.median_seconds || {}).theirs,
        mean_seconds: replies.their_mean_seconds,
        p90_seconds: (replies.p90_seconds || {}).theirs }) +
    "</tbody></table></div></div>" +
    '<div class="card an-chart-card"><div class="an-chart-head"><h2 class="an-chart-title">' +
    esc(coKey("respCoverage", "Coverage")) + "</h2></div>" +
    '<div class="co-kv">' +
    kv(coKey("respEligible", "Eligible sources"),
      anNum(((replies.eligible_sources || {}).all) || 0)) +
    kv(coKey("respEligibleYours", "Your eligible"),
       anNum(((replies.eligible_sources || {}).yours) || 0)) +
    kv(coKey("respEligibleTheirs", "Entity eligible"),
       anNum(((replies.eligible_sources || {}).theirs) || 0)) +
    kv(coKey("respUnmatched", "Unmatched sources"),
      anNum(((replies.unmatched || {}).all) || 0)) +
    "</div></div></div>" +
    '<div class="card an-chart-card an-chart-wide"><div class="an-chart-head"><h2 class="an-chart-title">' +
    esc(coKey("cardBasis", "Basis")) + "</h2></div>" +
    '<div class="co-notes">' +
    '<div class="co-note">' + icon("info") + "<span>" +
      esc(coKey("respNote1",
        "The pairing reuses the verified response analytics of the analytics workspace over this entity's scope. A response is attributable to the entity only when its sender belongs to the entity (or is the account); a reply from any other participant is counted apart, never adopted as the entity's response time.")) +
      "</span></div>" +
    '<div class="co-note">' + icon("info") + "<span>" +
      esc(coKey("respNote2",
        "An unmatched source is NOT confirmed unanswered — the reply may exist outside this archive or without recorded headers. Sample sizes are always reported next to the statistics; the figures describe the sample, never an average of medians.")) +
      "</span></div></div></div>";
  box.innerHTML = html;
}

function renderCoAttachments(p) {
  const det = p.attachments_detail || {};
  const ov = det.overview || {};
  const phys = det.physical_volume || null;
  const largest = det.largest || [];
  const box = $("coAttachments");
  const kv = (label, value) =>
    '<div><span class="co-kv-label">' + esc(label) +
    '</span><span class="co-kv-value">' + value + "</span></div>";
  let html = '<div class="an-charts">' +
    '<div class="card an-chart-card"><div class="an-chart-head"><h2 class="an-chart-title">' +
    esc(coKey("attSummary", "Recorded attachment metadata")) + "</h2></div>" +
    '<div class="co-kv">' +
    kv(coKey("attRecords", "Attachment records"), anNum(ov.records || 0)) +
    kv(coKey("attMessages", "Messages with attachments"),
      anNum(ov.messages_with_attachments || 0)) +
    kv(coKey("attMetadataVolume", "Known metadata volume"),
      anBytes(ov.known_metadata_bytes || 0)) +
    kv(coKey("attPayloadVolume", "Available payload volume"),
      phys ? anBytes(phys.available_bytes || 0) : "—") +
    kv(coKey("attPayloadFiles", "Available payload files"),
      phys ? anNum(phys.available_files || 0) +
        " / " + anNum(ov.unique_physical_files || 0) : "—") +
    "</div></div></div>";
  if (largest && largest.length) {
    html += '<div class="card an-chart-card an-chart-wide"><div class="an-chart-head">' +
      '<h2 class="an-chart-title">' + esc(anKey("attLargestTitle", "Largest attachments")) +
      "</h2></div>" +
      '<div class="co-table"><table><thead><tr><th>' +
      esc(coKey("colFile", "File")) + "</th><th>" +
      esc(coKey("colSize", "Size")) + "</th><th>" +
      esc(coKey("colType", "Type")) + "</th><th>" +
      esc(coKey("colMessage", "Message")) + "</th></tr></thead><tbody>" +
      largest.map((a) =>
        "<tr" + (a.message_id ? ' data-co-message="' + a.message_id + '"' : "") +
          ' tabindex="0"><td dir="ltr">' + esc(a.filename || a.filename_safe || "") +
          "</td><td class=\"num\">" + anBytes(a.size || 0) + "</td>" +
          '<td dir="ltr">' + esc(a.mime_type || "") + "</td>" +
          '<td dir="auto">' + esc(a.subject || "") + "</td></tr>").join("") +
      "</tbody></table></div></div>";
  }
  html += '<div class="card an-chart-card an-chart-wide"><div class="an-chart-head"><h2 class="an-chart-title">' +
    esc(coKey("cardBasis", "Basis")) + "</h2></div>" +
    '<div class="co-notes"><div class="co-note">' + icon("info") + "<span>" +
    esc(coKey("attNote",
      "Attachment figures are recorded METADATA (filename, declared size, MIME type, recorded payload path). The available volume checks the existence of the recorded files only — no file is opened, hashed or read. Logical records and unique physical files are reported apart; intentionally undownloaded attachments carry no payload path by design.")) +
    "</span></div></div></div>";
  box.innerHTML = html;
}

/* --------------------------------------------- thread-metadata panel */

// The conversations and responses sections need the thread metadata; while
// the extraction has not run (or was cancelled), the panel states why the
// figures are withheld and offers the one-time, resumable read.
function renderCoThreadsPanel(p) {
  const co = coState();
  const panel = $("coThreadsPanel");
  if (!panel) return;
  const threads = p.threads || {};
  const active = co.section || "overview";
  const needs = active === "conversations" || active === "responses";
  if (!needs || threads.available) { panel.classList.add("hidden"); return; }
  // Pick up an extraction already in flight (started from the analytics
  // workspace) so the panel shows live progress instead of a stale button.
  if (!co.threadsPoll && (!co.threads || !co.threads.running)) pollCoThreads();
  panel.classList.remove("hidden");
  $("coThreadsNote").textContent = coKey("threadsNote",
    "The conversations and response-time figures of this profile need the thread metadata of the archive, read once from the stored EML headers. The read is resumable: closing or cancelling it picks up where it stopped.");
  const s = co.threads;
  const running = !!(s && s.running);
  $("coThreadsRun").classList.toggle("hidden", running);
  $("coThreadsCancel").classList.toggle("hidden", !running);
  const prog = $("coThreadsProgress");
  if (running && s) {
    prog.classList.remove("hidden");
    const pending = s.pending || 0;
    const done = Math.max(0, (s.total || 0) - pending);
    const pct = s.total ? Math.round(100 * done / s.total) : 0;
    $("coThreadsFill").style.width = pct + "%";
    $("coThreadsCount").textContent = coKey("threadsCount", "{done} of {total}")
      .replace("{done}", anNum(done)).replace("{total}", anNum(s.total || 0));
  } else {
    prog.classList.add("hidden");
  }
}

async function pollCoThreads() {
  const co = coState();
  let s = null;
  try { s = await api().threadsStatus(); } catch (e) { s = null; }
  if (!s || s.error_key) { co.threadsPoll = setTimeout(pollCoThreads, 3000); return; }
  const wasRunning = co.threads && co.threads.running;
  co.threads = s;
  if (s.running) {
    if (state.view === "contacts" && co.payload) renderCoThreadsPanel(co.payload);
    co.threadsPoll = setTimeout(pollCoThreads, 700);
    return;
  }
  co.threadsPoll = null;
  if (wasRunning && state.view === "contacts") {
    // The run just ended: reload so the withheld figures appear — or, when
    // cancelled, stay withheld with their remaining count stated.
    loadContactsProfile(co.payload ? co.payload.sections : ["overview"]);
  } else if (state.view === "contacts" && co.payload) {
    renderCoThreadsPanel(co.payload);
  }
}

/* ------------------------------------------------------------- drill-down
 *
 * Reuses the analytics drill channel verbatim: the archive's drill bar,
 * filter overrides and its cleanup are shared infrastructure; the drill
 * opened from a profile simply returns to this workspace.
 */

function contactsDrill(extra, labelKey, labelParam) {
  const co = coState();
  const drill = (co.payload && co.payload.identity && co.payload.identity.drill) || {};
  const filters = {};
  // The workspace reports the all-time, drafts-excluded scope; the drilled
  // message list reconciles with the figure it was opened from.
  filters.exclude_drafts = true;
  Object.keys(drill).forEach((k) => { filters[k] = drill[k]; });
  Object.keys(extra || {}).forEach((k) => { filters[k] = extra[k]; });
  if (!state.analytics) anState();      // the drill channel lives on the analytics state
  state.analytics.drill = { filters, labelKey, labelParam: labelParam || "",
                            back: "contacts" };
  resetArchiveControls();
  show("archive");
  loadFolders();
  loadMessages();
  renderDetailEmpty();
  renderDrillBar();
}

/* ------------------------------------------------------------- export */

async function onContactsExport() {
  if (state.busy) return;
  const co = coState();
  if (!co.profile) return;
  const account = activeAccount();
  if (!account) { errorModal({ error_key: "accounts.none" }); return; }
  state.busy = true;
  try {
    const res = await api().contactsExport(JSON.stringify(coProfileBody(null)));
    if (!res) return;                   // the save dialog was cancelled
    if (res.error_key || res.error) { reportError(res); return; }
    toast(esc(t("export.created", "Report created.")) + "<br>" + esc(res.path), "success");
  } finally { state.busy = false; }
}

/* ---------------------------------------------------- organization editor
 *
 * The single place organizations are created, renamed, deleted and given
 * (or relieved of) members. Every action is a local table row: no message,
 * contact or attachment is ever touched, and deleting an organization only
 * removes its association rows.
 */

function openOrgEditor(profile) {
  const co = coState();
  // The editor works on the directory payload when opened from the
  // directory (profile null, org passed by id) or on the open profile.
  let org = null;
  if (profile && profile.identity && profile.identity.kind === "org") {
    org = { id: profile.identity.key, name: profile.identity.name || "",
            note: profile.identity.note || "" };
  } else if (profile && profile.id) {
    org = profile;
  }
  const isNew = !org;
  const name = org ? org.name : "";
  const note = org ? (org.note || "") : "";
  const titleKey = isNew ? "orgEditorTitleNew" : "orgEditorTitleEdit";
  const idAttr = org ? org.id : "";
  showModal(coKey(titleKey, isNew ? "New organization" : "Edit organization"),
    '<div class="org-editor">' +
      '<label class="field"><span>' + esc(coKey("orgName", "Name")) + "</span>" +
        '<input type="text" id="orgEdName" class="select" value="' + esc(name) +
        '" placeholder="' + esc(coKey("orgNamePlaceholder", "e.g. Globex Corp")) + '"></label>' +
      '<label class="field"><span>' + esc(coKey("orgNote", "Note (optional)")) + "</span>" +
        '<input type="text" id="orgEdNote" class="select" value="' + esc(note) + '"></label>' +
      '<div id="orgEdError" class="form-error hidden"></div>' +
      '<p class="form-note">' + esc(coKey("orgEditorNote",
        "An organization exists only as the domains and addresses stored here. Nothing is inferred from a domain, a display name or an address pattern, and no public-provider domain is ever auto-associated.")) +
      "</p>" +
    "</div>",
    [
      { label: t("common.cancel", "Cancel"), primary: !isNew },
      isNew
        ? { label: coKey("orgCreate", "Create"), primary: true, keepOpen: true,
            onClick: async () => {
              const res = await api().orgDirectoryCreate(
                $("orgEdName").value.trim(), $("orgEdNote").value.trim());
              if (res && res.error_key) { reportError(res); return; }
              if (res && res.error) {
                const err = $("orgEdError");
                err.textContent = coErrorText(res);
                err.classList.remove("hidden");
                return;
              }
              hideModal();
              markContactsStale();
              if (res && res.id) openContactProfile("org", res.id);
            } }
        : { label: t("common.save", "Save"), primary: true, keepOpen: true,
            onClick: async () => {
              const res = await api().orgDirectoryUpdate(idAttr,
                $("orgEdName").value.trim(), $("orgEdNote").value.trim());
              if (res && res.error_key) { reportError(res); return; }
              if (res && res.error) {
                const err = $("orgEdError");
                err.textContent = coErrorText(res);
                err.classList.remove("hidden");
                return;
              }
              hideModal();
              markContactsStale();
            } },
    ].concat(!isNew && org ? [
      { label: t("common.delete", "Delete"), danger: true, onClick: () => {
        showModal(t("common.delete", "Delete"),
          '<p>' + esc(coKey("orgDeleteConfirm",
            "Delete this organization and only its local association rows? Archived messages, contacts and attachment records are never touched; the correspondence of the former members stays fully intact.")) + "</p>",
          [
            { label: t("common.cancel", "Cancel"), primary: true },
            { label: t("common.delete", "Delete"), danger: true, onClick: async () => {
              const res = await api().orgDirectoryDelete(idAttr);
              if (res && res.error_key) { reportError(res); return; }
              markContactsStale();
              if (co.profile && String(co.profile.key) === String(idAttr)) {
                co.profile = null;
                co.payload = null;
                syncContactsToolbar();
                $("coProfilePane").classList.add("hidden");
                $("coDirectoryPane").classList.remove("hidden");
              }
            } } ]);
      } } ] : []));
}

/* ------------------------------------------------------------- charts */

function coChart(id) {
  const co = coState();
  const dom = $(id);
  if (!dom || !window.echarts) return null;
  let chart = co.charts[id];
  if (chart && chart.isDisposed()) { delete co.charts[id]; chart = null; }
  if (!chart) {
    dom.innerHTML = "";
    chart = window.echarts.init(dom, null, { renderer: "canvas" });
    co.charts[id] = chart;
  }
  return chart;
}

function disposeContactsCharts() {
  const co = state.contacts;
  if (!co) return;
  for (const id of Object.keys(co.charts)) {
    const chart = co.charts[id];
    if (chart && !chart.isDisposed()) chart.dispose();
  }
  co.charts = {};
}

function coResizeCharts() {
  const co = state.contacts;
  if (!co) return;
  for (const id of Object.keys(co.charts)) {
    const chart = co.charts[id];
    if (chart && !chart.isDisposed()) chart.resize();
  }
}

/* ----------------------------------------------------------------- bindings */

function bindAnalytics() {
  $("anRange").addEventListener("change", updateAnalyticsDateFields);
  $("anApply").addEventListener("click", () => loadAnalytics());
  $("anReset").addEventListener("click", () => {
    applyAnalyticsCfg({ range: "all", date_from: "", date_to: "", folder_ids: [],
                        direction: "both", include_drafts: false, party: "",
                        domain: "", keyword: "", granularity: "auto", limit: 10 });
    loadAnalytics();
  });
  $("anMore").addEventListener("click", () => {
    $("anMorePanel").classList.toggle("hidden");
    syncMoreFiltersLabel();
  });
  $("anGranularity").addEventListener("change", () => loadAnalytics());
  $("anLimit").addEventListener("change", () => loadAnalytics());
  $("anExport").addEventListener("click", onAnalyticsExport);
  document.querySelectorAll(".an-save-img").forEach((btn) => {
    btn.addEventListener("click", () => saveAnalyticsImage(btn.getAttribute("data-chart")));
  });
  window.addEventListener("resize", () => {
    if (state.view === "analytics") anResizeCharts();
  });
  $("anKpis").addEventListener("click", (e) => {
    const card = e.target.closest("[data-did]");
    if (!card) return;
    const drill = anState().cardDrills[card.getAttribute("data-did")];
    if (drill) analyticsDrill(drill.extra, drill.labelKey, drill.labelParam || "");
  });
  $("anThreadsRun").addEventListener("click", () => startThreadsExtraction());
  $("anThreadsCancel").addEventListener("click", () => cancelThreadsExtraction());
  // Section tabs: switch the workspace; the section's data loads on demand.
  document.querySelectorAll("[data-an-tab]").forEach((btn) => {
    btn.addEventListener("click", () =>
      setAnalyticsSection(btn.getAttribute("data-an-tab")));
  });
  $("anNetworkLimit").addEventListener("change", () => loadAnalytics());
  const netView = $("anNetworkView");
  if (netView) netView.addEventListener("change", () => {
    // The payload already carries both rings; the view switch re-renders
    // locally without a round-trip and keeps the workspace state.
    const an = state.analytics;
    if (an) an.networkView = netView.value;
    if (an && an.payload) renderNetworkChart(an.payload);
  });
  const netReset = $("anNetworkReset");
  if (netReset) netReset.addEventListener("click", () => {
    // Re-rendering with notMerge resets zoom and pan (a fresh view
    // coordinate system) while keeping the same deterministic layout.
    const an = state.analytics;
    if (an && an.payload) renderNetworkChart(an.payload);
  });
  $("anAttKpis").addEventListener("click", (e) => {
    const card = e.target.closest("[data-did]");
    if (!card) return;
    const drill = anState().attCardDrills[card.getAttribute("data-did")];
    if (drill) analyticsDrill(drill.extra, drill.labelKey, drill.labelParam || "");
  });
  $("anAttLargest").addEventListener("click", (e) => {
    const row = e.target.closest("tr[data-did]");
    if (!row) return;
    const id = anState().attRowDrills[row.getAttribute("data-did")];
    if (id) analyticsDrill({ message_ids: [id] }, "drillAttMessage");
  });
}

function bindContacts() {
  // Entity tabs.
  document.querySelectorAll("[data-co-entity]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const co = coState();
      co.entity = btn.getAttribute("data-co-entity");
      co.page = 1;
      co.orgId = "any";
      loadContactsDirectory();
    });
  });
  $("coSearch").addEventListener("input", (e) => {
    const co = coState();
    co.query = e.target.value || "";
    co.page = 1;
    loadContactsDirectory();
  });
  $("coSort").addEventListener("change", (e) => {
    coState().sort = e.target.value;
    loadContactsDirectory();
  });
  $("coOrg").addEventListener("change", (e) => {
    coState().orgId = e.target.value;
    coState().page = 1;
    loadContactsDirectory();
  });
  $("coPage").addEventListener("change", (e) => {
    coState().pageSize = Number(e.target.value) || 25;
    coState().page = 1;
    loadContactsDirectory();
  });
  // The inactivity threshold is a stored setting: the classification is
  // recomputed on demand from the recorded dates, so a new threshold
  // applies from the next directory or profile request.
  $("coInactive").addEventListener("change", async (e) => {
    const res = await api().setContactInactiveDays(Number(e.target.value) || 90);
    if (res && res.error_key) { reportError(res, { toast: true }); return; }
    coState().inactive = Number(e.target.value) || 90;
    state.contactInactiveDays = coState().inactive;
    markContactsStale();
  });
  $("coNewOrg").addEventListener("click", () => openOrgEditor(null));
  $("coExport").addEventListener("click", onContactsExport);
  $("coBack").addEventListener("click", closeContactProfile);
  $("coThreadsRun").addEventListener("click", async () => {
    const res = await api().threadsExtract();
    if (!res || res.error_key) { if (res) reportError(res); return; }
    pollCoThreads();
  });
  $("coThreadsCancel").addEventListener("click", () => api().threadsCancel());
  document.querySelectorAll("[data-co-tab]").forEach((btn) => {
    btn.addEventListener("click", () =>
      setContactsSection(btn.getAttribute("data-co-tab")));
  });
  // The save-image button of the timeline chart (PNG export of the one
  // chart of the profile, through the shared backend helper).
  document.querySelectorAll("[data-co-chart]").forEach((btn) => {
    btn.addEventListener("click", () => saveContactsImage(btn.getAttribute("data-co-chart")));
  });
  window.addEventListener("resize", () => {
    if (state.view === "contacts") coResizeCharts();
  });
  // Directory rows, org chips and pagination share one delegated handler
  // per container: the rows are re-rendered on every page, so per-row
  // bindings would need to be rebuilt each time.
  $("coTable").addEventListener("click", (e) => {
    const edit = e.target.closest("[data-co-edit]");
    if (edit) {
      e.stopPropagation();
      const orgs = coState().organizations || [];
      const org = orgs.find((o) => String(o.id) === String(edit.getAttribute("data-co-edit")));
      openOrgEditor(org || { id: edit.getAttribute("data-co-edit"), name: "", note: "" });
      return;
    }
    const del = e.target.closest("[data-co-delete]");
    if (del) {
      e.stopPropagation();
      const co = coState();
      const orgs = co.organizations || [];
      const org = orgs.find((o) => String(o.id) === String(del.getAttribute("data-co-delete")));
      const name = org ? org.name : "";
      showModal(t("common.delete", "Delete"),
        "<p>" + esc(coKey("orgDeleteConfirm",
          "Delete this organization and only its local association rows? Archived messages, contacts and attachment records are never touched; the correspondence of the former members stays fully intact.")) +
          (name ? " <b>" + esc(name) + "</b>" : "") + "</p>",
        [
          { label: t("common.cancel", "Cancel"), primary: true },
          { label: t("common.delete", "Delete"), danger: true, onClick: async () => {
            const res = await api().orgDirectoryDelete(del.getAttribute("data-co-delete"));
            if (res && res.error_key) { reportError(res); return; }
            markContactsStale();
          } } ]);
      return;
    }
    const chip = e.target.closest("[data-co-org]");
    if (chip) {
      e.stopPropagation();
      const oid = chip.getAttribute("data-co-org");
      if (oid) openContactProfile("org", oid);
      return;
    }
    const row = e.target.closest("[data-co-row]");
    if (row) {
      openContactProfile(row.getAttribute("data-co-row"), row.getAttribute("data-key"));
      return;
    }
  });
  $("coTable").addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const row = e.target.closest("[data-co-row]");
    if (row) {
      e.preventDefault();
      openContactProfile(row.getAttribute("data-co-row"), row.getAttribute("data-key"));
    }
  });
  $("coPagination").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-co-page]");
    if (!btn || btn.disabled) return;
    const co = coState();
    const pages = Math.max(1, Math.ceil((co.total || 0) / (co.pageSize || 25)));
    if (btn.getAttribute("data-co-page") === "prev") co.page = Math.max(1, co.page - 1);
    else co.page = Math.min(pages, co.page + 1);
    loadContactsDirectory();
  });
  // KPI cards drill into the archive through the shared channel.
  $("coKpis").addEventListener("click", (e) => {
    const card = e.target.closest("[data-co-kpi]");
    if (!card || !card.getAttribute("data-co-kpi")) return;
    const id = card.getAttribute("data-co-kpi");
    const extra = {
      total: {}, incoming: { direction: "incoming" },
      outgoing: { direction: "outgoing" }, undated: { undated: true },
      attachments: { has_attachment: true },
    }[id];
    if (!extra) return;
    const label = {
      total: coKey("kpiDrillTotal", "Messages of this entity"),
      incoming: coKey("kpiDrillIncoming", "Incoming messages of this entity"),
      outgoing: coKey("kpiDrillOutgoing", "Outgoing messages of this entity"),
      undated: coKey("kpiDrillUndated", "Undated messages of this entity"),
      attachments: coKey("kpiDrillAttachments", "Messages of this entity with attachments"),
    }[id];
    contactsDrill(extra, "drillEntity", coIdentityTitle(coState().payload || {}));
  });
  // Row drills of the on-demand sections: one subject ranking entry, one
  // conversation and one attachment record.
  $("coSubjects").addEventListener("click", (e) => {
    const row = e.target.closest("[data-co-subject]");
    if (!row) return;
    contactsDrill({ subject_norm: row.getAttribute("data-co-subject") },
      "drillSubject", row.getAttribute("data-co-subject"));
  });
  $("coConversations").addEventListener("click", (e) => {
    const row = e.target.closest("[data-co-thread]");
    if (!row) return;
    contactsDrill({ thread_root: row.getAttribute("data-co-thread") },
      "drillConversation", "");
  });
  $("coAttachments").addEventListener("click", (e) => {
    const row = e.target.closest("[data-co-message]");
    if (!row) return;
    const id = Number(row.getAttribute("data-co-message"));
    if (id) openMessage(id);
  });
}

// PNG export of one profile chart through the shared backend helper.
async function saveContactsImage(key) {
  const co = coState();
  const entry = { timeline: { id: "coChartTimeline", name: "contacts-activity" } }[key];
  const chart = entry && co.charts[entry.id];
  if (!chart || chart.isDisposed()) {
    toast("<div>" + esc(anKey("noChart", "Nothing to save yet.")) + "</div>", "error");
    return;
  }
  try {
    const dataUrl = chart.getDataURL({ type: "png", pixelRatio: 2,
      backgroundColor: anPalette().surface });
    const res = await api().saveChartDataUrl(dataUrl, entry.name);
    if (!res) return;
    if (res.error_key || res.error) { reportError(res); return; }
    toast(esc(t("common.savedToFile", "Saved to:")) + "<br>" + esc(res.path), "success");
  } catch (e) {
    toast("<div>" + esc(anKey("invalidImage", "The chart image could not be saved.")) +
      "</div>", "error");
  }
}

/* ----------------------------------------------------------------- settings */

/* ------------------------------------------------------------------ updates
   Compact update control: a small icon above the Exit button
   in the sidebar bottom section, with a subtle badge when a newer release is
   available and a small contextual popover for checking, downloading,
   verifying and installing. The updater backend (GitHub API, SHA-256
   verification, safe installation) is unchanged. */

const UPDATE = {
  IDLE: "idle", CHECKING: "checking", UPTODATE: "uptodate",
  AVAILABLE: "available", DOWNLOADING: "downloading", READY: "ready", ERROR: "error",
};

function updateBadgeVisible() {
  // A known newer release keeps its badge even when the last check could
  // not be completed (ERROR while the version is still known) or the
  // download failed: a network failure never removes the notification.
  return state.update.status === UPDATE.AVAILABLE ||
    state.update.status === UPDATE.READY ||
    (state.update.status === UPDATE.ERROR && !!state.update.version);
}

function refreshUpdateChrome() {
  const badge = $("updateBadge");
  if (badge) {
    badge.classList.toggle("hidden", !updateBadgeVisible());
    badge.classList.toggle("ready", state.update.status === UPDATE.READY);
  }
  const btn = $("btnUpdate");
  if (btn) {
    const u = state.update;
    btn.setAttribute("aria-expanded", u.popoverOpen ? "true" : "false");
    // Icon-driven states on the sidebar icon itself:
    //  available  -> download icon + badge dot
    //  downloading-> circular ring progress with live percentage
    //  ready      -> check icon (success) + green badge dot
    const pct = Math.max(0, Math.min(100, Math.round(u.percent || 0)));
    btn.classList.toggle("downloading", u.status === UPDATE.DOWNLOADING);
    btn.classList.toggle("ready", u.status === UPDATE.READY);
    const iconUse = $("updateIcon");
    if (iconUse) iconUse.setAttribute("href", u.status === UPDATE.READY ? "#i-check" : "#i-download");
    const ring = $("updateRingFill");
    if (ring) ring.style.strokeDashoffset = String(100 - pct);
    const pctNode = $("updatePct");
    if (pctNode) pctNode.textContent = toDigits(pct) + "%";
    let title = t("update.checkNow", "Check for Updates");
    if (u.status === UPDATE.AVAILABLE ||
        (u.status === UPDATE.ERROR && u.version))
      title = t("update.newVersion", "Version available").replace("{version}", u.version || "");
    else if (u.status === UPDATE.READY) title = t("update.install", "Install Update");
    else if (u.status === UPDATE.DOWNLOADING)
      title = t("update.downloading", "Downloading…") + " " + toDigits(pct) + "%";
    btn.title = title;
    btn.setAttribute("aria-label", title);
  }
}

function toggleUpdatePopover() {
  if (state.update.popoverOpen) closeUpdatePopover();
  else openUpdatePopover();
}

function openUpdatePopover() {
  state.update.popoverOpen = true;
  $("updatePopover").classList.remove("hidden");
  refreshUpdateChrome();
  // Opening the popover always reports the current state: pick up an
  // in-flight or finished download, then perform a fresh check.
  refreshUpdateProgress().then(() => {
    if (state.update.status !== UPDATE.DOWNLOADING &&
        state.update.status !== UPDATE.READY) {
      updateCheck(true);
    }
  });
  if (state.update.status === UPDATE.IDLE) state.update.status = UPDATE.CHECKING;
  renderUpdatePopover();
}

function closeUpdatePopover() {
  state.update.popoverOpen = false;
  $("updatePopover").classList.add("hidden");
  refreshUpdateChrome();
}

/* Place the popover relative to the sidebar update icon so it is always
   fully inside the application window: it opens upward from the icon and
   extends inward toward the main content area (mirrored for RTL), with the
   size clamped to the viewport. Runs synchronously before the first paint,
   so there is no flicker. */
function placeUpdatePopover() {
  const box = $("updatePopover");
  const btn = $("btnUpdate");
  if (!box || !btn) return;
  if (box.classList.contains("hidden")) return;
  const margin = 10;
  box.style.maxHeight = Math.max(160, window.innerHeight - 2 * margin) + "px";
  const width = box.offsetWidth;
  const height = box.offsetHeight;
  const rect = btn.getBoundingClientRect();
  // Vertical: open upward with a small gap; never above the top margin and
  // never past the bottom margin (short windows fall back to covering the
  // icon, which is harmless — the popover sits on top).
  let top = rect.top - height - 8;
  top = Math.max(margin, Math.min(top, window.innerHeight - margin - height));
  // Horizontal: the popover's leading edge aligns with the icon's leading
  // edge and it extends inward toward the main content area.
  let left = state.lang === "fa" ? rect.right - width : rect.left;
  left = Math.max(margin, Math.min(left, window.innerWidth - margin - width));
  box.style.left = left + "px";
  box.style.top = top + "px";
}

/* Translate the updater's stable error strings. */
function mapUpdateError(err) {
  const text = String(err || "");
  if (text === "cancelled") return t("update.cancelled", "The download was cancelled.");
  if (text === "install") return t("update.installFailed", "The update could not be installed.");
  if (text.indexOf("checksum verification failed") !== -1)
    return t("update.checksumFail", "Checksum verification failed.");
  if (text.indexOf("checksum unavailable") !== -1)
    return t("update.checksumMissing", "Checksum not available.");
  if (text.indexOf("installer not verified") !== -1)
    return t("update.installFailed", "The update could not be installed.");
  return t("update.downloadFailed", "The update could not be downloaded.");
}

function appVersionDisplay() {
  return window.__maildaanVersion || "";
}

function renderUpdatePopover() {
  const box = $("updatePopover");
  if (!box) return;
  const u = state.update;
  const head = '<div class="upd-head"><span class="upd-title">' +
    esc(t("nav.updates", "Updates")) + "</span></div>";
  const actions = (buttons) => '<div class="upd-actions">' + buttons + "</div>";
  const btn = (id, label, primary, danger) =>
    '<button class="btn small' + (primary ? " btn-primary" : "") +
      (danger ? " btn-danger" : "") + '" id="' + id + '">' + esc(label) + "</button>";
  let body = "";
  let footer = "";
  switch (u.status) {
    case UPDATE.CHECKING:
      body = '<div class="upd-message"><span class="upd-spinner"></span>' +
        '<span>' + esc(t("update.checking", "Checking…")) + "</span></div>";
      break;
    case UPDATE.UPTODATE:
      body = '<div class="upd-message">' + icon("check") +
        '<span class="upd-ok">' +
        esc(t("update.upToDateBody", "You are running the latest version of MailDaan.")) +
        "</span></div>" +
        '<p class="upd-version" style="margin-top:8px">' +
        esc(t("update.currentVersion", "Current version")) + ": " +
        esc(appVersionDisplay()) + "</p>";
      footer = actions(btn("updRetry", t("update.retry", "Check Again")) +
        btn("updClose", t("common.close", "Close")));
      break;
    case UPDATE.AVAILABLE:
      body = '<p class="upd-version">' +
        esc(t("update.newVersion", "Version {version} is available.")
          .replace("{version}", u.version || "")) + "</p>" +
        (u.notes ? '<div class="upd-notes">' + esc(u.notes) + "</div>" : "");
      footer = actions(btn("updDownload", t("update.download", "Download Update"), true) +
        btn("updClose", t("common.close", "Close")));
      break;
    case UPDATE.DOWNLOADING:
      body = '<div class="upd-message"><span class="upd-spinner"></span>' +
        '<span>' + esc(t("update.downloading", "Downloading…")) + "</span></div>" +
        '<div class="progress-block" style="margin:10px 0 0">' +
        '<div class="progress-head"><span class="pct">' + toDigits(u.percent || 0) +
        '%</span></div>' +
        '<div class="progress-track"><div class="progress-fill" style="width:' +
        (u.percent || 0) + '%"></div></div>' +
        "</div>";
      footer = actions(btn("updCancel", t("update.cancel", "Cancel"), false, true));
      break;
    case UPDATE.READY:
      body = '<div class="upd-message">' + icon("check") +
        '<span class="upd-ok">' + esc(t("update.verified", "Installer verified.")) +
        "</span></div>" +
        '<p class="upd-body" style="margin:6px 0 0">' +
        esc(t("update.installHint", "MailDaan will close and the verified installer will open.")) +
        "</p>";
      footer = actions(btn("updInstall", t("update.install", "Install Update"), true) +
        btn("updClose", t("common.close", "Close")));
      break;
    case UPDATE.ERROR:
      body = '<div class="upd-error">' +
        esc(u.error || t("update.error", "Update check failed.")) + "</div>";
      footer = actions(btn("updRetry", t("update.retry", "Check Again"), true));
      break;
    default:
      body = '<div class="upd-body">' +
        esc(t("update.upToDateBody", "You are running the latest version of MailDaan.")) +
        "</div>";
      footer = actions(btn("updRetry", t("update.retry", "Check Again")) +
        btn("updClose", t("common.close", "Close")));
      break;
  }
  box.innerHTML = head + '<div class="upd-body">' + body + "</div>" + footer;

  const bind = (id, fn) => {
    const el = $(id);
    if (el) el.addEventListener("click", fn);
  };
  bind("updRetry", () => updateCheck(true));
  bind("updDownload", updateDownload);
  bind("updCancel", updateCancel);
  bind("updInstall", attemptUpdateInstall);
  bind("updClose", closeUpdatePopover);
  // Re-anchor after every content change: the popover's height depends on
  // its state and must stay fully inside the window.
  placeUpdatePopover();
}

/* Pull the updater's current state once: used while bootstrapping so a
   release the backend already knows — restored from the persisted cache or
   just found by the immediate background check — lights the sidebar badge
   without waiting for anything. */
async function loadUpdateState() {
  try {
    applyBackgroundUpdateState(await api().getUpdateState());
  } catch (e) {
    /* harmless: the next check or opening the popover refreshes the state */
  }
}

/* Apply an update state that arrived from the background: the startup pull
   or a push from the backend after an automatic check. An active download,
   a verified installer or an installation in progress always wins, so a
   background response can never overwrite what the user is watching. */
function applyBackgroundUpdateState(res) {
  if (!res || res.error_key) return;
  const u = state.update;
  // An in-progress state always wins: an active download, a verified
  // installer, an installation in progress, or a check the popover is
  // currently waiting for must never be overwritten from the background.
  if (u.status === UPDATE.DOWNLOADING || u.status === UPDATE.READY ||
      u.status === UPDATE.CHECKING || u.installing) return;
  if (res.available) {
    u.status = UPDATE.AVAILABLE;
    u.version = res.version || "";
    u.notes = res.notes || "";
    refreshUpdateChrome();
    if (u.popoverOpen) renderUpdatePopover();
    return;
  }
  if (res.offline) {
    // The check could not be completed. The last-known release stays
    // exactly in place: a network failure never clears the notification.
    return;
  }
  // A completed, validated check confirmed this build is current, so any
  // previously known availability is obsolete.
  if (u.status === UPDATE.AVAILABLE || u.version) {
    u.status = UPDATE.UPTODATE;
    u.version = "";
    u.notes = "";
    refreshUpdateChrome();
    if (u.popoverOpen) renderUpdatePopover();
  }
}

async function updateCheck(force) {
  state.update.status = UPDATE.CHECKING;
  if (state.update.popoverOpen) renderUpdatePopover();
  try {
    const res = await api().checkForUpdates(!!force);
    if (res && res.available) {
      state.update.status = UPDATE.AVAILABLE;
      state.update.version = res.version || "";
      state.update.notes = res.notes || "";
    } else if (res && res.offline) {
      state.update.status = UPDATE.ERROR;
      state.update.error = t("update.offline", "Update check unavailable (offline).");
    } else {
      state.update.status = UPDATE.UPTODATE;
      // The check confirmed no newer release exists: drop any version the
      // popover may still be showing from a previous, now obsolete check.
      state.update.version = "";
      state.update.notes = "";
    }
  } catch (e) {
    state.update.status = UPDATE.ERROR;
    state.update.error = t("update.error", "Update check failed.");
  }
  refreshUpdateChrome();
  if (state.update.popoverOpen) renderUpdatePopover();
}

async function updateDownload() {
  state.update.status = UPDATE.DOWNLOADING;
  state.update.percent = 0;
  state.update.installPrompted = false;
  refreshUpdateChrome();
  if (state.update.popoverOpen) renderUpdatePopover();
  let res = null;
  try {
    res = await api().startUpdateDownload();
  } catch (e) {
    res = { error: "download" };
  }
  if (res && res.error) {
    state.update.status = UPDATE.ERROR;
    state.update.error = mapUpdateError(res.error);
    refreshUpdateChrome();
    if (state.update.popoverOpen) renderUpdatePopover();
    else toast("<div>" + esc(state.update.error) + "</div>", "error");
    return;
  }
  pollUpdateProgress();
}

async function updateCancel() {
  try {
    await api().cancelUpdateDownload();
  } catch (e) {
    toast("<div>" + esc(t("update.downloadFailed",
      "The update could not be downloaded.")) + "</div>", "error");
  }
  // The polling loop observes the cancellation and renders the final state.
}

/* One-shot state check used when the popover opens, so an already running
   or completed download is picked up without waiting for the next poll. */
async function refreshUpdateProgress() {
  const res = await api().updateDownloadProgress();
  if (!res || res.error_key) return;
  if (res.path_ready) {
    if (state.update.status !== UPDATE.READY) {
      state.update.status = UPDATE.READY;
      state.update.percent = 100;
      refreshUpdateChrome();
      if (state.update.popoverOpen) renderUpdatePopover();
      promptInstallUpdate();
    }
    return;
  }
  if (res.running) {
    if (state.update.status !== UPDATE.DOWNLOADING) {
      state.update.status = UPDATE.DOWNLOADING;
      state.update.percent = res.percent || 0;
      refreshUpdateChrome();
      if (state.update.popoverOpen) renderUpdatePopover();
    }
    pollUpdateProgress();
    return;
  }
  if (res.error && state.update.status !== UPDATE.ERROR) {
    state.update.status = UPDATE.ERROR;
    state.update.error = mapUpdateError(res.error);
    refreshUpdateChrome();
    if (state.update.popoverOpen) renderUpdatePopover();
  }
}

let updatePollTimer = null;
async function pollUpdateProgress() {
  if (updatePollTimer) clearTimeout(updatePollTimer);
  const res = await api().updateDownloadProgress();
  if (!res || res.error_key) {
    state.update.status = UPDATE.ERROR;
    state.update.error = t("update.downloadFailed", "The update could not be downloaded.");
    refreshUpdateChrome();
    if (state.update.popoverOpen) renderUpdatePopover();
    return;
  }
  if (res.running) {
    state.update.status = UPDATE.DOWNLOADING;
    state.update.percent = res.percent || 0;
    refreshUpdateChrome();
    if (state.update.popoverOpen) renderUpdatePopover();
    updatePollTimer = setTimeout(pollUpdateProgress, 800);
    return;
  }
  if (res.path_ready) {
    const wasReady = state.update.status === UPDATE.READY;
    state.update.status = UPDATE.READY;
    state.update.percent = 100;
    refreshUpdateChrome();
    if (state.update.popoverOpen) renderUpdatePopover();
    if (!wasReady) promptInstallUpdate();
    return;
  }
  if (res.error) {
    state.update.status = UPDATE.ERROR;
    state.update.error = mapUpdateError(res.error);
    refreshUpdateChrome();
    if (state.update.popoverOpen) renderUpdatePopover();
    else toast("<div>" + esc(state.update.error) + "</div>", "error");
  }
}

/* After the download has finished and the SHA-256 checksum has been
   verified, the user is asked explicitly — the update is never installed
   automatically. "Install now" checks that no synchronization is running
   first; "Remind me later" keeps the verified installer cached and the icon
   in its ready state, so the user can install from the popover later. */
function promptInstallUpdate() {
  if (state.update.installPrompted) return;
  state.update.installPrompted = true;
  showModal(
    t("update.readyTitle", "Update Ready"),
    '<p style="margin:0">' + esc(t("update.readyBody",
      "The update has been downloaded and its checksum verified. Would you like to install it now?")) + "</p>",
    [
      { label: t("update.remindLater", "Remind Me Later") },
      {
        label: t("update.installNow", "Install Now"), primary: true,
        onClick: () => attemptUpdateInstall()
      }
    ]
  );
}

async function attemptUpdateInstall() {
  // Never hand off to the installer twice: a second click (double click,
  // popover + modal, or a retry while the elevation prompt is up) must not
  // launch a second installer. The backend carries the same guard.
  if (state.update.installing) return;
  state.update.installing = true;
  // Immediate, honest feedback BEFORE any blocking backend call: the moment
  // the user confirms, the application is visibly updating. Everything the
  // app does from here on is milliseconds of preparation, but the user must
  // never watch a frozen window while waiting for the installer to appear.
  showUpdateInstallOverlay();
  if (state.update.popoverOpen) closeUpdatePopover();
  // An active email backup must never be interrupted: verify with the
  // backend that no synchronization is running before anything is closed.
  let syncRunning = false;
  try {
    const s = await api().getSyncProgress();
    syncRunning = !!(s && s.running);
  } catch (e) {
    syncRunning = false;
  }
  if (syncRunning) {
    state.update.installing = false;
    hideUpdateInstallOverlay();
    showUpdateSyncBlocked();
    return;
  }
  runInstall();
}

function showUpdateSyncBlocked() {
  showModal(
    t("update.syncBlockedTitle", "Synchronization in progress"),
    '<p style="margin:0">' + esc(t("update.syncBlockedBody",
      "The update cannot be installed while an email synchronization is running, because MailDaan must close to apply it. Cancel the synchronization first, or install the update later.")) + "</p>",
    [
      { label: t("update.remindLater", "Remind Me Later"), primary: true },
      {
        label: t("update.cancelSyncAndInstall", "Cancel Sync & Install"), danger: true,
        onClick: () => cancelSyncThenInstall()
      }
    ]
  );
}

async function cancelSyncThenInstall() {
  await api().cancelSync();
  infoModal(t("update.syncBlockedTitle", "Synchronization in progress"),
    t("update.cancellingSync",
      "Cancelling the synchronization… The verified update will be installed as soon as it is safe."));
  const deadline = Date.now() + 90000;
  const settle = () => {
    // The engine flags the run as finished slightly before its thread
    // exits; give it a moment so the backend's install gate stays open.
    hideModal();
    runInstall();
  };
  const wait = async () => {
    try {
      const s = await api().getSyncProgress();
      if (s && s.running && Date.now() < deadline) {
        setTimeout(wait, 500);
        return;
      }
    } catch (e) { /* fall through and try once */ }
    if (Date.now() >= deadline) {
      hideModal();
      toast("<div>" + esc(t("update.cancelFailed",
        "The synchronization is still running. The update stays ready — install it after the synchronization finishes.")) + "</div>", "error");
      state.update.status = UPDATE.READY;
      refreshUpdateChrome();
      return;
    }
    setTimeout(settle, 700);
  };
  setTimeout(wait, 500);
}

async function runInstall() {
  // Both entry points (the ready-modal and the cancel-sync-then-install
  // path) funnel through here; make sure the progress overlay is up and
  // mark the hand-off stage. The stage only ever describes what the app is
  // genuinely doing — no simulated installer progress is shown.
  if (!state.update.installing) state.update.installing = true;
  showUpdateInstallOverlay();
  setUpdateStage("update.stageLaunching", "Launching the installer…");
  let res = null;
  try {
    res = await api().installUpdate();
  } catch (e) {
    res = { error: "install" };
  }
  // On success the application exits and the installer takes over; the
  // overlay stays on the last honest stage until the window disappears.
  if (res && (res.error || res.error_key)) {
    state.update.installing = false;
    hideUpdateInstallOverlay();
    // The backend refuses to interrupt an active synchronization — never
    // an automatic cancellation. Offer the same choice as before.
    if (res.error_key === "update.syncRunning") {
      showUpdateSyncBlocked();
      return;
    }
    state.update.status = UPDATE.ERROR;
    state.update.error = res.error_key
      ? t(res.error_key, res.error_key)
      : mapUpdateError(res.error);
    refreshUpdateChrome();
    if (state.update.popoverOpen) renderUpdatePopover();
    else toast("<div>" + esc(state.update.error) + "</div>", "error");
  }
}

/* Full-application overlay shown from the moment the user confirms the
   install. It states the target version, explains that MailDaan will close
   and reopen by itself, and carries one honest stage line. The spinner is
   indeterminate on purpose: the application is preparing a hand-off, not
   running an installation, so no percentage is ever implied. */
function showUpdateInstallOverlay() {
  const version = String(state.update.version || "").replace(/^v/i, "");
  $("updOvTitle").textContent = t("update.progressTitle", "Updating MailDaan");
  $("updOvVersion").textContent = version
    ? t("update.versionLabel", "MailDaan {version}").replace("{version}", version)
    : "";
  $("updOvBody").textContent = t("update.progressBody",
    "Preparing the installation. MailDaan will close and reopen automatically to complete the update.");
  setUpdateStage("update.stagePreparing", "Preparing the installation…");
  $("updateOverlay").classList.remove("hidden");
}

function setUpdateStage(key, fallback) {
  const node = $("updOvStage");
  if (node) node.textContent = t(key, fallback);
}

function hideUpdateInstallOverlay() {
  $("updateOverlay").classList.add("hidden");
}

async function loadSettingsForms() {
  const s = state;
  $("settingsLang").value = s.lang;
  $("settingsTheme").value = s.theme;
  const sel = $("settingsAccount");
  sel.innerHTML = "";
  for (const a of s.accounts) {
    const opt = document.createElement("option");
    opt.value = a.id;
    opt.textContent = a.display_name ? a.display_name + " (" + a.email + ")" : a.email;
    sel.appendChild(opt);
  }
  if (s.accounts.length) {
    sel.value = s.activeAccountId || s.accounts[0].id;
    fillAccountSettingsForm(sel.value);
  }
  renderAppPasswordCard();
}

function fillAccountSettingsForm(accountId) {
  const a = state.accounts.find((x) => x.id === accountId);
  if (!a) return;
  $("setDisplayName").value = a.display_name || "";
  $("setUser").value = a.email || "";
  $("setHost").value = a.imap_host || "";
  $("setPort").value = a.imap_port || 993;
  $("setError").classList.add("hidden");
}

function bindSettingsForms() {
  $("settingsAccount").addEventListener("change", (e) => fillAccountSettingsForm(e.target.value));

  $("btnSaveAppSettings").addEventListener("click", async () => {
    const lang = $("settingsLang").value;
    const theme = $("settingsTheme").value;
    if (theme !== state.theme) {
      applyTheme(theme);
      await api().setTheme(theme);
    }
    if (lang !== state.lang) {
      await api().setLanguage(lang);
      await applyLanguage(lang);
    }
    infoModal(t("settings.saved", "Saved"), t("settings.saved", "Saved"));
  });

  $("accountSettingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $("setError");
    const port = Number($("setPort").value);
    if (!$("setHost").value.trim() || !$("setUser").value.trim())
      return err.textContent = t("config.fillAllFields", "Fill all fields"), err.classList.remove("hidden");
    if (!(port >= 1 && port <= 65535))
      return err.textContent = t("config.invalidPort", "Invalid port"), err.classList.remove("hidden");
    err.classList.add("hidden");
    const id = $("settingsAccount").value;
    const res = await api().updateAccount(id, $("setDisplayName").value.trim(),
      $("setUser").value.trim(), $("setHost").value.trim(), port);
    if (res && (res.error_key || res.error)) { reportError(res); return; }
    state.accounts = await api().getAccounts();
    renderAccounts();
    toast(esc(t("settings.saved", "Settings saved.")), "success");
  });

  $("btnCancelAccountSettings").addEventListener("click", () => goArchive());

  $("btnRemoveAccount").addEventListener("click", () => {
    const sel = $("settingsAccount");
    const account = state.accounts.find((a) => a.id === sel.value);
    if (!account) return;
    const name = account.display_name || account.email;
    const afterRemove = async (res, keepMessageKey) => {
      if (res && res.error_key) { reportError(res); return; }
      state.accounts = await api().getAccounts();
      state.activeAccountId = state.accounts.length ? state.accounts[0].id : null;
      resetSelection();
      renderAccounts();
      if (keepMessageKey) {
        toast(esc(t(keepMessageKey, "")).replace("{account}", "<b>" + esc(name) + "</b>"),
          "success");
      }
      if (!state.accounts.length) { openAccountForm("first"); return; }
      loadSettingsForms();
      goArchive();
    };
    showModal(
      t("accounts.removeTitle", "Remove Account"),
      '<p style="margin:0 0 12px">' +
        esc(t("accounts.removeChoose",
          "Choose what happens to the local archive of {account}:"))
          .replace("{account}", "<b>" + esc(name) + "</b>") + "</p>" +
      '<div class="remove-opt">' +
        '<span class="remove-opt-label">' + esc(t("accounts.remove", "Remove Account")) + "</span>" +
        '<span class="remove-opt-desc">' +
          esc(t("accounts.removeKeepDesc",
            "The account disappears from MailDaan, but its local archive (database, .eml files and attachments) stays on this computer. It is reattached automatically when you add this mailbox again.")) +
        "</span>" +
      "</div>" +
      '<div class="remove-opt danger">' +
        '<span class="remove-opt-label">' +
          esc(t("accounts.removeFull", "Remove Account and All Local Data")) + "</span>" +
        '<span class="remove-opt-desc">' +
          esc(t("accounts.removeFullDesc",
            "Additionally deletes this account’s local archive from this computer: SQLite database, .eml files, attachments and synchronization checkpoints. Nothing on the mail server is ever deleted.")) +
        "</span>" +
      "</div>",
      [
        { label: t("common.cancel", "Cancel"), primary: true },
        {
          label: t("accounts.remove", "Remove Account"), onClick: async () => {
            await afterRemove(await api().removeAccount(account.id, false),
              "accounts.removeKept");
          }
        },
        {
          label: t("accounts.removeFull", "Remove Account and All Local Data"), danger: true,
          keepOpen: true, onClick: () => {
            // Destructive action: a second confirmation names the account
            // and states plainly that local data cannot be recovered.
            showModal(
              t("accounts.removeFullTitle", "Delete Local Data"),
              esc(t("accounts.removeFullConfirm",
                  "Permanently delete the local archive of {account}? Its database, .eml files and attachments are removed from this computer and cannot be recovered without a separate backup. The messages on the mail server are not affected."))
                .replace("{account}", "<b>" + esc(name) + "</b>"),
              [
                { label: t("common.cancel", "Cancel"), primary: true },
                {
                  label: t("accounts.removeFullConfirmAction", "Delete Permanently"),
                  danger: true, onClick: async () => {
                    await afterRemove(await api().removeAccount(account.id, true),
                      "accounts.removedData");
                  }
                }
              ]);
          }
        }
      ]);
  });
}

/* --------------------------------------------------- application lock screen */

function bindEyeToggles() {
  document.querySelectorAll(".eye-toggle").forEach((btn) => {
    if (btn.dataset.bound) return;
    btn.dataset.bound = "1";
    btn.addEventListener("click", () => {
      const input = document.getElementById(btn.getAttribute("data-target"));
      if (!input) return;
      const show = input.getAttribute("type") === "password";
      input.setAttribute("type", show ? "text" : "password");
      btn.querySelector("use").setAttribute("href", show ? "#i-eye-off" : "#i-eye");
      btn.title = t(show ? "lock.hidePassword" : "lock.showPassword", btn.title);
    });
  });
}

async function submitUnlock(e) {
  e.preventDefault();
  const err = $("lockError");
  const input = $("lockPassword");
  const btn = $("lockUnlock");
  btn.disabled = true;
  const res = await api().unlock(input.value);
  btn.disabled = false;
  if (res && res.ok) {
    err.classList.add("hidden");
    input.value = "";
    finishBoot();
    return;
  }
  err.textContent = t("lock.invalidPassword", "The application password is incorrect.");
  err.classList.remove("hidden");
  input.value = "";
  input.focus();
}

function showLock() {
  applyTranslations();
  bindEyeToggles();
  $("lockError").classList.add("hidden");
  $("lockPassword").value = "";
  show("lock", { chrome: false });
  setTimeout(() => $("lockPassword").focus(), 50);
}

/* --------------------------------------------- application password settings */

const COMMON_PASSWORDS = [
  "password", "password1", "passw0rd", "12345678", "123456789", "qwerty",
  "qwerty123", "letmein", "welcome", "welcome1", "admin", "admin123",
  "iloveyou", "monkey", "dragon", "11111111", "12341234", "abc12345",
  "maildaan", "maildaan123", "maildaan1",
];

function passwordStrength(pw) {
  /* Lightweight locally-computed estimator (guidance, not validation).
     Rewards length and variety without demanding arbitrary character
     categories, and penalizes common passwords and predictable patterns. */
  if (!pw) return { level: "", score: 0 };
  let score = 0;
  if (pw.length >= 8) score++;
  if (pw.length >= 12) score++;
  const variety = [/[a-z]/, /[A-Z]/, /[0-9]/, /[^a-zA-Z0-9]/]
    .filter((re) => re.test(pw)).length;
  if (variety >= 2) score++;
  if (variety >= 3 && pw.length >= 10) score++;
  const low = pw.toLowerCase();
  if (COMMON_PASSWORDS.indexOf(low) !== -1) score = 0;
  if (/(.)\1\1/.test(pw)) score--;                                    // repeats
  if (/(?:0123|1234|2345|3456|4567|5678|6789|abcd|bcde|qwerty|asdf|zxcv)/i.test(low))
    score--;                                                          // sequences
  const account = activeAccount();
  const key = account && (account.email || "").split("@")[0].toLowerCase();
  if (key && key.length >= 4 && low.indexOf(key) !== -1) score = Math.min(score, 1);
  if (low.indexOf("maildaan") !== -1) score = Math.min(score, 1);
  const level = score <= 1 ? "weak" : score === 2 ? "medium" : "strong";
  return { level: level, score: Math.max(0, score) };
}

function updatePasswordMeter() {
  const pw = $("appPwNew").value || "";
  const meter = $("pwMeter");
  const label = $("pwMeterLabel");
  const res = passwordStrength(pw);
  meter.classList.remove("weak", "medium", "strong");
  label.classList.remove("weak", "medium", "strong");
  if (!res.level) {
    label.textContent = t("lock.strength", "Password strength");
    return;
  }
  meter.classList.add(res.level);
  label.classList.add(res.level);
  label.textContent = t("lock.strength", "Password strength") + ": " +
    t("lock." + res.level, res.level);
}

function renderAppPasswordCard() {
  $("lockEnabledView").classList.toggle("hidden", !state.lockEnabled);
  $("lockDisabledView").classList.toggle("hidden", state.lockEnabled);
  hideAppPasswordForms();
}

function hideAppPasswordForms() {
  $("appPasswordForm").classList.add("hidden");
  $("appPwDisableForm").classList.add("hidden");
  $("appPwError").classList.add("hidden");
  $("appPwDisableError").classList.add("hidden");
}

function openAppPasswordForm(mode) {
  state.appPwMode = mode;
  $("appPwDisableForm").classList.add("hidden");
  $("appPwCurrentField").classList.toggle("hidden", mode !== "change");
  $("appPasswordForm").classList.remove("hidden");
  $("appPasswordForm").reset();
  $("pwMeter").classList.remove("weak", "medium", "strong");
  $("pwMeterLabel").textContent = t("lock.strength", "Password strength");
  $("pwMeterLabel").classList.remove("weak", "medium", "strong");
  $("appPwError").classList.add("hidden");
  $("appPwSubmit").textContent =
    t(mode === "change" ? "lock.save" : "lock.enable", "Save");
  bindEyeToggles();
  $("appPw" + (mode === "change" ? "Current" : "New")).focus();
}

function bindAppPasswordForms() {
  $("btnEnableAppPassword").addEventListener("click", () => openAppPasswordForm("enable"));
  $("btnChangeAppPassword").addEventListener("click", () => openAppPasswordForm("change"));
  $("appPwCancel").addEventListener("click", hideAppPasswordForms);
  $("appPwNew").addEventListener("input", updatePasswordMeter);

  $("btnDisableAppPassword").addEventListener("click", () => {
    $("appPasswordForm").classList.add("hidden");
    $("appPwDisableForm").classList.remove("hidden");
    $("appPwDisableForm").reset();
    $("appPwDisableError").classList.add("hidden");
    bindEyeToggles();
    $("appPwDisableCurrent").focus();
  });
  $("appPwDisableCancel").addEventListener("click", hideAppPasswordForms);

  $("appPasswordForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $("appPwError");
    const fail = (key) => { err.textContent = t(key, key); err.classList.remove("hidden"); };
    const cur = $("appPwCurrent").value;
    const pw = $("appPwNew").value;
    const confirm = $("appPwConfirm").value;
    const res = state.appPwMode === "change"
      ? await api().changeAppPassword(cur, pw, confirm)
      : await api().enableAppPassword(pw, confirm);
    if (res && res.ok) {
      state.lockEnabled = true;
      renderAppPasswordCard();
      infoModal(t("settings.saved", "Saved"), t("settings.saved", "Saved"));
      return;
    }
    if (res && res.error_key) fail(res.error_key);
    else fail("common.error");
  });

  $("appPwDisableForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $("appPwDisableError");
    const res = await api().disableAppPassword($("appPwDisableCurrent").value);
    if (res && res.ok) {
      state.lockEnabled = false;
      renderAppPasswordCard();
      infoModal(t("settings.saved", "Saved"), t("settings.saved", "Saved"));
      return;
    }
    err.textContent = res && res.error_key ? t(res.error_key, res.error_key)
      : t("common.error", "Error");
    err.classList.remove("hidden");
  });
}

/* -------------------------------------------------------------------- search */

function bindSearchAndFilters() {
  let timer = null;
  $("searchBox").addEventListener("input", (e) => {
    clearTimeout(timer);
    const value = e.target.value;
    timer = setTimeout(() => {
      state.filters.search = value;
      state.page = 1;
      resetSelection();
      clearDrill(true);   // manual browsing leaves the analytics drill scope
      if (state.view === "archive") loadMessages();
    }, 350);
  });
  $("sortSelect").addEventListener("change", (e) => {
    state.sort = e.target.value;
    if (state.view === "archive") loadMessages();
  });
  $("btnSelectMessages").addEventListener("click", () => {
    state.selection.mode = !state.selection.mode;
    if (state.selection.mode && state.selection.scope !== selectionScopeKey()) {
      resetSelection();
      state.selection.mode = true;
    }
    if (state.selection.mode) {
      toast(esc(t("list.selectHint",
        "Click or Ctrl-click to select, Shift-click for a range. Select All covers the messages currently shown.")), "info");
    }
    loadMessages();
  });
  $("btnFilters").addEventListener("click", () => {
    $("filterPanel").classList.toggle("hidden");
  });
  $("btnSaveSearch").addEventListener("click", () => {
    if (!state.accounts.length) return;
    openSaveSearchModal();
  });
  $("btnApplyFilters").addEventListener("click", () => {
    state.filters.party = $("filterParty").value.trim();
    state.filters.folder_id = $("filterFolder").value ? Number($("filterFolder").value) : null;
    state.page = 1;
    resetSelection();
    clearDrill(true);
    loadFolders();
    loadMessages();
  });
  $("btnResetFilters").addEventListener("click", () => {
    $("filterFrom").value = "";
    $("filterTo").value = "";
    $("filterParty").value = "";
    $("filterFolder").value = "";
    state.filters = { search: "", folder_id: null, date_from: null, date_to: null, party: "" };
    $("searchBox").value = "";
    state.page = 1;
    resetSelection();
    clearDrill(true);
    // Reset retires the organization filters and any executed saved search
    // too: the message list returns to the full archive.
    state.org.filter = null;
    state.org.searchOverride = null;
    state.org.activeSearchId = null;
    renderOrgSidebar();
    renderOrgFilterBar();
    loadFolders();
    loadMessages();
  });
}

/* --------------------------------------------------- topic & market insights
 *
 * One bilingual workspace over the user's own archived correspondence:
 * word and phrase frequency (one-, two- and three-word terms, Persian and
 * English side by side), user-defined topics (included/excluded keywords
 * and phrases, ANY/ALL matching, subject/body/both), per-topic statistics
 * with timeline and period comparison, the topic's contacts, email domains
 * and the organizations explicitly associated with them, comparative
 * analysis with the exact overlap, exact drill-down into the matching
 * messages, and bilingual Excel reports.
 *
 * Every figure comes from the backend's term index and its SQL
 * aggregations (topics.py); this layer only presents results and manages
 * the local topic definitions — the only writable part, which never
 * touches a message, a contact or an attachment record. The workspace
 * mirrors the analytics one on purpose: the same KPI cards, the same
 * drill-down channel (the archive drill bar is shared — a drill opened
 * here returns here), the same chart tooling and the same honesty rules:
 * occurrences are never presented as message counts, topics are never
 * additive, and nothing here is a claim about a verified market, demand,
 * sentiment or intent.
 */

function tpState() {
  if (!state.topics) {
    state.topics = {
      tab: "topics", range: "all", dateFrom: "", dateTo: "",
      direction: "both", includeDrafts: false,
      topics: [],            // stored topic definitions
      current: null,         // topic id of the open topic stats
      payload: null,         // topic stats payload of the open topic
      terms: null,           // term-frequency payload
      comparePick: {},       // topic id -> selected for comparison
      compare: null,         // comparison payload
      seq: 0, loading: false, stale: false,
      charts: {},            // echarts instances by container id
      cardDrills: {},        // KPI card id -> { drill, drillKey, drillParam }
      rowDrills: {},         // row id -> drill filters
      poll: null,            // extraction polling timer
      pollErrorShown: false,
    };
  }
  return state.topics;
}
function tpKey(key, fallback) { return t("topics." + key, fallback); }

function markTopicsStale() {
  const tp = state.topics;
  if (!tp) return;                 // workspace never opened: nothing cached
  tp.stale = true;
  if (state.view !== "topics") return;
  goTopics();
}

// The shared toolbar options of every topics request (the analytics
// semantics: range + custom days resolve backend-side, so a topic figure
// and the analytics figure of the same period cover the same local days).
function tpOptions() {
  const tp = tpState();
  return {
    lang: state.lang,
    range: tp.range,
    date_from: tp.dateFrom,
    date_to: tp.dateTo,
    direction: tp.direction,
    include_drafts: tp.includeDrafts,
    granularity: "auto",
    limit: 10,
  };
}

function syncTopicsToolbar() {
  const tp = tpState();
  document.querySelectorAll("[data-tp-tab]").forEach((btn) => {
    const on = btn.getAttribute("data-tp-tab") === tp.tab;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  });
  $("tpRange").value = tp.range;
  $("tpDateFrom").value = tp.dateFrom;
  $("tpDateTo").value = tp.dateTo;
  $("tpDirection").value = tp.direction;
  $("tpDrafts").checked = tp.includeDrafts;
  const custom = tp.range === "custom";
  $("tpDateFrom").disabled = !custom;
  $("tpDateTo").disabled = !custom;
  $("tpExport").disabled = !(tp.topics || []).length;
}

function goTopics() {
  const tp = tpState();
  // The analytics/contacts thread pollers would keep polling with no view
  // to refresh: they are stopped here and resumed by their own entries.
  const an = state.analytics;
  if (an && an.threadsPoll) { clearTimeout(an.threadsPoll); an.threadsPoll = null; }
  const co = state.contacts;
  if (co && co.threadsPoll) { clearTimeout(co.threadsPoll); co.threadsPoll = null; }
  show("topics");
  syncTopicsToolbar();
  // The index panel always reflects the active account's coverage.
  pollTopicsStatus();
  if (!tp.topics.length) {
    loadTopicsList();
    return;
  }
  renderTopicBar();
  if (tp.tab === "terms") {
    if (tp.stale || !tp.terms) loadTopicsTerms(); else renderTopicTerms(tp.terms);
  } else if (tp.tab === "compare") {
    renderComparePick();
    if (tp.compare) renderTopicsCompare(tp.compare);
  } else {
    if (tp.stale || !tp.payload) {
      if (tp.current) loadTopicStats(tp.current);
    } else if (tp.payload) {
      renderTopicStats(tp.payload);
    }
  }
}

/* ------------------------------------------------------------- topic list */

async function loadTopicsList() {
  const tp = tpState();
  let res = null;
  try {
    res = await api().topicsList();
  } catch (e) { res = { error_key: "topics.failed" }; }
  if (!res || res.error_key) { if (res) reportError(res); return; }
  tp.topics = res.topics || [];
  // The open topic may have vanished (deleted elsewhere): fall back to the
  // first topic, or the empty state.
  if (tp.current && !tp.topics.some((x) => x.id === tp.current)) tp.current = null;
  if (!tp.current && tp.topics.length) tp.current = tp.topics[0].id;
  tp.stale = false;
  renderTopicBar();
  syncTopicsToolbar();
  if (tp.tab === "terms") loadTopicsTerms();
  else if (tp.tab === "compare") { renderComparePick(); }
  else if (tp.current) loadTopicStats(tp.current);
  else renderTopicStats(null);
}

function renderTopicBar() {
  const tp = tpState();
  const bar = $("tpTopicBar");
  const topics = tp.topics || [];
  if (!topics.length) {
    bar.innerHTML = '<div class="tp-empty-topics">' +
      esc(tpKey("noTopics", "No topics yet. Create one to analyze its correspondence.")) +
      "</div>";
    return;
  }
  bar.innerHTML = topics.map((topic) => {
    const on = topic.id === tp.current;
    // The badge is the definition-level total (every matching archived
    // message, drafts included), while the workspace figures apply the
    // toolbar window — the two are reported apart on purpose, so the
    // tooltip states what the badge counts.
    const badge = tpKey("chipCount",
      "{count} matching messages (every archived message counted, drafts included)")
      .replace("{count}", anNum(topic.messages || 0));
    return '<button type="button" class="tp-chip' + (on ? " active" : "") +
      '" data-tp-topic="' + topic.id + '" title="' + esc(topic.name) +
      " · " + esc(badge) + '">' +
      esc(topic.name) +
      ' <span class="tp-chip-count">' + anNum(topic.messages || 0) + "</span>" +
      "</button>";
  }).join("") +
    '<button type="button" class="tp-chip tp-chip-add" id="tpChipAdd">' +
      '<span class="tp-plus">+</span> ' + esc(tpKey("newTopic", "New topic")) +
    "</button>";
}

/* ------------------------------------------------------------- topic stats */

async function loadTopicStats(topicId) {
  const tp = tpState();
  if (!activeAccount()) { renderTopicStats(null); return; }
  const seq = ++tp.seq;
  tp.loading = true;
  tp.current = topicId;
  renderTopicStatsLoading(topicId);
  const options = Object.assign({ id: topicId }, tpOptions());
  let res = null;
  try {
    res = await api().topicStats(JSON.stringify(options));
  } catch (e) { res = { error_key: "topics.failed" }; }
  if (seq !== tp.seq) return;            // superseded by a newer request
  tp.loading = false;
  if (!res || res.error_key) {
    if (res) reportError(res);
    renderTopicStats(null);
    return;
  }
  tp.payload = res;
  tp.stale = false;
  if (state.view === "topics" && tp.tab === "topics") renderTopicStats(res);
}

function renderTopicStatsLoading(topicId) {
  const topic = (tpState().topics || []).find((x) => x.id === topicId);
  $("tpTopicContent").innerHTML =
    '<div class="card tp-loading">' +
      '<h2 class="card-title">' + esc(topic ? topic.name : "") + "</h2>" +
      '<p class="muted">' + esc(tpKey("computing", "Analyzing the topic's correspondence…")) +
      "</p></div>";
}

function tpDefinition(topic) {
  // Included/excluded keywords grouped the way the editor shows them.
  const kws = topic.keywords || [];
  const chip = (k) => '<span class="tp-kw">' + esc(k.value_raw || k.value || "") + "</span>";
  const include = kws.filter((k) => k.mode === "include").map(chip).join("");
  const exclude = kws.filter((k) => k.mode === "exclude").map(chip).join("");
  const match = topic.match_mode === "all"
    ? tpKey("matchAll", "ALL") : tpKey("matchAny", "ANY");
  const sources = {
    subject: tpKey("sourceSubject", "Subject"),
    body: tpKey("sourceBody", "Body"),
  }[topic.sources] || tpKey("sourceBoth", "Subject and body");
  return '<div class="card tp-definition">' +
    '<div class="tp-def-head">' +
      '<h2 class="card-title">' + esc(topic.name || "") + "</h2>" +
      '<div class="tp-def-actions">' +
        '<button class="btn small" data-tp-edit="' + topic.id + '">' +
          '<svg class="ic"><use href="#i-edit"/></svg><span>' +
          esc(tpKey("editTopic", "Edit")) + "</span></button>" +
        '<button class="btn btn-danger small" data-tp-delete="' + topic.id + '">' +
          '<svg class="ic"><use href="#i-x"/></svg><span>' +
          esc(tpKey("deleteTopic", "Delete")) + "</span></button>" +
      "</div></div>" +
    '<div class="tp-def-row"><span class="tp-def-label">' +
      esc(tpKey("matching", "Matching")) + '</span><span class="tp-def-tags">' +
      '<span class="tp-tag">' + esc(match) + "</span>" +
      '<span class="tp-tag">' + esc(sources) + "</span></span></div>" +
    '<div class="tp-def-row"><span class="tp-def-label">' +
      esc(tpKey("included", "Included")) + '</span><span class="tp-def-tags">' +
      (include || '<span class="muted">' + esc(tpKey("none", "None")) + "</span>") +
      "</span></div>" +
    (exclude ? '<div class="tp-def-row"><span class="tp-def-label">' +
      esc(tpKey("excluded", "Excluded")) + '</span><span class="tp-def-tags tp-def-exclude">' +
      exclude + "</span></div>" : "") +
    (topic.note ? '<div class="tp-def-row"><span class="tp-def-label">' +
      esc(tpKey("note", "Note")) + '</span><span>' + esc(topic.note) + "</span></div>" : "") +
    "</div>";
}

function tpKpiCards(p) {
  const k = p.kpis || {};
  const topic = p.topic || {};
  const scope = p.scope || {};
  const tp = tpState();
  // One drill-down per figure: the exact message set behind the number,
  // carrying the topic's window so the archive needs no second exploration.
  const base = { topic_id: topic.id };
  const cards = [
    { label: tpKey("kMessages", "Matching messages"), value: k.total,
      sub: scope.include_drafts ? tpKey("draftsIncluded", "Drafts included")
                                : tpKey("draftsExcluded", "Drafts excluded"),
      drill: base, drillKey: "drillTopicMessages", drillParam: topic.name },
    { label: tpKey("kIncoming", "Incoming"), value: k.incoming,
      drill: Object.assign({ direction: "incoming" }, base),
      drillKey: "drillTopicIncoming", drillParam: topic.name },
    { label: tpKey("kOutgoing", "Outgoing"), value: k.outgoing,
      drill: Object.assign({ direction: "outgoing" }, base),
      drillKey: "drillTopicOutgoing", drillParam: topic.name },
    { label: tpKey("kUndated", "Undated"), value: k.undated,
      sub: tpKey("kUndatedSub", "No stored date"),
      drill: Object.assign({ undated: true }, base),
      drillKey: "drillTopicUndated", drillParam: topic.name },
    { label: tpKey("kSpan", "Correspondence span"), value: anDate(k.first_date),
      sub: tpKey("kLatest", "Latest:") + " " + anDate(k.latest_date) },
  ];
  tp.cardDrills = {};
  return '<div class="an-kpis">' + cards.map((c) => {
    // Numeric figures are grouped (and Persian-digit rendered); a
    // pre-formatted value — the correspondence span is a localized date
    // range already — passes through untouched, like the analytics
    // workspace's cards.
    const raw = c.value;
    const value = (raw === undefined || raw === null || raw === "")
      ? "—" : (typeof raw === "number" ? anNum(raw) : raw);
    if (c.drill && c.value) {
      const did = c.drillKey + ":" + topic.id;
      tp.cardDrills[did] = c;
      return '<div class="an-kpi clickable" data-did="' + did + '" title="' +
        esc(tpKey("drillTitle", "Show the matching messages")) + '">' +
        '<div class="an-kpi-label">' + esc(c.label) + "</div>" +
        '<div class="an-kpi-value">' + value + "</div>" +
        (c.sub ? '<div class="an-kpi-sub">' + esc(c.sub) + "</div>" : "") +
        "</div>";
    }
    return '<div class="an-kpi">' +
      '<div class="an-kpi-label">' + esc(c.label) + "</div>" +
      '<div class="an-kpi-value">' + value + "</div>" +
      (c.sub ? '<div class="an-kpi-sub">' + esc(c.sub) + "</div>" : "") +
      "</div>";
  }).join("") + "</div>";
}

function tpContactsTable(p) {
  const rows = p.correspondents || [];
  if (!rows.length) return "";
  const tp = tpState();
  const topic = p.topic || {};
  tp.rowDrills = tp.rowDrills || {};
  return '<div class="card tp-section-card">' +
    '<h2 class="card-title">' + esc(tpKey("topContacts", "Top contacts of the topic")) + "</h2>" +
    '<div class="table-wrap"><table class="table">' +
    "<thead><tr><th>" + esc(t("contacts.name", "Name")) + "</th><th>" +
      esc(t("contacts.email", "Email address")) + "</th><th>" +
      esc(tpKey("messages", "Messages")) + "</th><th>" +
      esc(tpKey("incoming", "Incoming")) + "</th><th>" +
      esc(tpKey("outgoing", "Outgoing")) + "</th></tr></thead><tbody>" +
    rows.map((r) => {
      const did = "tpContact:" + topic.id + ":" + r.email;
      tp.rowDrills[did] = Object.assign({ contact_email: r.email },
                                        { topic_id: topic.id });
      return '<tr data-did="' + esc(did) + '" class="clickable-row">' +
        "<td>" + esc(r.display_name || t("contacts.noName", "(no display name)")) + "</td>" +
        '<td dir="ltr">' + esc(r.email || "") + "</td>" +
        "<td>" + anNum(r.messages || 0) + "</td>" +
        "<td>" + anNum(r.incoming || 0) + "</td>" +
        "<td>" + anNum(r.outgoing || 0) + "</td></tr>";
    }).join("") + "</tbody></table></div></div>";
}

function tpDomainsTable(p) {
  const rows = p.domains || [];
  if (!rows.length) return "";
  const tp = tpState();
  const topic = p.topic || {};
  const providerLabel = t("contacts.providerPublic", "Public email provider");
  const customLabel = t("contacts.providerCustom", "Custom domain");
  const orgLabel = t("contacts.confirmedOrg", "Organization domain (directory)");
  tp.rowDrills = tp.rowDrills || {};
  return '<div class="card tp-section-card">' +
    '<h2 class="card-title">' + esc(tpKey("topDomains", "Top email domains of the topic")) + "</h2>" +
    '<div class="table-wrap"><table class="table">' +
    "<thead><tr><th>" + esc(t("contacts.domain", "Domain")) + "</th><th>" +
      esc(t("contacts.domainType", "Domain type")) + "</th><th>" +
      esc(t("contacts.uniqueCorrespondents", "Contacts")) + "</th><th>" +
      esc(tpKey("messages", "Messages")) + "</th></tr></thead><tbody>" +
    rows.map((r) => {
      const type = r.is_public_provider ? providerLabel
        : r.is_organization ? orgLabel : customLabel;
      const did = "tpDomain:" + topic.id + ":" + r.domain;
      tp.rowDrills[did] = Object.assign({ participant_domain: r.domain },
                                        { topic_id: topic.id });
      return '<tr data-did="' + esc(did) + '" class="clickable-row">' +
        '<td dir="ltr">' + esc(r.domain || "") + "</td>" +
        "<td>" + esc(type) + "</td>" +
        "<td>" + anNum(r.contacts || 0) + "</td>" +
        "<td>" + anNum(r.messages || 0) + "</td></tr>";
    }).join("") + "</tbody></table></div></div>";
}

function tpOrgsCard(p) {
  const orgs = p.organizations || [];
  const tp = tpState();
  let html = '<div class="card tp-section-card">' +
    '<h2 class="card-title">' +
      esc(tpKey("organizations", "Associated organizations")) + "</h2>";
  if (!orgs.length) {
    html += '<p class="muted">' +
      esc(tpKey("noOrganizations",
        "No organization of the Contacts & Organizations directory is explicitly associated with this topic's contacts or domains. A domain by itself is never an organization.")) +
      "</p></div>";
    return html;
  }
  html += '<p class="muted tp-org-note">' +
    esc(tpKey("organizationsNote",
      "Explicit directory associations only — never inferred. One organization appears once even when several of the topic's contacts and domains are associated with it.")) +
    "</p>" +
    '<div class="table-wrap"><table class="table">' +
    "<thead><tr><th>" + esc(tpKey("organization", "Organization")) + "</th><th>" +
      esc(tpKey("associatedContacts", "Associated contacts")) + "</th><th>" +
      esc(tpKey("associatedDomains", "Associated domains")) + "</th></tr></thead><tbody>" +
    orgs.map((o) =>
      "<tr><td>" + esc(o.name || "") + "</td>" +
      "<td>" + esc((o.contacts || []).join(", ") || "—") + "</td>" +
      '<td dir="ltr">' + esc((o.domains || []).join(", ") || "—") + "</td></tr>"
    ).join("") + "</tbody></table></div></div>";
  return html;
}

function tpComparisonBlock(p) {
  const comparison = p.comparison || {};
  if (!comparison.enabled) return "";
  const cur = comparison.current || {};
  const prev = comparison.previous || {};
  const changes = comparison.changes || {};
  const row = (label, key) => {
    const delta = (changes[key] || {}).delta;
    const percent = (changes[key] || {}).percent;
    const sign = delta > 0 ? "+" : delta < 0 ? "−" : "";
    return "<tr><td>" + esc(label) + "</td>" +
      "<td>" + anNum(prev[key] || 0) + "</td>" +
      "<td>" + anNum(cur[key] || 0) + "</td>" +
      "<td>" + (delta === undefined ? "—" : sign + anNum(Math.abs(delta))) + "</td>" +
      "<td>" + (percent === null || percent === undefined ? "—" :
        anPercent(percent, true)) + "</td></tr>";
  };
  const fmt = (period) => period && period.from
    ? esc(period.from) + " – " + esc(period.to) : "—";
  return '<div class="card tp-section-card tp-compare-card">' +
    '<h2 class="card-title">' + esc(tpKey("periodComparison", "Period comparison")) + "</h2>" +
    '<p class="muted">' +
      esc(tpKey("comparisonCurrent", "Current period:")) + " " +
      fmt(comparison.current_period) + " • " +
      esc(tpKey("comparisonPrevious", "Previous period:")) + " " +
      fmt(comparison.previous_period) + "</p>" +
    '<div class="table-wrap"><table class="table">' +
    "<thead><tr><th>" + esc(tpKey("metric", "Metric")) + "</th><th>" +
      esc(tpKey("previous", "Previous")) + "</th><th>" +
      esc(tpKey("current", "Current")) + "</th><th>" +
      esc(tpKey("change", "Change")) + "</th><th>" +
      esc(tpKey("percent", "Percent")) + "</th></tr></thead><tbody>" +
    row(tpKey("messages", "Messages"), "total") +
    row(tpKey("incoming", "Incoming"), "incoming") +
    row(tpKey("outgoing", "Outgoing"), "outgoing") +
    row(tpKey("correspondents", "Unique correspondents"), "correspondents") +
    row(tpKey("domains", "Unique domains"), "domains") +
    "</tbody></table></div></div>";
}

function tpNotes(notes) {
  const list = notes || [];
  if (!list.length) return "";
  return '<div class="tp-notes">' + list.map((note) => {
    const key = (note && note.key) || "";
    if (key === "topics.indexPending") {
      return '<p class="tp-note">' + icon("info") +
        esc(tpKey("indexPendingNote",
          "Figures cover part of the archive: {done} of {total} messages are indexed so far.")
          .replace("{done}", anNum(note.done || 0))
          .replace("{total}", anNum(note.total || 0))) + "</p>";
    }
    if (key === "topics.partialText") {
      return '<p class="tp-note">' + icon("info") +
        esc(tpKey("partialTextNote",
          "{partial} message(s) carry partial text (subject- or body-only) and {empty} have no text at all; figures are computed over what exists.")
          .replace("{partial}", anNum(note.partial || 0))
          .replace("{empty}", anNum(note.empty || 0))) + "</p>";
    }
    if (key === "topics.anyMatch") {
      return '<p class="tp-note">' + icon("info") +
        esc(tpKey("anyMatchNote",
          "ANY matching: a message belongs to this topic when it carries at least one included keyword.")) +
        "</p>";
    }
    if (key === "topics.notAdditive") {
      return '<p class="tp-note">' + icon("info") +
        esc(tpKey("notAdditiveNote",
          "Topics are not additive: one message may belong to several topics, so these totals must not be summed.")) +
        "</p>";
    }
    return '<p class="tp-note">' + icon("info") +
      esc(tpKey(key.replace(/^topics\./, ""), key)) + "</p>";
  }).join("") + "</div>";
}

function renderTopicStats(p) {
  const tp = tpState();
  const host = $("tpTopicContent");
  if (!p || !p.topic) {
    host.innerHTML =
      '<div class="card tp-empty">' +
        '<h2 class="card-title">' + esc(tpKey("topicsTitle", "Topics")) + "</h2>" +
        '<p class="muted">' + esc(tpKey("emptyHint",
          "Create a topic to follow a subject across your archive: included and excluded keywords, subject and/or body sources, and ANY or ALL matching.")) +
        "</p>" +
        '<button class="btn btn-primary" id="tpEmptyNew">' +
          '<svg class="ic"><use href="#i-plus"/></svg><span>' +
          esc(tpKey("newTopic", "New topic")) + "</span></button>" +
      "</div>";
    const btn = $("tpEmptyNew");
    if (btn) btn.addEventListener("click", () => openTopicEditor(null));
    return;
  }
  host.innerHTML =
    tpDefinition(p.topic) +
    tpNotes(p.notes) +
    tpKpiCards(p) +
    '<div class="card an-chart-card an-chart-wide">' +
      '<div class="an-chart-head"><h2 class="an-chart-title">' +
        esc(tpKey("timelineTitle", "Topic activity")) + "</h2>" +
      '<span class="an-chart-tools"><button class="btn btn-ghost small an-save-img" data-tp-chart="timeline"' +
        ' data-i18n-title="analytics.saveImage" title="Save as PNG">' +
        '<svg class="ic"><use href="#i-download"/></svg></button></span></div>' +
      '<div id="tpChartTimeline" class="an-chart an-chart-tall"></div></div>' +
    '<div class="tp-split">' +
      '<div class="card an-chart-card"><div class="an-chart-head"><h2 class="an-chart-title">' +
        esc(tpKey("directionTitle", "Direction")) + "</h2>" +
      '<span class="an-chart-tools"><button class="btn btn-ghost small an-save-img" data-tp-chart="direction"' +
        ' data-i18n-title="analytics.saveImage" title="Save as PNG">' +
        '<svg class="ic"><use href="#i-download"/></svg></button></span></div>' +
      '<div id="tpChartDirection" class="an-chart"></div></div>' +
      tpComparisonBlock(p) +
    "</div>" +
    tpContactsTable(p) +
    tpDomainsTable(p) +
    tpOrgsCard(p);
  renderTopicsTimeline(p);
  renderTopicsDirection(p);
}

/* ------------------------------------------------------------------ charts */

function tpChart(id) {
  const tp = tpState();
  const dom = $(id);
  if (!dom || !window.echarts) return null;
  let chart = tp.charts[id];
  if (chart && chart.isDisposed()) { delete tp.charts[id]; chart = null; }
  if (!chart) {
    dom.innerHTML = "";
    chart = window.echarts.init(dom, null, { renderer: "canvas" });
    tp.charts[id] = chart;
  }
  return chart;
}

function disposeTopicsCharts() {
  const tp = state.topics;
  if (!tp) return;
  for (const id of Object.keys(tp.charts)) {
    const chart = tp.charts[id];
    if (chart && !chart.isDisposed()) chart.dispose();
  }
  tp.charts = {};
}

function tpResizeCharts() {
  const tp = state.topics;
  if (!tp) return;
  for (const id of Object.keys(tp.charts)) {
    const chart = tp.charts[id];
    if (chart && !chart.isDisposed()) chart.resize();
  }
}

const TP_CHARTS = {
  timeline: { id: "tpChartTimeline", name: "topic-activity" },
  direction: { id: "tpChartDirection", name: "topic-direction" },
};

async function saveTopicsImage(key) {
  const entry = TP_CHARTS[key];
  const chart = entry && tpState().charts[entry.id];
  if (!chart || chart.isDisposed()) {
    toast("<div>" + esc(tpKey("noChart", "Nothing to save yet.")) + "</div>", "error");
    return;
  }
  try {
    const dataUrl = chart.getDataURL({ type: "png", pixelRatio: 2,
      backgroundColor: anPalette().surface });
    const res = await api().saveChartDataUrl(dataUrl, entry.name);
    if (!res) return;
    if (res.error_key || res.error) { reportError(res); return; }
    toast(esc(t("common.savedToFile", "Saved to:")) + "<br>" + esc(res.path), "success");
  } catch (e) {
    toast("<div>" + esc(tpKey("invalidImage", "The chart image could not be saved.")) +
      "</div>", "error");
  }
}

function renderTopicsTimeline(p) {
  const chart = tpChart("tpChartTimeline");
  if (!chart) return;
  const activity = p.activity || {};
  const rows = activity.rows || [];
  const g = p.granularity || "month";
  const includeDrafts = !!((p.scope || {}).include_drafts);
  if (!rows.length) {
    chart.clear();
    chart.setOption({
      textStyle: { fontFamily: AN_FONT },
      title: { text: tpKey("noActivity", "No dated messages in this topic"),
        left: "center", top: "middle", textStyle: { color: anPalette().muted,
        fontFamily: AN_FONT, fontSize: 13, fontWeight: "normal" } },
    });
    return;
  }
  const pal = anPalette();
  const names = {
    incoming: tpKey("incoming", "Incoming"),
    outgoing: tpKey("outgoing", "Outgoing"),
    draft: tpKey("drafts", "Drafts"),
  };
  const zoom = rows.length > 30;
  const topic = p.topic || {};
  chart.setOption({
    color: [pal.primary, pal.success, pal.warning],
    textStyle: { fontFamily: AN_FONT, color: pal.text, fontSize: 12 },
    tooltip: Object.assign({ trigger: "axis",
      formatter: (params) => {
        const row = rows[params[0].dataIndex];
        if (!row) return "";
        const lines = ['<div style="font-weight:700;margin-bottom:4px">' +
          esc(bucketLabel(row.bucket, g)) + "</div>"];
        lines.push(names.incoming + ": " + anNum(row.incoming));
        lines.push(names.outgoing + ": " + anNum(row.outgoing));
        if (includeDrafts) lines.push(names.draft + ": " + anNum(row.drafts || 0));
        lines.push("<b>" + tpKey("total", "Total") + ": " + anNum(row.total) + "</b>");
        return lines.join("<br>");
      } }, anTooltip(pal)),
    legend: { data: includeDrafts ? [names.incoming, names.outgoing, names.draft]
                               : [names.incoming, names.outgoing],
      top: 0, right: 6, itemWidth: 11, itemHeight: 11,
      textStyle: { color: pal.muted, fontFamily: AN_FONT, fontSize: 11.5 } },
    grid: { left: 12, right: 16, top: 30, bottom: zoom ? 42 : 14, containLabel: true },
    xAxis: { type: "category", data: rows.map((r) => bucketLabel(r.bucket, g)),
      axisLabel: Object.assign({ hideOverlap: true }, anAxisLabel(pal)),
      axisLine: { lineStyle: { color: pal.border } }, axisTick: { show: false } },
    yAxis: { type: "value", axisLabel: Object.assign({}, anAxisLabel(pal),
        { formatter: anAxisNum }),
      splitLine: { lineStyle: { color: pal.border } } },
    dataZoom: zoom ? [{
      type: "slider", bottom: 8, height: 16, start: 0, end: 100,
      borderColor: pal.border, fillerColor: pal.primary + "33",
      handleStyle: { color: pal.primary }, moveHandleSize: 14,
      labelFormatter: (value) => bucketLabel(rows[value] ? rows[value].bucket : "", g),
      textStyle: { color: pal.muted, fontFamily: AN_FONT, fontSize: 10 },
    }] : [],
    series: [
      { name: names.incoming, type: "bar", stack: "tp", barMaxWidth: 34,
        emphasis: { focus: "series" },
        itemStyle: { color: pal.primary, borderRadius: zoom ? 0 : [3, 3, 0, 0] },
        data: rows.map((r) => r.incoming) },
      { name: names.outgoing, type: "bar", stack: "tp", barMaxWidth: 34,
        emphasis: { focus: "series" },
        itemStyle: { color: pal.success, borderRadius: zoom ? 0 : [3, 3, 0, 0] },
        data: rows.map((r) => r.outgoing) },
      ...(includeDrafts ? [{
        name: names.draft, type: "bar", stack: "tp", barMaxWidth: 34,
        emphasis: { focus: "series" }, itemStyle: { color: pal.warning },
        data: rows.map((r) => r.drafts || 0) }] : []),
    ],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    const row = rows[params.dataIndex];
    if (!row) return;
    const fromTo = bucketRange(row.bucket, g);
    topicsDrill({ topic_id: topic.id, date_from: fromTo[0], date_to: fromTo[1] },
      "drillTopicBucket", bucketLabel(row.bucket, g));
  });
}

function renderTopicsDirection(p) {
  const chart = tpChart("tpChartDirection");
  if (!chart) return;
  const k = p.kpis || {};
  const rows = [
    { key: "incoming", label: tpKey("incoming", "Incoming"), value: k.incoming || 0 },
    { key: "outgoing", label: tpKey("outgoing", "Outgoing"), value: k.outgoing || 0 },
    { key: "draft", label: tpKey("drafts", "Drafts"), value: k.drafts || 0 },
  ].filter((r) => r.value > 0);
  if (!rows.length) {
    chart.clear();
    chart.setOption({
      textStyle: { fontFamily: AN_FONT },
      title: { text: tpKey("noMessages", "No messages"),
        left: "center", top: "middle", textStyle: { color: anPalette().muted,
        fontFamily: AN_FONT, fontSize: 13, fontWeight: "normal" } },
    });
    return;
  }
  const pal = anPalette();
  const colors = { incoming: pal.primary, outgoing: pal.success, draft: pal.warning };
  const topic = p.topic || {};
  const total = (k.total || 0);
  chart.setOption({
    textStyle: { fontFamily: AN_FONT, color: pal.text },
    tooltip: Object.assign({ trigger: "item",
      formatter: (params) =>
        "<div>" + esc(params.name) + ": " + anNum(params.value) +
        " (" + anPercent(total ? 100.0 * params.value / total : 0) + ")</div>" },
      anTooltip(pal)),
    legend: { bottom: 0, icon: "circle",
      textStyle: { color: pal.muted, fontFamily: AN_FONT, fontSize: 11.5 } },
    series: [{
      type: "pie", radius: ["42%", "68%"], center: ["50%", "44%"],
      avoidLabelOverlap: true,
      itemStyle: { borderColor: pal.surface, borderWidth: 2 },
      label: { color: pal.text, fontFamily: AN_FONT, fontSize: 11.5 },
      data: rows.map((r) => ({
        name: r.label, value: r.value, itemStyle: { color: colors[r.key] },
      })),
    }],
  }, true);
  chart.off("click");
  chart.on("click", (params) => {
    const row = rows.find((r) => r.label === params.name);
    if (!row) return;
    topicsDrill({ topic_id: topic.id, direction: row.key },
      "drillTopicDirection", topic.name || "");
  });
}

/* ------------------------------------------------------------------- drill */

// A drill-down from this workspace takes over the archive message list with
// the exact message set behind one figure (the topic's statistics, a
// timeline bucket, a contact or domain row), carrying the topic's window so
// the archive needs no second exploration. The shared drill bar states where
// it came from and returns here.
function topicsDrill(extra, labelKey, labelParam) {
  const tp = tpState();
  const p = tp.payload || {};
  const scope = (tp.tab === "terms" ? (tp.terms || {}) : p).scope || {};
  const filters = {};
  if (scope.date_from) filters.date_from = scope.date_from;
  if (scope.date_to) filters.date_to = scope.date_to;
  if (scope.direction && scope.direction !== "both") filters.direction = scope.direction;
  if (!scope.include_drafts) filters.exclude_drafts = true;
  Object.keys(extra || {}).forEach((k) => { filters[k] = extra[k]; });
  const an = anState();
  an.drill = { filters, labelKey, labelParam: labelParam || "", back: "topics" };
  resetArchiveControls();
  show("archive");
  loadFolders();
  loadMessages();
  renderDetailEmpty();
  renderDrillBar();
}

/* ------------------------------------------------------- word & phrase frequency */

async function loadTopicsTerms() {
  const tp = tpState();
  if (!activeAccount()) { renderTopicTerms(null); return; }
  const seq = ++tp.seq;
  let res = null;
  try {
    res = await api().topicsTerms(JSON.stringify(tpOptions()));
  } catch (e) { res = { error_key: "topics.failed" }; }
  if (seq !== tp.seq) return;
  if (!res || res.error_key) { if (res) reportError(res); renderTopicTerms(null); return; }
  tp.terms = res;
  if (state.view === "topics" && tp.tab === "terms") renderTopicTerms(res);
}

function tpTermRows(rows) {
  const tp = tpState();
  if (!rows || !rows.length) {
    return '<p class="muted tp-term-empty">' +
      esc(tpKey("noTerms", "No indexed terms in this period.")) + "</p>";
  }
  tp.rowDrills = tp.rowDrills || {};
  return '<table class="table tp-term-table"><tbody>' +
    rows.map((r) => {
      const did = "tpTerm:" + r.term;
      tp.rowDrills[did] = { topic_term: r.term };
      return '<tr data-did="' + esc(did) + '" class="clickable-row" title="' +
        esc(tpKey("termDrillTitle", "Show the messages carrying this term")) + '">' +
        '<td class="tp-term" dir="auto">' + esc(r.term) + "</td>" +
        '<td class="tp-num">' + anNum(r.occurrences) + "</td>" +
        '<td class="tp-num tp-num-msgs">' + anNum(r.messages) + "</td></tr>";
    }).join("") + "</tbody></table>";
}

function renderTopicTerms(p) {
  if (!p) {
    ["tpWords", "tpBigrams", "tpTrigrams"].forEach((id) => { $(id).innerHTML = ""; });
    $("tpTermsNote").innerHTML = "";
    return;
  }
  $("tpWords").innerHTML = tpTermRows(p.words);
  $("tpBigrams").innerHTML = tpTermRows(p.bigrams);
  $("tpTrigrams").innerHTML = tpTermRows(p.trigrams);
  const legend = '<span class="tp-legend">' +
    '<span class="tp-legend-item">' + esc(tpKey("occurrences", "Occurrences")) +
      ' <b>' + esc(tpKey("occurrencesLegend", "every occurrence counted")) + "</b></span>" +
    '<span class="tp-legend-item">' + esc(tpKey("uniqueMessages", "Messages")) +
      ' <b>' + esc(tpKey("uniqueMessagesLegend", "unique messages carrying the term")) +
      "</b></span></span>";
  $("tpTermsNote").innerHTML = legend + tpNotes(p.notes);
}

/* ------------------------------------------------------------------ compare */

function renderComparePick() {
  const tp = tpState();
  const topics = tp.topics || [];
  const host = $("tpComparePick");
  if (!topics.length) {
    host.innerHTML = '<p class="muted">' +
      esc(tpKey("noTopicsCompare", "Create at least one topic first.")) + "</p>";
    return;
  }
  host.innerHTML = topics.map((t) =>
    '<label class="tp-compare-item">' +
      '<input type="checkbox" data-tp-compare="' + t.id + '"' +
      (tp.comparePick[t.id] ? " checked" : "") + ">" +
      "<span>" + esc(t.name) + ' <small class="muted">(' +
      anNum(t.messages || 0) + ")</small></span></label>").join("");
}

async function runTopicsCompare() {
  const tp = tpState();
  if (!activeAccount()) return;
  const ids = Object.keys(tp.comparePick || {})
    .filter((k) => tp.comparePick[k])
    .map((k) => Number(k));
  if (ids.length < 2) {
    infoModal(tpKey("compare", "Compare"),
      tpKey("compareNeedTwo", "Select at least two topics to compare them."));
    return;
  }
  const seq = ++tp.seq;
  $("tpCompareContent").innerHTML = '<div class="card tp-loading"><p class="muted">' +
    esc(tpKey("comparing", "Comparing the selected topics…")) + "</p></div>";
  const options = Object.assign({ topic_ids: ids }, tpOptions());
  let res = null;
  try {
    res = await api().topicsCompare(JSON.stringify(options));
  } catch (e) { res = { error_key: "topics.failed" }; }
  if (seq !== tp.seq) return;
  if (!res || res.error_key) { if (res) reportError(res); $("tpCompareContent").innerHTML = ""; return; }
  tp.compare = res;
  if (state.view === "topics" && tp.tab === "compare") renderTopicsCompare(res);
}

function renderTopicsCompare(p) {
  const tp = tpState();
  const topics = p.topics || [];
  const overlaps = p.overlaps || [];
  if (!topics.length) { $("tpCompareContent").innerHTML = ""; return; }
  tp.rowDrills = tp.rowDrills || {};
  const totals = '<div class="card tp-section-card">' +
    '<h2 class="card-title">' + esc(tpKey("topicTotals", "Topic totals")) + "</h2>" +
    '<div class="table-wrap"><table class="table">' +
    "<thead><tr><th>" + esc(tpKey("topic", "Topic")) + "</th><th>" +
      esc(tpKey("messages", "Messages")) + "</th><th>" +
      esc(tpKey("incoming", "Incoming")) + "</th><th>" +
      esc(tpKey("outgoing", "Outgoing")) + "</th><th>" +
      esc(tpKey("firstMessage", "First message")) + "</th><th>" +
      esc(tpKey("latestMessage", "Latest message")) + "</th></tr></thead><tbody>" +
    topics.map((t) => {
      const did = "tpCompare:" + t.topic_id;
      tp.rowDrills[did] = { topic_id: t.topic_id };
      return '<tr data-did="' + esc(did) + '" class="clickable-row">' +
        "<td>" + esc(t.topic_name || "") + "</td>" +
        "<td>" + anNum(t.total || 0) + "</td>" +
        "<td>" + anNum(t.incoming || 0) + "</td>" +
        "<td>" + anNum(t.outgoing || 0) + "</td>" +
        "<td>" + esc(anDate(t.first_date)) + "</td>" +
        "<td>" + esc(anDate(t.latest_date)) + "</td></tr>";
    }).join("") + "</tbody></table></div></div>";
  const overlap = !overlaps.length ? "" :
    '<div class="card tp-section-card">' +
      '<h2 class="card-title">' + esc(tpKey("exactOverlap", "Exact overlap")) + "</h2>" +
      '<p class="muted">' + esc(tpKey("overlapNote",
        "Messages counted in both topics. Overlapping topics are not additive: the shared messages must not be added to any combined total.")) +
      "</p>" +
      '<div class="table-wrap"><table class="table">' +
      "<thead><tr><th>" + esc(tpKey("topicA", "Topic A")) + "</th><th>" +
        esc(tpKey("topicB", "Topic B")) + "</th><th>" +
        esc(tpKey("shared", "Shared messages")) + "</th></tr></thead><tbody>" +
      overlaps.map((o) => {
        const did = "tpOverlap:" + o.a + ":" + o.b;
        tp.rowDrills[did] = { topic_ids_both: [o.a, o.b] };
        return '<tr data-did="' + esc(did) + '" class="clickable-row" title="' +
          esc(tpKey("overlapDrillTitle", "Show the messages shared by both topics")) + '">' +
          "<td>" + esc(o.a_name || "") + "</td>" +
          "<td>" + esc(o.b_name || "") + "</td>" +
          "<td>" + anNum(o.messages || 0) + "</td></tr>";
      }).join("") + "</tbody></table></div></div>";
  $("tpCompareContent").innerHTML =
    tpNotes(p.notes) + totals + overlap;
}

/* ------------------------------------------------------------------ editor */

// One topic definition editor: name, ANY/ALL matching, subject/body/both
// sources, an optional note, and the included/excluded keywords and phrases
// (one per line; a multi-word line is stored as a phrase). The term index is
// definition-independent, so saving never re-indexes anything.
function openTopicEditor(topic) {
  const isNew = !topic || !topic.id;
  const name = topic ? (topic.name || "") : "";
  const note = topic ? (topic.note || "") : "";
  const matchMode = topic ? (topic.match_mode || "any") : "any";
  const sources = topic ? (topic.sources || "both") : "both";
  const kws = topic ? (topic.keywords || []) : [];
  const include = kws.filter((k) => k.mode === "include")
    .map((k) => k.value_raw || k.value || "").join("\n");
  const exclude = kws.filter((k) => k.mode === "exclude")
    .map((k) => k.value_raw || k.value || "").join("\n");
  const titleKey = isNew ? "editorTitleNew" : "editorTitleEdit";
  showModal(tpKey(titleKey, isNew ? "New topic" : "Edit topic"),
    '<div class="org-editor tp-editor">' +
      '<label class="field"><span>' + esc(tpKey("topicsName", "Name")) + "</span>" +
        '<input type="text" id="tpEdName" class="select" value="' + esc(name) +
        '" placeholder="' + esc(tpKey("namePlaceholder", "e.g. Product launch")) + '"></label>' +
      '<div class="tp-editor-row">' +
        '<label class="field"><span>' + esc(tpKey("matching", "Matching")) + "</span>" +
          '<select id="tpEdMatch" class="select">' +
            '<option value="any"' + (matchMode === "any" ? " selected" : "") + ">" +
              esc(tpKey("matchAny", "ANY — at least one included keyword")) + "</option>" +
            '<option value="all"' + (matchMode === "all" ? " selected" : "") + ">" +
              esc(tpKey("matchAll", "ALL — every included keyword")) + "</option>" +
          "</select></label>" +
        '<label class="field"><span>' + esc(tpKey("sources", "Sources")) + "</span>" +
          '<select id="tpEdSources" class="select">' +
            '<option value="both"' + (sources === "both" ? " selected" : "") + ">" +
              esc(tpKey("sourceBoth", "Subject and body")) + "</option>" +
            '<option value="subject"' + (sources === "subject" ? " selected" : "") + ">" +
              esc(tpKey("sourceSubject", "Subject only")) + "</option>" +
            '<option value="body"' + (sources === "body" ? " selected" : "") + ">" +
              esc(tpKey("sourceBody", "Body only")) + "</option>" +
          "</select></label>" +
      "</div>" +
      '<label class="field"><span>' + esc(tpKey("includedKeywords", "Included keywords and phrases")) + "</span>" +
        '<textarea id="tpEdInclude" class="select tp-textarea" rows="3"' +
          ' placeholder="' + esc(tpKey("keywordsPlaceholder", "One keyword or phrase per line")) +
          '">' + esc(include) + "</textarea></label>" +
      '<label class="field"><span>' + esc(tpKey("excludedKeywords", "Excluded keywords and phrases")) + "</span>" +
        '<textarea id="tpEdExclude" class="select tp-textarea" rows="3"' +
          ' placeholder="' + esc(tpKey("keywordsPlaceholder", "One keyword or phrase per line")) +
          '">' + esc(exclude) + "</textarea></label>" +
      '<label class="field"><span>' + esc(tpKey("note", "Note (optional)")) + "</span>" +
        '<input type="text" id="tpEdNote" class="select" value="' + esc(note) + '"></label>' +
      '<div id="tpEdError" class="form-error hidden"></div>' +
      '<p class="form-note">' + esc(tpKey("editorNote",
        "A topic matches messages by the indexed words and phrases of its keywords (one term per line; two or three words form a phrase). Longer phrases are not indexed and cannot match. Keywords match verbatim — the stopword list that shapes the frequency rankings never alters a topic definition. A topic is a local research lens over your own archive, never a statement about a market, a demand, a sentiment or an intent.")) +
      "</p>" +
    "</div>",
    [
      { label: t("common.cancel", "Cancel"), primary: !isNew },
      isNew
        ? { label: tpKey("create", "Create"), primary: true, keepOpen: true,
            onClick: async () => { await tpEditorSave(null); } }
        : { label: t("common.save", "Save"), primary: true, keepOpen: true,
            onClick: async () => { await tpEditorSave(topic.id); } },
    ].concat(!isNew ? [
      { label: t("common.delete", "Delete"), danger: true, onClick: () =>
        confirmDeleteTopic(topic) },
    ] : []),
  );
}

function tpEditorLines(id) {
  return $(id).value.split("\n").map((l) => l.trim())
    .filter((l) => l.length > 0);
}

async function tpEditorSave(topicId) {
  const payload = {
    name: $("tpEdName").value.trim(),
    match: $("tpEdMatch").value,
    sources: $("tpEdSources").value,
    include: tpEditorLines("tpEdInclude"),
    exclude: tpEditorLines("tpEdExclude"),
    note: $("tpEdNote").value.trim(),
  };
  const err = $("tpEdError");
  const fail = (res) => {
    const text = res && res.error_key ? t(res.error_key, res.error_key)
      : (res && res.error) || t("common.error", "Error");
    err.textContent = text;
    err.classList.remove("hidden");
  };
  let res = null;
  try {
    res = topicId == null
      ? await api().topicCreate(JSON.stringify(payload))
      : await api().topicUpdate(JSON.stringify(Object.assign({ id: topicId }, payload)));
  } catch (e) { res = { error: String(e) }; }
  if (!res) return;
  if (res.error_key) { fail(res); return; }
  if (res.ok === false) { fail(res); return; }
  hideModal();
  const tp = tpState();
  tp.stale = true;
  await loadTopicsList();
  // Open the created topic (or stay on the edited one) to show the result.
  const target = topicId == null ? res.id : topicId;
  if (target) {
    tp.tab = "topics";
    syncTopicsToolbar();
    $("tpPaneTopics").classList.remove("hidden");
    $("tpPaneTerms").classList.add("hidden");
    $("tpPaneCompare").classList.add("hidden");
    loadTopicStats(target);
  }
}

function confirmDeleteTopic(topic) {
  if (!topic || !topic.id) return;
  showModal(t("common.delete", "Delete"),
    '<p>' + esc(tpKey("deleteConfirm",
      "Delete this topic and only its keyword definitions? The term index, every archived message, every contact and every attachment record stays exactly where it is.")) +
      "</p>",
    [
      { label: t("common.cancel", "Cancel"), primary: true },
      { label: t("common.delete", "Delete"), danger: true, onClick: async () => {
        const res = await api().topicDelete(JSON.stringify({ id: topic.id }));
        if (res && res.error_key) { reportError(res); return; }
        if (res && res.ok === false) { reportError(res); return; }
        const tp = tpState();
        if (tp.current === topic.id) { tp.current = null; tp.payload = null; }
        tp.stale = true;
        loadTopicsList();
      } },
    ]);
}

/* ------------------------------------------------------------ index extraction */

// The term index is built by one resumable background pass over the archived
// text. The panel states coverage honestly: pending messages, partial text
// (subject- or body-only) and messages with no text at all are reported
// apart, so no figure is ever presented as full-coverage silently.
function renderTopicsStatus(s) {
  const host = $("tpIndexStatus");
  if (!host) return;
  const coverage = (s && s.coverage) || {};
  const index = (s && s.index) || {};
  const pending = (s && s.pending) || 0;
  const total = coverage.total || 0;
  const running = !!(s && s.running);
  const parts = [];
  if (running) {
    const pct = Math.max(0, Math.min(100, Number(s.percent || 0)));
    parts.push('<div class="tp-index-running">' +
      '<div class="progress-track"><div class="progress-fill" style="width:' +
      pct + '%"></div></div>' +
      '<span class="progress-count">' +
      esc(tpKey("indexProgress", "{done} of {total} messages indexed ({pct}%)")
        .replace("{done}", anNum(s.done || 0))
        .replace("{total}", anNum(s.total || total))
        .replace("{pct}", anNum(pct))) + "</span>" +
      '<button class="btn btn-danger small" id="tpIndexCancel">' +
        '<svg class="ic"><use href="#i-x"/></svg><span>' +
        esc(tpKey("indexCancel", "Cancel")) + "</span></button>" +
      "</div>");
  } else if (pending > 0) {
    parts.push('<div class="tp-index-pending">' +
      icon("info") +
      "<span>" + esc(tpKey("indexPending", "{pending} of {total} messages are not indexed yet — figures cover only the indexed part.")
        .replace("{pending}", anNum(pending))
        .replace("{total}", anNum(total))) + "</span>" +
      '<button class="btn btn-primary small" id="tpIndexRun">' +
        '<svg class="ic"><use href="#i-mail"/></svg><span>' +
        esc(tpKey("indexRun", "Build the term index")) + "</span></button>" +
      "</div>");
  }
  // Storage of the derived index, with the removal control: only meaningful
  // when an index exists and nothing is writing to it. The byte figure is a
  // labeled estimate (per-object page accounting is unavailable); the row
  // count is exact.
  if (!running && index.rows > 0) {
    parts.push('<div class="tp-index-pending">' +
      icon("archive") +
      "<span>" + esc(tpKey("indexStorage",
        "Term index: {rows} rows over the archive — about {size} of database storage.")
        .replace("{rows}", anNum(index.rows))
        .replace("{size}", formatBytes(index.est_bytes || 0))) + "</span>" +
      '<button class="btn small" id="tpIndexRemove">' +
        '<svg class="ic"><use href="#i-trash"/></svg><span>' +
        esc(tpKey("indexRemove", "Remove index data")) + "</span></button>" +
      "</div>");
  }
  const partial = coverage.partial || 0;
  const emptyText = coverage.empty_text || 0;
  if (!running && total && (partial || emptyText)) {
    parts.push('<p class="tp-index-note muted">' +
      esc(tpKey("coverageNote", "{full} message(s) fully indexed, {partial} with partial text (subject- or body-only), {empty} with no text at all.")
        .replace("{full}", anNum(coverage.full_text || 0))
        .replace("{partial}", anNum(partial))
        .replace("{empty}", anNum(emptyText))) + "</p>");
  }
  if (!running && pending === 0 && total && !partial && !emptyText) {
    parts.push('<p class="tp-index-note muted">' +
      esc(tpKey("indexComplete", "Term index complete: every archived message is indexed.")) +
      "</p>");
  }
  host.innerHTML = parts.join("");
  const run = $("tpIndexRun");
  if (run) run.addEventListener("click", tpIndexRun);
  const remove = $("tpIndexRemove");
  if (remove) remove.addEventListener("click", tpIndexRemove);
  const cancel = $("tpIndexCancel");
  if (cancel) cancel.addEventListener("click", tpIndexCancel);
}

let topicsPollErrorShown = false;
async function pollTopicsStatus() {
  const tp = tpState();
  if (tp.poll) clearTimeout(tp.poll);
  if (state.view !== "topics") { tp.poll = null; return; }
  let s = null;
  try {
    s = await api().topicsStatus();
  } catch (e) { s = null; }
  if (!s || s.error_key) {
    if (s && s.error_key && !topicsPollErrorShown) {
      reportError(s, { toast: true });
      topicsPollErrorShown = true;
    }
    tp.poll = setTimeout(pollTopicsStatus, 3000);
    return;
  }
  topicsPollErrorShown = false;
  const wasRunning = tp.extract && tp.extract.running;
  tp.extract = s;
  renderTopicsStatus(s);
  if (s.running) {
    tp.poll = setTimeout(pollTopicsStatus, 700);
    return;
  }
  tp.poll = null;
  // A run that just ended changed the coverage: reload the open tab so the
  // figures stop being withheld (or labeled partial) exactly as the index
  // now stands.
  if (wasRunning) {
    if (tp.tab === "terms") loadTopicsTerms();
    else if (tp.tab === "compare" && tp.compare) runTopicsCompare();
    else if (tp.current) loadTopicStats(tp.current);
  }
}

async function tpIndexRun() {
  // Building the term index adds derived rows to the archive database —
  // substantial storage the user should consent to with a size estimate in
  // front of them, derived from this account's actual pending text.
  const tp = tpState();
  const est = ((tp.extract || {}).index || {}).est_build_bytes || null;
  const detail = est != null
    ? tpKey("indexConfirmBody", "The term index adds about {size} to the archive database (roughly 8x the archived text: every word and two- and three-word phrase of every message, stored for exact counting). You can remove the index later and the space is reclaimed.")
        .replace("{size}", formatBytes(est))
    : tpKey("indexConfirmBodyNoEst", "The term index stores every word and two- and three-word phrase of every message for exact counting, which adds substantial storage to the archive database. You can remove the index later and the space is reclaimed.");
  showModal(tpKey("indexConfirmTitle", "Build the term index?"),
    "<p>" + esc(detail) + "</p>",
    [{ label: tpKey("indexConfirmCancel", "Not now") },
     { label: tpKey("indexConfirmOk", "Build it"), primary: true,
       onClick: () => tpIndexRunConfirmed() }]);
}

async function tpIndexRunConfirmed() {
  const tp = tpState();
  // The confirmation covers this click only: the next build asks again.
  const res = await api().topicsExtract();
  if (!res || res.error_key) { if (res) reportError(res); return; }
  tp.extract = await api().topicsStatus();
  renderTopicsStatus(tp.extract);
  pollTopicsStatus();
}

function tpIndexRemove() {
  // Removal is destructive to the derived index only: the confirm states
  // exactly what stays, and the backend reports the real file size before
  // and after, so no row count is ever shown as reclaimed disk space.
  const tp = tpState();
  const index = ((tp.extract || {}).index) || {};
  const rows = index.rows ? anNum(index.rows) : "";
  const size = index.est_bytes ? formatBytes(index.est_bytes) : "";
  // The row and size fragment is locale-aware ("rows"/"about" are words of
  // the sentence, not raw English injected into the Persian text).
  let frag = "";
  if (rows) {
    frag = " (" + tpKey("indexRowCount", "{rows} rows").replace("{rows}", rows);
    if (size) frag += ", " + tpKey("indexSizeAbout", "about {size}")
      .replace("{size}", size);
    frag += ")";
  }
  const detail = tpKey("indexRemoveBody",
    "This deletes the derived term index{rows}{size} and reclaims the database space it occupies. Your messages, attachments, topic definitions, tags, notes and all other data stay untouched; topic figures are unavailable until you build the index again.")
    .replace("{rows}", frag)
    .replace("{size}", "");
  showModal(tpKey("indexRemoveTitle", "Remove the term index?"),
    "<p>" + esc(detail) + "</p>",
    [{ label: tpKey("indexRemoveCancel", "Keep the index") },
     { label: tpKey("indexRemoveOk", "Remove it"), danger: true,
       onClick: () => tpIndexRemoveConfirmed() }]);
}

async function tpIndexRemoveConfirmed() {
  const tp = tpState();
  const res = await api().topicsReset();
  if (!res || res.error_key) { if (res) reportError(res); return; }
  // Real reclamation, measured on the file itself — and only claimed when
  // the file actually shrank (a very small index can free nothing).
  const reclaimed = Number(res.reclaimed_bytes || 0);
  if (reclaimed > 0) {
    toast(esc(tpKey("indexRemoved",
        "Term index removed: {size} of database space reclaimed.")
        .replace("{size}", formatBytes(reclaimed))), "success");
  } else {
    toast(esc(tpKey("indexRemovedNoSpace", "Term index removed.")), "success");
  }
  tp.extract = await api().topicsStatus();
  renderTopicsStatus(tp.extract);
  // The topics pane figures depend on the index: show the empty state.
  if (tp.current) loadTopicStats(tp.current);
  if (tp.tab === "terms") loadTopicsTerms();
  else if (tp.tab === "compare" && tp.compare) runTopicsCompare();
}

function tpIndexCancel() {
  api().topicsCancel();
}

/* ------------------------------------------------------------- export */

async function onTopicsExport() {
  if (state.busy) return;
  const account = activeAccount();
  if (!account) { errorModal({ error_key: "accounts.none" }); return; }
  const tp = tpState();
  const ids = (tp.topics || []).map((x) => x.id);
  if (!ids.length) return;
  state.busy = true;
  try {
    const options = Object.assign({ topic_ids: ids, lang: state.lang }, tpOptions());
    const res = await api().topicsExport(JSON.stringify(options));
    if (!res) return;                     // the save dialog was cancelled
    if (res.error_key || res.error) { reportError(res); return; }
    toast(esc(t("export.created", "Report created.")) + "<br>" + esc(res.path), "success");
  } finally { state.busy = false; }
}

/* ------------------------------------------------------------- bindings */

function bindTopics() {
  // Workspace tabs: the terms and compare panes load on demand, the topics
  // pane follows the open topic.
  document.querySelectorAll("[data-tp-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tp = tpState();
      tp.tab = btn.getAttribute("data-tp-tab");
      syncTopicsToolbar();
      $("tpPaneTopics").classList.toggle("hidden", tp.tab !== "topics");
      $("tpPaneTerms").classList.toggle("hidden", tp.tab !== "terms");
      $("tpPaneCompare").classList.toggle("hidden", tp.tab !== "compare");
      if (tp.tab === "terms") { tp.seq++; loadTopicsTerms(); }
      else if (tp.tab === "compare") { renderComparePick(); if (tp.compare) renderTopicsCompare(tp.compare); }
      else if (tp.current) { tp.seq++; loadTopicStats(tp.current); }
    });
  });
  // Scope toolbar: a change rebuilds the open tab's figures.
  $("tpRange").addEventListener("change", () => {
    const tp = tpState();
    tp.range = $("tpRange").value;
    syncTopicsToolbar();
    tp.seq++;
    if (tp.tab === "terms") loadTopicsTerms();
    else if (tp.current) loadTopicStats(tp.current);
  });
  ["tpDateFrom", "tpDateTo"].forEach((id) => {
    $(id).addEventListener("change", () => {
      const tp = tpState();
      tp.dateFrom = $("tpDateFrom").value;
      tp.dateTo = $("tpDateTo").value;
      syncTopicsToolbar();
      tp.seq++;
      if (tp.tab === "terms") loadTopicsTerms();
      else if (tp.current) loadTopicStats(tp.current);
    });
  });
  $("tpDirection").addEventListener("change", () => {
    const tp = tpState();
    tp.direction = $("tpDirection").value;
    tp.seq++;
    if (tp.tab === "terms") loadTopicsTerms();
    else if (tp.current) loadTopicStats(tp.current);
  });
  $("tpDrafts").addEventListener("change", () => {
    const tp = tpState();
    tp.includeDrafts = $("tpDrafts").checked;
    tp.seq++;
    if (tp.tab === "terms") loadTopicsTerms();
    else if (tp.current) loadTopicStats(tp.current);
  });
  $("tpNew").addEventListener("click", () => openTopicEditor(null));
  $("tpExport").addEventListener("click", onTopicsExport);
  $("tpCompareRun").addEventListener("click", runTopicsCompare);
  // Topic bar (delegated: chips are re-rendered on every list load).
  $("tpTopicBar").addEventListener("click", (e) => {
    const chip = e.target.closest("[data-tp-topic]");
    if (chip) {
      const tp = tpState();
      tp.seq++;
      loadTopicStats(Number(chip.getAttribute("data-tp-topic")));
      return;
    }
    if (e.target.closest("#tpChipAdd")) openTopicEditor(null);
  });
  // Terms pane rows (delegated: rows are re-rendered on every load).
  ["tpWords", "tpBigrams", "tpTrigrams"].forEach((id) => {
    $(id).addEventListener("click", (e) => {
      const row = e.target.closest("[data-did]");
      if (!row) return;
      const drill = (tpState().rowDrills || {})[row.getAttribute("data-did")];
      if (drill) topicsDrill(drill, "drillTopicTerm", drill.topic_term || "");
    });
  });
  // Compare pane.
  $("tpComparePick").addEventListener("change", (e) => {
    const box = e.target.closest("[data-tp-compare]");
    if (!box) return;
    const tp = tpState();
    tp.comparePick[box.getAttribute("data-tp-compare")] = box.checked;
  });
  $("tpCompareContent").addEventListener("click", (e) => {
    const row = e.target.closest("[data-did]");
    if (!row) return;
    const drill = (tpState().rowDrills || {})[row.getAttribute("data-did")];
    if (!drill) return;
    if (drill.topic_ids_both) {
      // The overlap of two topics: the exact intersection, drilled server-side.
      topicsDrill({ topic_ids_both: drill.topic_ids_both },
        "drillTopicOverlap", "");
      return;
    }
    topicsDrill(drill, "drillTopicMessages", "");
  });
  // Topic stats content: KPI cards, rows, editor buttons and chart image
  // buttons (delegated: the pane is re-rendered on every load).
  $("tpTopicContent").addEventListener("click", (e) => {
    const card = e.target.closest("[data-did]");
    if (card) {
      const tp = tpState();
      const drill = (tp.cardDrills || {})[card.getAttribute("data-did")] ||
        (tp.rowDrills || {})[card.getAttribute("data-did")];
      if (drill) {
        topicsDrill(drill.drill || drill, drill.drillKey || "drillTopicMessages",
          drill.drillParam || "");
        return;
      }
    }
    const chartBtn = e.target.closest("[data-tp-chart]");
    if (chartBtn) { saveTopicsImage(chartBtn.getAttribute("data-tp-chart")); return; }
    const edit = e.target.closest("[data-tp-edit]");
    if (edit) { openTopicEditor(tpState().payload && tpState().payload.topic); return; }
    const del = e.target.closest("[data-tp-delete]");
    if (del) { confirmDeleteTopic(tpState().payload && tpState().payload.topic); }
  });
  window.addEventListener("resize", () => {
    if (state.view === "topics") tpResizeCharts();
  });
}

/* -------------------------------------------------------------------- exit */

function requestExit() {
  if (state.syncRunning) {
    showModal(t("common.confirmExit", "Exit MailDaan?"),
      esc(t("sync.syncActiveExit", "Sync is still running.")), [
        { label: t("common.no", "No"), primary: true },
        { label: t("common.yes", "Yes"), danger: true, onClick: () => api().exitApp(true) },
      ]);
  } else if (state.health && state.health.pollTimer) {
    // A health scan is read-only, but its results would be incomplete:
    // confirm instead of silently cutting it off.
    showModal(t("common.confirmExit", "Exit MailDaan?"),
      esc(t("health.scanActiveExit", "A health scan is still running.")), [
        { label: t("common.no", "No"), primary: true },
        { label: t("common.yes", "Yes"), danger: true, onClick: () => api().exitApp(true) },
      ]);
  } else {
    api().exitApp();
  }
}

/* ------------------------------------------------------------------- startup */

function bindOnce() {
  // Every static date field becomes the shared bilingual calendar (Jalali in
  // Persian mode, Gregorian in English); the native <input type="date">
  // stays as the canonical ISO value holder.
  if (window.MDPicker) MDPicker.enhanceAll();
  $("navArchive").addEventListener("click", goArchive);
  $("navAnalytics").addEventListener("click", goAnalytics);
  $("navContacts").addEventListener("click", goContacts);
  $("navTopics").addEventListener("click", goTopics);
  $("navSync").addEventListener("click", () => { show("sync"); renderSyncScreen(); });
  $("navHealth").addEventListener("click", goHealth);
  $("navSettings").addEventListener("click", () => { show("settings"); loadSettingsForms(); });
  $("btnExport").addEventListener("click", openReportDialog);
  $("btnTheme").addEventListener("click", toggleTheme);
  $("btnLang").addEventListener("click", toggleLanguage);
  bindHealthButtons();
  $("btnUpdate").addEventListener("click", (e) => { e.stopPropagation(); toggleUpdatePopover(); });
  $("btnExit").addEventListener("click", requestExit);
  $("btnLangFa").addEventListener("click", () => chooseLanguage("fa"));
  $("btnLangEn").addEventListener("click", () => chooseLanguage("en"));
  $("devLink").addEventListener("click", (e) => {
    e.preventDefault();
    api().openExternal("https://github.com/TahaSarhangi");
  });
  $("lockForm").addEventListener("submit", submitUnlock);
  $("lockExit").addEventListener("click", () => api().exitApp());
  // Close the update popover when clicking elsewhere or pressing Escape.
  // The popover is anchored to the icon but is not a DOM child of the
  // update button wrapper, so both containers count as "inside".
  document.addEventListener("click", (e) => {
    if (state.update.popoverOpen && !e.target.closest(".update-wrap") &&
        !e.target.closest("#updatePopover")) closeUpdatePopover();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && state.update.popoverOpen) closeUpdatePopover();
  });
  // Keep the fixed popover inside the window when the window is resized.
  window.addEventListener("resize", () => {
    if (state.update.popoverOpen) placeUpdatePopover();
  });
  bindEyeToggles();
  bindAccountForm();
  bindSettingsForms();
  bindAppPasswordForms();
  bindSearchAndFilters();
  bindAnalytics();
  bindContacts();
  bindTopics();
}

async function chooseLanguage(lang) {
  const bridge = api();
  if (!bridge) return;
  const res = await bridge.setLanguage(lang);
  if (res && res.error) return;
  await applyLanguage(lang);
  if (state.accounts.length) { goArchive(); return; }
  openAccountForm("first");
}

async function bootstrap() {
  bindOnce();
  const initial = await api().getInitialState();
  state.lang = initial.language || "en";
  state.theme = initial.theme || "light";
  state.accounts = initial.accounts || [];
  state.activeAccountId = initial.active_account_id;
  state.lockEnabled = !!initial.lock_enabled;
  state.languageChosen = !!initial.language;
  // The inactivity threshold of the Contacts workspace is a stored setting;
  // the toolbar select mirrors it before the workspace is first opened.
  state.contactInactiveDays = Number(initial.contact_inactive_days) || 90;
  window.__maildaanVersion = initial.version || "";
  state.pendingUpdateVersion = initial.pending_update_version || null;
  applyTheme(state.theme);
  await loadLocale(state.lang);
  state.folderDisplay = (state.locale.folders && state.locale.folders.map) || {};
  applyTranslations();
  // The picker was enhanced before the locale was available; now that the
  // active language is known, refresh every button label in the right
  // calendar.
  if (window.MDPicker) MDPicker.refreshAll();
  updateLangButton();
  updateThemeButton();
  renderAccounts();
  // Pull the updater's current state (non-blocking): restores the badge for
  // a release the backend already knows, on the lock screen included.
  loadUpdateState();
  refreshUpdateChrome();

  if (initial.locked) {
    showLock();
    return;
  }
  finishBoot();
}

/* Verify the outcome of an applied update before reporting anything. The
   previous session recorded the version it handed to the installer — a
   persistent record, so it survives the restart — and success is announced
   only when this build's version matches it exactly. A mismatch means the
   installer was cancelled, its elevation was declined, or it failed: it is
   reported as a clear error, never as a false success, while the previous
   installation stays fully usable. The record is cleared either way, so the
   notice can never be shown more than once. */
function checkPendingUpdate(pendingVersion) {
  if (!pendingVersion) return;
  state.pendingUpdateVersion = null;
  const expected = String(pendingVersion).replace(/^v/i, "");
  const installed = appVersionDisplay();
  try { api().clearPendingUpdate(); } catch (e) { /* cleared server-side anyway */ }
  if (installed && installed === expected) {
    infoModal(
      t("update.successTitle", "Update Complete"),
      t("update.successBody", "MailDaan was successfully updated to version {version}.")
        .replace("{version}", toDigits(expected)));
    return;
  }
  // The recorded hand-off did not produce this build: report the mismatch
  // clearly, keep the previous installation usable, and leave the verified
  // installer cached so the user can retry from the update icon.
  infoModal(
    t("update.failedTitle", "Update Not Completed"),
    t("update.failedBody",
      "The update to version {version} was not installed. This version of MailDaan is unchanged and still usable. You can try installing it again from the update icon.")
      .replace("{version}", toDigits(expected)));
}

function finishBoot() {
  /* Route into the application. Called from bootstrap after authentication
     (or directly when no application password is enabled). */
  // Report the result of an update the previous session handed to the
  // installer — but only after verifying this build really is that version.
  checkPendingUpdate(state.pendingUpdateVersion);
  // The backend already runs its immediate update check on startup and
  // pushes availability changes here; nothing extra is scheduled here.
  if (!state.languageChosen) {
    show("language");
    return;
  }
  if (!state.accounts.length) {
    openAccountForm("first");
    return;
  }
  goArchive();
}

document.addEventListener("DOMContentLoaded", () => {
  // 'pywebviewready' and the fallback timer can both fire, so make sure the
  // interface is only bootstrapped (and its handlers bound) once.
  let started = false;
  const start = () => {
    if (started || !api()) return;
    started = true;
    bootstrap();
  };
  if (window.pywebview && window.pywebview.readyState === 1) start();
  else {
    window.addEventListener("pywebviewready", start);
    setTimeout(start, 400);
  }
});

/* ---------------------------------------------------------- exit interception */

window.maildaan = {
  handleExitRequest: function () { requestExit(); },
  // Pushed by the backend after an automatic check changed update
  // availability: only lights or clears the sidebar badge.
  pushUpdateState: function (stateJson) {
    try {
      applyBackgroundUpdateState(JSON.parse(stateJson));
    } catch (e) { /* ignore */ }
  },
  pushReport: function (reportJson) {
    try {
      const report = JSON.parse(reportJson);
      state.pendingReport = report;
      state.syncReport = report;
      state.syncRunning = false;
      api().getAccounts().then((accounts) => {
        state.accounts = accounts;
        renderAccounts();
        if (state.view === "sync") renderSyncScreen();
      });
      // A failed synchronization is reported on the sync screen; users who
      // navigated elsewhere still get a clear, dismissible toast.
      if (report && report.status === "error" && state.view !== "sync") {
        const msg = report.error_key
          ? t(report.error_key, report.error_key)
          : (report.last_error || t("sync.failed", "Synchronization failed."));
        toast("<div>" + esc(msg) + "</div>", "error");
      }
    } catch (e) { /* ignore */ }
  },
};
