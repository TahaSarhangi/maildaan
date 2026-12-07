/* ------------------------------------------------------------------ calendar
 *
 * MailDaan shared bilingual date picker.
 *
 * One reusable control replaces every native <input type="date">: native
 * date inputs always render the operating-system calendar (Gregorian in
 * WebView2) whatever the application language is, so they can never serve
 * the Persian interface. This component follows state.lang instead:
 *
 *   fa: real interactive Jalali calendar — Persian month names, Persian
 *       digits, Saturday-first week, RTL layout, correct Jalali month
 *       lengths and leap years (Esfand 30 included).
 *   en: real interactive Gregorian calendar — English month names and
 *       digits, Sunday-first week, LTR layout.
 *
 * The underlying <input type="date"> stays in the DOM as the canonical
 * value holder: its value is ALWAYS the Gregorian 'YYYY-MM-DD' string the
 * backend stores and filters on, so no stored timestamp, filter boundary
 * or saved search changes. The picker only localizes selection and
 * display: the 'value' and 'disabled' properties are redefined on the
 * input so every existing reader, writer andlistener keeps working, and
 * the visible button next to the input stays in sync.
 *
 * Pure vanilla JS, fully offline, no external dependency.
 */

(function () {
  "use strict";

  // ------------------------------------------------------------- calendar math

  var G_DIM = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  var J_DIM = [31, 31, 31, 31, 31, 31, 30, 30, 30, 30, 30, 29];

  function gLeap(gy) {
    return (gy % 4 === 0 && gy % 100 !== 0) || gy % 400 === 0;
  }

  // Leap rule of the 979/12053 (33-year cycle) conversion below: the cycle
  // holds 8 leap years at positions 0, 4, …, 28; position 32 is the short
  // closing year of the cycle.
  function jalaliLeap(jy) {
    var r = (jy - 979) % 33;
    return r % 4 === 0 && r !== 32;
  }

  function jMonthLen(jy, jm) {
    if (jm === 12) return jalaliLeap(jy) ? 30 : 29;
    return J_DIM[jm - 1];
  }

  // Gregorian -> Jalali. The same 979/12053 algorithm as export.py, with the
  // month-finding loop fixed so the 30th day of Esfand in a leap year maps
  // to month 12 day 30 (the unfixed loop falls through and returns an
  // invalid 'month 1, day 366').
  function g2j(gy, gm, gd) {
    var gy2 = gy - 1600;
    var dayNo = 365 * gy2 + Math.floor((gy2 + 3) / 4)
      - Math.floor((gy2 + 99) / 100) + Math.floor((gy2 + 399) / 400);
    for (var i = 0; i < gm - 1; i++) dayNo += G_DIM[i];
    if (gm > 2 && gLeap(gy)) dayNo += 1;
    dayNo += gd - 1;

    var jDayNo = dayNo - 79;
    var jNp = Math.floor(jDayNo / 12053);
    jDayNo %= 12053;
    var jy = 979 + 33 * jNp + 4 * Math.floor(jDayNo / 1461);
    jDayNo %= 1461;
    if (jDayNo >= 366) {
      jy += Math.floor((jDayNo - 1) / 365);
      jDayNo = (jDayNo - 1) % 365;
    }
    var jm = 1, jd = jDayNo + 1;
    for (var m = 0; m < 12; m++) {
      if (jDayNo < J_DIM[m] || m === 11) {    // Esfand 30 of a leap year
        jm = m + 1;
        jd = jDayNo + 1;
        break;
      }
      jDayNo -= J_DIM[m];
    }
    return [jy, jm, jd];
  }

  // Jalali -> Gregorian: the exact inverse of g2j (round-trip verified over
  // 1900-2100). The forward year count runs 4-year blocks of 1461 days
  // inside each 33-year cycle of 12053 days, the first year of a block
  // being its leap year.
  function j2g(jy, jm, jd) {
    var jdoy = 0;
    for (var i = 0; i < jm - 1; i++) jdoy += J_DIM[i];
    jdoy += jd - 1;                            // 0-based day of the Jalali year

    var n = jy - 979;
    var jNp = Math.floor(n / 33), rem = n % 33;
    var k = Math.floor(rem / 4), rr = rem - 4 * k;
    var d = k * 1461 + jdoy;                   // rr === 0: leap year of block k
    if (rr > 0) d = k * 1461 + 366 + (rr - 1) * 365 + jdoy;
    var jDayNo = jNp * 12053 + d;

    var gDayNo = jDayNo + 79;
    var gy = 1600 + 400 * Math.floor(gDayNo / 146097);
    var r = gDayNo % 146097;
    if (r > 36524) {                           // 100-year block, extra leap day
      r -= 1;
      gy += 100 * Math.floor(r / 36524);
      r %= 36524;
      if (r >= 365) r += 1;
    }
    gy += 4 * Math.floor(r / 1461);
    r %= 1461;
    if (r > 365) {                             // leap year of the 4-year block
      gy += Math.floor((r - 1) / 365);
      r = (r - 1) % 365;
    }
    // r is the 0-based day of the forward year (Mar..Feb accumulation).
    var mar1 = 31 + 28 + (gLeap(gy) ? 1 : 0);
    if (r >= mar1) {
      var doy = r - mar1;
      var months = [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 1, 2];
      var acc = 0;
      for (var mi = 0; mi < months.length; mi++) {
        var mth = months[mi];
        var len = G_DIM[mth - 1] + ((mth === 2 && gLeap(gy + (mi >= 10 ? 1 : 0))) ? 1 : 0);
        if (doy < acc + len) return [gy + (mi >= 10 ? 1 : 0), mth, doy - acc + 1];
        acc += len;
      }
      return [gy + 1, 2, doy - acc + 1];       // unreachable; keeps it total
    }
    if (r < 31) return [gy, 1, r + 1];
    return [gy, 2, r - 31 + 1];
  }

  // ------------------------------------------------------------- localization

  var JALALI_MONTHS = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
    "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"];
  var GREGORIAN_MONTHS = ["January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December"];
  // Calendar order (week start first): Sat-first for Persian, Sun-first for English.
  var FA_WEEKDAYS = ["شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه"];
  var EN_WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

  // The app pushes (lang, locale) through MDPicker.setLocale; the HTML
  // documentElement.lang is the bootstrap fallback (set on first render).
  var ui = { lang: null, locale: null };
  function loc() {
    var s = ui.lang || (document.documentElement && document.documentElement.lang)
      || (window.state || {}).lang || "en";
    var cal = ((ui.locale || (window.state || {}).locale || {}).calendar) || {};
    return {
      fa: s === "fa",
      months: cal.months || null,
      weekdays: cal.weekdays || null,
      today: cal.today || "Today",
      clear: cal.clear || "Clear",
      choose: cal.chooseDate || "Choose a date",
      month: cal.month || "Month",
      year: cal.year || "Year",
    };
  }

  function digits(text) {
    var s = ui.lang || (document.documentElement && document.documentElement.lang) || "en";
    if (s !== "fa") return String(text);
    var map = "۰۱۲۳۴۵۶۷۸۹";
    return String(text).replace(/[0-9]/g, function (d) { return map[+d]; });
  }

  function monthNames() {
    var L = loc();
    if (L.months && L.months.length === 12) return L.months;
    return L.fa ? JALALI_MONTHS : GREGORIAN_MONTHS;
  }

  function weekdayNames() {
    var L = loc();
    if (L.weekdays && L.weekdays.length === 7) return L.weekdays;
    return L.fa ? FA_WEEKDAYS : EN_WEEKDAYS;
  }

  var WEEK_START = { fa: 6, en: 0 };   // Saturday-first in Persian mode

  // --------------------------------------------------------- date <-> ISO glue

  function pad(n) { return String(n).padStart(2, "0"); }

  function todayISO() {
    var d = new Date();
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
  }

  function isoToParts(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || ""));
    return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
  }

  // Display label of one canonical ISO value in the active calendar.
  function isoLabel(iso) {
    var parts = isoToParts(iso);
    if (!parts) return "";
    var L = loc();
    var names = monthNames();
    if (L.fa) {
      var j = g2j(parts[0], parts[1], parts[2]);
      return digits(pad(j[0]) + "/" + pad(j[1]) + "/" + pad(j[2]));
    }
    return names[parts[1] - 1] + " " + digits(parts[2]) + ", " + digits(parts[0]);
  }

  // -------------------------------------------------------------- the popovers

  var popup = null;          // shared calendar element (document.body child)
  var openInput = null;      // input the open calendar belongs to
  var viewY = 0, viewM = 0;  // currently displayed year/month (active calendar)

  function close() {
    if (popup) popup.remove();
    popup = null;
    openInput = null;
  }

  function ensurePopup() {
    if (popup) return popup;
    popup = document.createElement("div");
    popup.className = "mdp-popup";
    popup.setAttribute("role", "dialog");
    // No stopPropagation here: the document-level click handler must see
    // clicks inside the popup (day/month/year selection, navigation) as
    // well as outside clicks (close). It distinguishes them with
    // popup.contains(target).
    document.body.appendChild(popup);
    return popup;
  }

  function place(button) {
    if (!popup) return;
    var r = button.getBoundingClientRect();
    var ph = popup.offsetHeight || 320;
    var pw = popup.offsetWidth || 280;
    var top = r.bottom + 6;
    if (top + ph > window.innerHeight - 8) top = Math.max(8, r.top - ph - 6);
    var left = r.left;
    if (left + pw > window.innerWidth - 8) left = Math.max(8, window.innerWidth - pw - 8);
    popup.style.left = left + "px";
    popup.style.top = top + "px";
  }

  function escHtml(text) {
    return String(text == null ? "" : text)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // The calendar grid of one month of the active calendar, with the week
  // starting on the conventional day of that language.
  function renderGrid() {
    var L = loc();
    var names = monthNames();
    var wnames = weekdayNames();
    var weekStart = WEEK_START[L.fa ? "fa" : "en"];
    var html = "";
    var wi = 0;
    // Both name lists are already ordered week-start-first (Sat-first for
    // Persian, Sun-first for English), so the header takes them in order.
    for (var i = 0; i < 7; i++) {
      var idx = i;
      var full = wnames[idx];
      var short = full.length > 3 ? full.substr(0, 3) : full;
      if (L.fa) short = full.substr(0, 2);
      html += '<div class="mdp-dow" title="' + escHtml(full) + '">' +
        escHtml(short) + "</div>";
      wi++;
    }
    var firstDow = 0, days = 0;
    if (L.fa) {
      days = jMonthLen(viewY, viewM);
      // Weekday of Jalali viewM/1: convert to Gregorian and read getDay().
      var g = j2g(viewY, viewM, 1);
      firstDow = new Date(g[0], g[1] - 1, g[2]).getDay();
    } else {
      days = new Date(viewY, viewM, 0).getDate();
      firstDow = new Date(viewY, viewM - 1, 1).getDay();
    }
    var lead = (firstDow - weekStart + 7) % 7;
    var cells = lead + days;
    var rows = Math.ceil(cells / 7);
    var iso = openInput ? openInput.value : "";
    var sel = isoToParts(iso);
    var selKey = "";
    if (sel) {
      if (L.fa) {
        var sj = g2j(sel[0], sel[1], sel[2]);
        selKey = sj[0] + "-" + sj[1] + "-" + sj[2];
      } else {
        selKey = sel[0] + "-" + sel[1] + "-" + sel[2];
      }
    }
    var todayKey = "";
    {
      var t = isoToParts(todayISO());
      if (L.fa) {
        var tj = g2j(t[0], t[1], t[2]);
        todayKey = tj[0] + "-" + tj[1] + "-" + tj[2];
      } else todayKey = t[0] + "-" + t[1] + "-" + t[2];
    }
    for (var row = 0; row < rows; row++) {
      for (var col = 0; col < 7; col++) {
        var n = row * 7 + col - lead + 1;
        if (n < 1 || n > days) { html += '<div class="mdp-cell mdp-off"></div>'; continue; }
        var key = viewY + "-" + viewM + "-" + n;
        var cls = "mdp-cell mdp-day";
        if (key === selKey) cls += " mdp-sel";
        if (key === todayKey) cls += " mdp-today";
        html += '<button type="button" class="' + cls + '" data-day="' + n + '">' +
          digits(n) + "</button>";
      }
    }
    return html;
  }

  function renderHeader() {
    var L = loc();
    var names = monthNames();
    var title = names[viewM - 1] + " " + digits(viewY);
    var prevTitle = L.fa ? "ماه قبل" : "Previous month";
    var nextTitle = L.fa ? "ماه بعد" : "Next month";
    return '<div class="mdp-head">' +
      '<button type="button" class="mdp-nav mdp-prev" title="' + prevTitle +
      '" aria-label="' + prevTitle + '">' +
      '<svg viewBox="0 0 24 24" class="mdp-ic"><path d="m15 18-6-6 6-6"/></svg></button>' +
      '<button type="button" class="mdp-title" data-mode="month">' + escHtml(title) + "</button>" +
      '<button type="button" class="mdp-nav mdp-next" title="' + nextTitle +
      '" aria-label="' + nextTitle + '">' +
      '<svg viewBox="0 0 24 24" class="mdp-ic"><path d="m9 18 6-6-6-6"/></svg></button>' +
      "</div>";
  }

  function renderFooter() {
    var L = loc();
    return '<div class="mdp-foot">' +
      '<button type="button" class="mdp-today-btn" data-act="today">' +
      escHtml(L.today) + "</button>" +
      '<button type="button" class="mdp-clear-btn" data-act="clear">' +
      escHtml(L.clear) + "</button></div>";
  }

  // Month picker: twelve month buttons of the viewed year.
  function renderMonths() {
    var names = monthNames();
    var html = '<div class="mdp-head">' +
      '<button type="button" class="mdp-title" data-mode="year">' +
      digits(viewY) + "</button></div><div class='mdp-month-grid'>";
    for (var i = 0; i < 12; i++) {
      html += '<button type="button" class="mdp-month' +
        (i + 1 === viewM ? " mdp-sel" : "") + '" data-month="' + (i + 1) + '">' +
        escHtml(names[i]) + "</button>";
    }
    return html + "</div>" + renderFooter();
  }

  // Year picker: a compact grid of years around the viewed one.
  function renderYears() {
    var L = loc();
    var base = Math.floor(viewY / 12) * 12;
    var html = '<div class="mdp-head">' +
      '<button type="button" class="mdp-nav mdp-prev" data-act="years-prev">' +
      '<svg viewBox="0 0 24 24" class="mdp-ic"><path d="m15 18-6-6 6-6"/></svg></button>' +
      '<button type="button" class="mdp-title" data-mode="months">' +
      digits(base) + " – " + digits(base + 11) + "</button>" +
      '<button type="button" class="mdp-nav mdp-next" data-act="years-next">' +
      '<svg viewBox="0 0 24 24" class="mdp-ic"><path d="m9 18 6-6-6-6"/></svg></button>' +
      "</div><div class='mdp-year-grid'>";
    for (var i = 0; i < 12; i++) {
      var y = base + i;
      html += '<button type="button" class="mdp-year' +
        (y === viewY ? " mdp-sel" : "") + '" data-year="' + y + '">' +
        digits(y) + "</button>";
    }
    return html + "</div>" + renderFooter();
  }

  function renderDays() {
    return renderHeader() + '<div class="mdp-grid">' + renderGrid() + "</div>" +
      renderFooter();
  }

  function repaint() {
    if (!popup) return;
    var mode = popup.getAttribute("data-mode") || "days";
    if (mode === "months") popup.innerHTML = renderMonths();
    else if (mode === "years") popup.innerHTML = renderYears();
    else {
      popup.innerHTML = renderDays();
    }
    popup.setAttribute("dir", loc().fa ? "rtl" : "ltr");
    place(buttonOf(openInput));
  }

  function buttonOf(input) {
    return input && input._mdpButton ? input._mdpButton : null;
  }

  // -------------------------------------------------------------- enhancer

  function syncButton(input) {
    var btn = buttonOf(input);
    if (!btn) return;
    var L = loc();
    var has = /^\d{4}-\d{2}-\d{2}$/.test(input.value || "");
    btn.classList.toggle("mdp-empty", !has);
    btn.innerHTML = calendarIcon() +
      "<span class='mdp-label'>" + (has ? escHtml(isoLabel(input.value)) :
        escHtml(L.choose)) + "</span>";
    btn.disabled = !!input._mdpNativeDisabled;
  }

  function calendarIcon() {
    return '<svg viewBox="0 0 24 24" class="mdp-ic"><rect x="3" y="4" width="18" ' +
      'height="17" rx="2"/><path d="M8 2v4M16 2v4M3 10h18"/></svg>';
  }

  var RE_SECONDS = /^(\d{4}-\d{2}-\d{2})([ T]\d{2}:\d{2}:\d{2})?$/;

  function enhance(input) {
    if (!input || input.tagName !== "INPUT" || input.type !== "date") return;
    if (input._mdp) return;
    input._mdp = true;

    // Keep the native input as the value holder but hide it: its value stays
    // the canonical Gregorian ISO string the backend filters on.
    input.classList.add("mdp-native");
    input.tabIndex = -1;
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "mdp-btn select";
    btn.setAttribute("data-i18n-title", "calendar.chooseDate");
    input._mdpButton = btn;
    if (input.parentNode) input.parentNode.insertBefore(btn, input.nextSibling);

    // Programmatic value/disabled writes (saved searches, filter resets,
    // toolbar syncs) keep working and stay visible.
    var nativeValue = input.value;
    var nativeDisabled = input.disabled;
    try {
      Object.defineProperty(input, "value", {
        configurable: true,
        get: function () { return nativeValue; },
        set: function (v) {
          var s = String(v == null ? "" : v).trim();
          var m = RE_SECONDS.exec(s);
          nativeValue = m ? m[1] : "";
          syncButton(input);
        },
      });
      Object.defineProperty(input, "disabled", {
        configurable: true,
        get: function () { return nativeDisabled; },
        set: function (v) {
          nativeDisabled = !!v;
          input._mdpNativeDisabled = nativeDisabled;
          syncButton(input);
        },
      });
    } catch (e) { /* property redefinition unavailable: native control still works */ }
    input._mdpNativeDisabled = nativeDisabled;

    btn.addEventListener("click", function (e) {
      e.stopPropagation();
      if (input.disabled) return;
      if (openInput === input && popup) { close(); return; }
      openInput = input;
      popup = ensurePopup();
      popup.setAttribute("data-mode", "days");
      // Open on the month of the current value, else today.
      var parts = isoToParts(input.value);
      var L = loc();
      if (parts && L.fa) {
        var j = g2j(parts[0], parts[1], parts[2]);
        viewY = j[0]; viewM = j[1];
      } else if (parts) {
        viewY = parts[0]; viewM = parts[1];
      } else {
        var t = isoToParts(todayISO());
        if (L.fa) { var tj = g2j(t[0], t[1], t[2]); viewY = tj[0]; viewM = tj[1]; }
        else { viewY = t[0]; viewM = t[1]; }
      }
      repaint();
    });

    syncButton(input);
  }

  function enhanceAll(root) {
    var scope = root || document;
    var list = scope.querySelectorAll ? scope.querySelectorAll('input[type="date"]') : [];
    for (var i = 0; i < list.length; i++) enhance(list[i]);
  }

  function refresh(input) {
    if (input && input._mdp) syncButton(input);
    if (openInput === input && popup) repaint();
  }

  function refreshAll() {
    var list = document.querySelectorAll('input[type="date"]');
    for (var i = 0; i < list.length; i++) refresh(list[i]);
  }

  // --------------------------------------------------------- global handling

  document.addEventListener("click", function (e) {
    if (!popup) return;
    var t = e.target;
    if (popup.contains(t)) {
      var day = t.closest ? t.closest(".mdp-day") : null;
      if (day) {
        var n = Number(day.getAttribute("data-day"));
        var L = loc();
        var iso = "";
        if (L.fa) {
          var g = j2g(viewY, viewM, n);
          iso = g[0] + "-" + pad(g[1]) + "-" + pad(g[2]);
        } else {
          iso = viewY + "-" + pad(viewM) + "-" + pad(n);
        }
        choose(iso);
        return;
      }
      var month = t.closest ? t.closest(".mdp-month") : null;
      if (month) {
        viewM = Number(month.getAttribute("data-month"));
        popup.setAttribute("data-mode", "days");
        repaint();
        return;
      }
      var year = t.closest ? t.closest(".mdp-year") : null;
      if (year) {
        viewY = Number(year.getAttribute("data-year"));
        popup.setAttribute("data-mode", "months");
        repaint();
        return;
      }
      var nav = t.closest ? t.closest(".mdp-nav") : null;
      if (nav) {
        var L2 = loc();
        if (popup.getAttribute("data-mode") === "years") {
          var act = nav.getAttribute("data-act");
          viewY += (act === "years-next" ? 12 : -12);
        } else {
          // Month navigation respects each calendar's own month count and
          // length (Jalali: 12 months, Esfand 29/30).
          viewM += (nav.classList.contains("mdp-next") ? 1 : -1);
          if (viewM > 12) { viewM = 1; viewY += 1; }
          if (viewM < 1) { viewM = 12; viewY -= 1; }
        }
        repaint();
        return;
      }
      var title = t.closest ? t.closest(".mdp-title") : null;
      if (title) {
        var mode = popup.getAttribute("data-mode");
        if (title.getAttribute("data-mode") === "month" && mode !== "months")
          popup.setAttribute("data-mode", "months");
        else if (title.getAttribute("data-mode") === "year" && mode === "months")
          popup.setAttribute("data-mode", "years");
        else if (mode === "months" || mode === "years")
          popup.setAttribute("data-mode", "days");
        repaint();
        return;
      }
      var actBtn = t.closest ? t.closest("[data-act]") : null;
      if (actBtn) {
        var action = actBtn.getAttribute("data-act");
        if (action === "today") {
          var ti = isoToParts(todayISO());
          var Lt = loc();
          if (Lt.fa) { var tj2 = g2j(ti[0], ti[1], ti[2]); viewY = tj2[0]; viewM = tj2[1]; }
          else { viewY = ti[0]; viewM = ti[1]; }
          popup.setAttribute("data-mode", "days");
          repaint();
        } else if (action === "clear") {
          choose("");
        }
        return;
      }
      return;
    }
    if (!buttonOf(openInput) || !buttonOf(openInput).contains(t)) close();
  });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && popup) close();
  });

  window.addEventListener("resize", function () {
    if (popup) place(buttonOf(openInput));
  });

  function choose(iso) {
    if (!openInput) return;
    var input = openInput;
    // Write through the redefined property so the button and every reader
    // see the canonical ISO value.
    input.value = iso;
    input.dispatchEvent(new Event("change", { bubbles: true }));
    close();
  }

  window.MDPicker = {
    enhance: enhance,
    enhanceAll: enhanceAll,
    refresh: refresh,
    refreshAll: refreshAll,
    close: close,
    setLocale: function (lang, locale) { ui.lang = lang; ui.locale = locale; },
    cal: {
      g2j: g2j, j2g: j2g, jalaliLeap: jalaliLeap, jMonthLen: jMonthLen,
      isoLabel: isoLabel, monthNames: monthNames, weekdayNames: weekdayNames,
      weekStart: function () { return WEEK_START[ui.lang === "fa" ? "fa" : "en"]; },
    },
  };
})();
