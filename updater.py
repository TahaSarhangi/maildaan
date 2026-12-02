"""Lightweight GitHub release updater for MailDaan."""
import ctypes
import email.utils
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
import urllib.error
import urllib.request

import config

LOG = logging.getLogger("maildaan.updater")
API_URL = "https://api.github.com/repos/TahaSarhangi/maildaan/releases/latest"

# Automatic checking: one immediate check when MailDaan starts, then one
# check per hour while the application runs.
CHECK_INTERVAL = 60 * 60
# A failed automatic check retries after 5 minutes, backing off (bounded
# doubling) up to the normal interval.
RETRY_FIRST = 5 * 60
# A manual "Check again" never sends more than one request per 30 seconds.
MANUAL_MIN_INTERVAL = 30
# GitHub rate-limit guidance is always honored, but a bogus or hostile
# Retry-After value must never paralyze the updater for more than a day.
RATE_LIMIT_MAX_WAIT = 24 * 60 * 60


def _version(value):
    try:
        return tuple(int(x) for x in str(value).lstrip("vV").split(".")[:3])
    except (TypeError, ValueError):
        return (0, 0, 0)


def _valid_cached_version(value) -> bool:
    """A cached release version must be shaped like a real version tag.

    Guards the persisted cache against corrupted records: MailDaan
    publishes two- or three-part numeric tags (1.4.4, 1.5), so anything
    else is treated as a bad record and never restored.
    """
    parts = str(value or "").strip().lstrip("vV").split(".")
    return 2 <= len(parts) <= 3 and all(part.isdigit() for part in parts)


def _launch_installer(path):
    """Start the verified installer detached from this process.

    The MailDaan installer requires elevation (PrivilegesRequired=admin in
    the Inno Setup script, so its manifest says requireAdministrator) and
    must be started through the shell — like Explorer starting a
    double-clicked program — never via CreateProcess, which cannot raise
    the UAC prompt at all.

    It is started with the plain 'open' verb, NOT an explicit 'runas':
    Windows then elevates the installer itself through the standard
    elevation moniker, exactly as on a double-click. The UAC prompt still
    appears (legitimate Windows security, never bypassed), but an
    unelevated 'outer' setup process stays alive for the whole installation
    because the installer needs it to relaunch MailDaan as the ordinary
    desktop user. An explicit 'runas' would run the installer with no such
    outer process, and MailDaan would come back elevated — running with the
    wrong (elevated) integrity level.

    /SILENT runs the installer with no wizard pages to click while still
    showing the native progress window; /SUPPRESSMSGBOXES keeps an
    unattended failure from blocking on a dialog that MailDaan (already
    closing) cannot answer — the restarted MailDaan reports the real
    outcome after verifying the installed version; /SP- skips the 'this
    will install' confirmation; /NORESTART keeps setup from restarting
    Windows. A user running the standalone installer by hand still gets the
    normal interactive wizard: these arguments only affect this hand-off.

    Raises OSError when the user declines the prompt or the file cannot be
    started, so the caller keeps the application open and reports the failure.
    """
    sw_shownormal = 1
    error_cancelled = 1223  # the user declined the elevation prompt
    shell32 = ctypes.windll.shell32
    # HINSTANCE is pointer-sized: without an explicit return type a 64-bit
    # build would truncate the handle and misread it as an error code.
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    full = os.path.abspath(path)
    params = "/SILENT /SP- /NORESTART /SUPPRESSMSGBOXES"
    handle = shell32.ShellExecuteW(None, None, full, params,
                                   os.path.dirname(full), sw_shownormal)
    code = int(handle or 0)
    if code <= 32 or code == error_cancelled:
        raise OSError("ShellExecuteW returned %d" % code)


class UpdateManager:
    """GitHub release checker with persistent availability and a schedule.

    MailDaan checks for updates immediately on startup and then once per
    hour while it runs. Only the notification metadata of an available
    release (version, release page, notes) is persisted through the atomic
    settings mechanism, so the badge survives restarts and temporary
    network failures. A failed request is never interpreted as evidence
    that no update exists: the scheduler retries with bounded backoff and
    always honors GitHub's rate-limit guidance.
    """

    def __init__(self, api, on_change=None, now=None, timer=None):
        self.api = api
        # Pushes availability transitions to the frontend (badge updates).
        self._on_change = on_change or (lambda payload: None)
        # Injectable clock and timer so the schedule can be exercised in
        # tests without waiting on real intervals.
        self._now = now or time.time
        self._timer_factory = timer or threading.Timer
        self._lock = threading.Lock()
        self.release = None
        self._release_cached = False  # self.release restored from the cache
        self.download_path = None
        self.download_error = ""
        self.download_cancel = None
        self.downloading = False
        self.progress = {"running": False, "downloaded": 0, "total": 0, "percent": 0}
        self.last_check = 0
        self._last_success = 0
        self._last_manual_check = 0
        self._consecutive_failures = 0
        self._rate_limited_until = 0
        self._last_result = None
        # Guards install() against a second hand-off while one is already in
        # progress: two rapid "install" requests must never launch two
        # elevated installers. Cleared again only when the hand-off failed,
        # so a genuine retry stays possible.
        self._installing = False
        self._install_lock = threading.Lock()
        # One network check at a time, shared by manual and automatic calls:
        # a request that is already running is waited for, never duplicated.
        self._check_lock = threading.Lock()
        self._checking = False
        self._check_done = None
        # Exactly one background timer, replaced (never duplicated) whenever
        # the schedule changes.
        self._timer_lock = threading.Lock()
        self._timer_handle = None
        self._stopping = False
        self._load_last_check()
        self._load_cached_release()
        self._notified_available = bool(self.release)

    # ------------------------------------------------------- scheduling

    def start(self):
        """Begin the automatic schedule: one immediate check, then periodic."""
        thread = threading.Thread(target=self._tick,
                                   name="maildaan-update-check", daemon=True)
        thread.start()

    def stop(self):
        """Stop scheduling automatic checks (called when the app exits)."""
        with self._timer_lock:
            self._stopping = True
            self._cancel_timer_locked()

    def _tick(self):
        """One scheduled automatic check; the chain re-arms itself."""
        if self._stopping:
            return
        try:
            self.check(force=False)
        except Exception:
            LOG.exception("automatic update check failed")

    def _schedule_next(self, delay):
        """Arm the single background timer for the next automatic check."""
        with self._timer_lock:
            if self._stopping:
                return
            self._cancel_timer_locked()
            timer = self._timer_factory(delay, self._tick)
            timer.daemon = True
            timer.start()
            self._timer_handle = timer

    def _cancel_timer_locked(self):
        handle = self._timer_handle
        self._timer_handle = None
        if handle is None:
            return
        try:
            handle.cancel()
        except Exception:
            pass

    def _next_delay(self):
        """Seconds until the next automatic check.

        After a successful check this is the normal interval. After a
        failure it retries quickly with bounded doubling, never exceeding
        the interval. GitHub's rate-limit guidance always wins when it
        asks for longer.
        """
        if self._consecutive_failures > 0:
            delay = min(RETRY_FIRST * 2 ** (self._consecutive_failures - 1),
                        CHECK_INTERVAL)
        else:
            delay = CHECK_INTERVAL
        now = self._now()
        if self._rate_limited_until > now:
            delay = max(delay, self._rate_limited_until - now)
        return delay

    # ------------------------------------------------------------- checking

    def check(self, force=False):
        """Run one update check and return the current update state.

        Automatic checks (force=False) come from the background scheduler
        and never disturb an active download or installation. Manual checks
        (force=True, the popover's *Check again*) are immediate but share
        the in-flight guard and the manual rate limit. A failed request
        keeps the last-known availability: only a validated response can
        confirm that no newer release exists.
        """
        result = self._perform_check(force)
        self._schedule_next(self._next_delay())
        return result

    def _perform_check(self, force):
        now = self._now()
        while True:
            with self._check_lock:
                if not self._checking:
                    if self._rate_limited_until > now:
                        return self._last_result or self.result()
                    if force and now - self._last_manual_check < MANUAL_MIN_INTERVAL:
                        return self._last_result or self.result()
                    if not force and (self.downloading or self._installing):
                        return self._last_result or self.result()
                    self._checking = True
                    self._check_done = threading.Event()
                    if force:
                        self._last_manual_check = now
                    break
                event = self._check_done
            # Another thread is already checking: wait for its result instead
            # of duplicating the request, so a manual check never reports a
            # stale state while a fresh response is on its way.
            event.wait()
            return self._last_result or self.result()
        try:
            release = self._fetch_release()
        except Exception as exc:
            LOG.info("update check unavailable: %s", exc)
            self._consecutive_failures += 1
            # A failed request is not evidence that no update exists: the
            # last-known availability is kept and merely flagged as
            # unverified, so the badge survives and the popover can say
            # why the check could not be completed.
            result = self.result()
            result["offline"] = True
            self._last_result = result
            with self._check_lock:
                self._checking = False
                if self._check_done is not None:
                    self._check_done.set()
            return self._last_result
        with self._check_lock:
            self._checking = False
            self._last_success = now
            # Recorded only after a validated response was received: a
            # network failure never consumes a check slot.
            self.last_check = now
            self._consecutive_failures = 0
            if self._check_done is not None:
                self._check_done.set()
        self._save_last_check()
        if release is None:
            # A validated response confirmed that no newer release exists,
            # so any previously known availability is now obsolete.
            self.release = None
            self._release_cached = False
            self._clear_cached_release()
        else:
            self.release = release
            self._release_cached = False
            self._save_cached_release(release)
        self._last_result = self.result()
        self._notify_if_changed()
        return self._last_result

    def _fetch_release(self):
        """Fetch and validate the latest release from GitHub.

        Returns the release dict when a newer release is available, None
        when the latest release is a draft, a prerelease or not newer than
        this build. Raises when the request itself failed, so callers can
        tell a network failure apart from a valid "no newer release".
        """
        req = urllib.request.Request(API_URL, headers={"User-Agent": "MailDaan/" + config.APP_VERSION, "Accept": "application/vnd.github+json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as response:
                self._observe_rate_limit_headers(response.headers)
                release = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            self._observe_rate_limit_headers(getattr(exc, "hdrs", None), exc.code)
            raise
        tag = release.get("tag_name", "")
        if release.get("draft") or release.get("prerelease") or _version(tag) <= _version(config.APP_VERSION):
            return None
        return release

    def _observe_rate_limit_headers(self, headers, status=None):
        """Record GitHub's rate-limit guidance (Retry-After / reset).

        Only honored when the server actually throttles us (a 403/429
        response, or an explicit Retry-After on any response): a successful
        response's X-RateLimit-Reset merely describes when the quota resets
        and never extends the schedule on its own.
        """
        if headers is None or not hasattr(headers, "get"):
            return
        wait = None
        if status in (403, 429):
            wait = self._retry_after_seconds(headers.get("Retry-After"))
            if wait is None:
                wait = self._reset_seconds(headers.get("X-RateLimit-Reset"))
            if wait is None:
                wait = RETRY_FIRST  # a bare throttling error with no guidance
        else:
            wait = self._retry_after_seconds(headers.get("Retry-After"))
        if wait is None:
            return
        wait = min(wait, RATE_LIMIT_MAX_WAIT)
        self._rate_limited_until = max(self._rate_limited_until,
                                       self._now() + wait)

    def _retry_after_seconds(self, value):
        """Parse a Retry-After header: a delay in seconds or an HTTP-date.

        In the HTTP-date form the server names the moment to retry at, so
        the returned wait is that instant relative to now.
        """
        if not value:
            return None
        text = str(value).strip()
        try:
            return max(0.0, float(text))
        except ValueError:
            pass
        try:
            return max(0.0, email.utils.parsedate_to_datetime(text).timestamp()
                       - self._now())
        except (TypeError, ValueError):
            return None

    def _reset_seconds(self, value):
        """X-RateLimit-Reset (epoch seconds) as a wait duration."""
        if not value:
            return None
        try:
            return max(0.0, float(value) - self._now())
        except ValueError:
            return None

    # -------------------------------------------------- persisted availability

    def _load_cached_release(self):
        """Restore last-known availability from the settings file.

        Only notification metadata is cached — never assets or temporary
        download URLs. A record that is missing, malformed or not newer
        than this build is ignored, so a bad cache record can never disturb
        startup; installing the cached release invalidates it automatically
        (an equal or older version is dropped).
        """
        try:
            record = config.load_settings().get("cached_release")
        except Exception:
            return
        if not isinstance(record, dict):
            return
        version = record.get("version")
        if not _valid_cached_version(version) or \
                _version(version) <= _version(config.APP_VERSION):
            return
        self.release = {
            "tag_name": str(version),
            "html_url": str(record.get("url") or ""),
            "body": str(record.get("notes") or ""),
        }
        self._release_cached = True

    def _save_cached_release(self, release):
        """Persist the minimum validated release metadata."""
        record = {
            "version": release.get("tag_name", ""),
            "url": release.get("html_url", ""),
            "notes": (release.get("body") or "")[:1200],
        }
        try:
            config.update_settings(
                lambda s, r=record: s.update(cached_release=r))
        except Exception:
            LOG.info("could not cache the available update")

    def _clear_cached_release(self):
        """Drop cached availability once a check confirmed it is obsolete."""
        try:
            config.update_settings(
                lambda s: s.pop("cached_release", None))
        except Exception:
            LOG.info("could not clear the cached update")

    def _notify_if_changed(self):
        """Push an availability transition to the frontend (badge update)."""
        available = bool(self.release)
        if available == self._notified_available:
            return
        self._notified_available = available
        try:
            self._on_change(self.result())
        except Exception:
            LOG.info("could not notify the frontend of the update state")

    def _load_last_check(self):
        try:
            self.last_check = float(config.load_settings().get("updates_last_check", 0) or 0)
        except (TypeError, ValueError):
            self.last_check = 0

    def _save_last_check(self):
        try:
            config.update_settings(
                lambda s: s.update(updates_last_check=self.last_check))
        except Exception:
            LOG.info("could not record the last update-check time")

    def result(self):
        if not self.release:
            return {"available": False}
        return {"available": True, "version": self.release.get("tag_name", ""), "notes": (self.release.get("body") or "")[:1200], "url": self.release.get("html_url", ""), "downloaded": bool(self.download_path), "download_error": self.download_error}

    def _expected_asset_names(self):
        """Canonical release asset names for a given release tag, e.g. v1.4.4.

        One top-level installer (MailDaan-Setup-<version>.exe) plus its
        matching checksum sidecar; the Full Offline Installer and its
        checksum are published *inside* the offline ZIP archive so legacy
        MailDaan versions — which select the first .exe and first checksum
        asset — can never pick them up by accident.
        """
        version = str((self.release or {}).get("tag_name", "")).lstrip("vV")
        installer = "MailDaan-Setup-%s.exe" % version
        return installer, installer + ".sha256"

    def _asset(self, release):
        if not release:
            return None
        assets = release.get("assets") or []
        installer_name, checksum_name = self._expected_asset_names()
        # Select by exact file name (never by GitHub asset order): the
        # release must publish exactly one top-level installer and one
        # matching checksum.
        installer = next((a for a in assets
                          if str(a.get("name", "")).lower() == installer_name.lower()), None)
        checksum = next((a for a in assets
                         if str(a.get("name", "")).lower() == checksum_name.lower()), None)
        expected = None
        if checksum:
            try:
                with urllib.request.urlopen(urllib.request.Request(checksum.get("browser_download_url"), headers={"User-Agent": "MailDaan"}), timeout=20) as r:
                    text = r.read().decode("utf-8", "replace")
                expected = next((x.lower() for x in text.split() if len(x) == 64 and all(c in "0123456789abcdefABCDEF" for c in x)), None)
            except Exception:
                expected = None
        return installer, expected

    def start_download(self):
        if self.downloading:
            return {"ok": True}
        release = self.release
        if not release or self._release_cached:
            # Availability came from the cache (or is unknown): the installer
            # must be resolved from the live release record and its actual
            # assets validated before anything is downloaded.
            try:
                release = self._fetch_release()
            except Exception as exc:
                self.download_error = "release unavailable"
                LOG.info("could not resolve the release before download: %s", exc)
                return {"error": self.download_error}
            if release is None:
                self.download_error = "no newer release"
                return {"error": self.download_error}
            self.release = release
            self._release_cached = False
            self._save_cached_release(release)
        asset = self._asset(release)
        if not asset or not asset[0]:
            self.download_error = "installer asset not found"
            return {"error": self.download_error}
        if not asset[1]:
            self.download_error = "checksum unavailable"
            return {"error": self.download_error}
        self.download_cancel = threading.Event()
        self.downloading = True
        self.download_error = ""
        self.progress = {"running": True, "downloaded": 0, "total": asset[0].get("size") or 0, "percent": 0}
        threading.Thread(target=self._download, args=asset, daemon=True).start()
        return {"ok": True}

    def _download(self, installer, expected):
        path = os.path.join(tempfile.gettempdir(), installer.get("name") or "MailDaan-update.exe")
        tmp = path + ".part"
        try:
            req = urllib.request.Request(installer["browser_download_url"], headers={"User-Agent": "MailDaan/" + config.APP_VERSION, "Accept": "application/octet-stream"})
            digest = hashlib.sha256()
            with urllib.request.urlopen(req, timeout=60) as response, open(tmp, "wb") as fh:
                total = int(response.headers.get("Content-Length") or installer.get("size") or 0)
                done = 0
                while True:
                    if self.download_cancel.is_set():
                        raise InterruptedError()
                    chunk = response.read(1024 * 256)
                    if not chunk:
                        break
                    fh.write(chunk); digest.update(chunk); done += len(chunk)
                    self.progress = {"running": True, "downloaded": done, "total": total, "percent": round(done * 100 / total, 1) if total else 0}
            if digest.hexdigest().lower() != expected.lower():
                raise ValueError("checksum verification failed")
            self.download_path = path
            os.replace(tmp, path)
        except InterruptedError:
            self.download_error = "cancelled"
            try: os.remove(tmp)
            except OSError: pass
        except Exception as exc:
            self.download_error = str(exc)
            try: os.remove(tmp)
            except OSError: pass
        finally:
            self.downloading = False
            self.progress["running"] = False

    def cancel_download(self):
        if self.download_cancel: self.download_cancel.set()
        return {"ok": True}

    def progress_state(self):
        result = dict(self.progress)
        result["downloaded"] = result.get("downloaded", 0)
        result["path_ready"] = bool(self.download_path)
        result["error"] = self.download_error
        return result

    def install(self):
        with self._install_lock:
            if self._installing:
                # A hand-off is already in progress (double click, or a
                # retry while the elevation prompt is still up): never start
                # a second installer.
                return {"error_key": "update.alreadyInstalling"}
            self._installing = True
        if not self.download_path or not os.path.exists(self.download_path):
            self._installing = False
            return {"error": "installer not verified"}
        if self.api.sync_running():
            # Never interrupt an active synchronization: an update is only
            # applied with the user's explicit consent, and never while a
            # backup is in progress. The verified installer stays cached so
            # the user can install once the synchronization has finished or
            # been cancelled.
            self._installing = False
            return {"error_key": "update.syncRunning"}
        try:
            _launch_installer(self.download_path)
        except OSError as exc:
            # The elevation request was declined or the installer could not
            # be started: keep MailDaan open and say so instead of closing
            # silently with nothing installed.
            LOG.error("could not start the verified update installer: %s", exc)
            self._installing = False
            return {"error_key": "update.launchFailed"}
        # Remember the version handed over to the installer. The next MailDaan
        # start compares its own APP_VERSION against this value and reports
        # success only on an exact match; a cancelled or failed install, or
        # any other version, leaves no stale record and no false message.
        self._save_pending_update((self.release or {}).get("tag_name", ""))
        self.api.exitApp()
        return {"ok": True}

    def _save_pending_update(self, version):
        try:
            config.update_settings(
                lambda s: s.update(pending_update_version=version))
        except Exception:
            LOG.info("could not record the pending update version")
