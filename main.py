"""MailDaan — offline email archive & explorer.

pywebview application with a JavaScript-to-Python bridge. User data lives in
%LOCALAPPDATA%\\MailDaan and is never mixed with application assets.
"""

import datetime as dt
import functools
import hashlib
import json
import logging
import os
import shutil
import ssl
import sys
import threading
import time
import traceback

import webview

import accounts
import applock
import analytics
import config
import contacts
import dialogs
import email_export
import export
import health
import imap_sync
import imaptls
import search
import security
import storage
import threads
import topics
import updater

logger = logging.getLogger("maildaan")

# While the application is locked, sensitive bridge methods return an error
# instead of running. Lock enforcement happens here in Python — not only by
# hiding the UI — so no backend operation can be reached before the user
# authenticates. Requests that must stay available while locked (unlock,
# settings of the interface itself, exiting) are left undecorated.
def requires_unlock(method):
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        if self.lock.enabled and not self.unlocked:
            return {"error_key": "lock.locked"}
        return method(self, *args, **kwargs)
    return wrapper


def user_facing(method):
    """Bridge wrapper: a failed operation must never die silently.

    The traceback is written to the application log and the frontend
    receives a translated error key it can report — no raw tracebacks,
    tokens or credentials cross the bridge. Methods that legitimately
    return None on user cancellation are unaffected (no exception raised).
    """
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception:
            logger.error("%s failed\n%s", method.__name__, traceback.format_exc())
            return {"error_key": "common.internalError"}
    return wrapper


def setup_logging():
    try:
        os.makedirs(config.get_log_dir(), exist_ok=True)
        log_path = os.path.join(config.get_log_dir(), "maildaan.log")
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            handlers=[logging.FileHandler(log_path, encoding="utf-8")],
        )
        logging.getLogger("webview").addHandler(
            logging.FileHandler(log_path, encoding="utf-8"))
    except OSError:
        logging.basicConfig(level=logging.CRITICAL)


class AppApi:
    """Bridge API exposed to the frontend as window.pywebview.api."""

    def __init__(self):
        # One-time, non-destructive adoption of a MailDaan 1.0 archive.
        try:
            legacy = accounts.adopt_legacy_account()
            if legacy:
                logger.info("adopted legacy single-account archive for %s",
                            legacy.get("email") or "(unknown)")
        except Exception:
            logger.error("legacy adoption failed\n%s", traceback.format_exc())
        self.settings = config.load_settings()
        self.lock = applock.AppLock()
        self.unlocked = not self.lock.enabled
        self.sync_state = None
        self.cancel_event = None
        self.sync_thread = None
        self.sync_account_id = None
        # Archive Health diagnostics: one background scan at a time,
        # strictly read-only, and its last result (per account, in memory
        # only — a scan result is re-derivable and never persisted).
        self.health_state = None
        self.health_cancel = None
        self.health_thread = None
        self.health_account_id = None
        self.last_health = None
        self.last_report = None
        # Email Security Inspector: one message inspection at a time, run
        # in the background like a health scan so the user sees live
        # progress and can cancel it. The last completed result (per
        # account and message, in memory only) is what the report export
        # builds from — never a frontend-supplied result.
        self.last_inspection = None
        self.inspection_state = None
        self.inspection_cancel = None
        self.inspection_thread = None
        self.inspection_account_id = None
        # Conversation (thread) metadata extraction: one resumable
        # background read of the archived EML headers per account. Strictly
        # additive metadata (the linkage columns of the messages table),
        # never a rewrite of archived content, and restart-safe: each
        # processed row is marked, so an interrupted run continues exactly
        # where it stopped.
        self.threads_state = None
        self.threads_cancel = None
        self.threads_thread = None
        self.threads_account_id = None
        # Term-index extraction for the Topic & Market Insights workspace:
        # one resumable background pass over the archived text per account.
        # Strictly additive rows (the topic_terms index plus the lifecycle
        # column of messages), never a rewrite of archived content, and
        # restart-safe: each processed row is marked, so an interrupted run
        # continues exactly where it stopped.
        self.topics_state = None
        self.topics_cancel = None
        self.topics_thread = None
        self.topics_account_id = None
        self.bootstrapped = False  # set by getInitialState (frontend live)
        self._password = ""  # in-memory only, cleared when sync ends
        self._lock = threading.Lock()
        self.updater = updater.UpdateManager(
            self, on_change=self._push_update_state)
        # Immediate first check in a background thread, then the periodic
        # schedule: never blocks startup, accounts or the archive.
        self.updater.start()

    # -------------------------------------------------------- application lock

    def _locked(self):
        return self.lock.enabled and not self.unlocked

    def getInitialState(self):
        self.settings = config.load_settings()
        registry = [accounts.public_account(a) for a in accounts.all_accounts()]
        active = self._resolve_active()
        logger.info("frontend bootstrap: %d account(s) configured", len(registry))
        self.bootstrapped = True
        return {
            "language": self.settings.get("language"),
            "theme": self.settings.get("theme") or "light",
            "accounts": registry,
            "active_account_id": active["id"] if active else None,
            "version": config.APP_VERSION,
            "pending_update_version": self.settings.get("pending_update_version"),
            "lock_enabled": self.lock.enabled,
            "locked": self._locked(),
            "contact_inactive_days": self.settings.get("contact_inactive_days")
            or 90,
        }

    def unlock(self, password):
        """Verify the application password and unlock this session."""
        if not self.lock.enabled:
            return {"ok": True, "unlocked": True}
        if self.lock.verify(password):
            self.unlocked = True
            return {"ok": True, "unlocked": True}
        return {"error_key": "lock.invalidPassword"}

    def getAppLockState(self):
        return {"enabled": self.lock.enabled}

    @requires_unlock
    def enableAppPassword(self, new_password, confirm):
        if self.lock.enabled:
            return {"error_key": "lock.alreadyEnabled"}
        if not isinstance(new_password, str) or len(new_password) < 8:
            return {"error_key": "lock.tooShort"}
        if new_password != confirm:
            return {"error_key": "lock.mismatch"}
        self.lock.enable(new_password)
        self.unlocked = True
        logger.info("application password enabled")
        return {"ok": True}

    @requires_unlock
    def changeAppPassword(self, current, new_password, confirm):
        if not self.lock.enabled:
            return {"error_key": "lock.notEnabled"}
        if not self.lock.verify(current):
            return {"error_key": "lock.invalidPassword"}
        if not isinstance(new_password, str) or len(new_password) < 8:
            return {"error_key": "lock.tooShort"}
        if new_password != confirm:
            return {"error_key": "lock.mismatch"}
        self.lock.enable(new_password)
        logger.info("application password changed")
        return {"ok": True}

    @requires_unlock
    def disableAppPassword(self, current):
        if not self.lock.enabled:
            return {"error_key": "lock.notEnabled"}
        if not self.lock.verify(current):
            return {"error_key": "lock.invalidPassword"}
        self.lock.disable()
        self.unlocked = True
        logger.info("application password disabled")
        return {"ok": True}

    # -------------------------------------------------------- accounts/themes

    def _resolve_active(self):
        account = accounts.get_account(self.settings.get("active_account_id"))
        if account is None:
            registry = accounts.all_accounts()
            fallback = registry[0] if registry else None
            if fallback:
                # Adopted atomically from the file's current contents: the
                # fallback is applied only when the file itself has no
                # resolvable active account, so a valid stored preference is
                # never overwritten by this snapshot save.
                def _adopt(s, cid=fallback["id"]):
                    if not accounts.get_account(s.get("active_account_id")):
                        s["active_account_id"] = cid
                self.settings = config.update_settings(_adopt)
                account = accounts.get_account(
                    self.settings.get("active_account_id")) or fallback
        return account

    def _active_paths(self):
        account = self._resolve_active()
        if account is None:
            return None, None
        return account, accounts.account_paths(account)

    def setLanguage(self, lang):
        if lang not in ("fa", "en"):
            return {"error": "invalid language"}
        # Atomic load -> modify -> save: the choice is merged into whatever
        # the settings file currently holds and can never be reverted by a
        # concurrent writer.
        self.settings = config.update_settings(
            lambda s: s.update(language=lang))
        return {"ok": True}

    def setTheme(self, theme):
        if theme not in ("light", "dark"):
            return {"error": "invalid theme"}
        self.settings = config.update_settings(
            lambda s: s.update(theme=theme))
        return {"ok": True}

    @requires_unlock
    def getAccounts(self):
        return [accounts.public_account(a) for a in accounts.all_accounts()]

    @requires_unlock
    @user_facing
    def addAccount(self, display_name, email, host, port):
        try:
            port = int(port)
        except (TypeError, ValueError):
            return {"error_key": "config.invalidPort"}
        if not host or not email:
            return {"error_key": "config.fillAllFields"}
        if not (1 <= port <= 65535):
            return {"error_key": "config.invalidPort"}
        try:
            account = accounts.create_account(display_name, email, host, port)
        except OSError as exc:
            # The account directory could not be created. The filesystem
            # detail is safe to show; the cause is logged as well.
            logger.warning("account creation failed for %s: %s", email, exc)
            return {"error_key": "accounts.createFailed",
                    "error_detail": str(exc)}
        if not self.settings.get("active_account_id"):
            # The first configured account becomes the active one; merged
            # into the file's current contents so no other setting is
            # overwritten by this default.
            def _first(s, aid=account["id"]):
                if not s.get("active_account_id"):
                    s["active_account_id"] = aid
            self.settings = config.update_settings(_first)
        return {"ok": True, "account": accounts.public_account(account)}

    @requires_unlock
    @user_facing
    def updateAccount(self, account_id, display_name, email, host, port):
        try:
            port = int(port)
        except (TypeError, ValueError):
            return {"error_key": "config.invalidPort"}
        if not host or not email:
            return {"error_key": "config.fillAllFields"}
        account = accounts.update_account(account_id, display_name=display_name,
                                          email=email, imap_host=host,
                                          imap_port=port)
        if account is None:
            return {"error_key": "accounts.notFound"}
        return {"ok": True, "account": accounts.public_account(account)}

    @requires_unlock
    @user_facing
    def removeAccount(self, account_id, delete_data=False):
        """Remove an account, optionally with all of its local data.

        delete_data=False removes only the registry entry: the archive,
        EML files and attachments stay on disk and are reattached
        automatically when the same mailbox is added again.
        delete_data=True additionally deletes the account's dedicated
        archive directory (never the server-side mailbox, and never another
        account's data).
        """
        account = accounts.get_account(account_id)
        if account is None:
            return {"error_key": "accounts.notFound"}
        if self.sync_running() and self.sync_account_id == account_id:
            return {"error_key": "accounts.removeWhileSyncing"}
        if self.health_scan_running() and \
                self.health_account_id == account_id:
            self._abort_health("account removal")
            self.last_health = None
        if self.inspection_running() and \
                self.inspection_account_id == account_id:
            self._abort_inspection("account removal")
        # Any held inspection of this account is void once the account
        # (and possibly its data) is removed.
        self.last_inspection = None
        bytes_deleted = 0
        if delete_data:
            try:
                result = accounts.remove_account_data(account)
                bytes_deleted = result.get("bytes", 0)
            except (OSError, ValueError) as exc:
                # Partial deletion is never reported as success: the account
                # stays registered so the user can retry or investigate.
                logger.warning("account data deletion failed for %s: %s",
                               account_id, exc)
                return {"error_key": "accounts.deleteFailed",
                        "error_detail": str(exc)}
        removed = accounts.remove_account(account_id)
        if not removed:
            return {"error_key": "accounts.notFound"}
        if not delete_data:
            # Keep the archive retrievable: the record allows reattaching the
            # retained archive when the same mailbox is added again.
            accounts.record_removed_archive(account)
        self.settings = config.load_settings()
        if self.settings.get("active_account_id") == account_id:
            registry = accounts.all_accounts()
            next_id = registry[0]["id"] if registry else None
            def _fix_active(s, removed=account_id, nid=next_id):
                if s.get("active_account_id") == removed:
                    s["active_account_id"] = nid
            self.settings = config.update_settings(_fix_active)
        return {"ok": True, "bytes": bytes_deleted}

    @requires_unlock
    @user_facing
    def queryMessageIds(self, filters_json, sort="newest"):
        """Ids of every message in the current filter scope (Select All)."""
        account, paths = self._active_paths()
        if account is None:
            return []
        filters = {}
        try:
            if filters_json:
                filters = json.loads(filters_json)
        except ValueError:
            filters = {}
        # Own addresses let the analytics drill-down predicates reuse the
        # report direction definition; ordinary archive filters never set
        # them, so the archive behavior is unchanged.
        own = export.own_addresses(account)
        with storage.ArchiveDB(paths["db"]) as db:
            rows = db.query_messages(filters, sort, page=1, page_size=1000000,
                                     own_addresses=own)
            return [r["id"] for r in rows]

    @requires_unlock
    @user_facing
    def deleteMessages(self, message_ids_json, folder_id=None):
        """Delete one or more messages from the LOCAL archive only.

        No IMAP deletion command is ever issued. The (folder, uid) pairs of
        the removed memberships are recorded as tombstones so an ordinary
        synchronization does not silently download them again, while failed
        or incomplete downloads stay fully eligible for retry. A message
        that also lives in another folder survives there untouched.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        # Never edit the archive while its own synchronization is writing
        # to the same database and attachment directory.
        if self.sync_running() and self.sync_account_id == account["id"]:
            return {"error_key": "sync.statusRunning"}
        # A health scan of this archive would observe the deletion: the
        # findings must not mix pre- and post-deletion states.
        if self.health_scan_running() and \
                self.health_account_id == account["id"]:
            return {"error_key": "health.scanRunning"}
        try:
            ids = json.loads(message_ids_json) if message_ids_json else []
        except ValueError:
            return {"error_key": "common.internalError"}
        if not isinstance(ids, list) or not ids:
            return {"error_key": "viewer.deleteNoneSelected"}
        # An inspection (running or held) of a message the user asked to
        # delete is void: its EML and attachment files may disappear, and
        # the report export must never describe a message the archive no
        # longer holds.
        if self.inspection_running() and self.inspection_state and \
                self.inspection_state.account_id == account["id"] and \
                self.inspection_state.message_id in ids:
            self._abort_inspection("message deleted")
        if self.last_inspection and \
                self.last_inspection.get("account_id") == account["id"] and \
                self.last_inspection.get("message_id") in ids:
            self.last_inspection = None
        folder = int(folder_id) if folder_id else None
        with storage.ArchiveDB(paths["db"]) as db:
            result = db.delete_messages(ids, folder_id=folder)
            referenced = db.referenced_attachment_paths(result.get("files", []))
        removed_files, missing = [], []
        for relpath in result.get("files", []):
            if not relpath:
                continue
            target = os.path.join(paths["root"], relpath)
            # Never remove a payload file that another message still uses.
            if relpath in referenced:
                continue
            try:
                if os.path.exists(target):
                    os.remove(target)
                    removed_files.append(relpath)
            except OSError as exc:
                logger.warning("could not remove archived file %s: %s", relpath, exc)
                missing.append(os.path.basename(relpath))
        if folder is None and result["messages"] == 0 and result["memberships"] == 0:
            return {"error_key": "viewer.notFound"}
        logger.info("local deletion: %d message(s), %d file(s) removed "
                    "(account %s)", result["messages"], len(removed_files),
                    account.get("email") or account.get("id"))
        response = {"ok": True, "messages": result["messages"],
                    "memberships": result["memberships"],
                    "files_removed": len(removed_files)}
        if missing:
            response["error_key"] = "viewer.deleteFilesFailed"
            response["error_detail"] = "; ".join(missing[:8])
        return response

    @requires_unlock
    def selectAccount(self, account_id):
        if self.sync_running() and self.sync_account_id != account_id:
            return {"error_key": "sync.switchWhileRunning"}
        if self.health_scan_running():
            # Switching accounts invalidates an ongoing scan's results:
            # cancel it and drop its partial result set so no other
            # account's findings can ever be served.
            self._abort_health("account switch")
            self.last_health = None
        if self.inspection_running():
            # Same rule for an ongoing message inspection: partial or
            # completed results of the previous account must not survive
            # the switch.
            self._abort_inspection("account switch")
        self.last_inspection = None
        account = accounts.get_account(account_id)
        if account is None:
            return {"error_key": "accounts.notFound"}
        self.settings = config.update_settings(
            lambda s: s.update(active_account_id=account_id))
        return {"ok": True, "account": accounts.public_account(account)}

    # ------------------------------------------------------------- syncing

    def sync_running(self):
        return bool(self.sync_thread and self.sync_thread.is_alive())

    @requires_unlock
    @user_facing
    def startSync(self, account_id, password, with_attachments=True):
        if self.sync_running():
            return {"error_key": "sync.statusRunning"}
        # A health scan only reads the archive, so it is cancelled (never
        # blocked) the moment a synchronization needs the same files.
        if self.health_scan_running():
            self._abort_health("synchronization started")
        if self.inspection_running() and \
                self.inspection_account_id == account_id:
            # A sync can insert, complete, merge or delete message rows, so
            # an ongoing inspection of the same archive is void.
            self._abort_inspection("synchronization started")
        if self.last_inspection and \
                self.last_inspection.get("account_id") == account_id:
            self.last_inspection = None
        account = accounts.get_account(account_id)
        if account is None:
            return {"error_key": "accounts.notFound"}
        host = account.get("imap_host")
        username = account.get("email")
        port = account.get("imap_port") or 993
        if not host or not account.get("email") or not password:
            return {"error_key": "config.fillAllFields"}
        self.settings = config.update_settings(
            lambda s: s.update(active_account_id=account_id))
        self.sync_account_id = account_id
        self._password = password
        self.cancel_event = threading.Event()
        self.sync_state = imap_sync.SyncState()
        self.last_report = None
        # Mark running synchronously so the frontend cannot observe an idle
        # snapshot in the gap between this call returning and the engine
        # thread becoming visible.
        with self.sync_state.lock:
            self.sync_state.running = True
            self.sync_state.status = "running"
            self.sync_state.account_id = account_id
            self.sync_state.account_email = account.get("email") or ""
        paths = accounts.account_paths(account)
        engine = imap_sync.SyncEngine(
            host, port, account["email"], password, self.sync_state,
            self.cancel_event, db_path=paths["db"], data_dir=paths["root"],
            account_id=account_id, account_email=account.get("email") or "",
            account=account, with_attachments=with_attachments)
        self.sync_thread = threading.Thread(target=self._run_sync, args=(engine,),
                                            name="maildaan-sync", daemon=True)
        self.sync_thread.start()
        return {"ok": True}

    def _run_sync(self, engine):
        try:
            self.last_report = engine.run()
        except Exception:
            logger.error("sync engine crashed\n%s", traceback.format_exc())
            self.last_report = {"status": "error", "errors": 1,
                                "error_key": "common.internalError",
                                "last_error": "internal error",
                                "new_messages": 0, "deduped": 0,
                                "elapsed": 0, "folders_processed": 0,
                                "account_id": self.sync_account_id}
        finally:
            self._password = ""
            account_id = self.sync_account_id
            self.sync_account_id = None
            report = self.last_report or {}
            if account_id:
                try:
                    accounts.update_account(
                        account_id,
                        last_sync_at=dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
                        last_sync_status=report.get("status") or "error")
                except Exception:
                    pass
            try:
                payload = json.dumps(report, ensure_ascii=False)
                # Pass the report as a JSON *string*: pushReport() runs
                # JSON.parse() on its argument.
                for window in webview.windows:
                    window.evaluate_js(
                        "window.maildaan && maildaan.pushReport('" +
                        payload.replace("\\", "\\\\").replace("'", "\\'") + "')")
            except Exception:
                pass

    @requires_unlock
    def getSyncProgress(self):
        if self.sync_state:
            snapshot = self.sync_state.snapshot()
            snapshot["sync_account_id"] = self.sync_account_id
            return snapshot
        return {"running": False, "status": "idle", "total_pending": 0,
                "total_processed": 0, "overall_percent": 0,
                "connected": False, "sync_account_id": None}

    @requires_unlock
    def cancelSync(self):
        if self.cancel_event:
            self.cancel_event.set()
        return {"ok": True}

    # ---------------------------------------------------------- archive health
    #
    # Read-only Archive Health diagnostics. Every endpoint resolves the
    # active account and reads only its own archive; scans run in the
    # background like synchronization, never block the interface, and no
    # check ever modifies, moves or re-downloads an archived file.

    def health_scan_running(self) -> bool:
        return bool(self.health_thread and self.health_thread.is_alive())

    def _abort_health(self, reason: str = "") -> None:
        """Cancel an ongoing scan. Scans are read-only, so cancelling is
        always safe: the partial results simply stay partial."""
        if self.health_cancel:
            self.health_cancel.set()
        if reason:
            logger.info("health scan cancelled (%s)", reason)

    def _health_abort_reason(self, account_id):
        """Why an ongoing scan must stop, or None. Re-checked between every
        batch so the scan can never outlive a lock or an account switch."""
        if self._locked():
            return "application locked"
        active = self.settings.get("active_account_id")
        if active and str(active) != str(account_id):
            return "active account changed"
        return None

    # ------------------------------------------------------- security inspector

    def inspection_running(self) -> bool:
        return bool(self.inspection_thread and
                    self.inspection_thread.is_alive())

    def _abort_inspection(self, reason: str = "") -> None:
        """Cancel an ongoing inspection. Inspections are read-only, so
        cancelling is always safe: no partial result is ever published."""
        if self.inspection_cancel:
            self.inspection_cancel.set()
        if reason:
            logger.info("message inspection cancelled (%s)", reason)

    def _inspection_abort_reason(self, account_id):
        """Why an ongoing inspection must stop, or None. Mirrors the health
        scan guard: an inspection must never outlive the account it reads,
        the application lock, or a synchronization that changes the archive."""
        if self._locked():
            return "application locked"
        active = self.settings.get("active_account_id")
        if active and str(active) != str(account_id):
            return "active account changed"
        if self.sync_running() and self.sync_account_id == account_id:
            return "synchronization started"
        return None

    # -------------------------------------------------- thread metadata extraction

    def threads_running(self) -> bool:
        return bool(self.threads_thread and self.threads_thread.is_alive())

    def _abort_threads(self, reason: str = "") -> None:
        """Cancel an ongoing extraction. The extraction only ever writes
        additive linkage metadata, so cancelling is always safe: the rows
        already processed stay marked, and the next run continues from
        there."""
        if self.threads_cancel:
            self.threads_cancel.set()
        if reason:
            logger.info("thread extraction cancelled (%s)", reason)

    def _threads_abort_reason(self, account_id):
        """Why an ongoing extraction must stop, or None. Same guards as an
        inspection: it must never outlive the account it reads, the
        application lock, or a synchronization that adds messages — a
        cancelled run restarts from the first unprocessed row, so no work
        is lost and no half-extracted state is ever presented as final."""
        if self._locked():
            return "application locked"
        active = self.settings.get("active_account_id")
        if active and str(active) != str(account_id):
            return "active account changed"
        if self.sync_running() and self.sync_account_id == account_id:
            return "synchronization started"
        return None

    # ------------------------------------------------------ term index extraction

    def topics_running(self) -> bool:
        return bool(self.topics_thread and self.topics_thread.is_alive())

    def _abort_topics(self, reason: str = "") -> None:
        """Cancel an ongoing term-index extraction. The extraction only
        ever inserts additive rows, so cancelling is always safe: the
        messages already indexed stay marked, and the next run continues
        from there."""
        if self.topics_cancel:
            self.topics_cancel.set()
        if reason:
            logger.info("topic extraction cancelled (%s)", reason)

    def _topics_abort_reason(self, account_id):
        """Why an ongoing term-index extraction must stop, or None. Same
        guards as the thread extraction: the run must never outlive the
        account it reads, the application lock, or a synchronization that
        adds messages to the archive it is indexing."""
        if self._locked():
            return "application locked"
        active = self.settings.get("active_account_id")
        if active and str(active) != str(account_id):
            return "active account changed"
        if self.sync_running() and self.sync_account_id == account_id:
            return "synchronization started"
        return None

    @requires_unlock
    @user_facing
    def healthOverview(self):
        """Archive overview: completeness, storage and sync statistics."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                overview = db.health_overview()
                sync_runs = db.health_sync_runs(15)
            overview.update(health.archive_disk_usage(paths["root"]))
            try:
                overview["database_bytes"] = os.path.getsize(paths["db"])
            except OSError:
                overview["database_bytes"] = None
            overview["last_health_scan"] = account.get("last_health_scan") \
                or ""
            overview["sync_runs"] = sync_runs
            return overview
        except Exception as exc:
            logger.error("health overview failed\n%s", traceback.format_exc())
            return {"error_key": "health.failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def startHealthScan(self, kind):
        """Start one background health scan ('quick' or 'full')."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        if self.health_scan_running():
            return {"error_key": "health.alreadyRunning"}
        if self.sync_running() and self.sync_account_id == account["id"]:
            return {"error_key": "health.syncRunning"}
        scan_kind = "full" if str(kind) == "full" else "quick"
        self.health_cancel = threading.Event()
        self.health_state = health.HealthState()
        self.health_account_id = account["id"]
        scan = health.HealthScan(
            paths["db"], paths["root"], account["id"],
            account.get("email") or "", self.health_state,
            self.health_cancel, scan_kind,
            abort_check=lambda: self._health_abort_reason(account["id"]))
        self.health_thread = threading.Thread(
            target=self._run_health, args=(scan,),
            name="maildaan-health", daemon=True)
        self.health_thread.start()
        return {"ok": True}

    def _run_health(self, scan):
        account_id = scan.account_id
        try:
            result = scan.run()
        except Exception:
            logger.error("health scan crashed\n%s", traceback.format_exc())
            try:
                scan.state.finish("error", None, "internal error")
            except Exception:
                pass
            result = {"account_id": account_id, "kind": scan.kind,
                      "status": "error", "summary": None, "findings": [],
                      "observations": []}
        finally:
            self.health_account_id = None
        if result.get("status") == "completed" and account_id:
            # Only a scan that ran to completion updates the "last
            # completed health scan" of this account.
            stamp = (result.get("summary") or {}).get("finished_at") \
                or storage.utc_now_iso()
            try:
                accounts.update_account(account_id,
                                        last_health_scan=stamp)
            except Exception:
                pass
        self.last_health = result

    @requires_unlock
    def getHealthProgress(self):
        """Snapshot of the running (or last finished) health scan."""
        if self.health_state:
            snapshot = self.health_state.snapshot()
            snapshot["health_account_id"] = self.health_account_id
            return snapshot
        return {"running": False, "status": "idle", "kind": None,
                "stage_key": "", "processed": 0, "total": 0,
                "percent": 0, "account_id": None, "account_email": "",
                "elapsed_seconds": 0, "error": "", "summary": None,
                "health_account_id": None}

    @requires_unlock
    def cancelHealthScan(self):
        self._abort_health("user request")
        return {"ok": True}

    @requires_unlock
    @user_facing
    def healthFindings(self, offset, limit, category, status):
        """One bounded page of the last scan's findings (or observed
        attachment hashes), optionally filtered. The scan result itself
        stays server-side: no unlimited inventory is ever transferred."""
        account, _paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        last = self.last_health
        if not last or last.get("account_id") != account["id"]:
            return {"rows": [], "total": 0, "empty_reason": "no_scan"}
        try:
            offset = max(0, int(offset or 0))
            limit = max(1, min(200, int(limit or 25)))
        except (TypeError, ValueError):
            offset, limit = 0, 25
        category = str(category or "").strip()
        status = str(status or "").strip()
        # Attachment hashes computed by a full check are observations, not
        # findings: they are served as their own explicitly labeled page.
        if status == "observed":
            observations = [{
                "category": "attachment",
                "status": "observed",
                "path": rel,
                "observed_hash": digest,
                "expected_hash": "",
                "explanation_key": "health.expAttachmentObserved",
                "message_id": None, "folder_id": None, "subject": "",
                "folder": "", "detail": "",
                "verified_at": (last.get("summary") or {}).get(
                    "finished_at") or "",
            } for rel, digest in (last.get("observations") or [])]
            if category and category != "attachment":
                observations = []
            return {"rows": observations[offset:offset + limit],
                    "total": len(observations),
                    "empty_reason": "empty" if not observations else "rows"}
        findings = last.get("findings") or []
        if category:
            findings = [f for f in findings if f.get("category") == category]
        if status:
            findings = [f for f in findings if f.get("status") == status]
        return {"rows": findings[offset:offset + limit],
                "total": len(findings),
                "empty_reason": "empty" if not findings else "rows"}

    @requires_unlock
    @user_facing
    def exportHealthReport(self, options_json):
        """Bilingual Excel workbook of the last health scan (Save As)."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        if self.health_scan_running() and \
                self.health_account_id == account["id"]:
            return {"error_key": "health.exportWhileRunning"}
        last = self.last_health
        if not last or last.get("account_id") != account["id"]:
            return {"error_key": "health.noScan"}
        options = self._parse_options(options_json)
        self.settings = config.load_settings()
        lang = (options.get("lang") or self.settings.get("language") or "en")
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        target = dialogs.save_dialog(
            "MailDaan", f"maildaan-health-{stamp}.xlsx", extension="xlsx")
        if not target:
            return None
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                overview = db.health_overview()
                sync_runs = db.health_sync_runs(15)
            overview.update(health.archive_disk_usage(paths["root"]))
            overview["last_health_scan"] = \
                account.get("last_health_scan") or ""
            try:
                database_bytes = os.path.getsize(paths["db"])
            except OSError:
                database_bytes = 0
            payload = {"health": last, "overview": overview,
                       "sync_runs": sync_runs,
                       "database_bytes": database_bytes}
            summary = export.build_health_report(payload, lang, account,
                                                 target)
        except Exception as exc:
            logger.error("health report generation failed\n%s",
                         traceback.format_exc())
            return {"error_key": "export.failed",
                    "error_detail": str(exc)}
        return summary

    # ------------------------------------------------------------- TLS trust

    @requires_unlock
    def trustServerCertificate(self, account_id, sha256):
        """Pin the presented server certificate for this account only.

        Binds the user's decision to exactly the fingerprint shown in the
        certificate dialog, so a certificate swapped in the meantime can
        never be trusted silently.
        """
        account = accounts.get_account(account_id)
        if account is None:
            return {"error_key": "accounts.notFound"}
        try:
            imaptls.save_pin(account, str(sha256 or ""))
        except ValueError:
            return {"error_key": "tls.changed"}
        logger.info("pinned server certificate for account %s", account_id)
        return {"ok": True}

    @requires_unlock
    @user_facing
    def importCaCertificate(self, account_id):
        """Import a custom trusted CA certificate (PEM) for this account."""
        account = accounts.get_account(account_id)
        if account is None:
            return {"error_key": "accounts.notFound"}
        source = dialogs.open_dialog("MailDaan", extension="pem")
        if not source:
            return None
        try:
            saved = imaptls.save_ca(account, source)
        except (ssl.SSLError, OSError, ValueError) as exc:
            logger.warning("CA import failed for account %s: %s", account_id, exc)
            return {"error_key": "tls.caFailed",
                    "error_detail": str(exc)}
        logger.info("imported custom CA for account %s", account_id)
        return {"ok": True, "path": saved}

    def exitApp(self, force=False):
        # Stop the automatic update schedule: no timer may survive the
        # window it would notify.
        self.updater.stop()
        if self.sync_running():
            if self.cancel_event:
                self.cancel_event.set()
            self.sync_thread.join(timeout=30)
        for window in webview.windows:
            try:
                window.destroy()
            except Exception:
                pass
        return {"ok": True}

    # -------------------------------------------------------------- archive

    @requires_unlock
    @user_facing
    def getStats(self):
        account, paths = self._active_paths()
        if account is None:
            return {"messages": 0, "total_size": 0, "contacts": 0,
                    "attachments": 0, "organizations": 0, "folders": 0,
                    "account_id": None}
        with storage.ArchiveDB(paths["db"]) as db:
            stats = db.archive_stats()
        stats["account_id"] = account["id"]
        return stats

    @requires_unlock
    @user_facing
    def listFolders(self):
        account, paths = self._active_paths()
        if account is None:
            return []
        with storage.ArchiveDB(paths["db"]) as db:
            return db.list_folders()

    @requires_unlock
    @user_facing
    def queryMessages(self, filters_json, sort="newest", page=1, page_size=50):
        account, paths = self._active_paths()
        if account is None:
            return {"total": 0, "page": int(page or 1), "rows": [],
                    "suggestion": None}
        filters = {}
        try:
            if filters_json:
                filters = json.loads(filters_json)
        except ValueError:
            filters = {}
        own = export.own_addresses(account)
        with storage.ArchiveDB(paths["db"]) as db:
            return db.search_query(filters, sort, int(page or 1),
                                   int(page_size or 50), own_addresses=own)

    @requires_unlock
    @user_facing
    def getMessage(self, message_id):
        account, paths = self._active_paths()
        if account is None:
            return None
        with storage.ArchiveDB(paths["db"]) as db:
            msg = db.get_message(int(message_id))
            if not msg:
                return None
            msg["eml_exists"] = os.path.exists(
                os.path.join(paths["root"], msg.get("eml_relpath") or ""))
            for att in msg["attachments"]:
                att["exists"] = os.path.exists(
                    os.path.join(paths["root"], att.get("relpath") or ""))
            return msg

    @requires_unlock
    @user_facing
    def saveAttachment(self, message_id, attachment_id):
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "common.saveFailed"}
        with storage.ArchiveDB(paths["db"]) as db:
            att = db.message_attachment(int(message_id), int(attachment_id))
        if not att:
            return {"error_key": "common.saveFailed"}
        src = os.path.join(paths["root"], att["relpath"])
        if not os.path.exists(src):
            # The row exists but the payload file does not: the message was
            # archived without attachments. Say so — it is recoverable.
            return {"error_key": "viewer.attachmentMissing"}
        # The stored payload uses a short physical name; the user saves the
        # original readable filename.
        original = storage.safe_filename(att["filename"]) if att.get("filename") else ""
        target = dialogs.save_dialog("MailDaan", original or att["filename_safe"])
        if not target:
            return None
        try:
            shutil.copy2(src, target)
        except OSError as exc:
            logger.warning("attachment save failed: %s", exc)
            return {"error_key": "common.saveFailed",
                    "error_detail": str(exc)}
        return {"path": target}

    @requires_unlock
    @user_facing
    def saveAllAttachments(self, message_id):
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "common.saveFailed"}
        with storage.ArchiveDB(paths["db"]) as db:
            msg = db.get_message(int(message_id))
            attachments = msg["attachments"] if msg else []
        if not attachments:
            return {"error_key": "common.saveFailed"}
        target_dir = dialogs.folder_dialog("MailDaan")
        if not target_dir:
            return None
        saved = []
        for att in attachments:
            src = os.path.join(paths["root"], att["relpath"])
            if not os.path.exists(src):
                continue
            original = storage.safe_filename(att["filename"]) if att.get("filename") else ""
            dest = os.path.join(target_dir, original or att["filename_safe"])
            base, ext = os.path.splitext(dest)
            counter = 1
            while os.path.exists(dest):
                dest = f"{base} ({counter}){ext}"
                counter += 1
            try:
                shutil.copy2(src, dest)
                saved.append(dest)
            except OSError:
                pass
        if not saved:
            # Either no payload file exists at all (attachment-free sync —
            # recoverable) or copying them failed; tell them apart.
            any_on_disk = any(
                os.path.exists(os.path.join(paths["root"], att["relpath"]))
                for att in attachments)
            if any_on_disk:
                return {"error_key": "common.saveFailed"}
            return {"error_key": "viewer.attachmentMissing"}
        return {"path": target_dir, "count": len(saved)}

    @requires_unlock
    @user_facing
    def saveEml(self, message_id):
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "common.saveFailed"}
        with storage.ArchiveDB(paths["db"]) as db:
            msg = db.get_message(int(message_id))
        if not msg:
            return {"error_key": "common.saveFailed"}
        src = os.path.join(paths["root"], msg["eml_relpath"] or "")
        if not os.path.exists(src):
            return {"error_key": "common.saveFailed"}
        from storage import safe_filename
        default = safe_filename(msg.get("subject") or "message", "message")[:120] + ".eml"
        target = dialogs.save_dialog("MailDaan", default, extension="eml")
        if not target:
            return None
        try:
            shutil.copy2(src, target)
        except OSError as exc:
            logger.warning("eml save failed: %s", exc)
            return {"error_key": "common.saveFailed",
                    "error_detail": str(exc)}
        return {"path": target}

    # --------------------------------------------- message security inspector

    @requires_unlock
    @user_facing
    def inspectMessage(self, message_id):
        """Security inspection of ONE archived message (read-only, offline).

        Everything the inspector reports is an observation labelled with a
        transparent evidence category; no SPF/DKIM/DMARC check is ever
        re-run here, no network lookup happens, and no archive file is
        modified. The inspection itself runs in the background — hashing a
        large attachment set can take seconds — so the frontend polls
        ``getInspectionProgress`` and may cancel at any time. Only a
        completed inspection is held server-side for the report export.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                msg = db.get_message(int(message_id))
        except (TypeError, ValueError):
            return {"error_key": "viewer.notFound"}
        if not msg:
            return {"error_key": "viewer.notFound"}
        if self.inspection_running():
            # One inspection at a time; the previous one is read-only, so
            # dropping it is always safe.
            self._abort_inspection("another message selected")
        self.inspection_cancel = threading.Event()
        state = security.InspectionState()
        state.begin(msg["id"], account["id"])
        self.inspection_state = state
        self.inspection_account_id = account["id"]

        def progress(name, done=None, total=None):
            state.stage(name, done, total)
            reason = self._inspection_abort_reason(account["id"])
            if reason:
                self._abort_inspection(reason)
                # Whatever voided this inspection (a sync that can change
                # rows, an account switch, a lock) also voids any held
                # result of the same account: it may no longer describe
                # the archive, and the export must never build from it.
                self.last_inspection = None

        def run():
            try:
                result = security.inspect_message(
                    msg, paths["root"], cancel=self.inspection_cancel,
                    progress=progress)
            except security.InspectionCancelled:
                state.finish("cancelled")
            except Exception:
                logger.error("message inspection crashed\n%s",
                             traceback.format_exc())
                state.finish("error", None, "internal error")
            else:
                state.finish("completed", result)
                self.last_inspection = {"account_id": account["id"],
                                        "message_id": msg["id"],
                                        "result": result}
            finally:
                self.inspection_account_id = None

        self.inspection_thread = threading.Thread(
            target=run, name="maildaan-inspection", daemon=True)
        self.inspection_thread.start()
        return {"ok": True, "message_id": msg["id"]}

    @requires_unlock
    def getInspectionProgress(self):
        """Snapshot of the running (or last finished) message inspection.
        The completed result travels in the snapshot, so the frontend
        never holds an inspection it cannot re-derive."""
        if self.inspection_state:
            snapshot = self.inspection_state.snapshot()
            snapshot["inspection_account_id"] = self.inspection_account_id
            return snapshot
        return {"running": False, "status": "idle", "stage_key": "",
                "percent": 0, "message_id": None, "account_id": None,
                "elapsed_seconds": 0, "result": None, "error_key": "",
                "inspection_account_id": None}

    @requires_unlock
    def cancelInspection(self):
        self._abort_inspection("user request")
        return {"ok": True}

    @requires_unlock
    @user_facing
    def exportMessageSecurityReport(self, message_id, options_json):
        """Bilingual Excel workbook of one message's security inspection.

        Exports the inspection held server-side, so the workbook can never
        be built from a stale or frontend-supplied result.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        try:
            message_id = int(message_id)
        except (TypeError, ValueError):
            return {"error_key": "viewer.notFound"}
        held = self.last_inspection
        if not held or held.get("account_id") != account["id"] or \
                held.get("message_id") != message_id:
            # No inspection of this message exists yet, or it belonged to
            # another account: never export a result that is not current.
            return {"error_key": "security.notInspected"}
        if self.inspection_running() and self.inspection_state and \
                self.inspection_state.message_id == message_id and \
                self.inspection_state.account_id == account["id"]:
            # This very message is being re-inspected: the held result is
            # now stale, so it must not be exported.
            return {"error_key": "security.alreadyRunning"}
        options = self._parse_options(options_json)
        lang = (options.get("lang") or
                config.load_settings().get("language") or "en")
        subject = held["result"].get("subject") or "message"
        default = storage.safe_filename(subject, "message")[:110]
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        target = dialogs.save_dialog(
            "MailDaan", f"maildaan-security-{default}-{stamp}.xlsx",
            extension="xlsx")
        if not target:
            return None
        try:
            export.build_message_security_report(held["result"], target, lang)
        except (OSError, ValueError) as exc:
            logger.warning("security report export failed: %s", exc)
            return {"error_key": "common.saveFailed",
                    "error_detail": str(exc)}
        return {"path": target}

    @requires_unlock
    @user_facing
    def exportMessage(self, message_id, fmt):
        """Export the currently opened message as a PDF document or a PNG
        image (subject, correspondents, date and body). The Save As dialog
        and the rendering live in email_export; the Excel report builder is
        not involved. Returns None when the user cancels the dialog."""
        if fmt not in ("pdf", "png"):
            return {"error_key": "common.saveFailed"}
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "common.saveFailed"}
        with storage.ArchiveDB(paths["db"]) as db:
            msg = db.get_message(int(message_id))
        if not msg:
            return {"error_key": "common.saveFailed"}
        lang = (self.settings or {}).get("language") or "en"
        return email_export.export_message(msg, lang, fmt)

    @requires_unlock
    @user_facing
    def downloadMissingAttachments(self, message_ids, password=None):
        """Download attachment payloads for previously skipped messages.

        Fetches the full RFC822 message for each partial row from IMAP,
        upgrades the row with attachment metadata and payload files, and
        drops duplicate rows that already have a complete copy.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        if not message_ids:
            return {"ok": True, "completed": 0}
        # A health scan only reads the archive, but its findings would be
        # observing the download: it is cancelled instead of racing it.
        if self.health_scan_running() and self.health_account_id == account["id"]:
            self._abort_health("attachment download started")
        # Same for an inspection: the download changes rows and payload
        # files, so its observations would describe pre-download state.
        if self.inspection_running() and \
                self.inspection_account_id == account["id"]:
            self._abort_inspection("attachment download started")
        if self.last_inspection and \
                self.last_inspection.get("account_id") == account["id"]:
            self.last_inspection = None
        host = account.get("imap_host")
        username = account.get("email")
        port = account.get("imap_port") or 993
        if not host or not username:
            return {"error_key": "config.fillAllFields"}
        if not password:
            return {"error_key": "config.fillAllFields"}
        completed = 0
        engine = imap_sync.SyncEngine(
            host, port, username, password, imap_sync.SyncState(),
            threading.Event(), db_path=paths["db"], data_dir=paths["root"],
            account_id=account.get("id", ""),
            account_email=account.get("email") or "",
            account=account, with_attachments=True)
        # The engine's database handle resolves folder ids to IMAP names.
        # ArchiveDB opens the SQLite file, so it must be closed again.
        engine.db = storage.ArchiveDB(paths["db"])
        try:
            # Partial rows must carry the message id: without it
            # complete_message() could never upgrade the row and the
            # downloaded payload would be silently discarded.
            with storage.ArchiveDB(paths["db"]) as db:
                rows = [dict(r) for r in db.conn.execute(
                    "SELECT m.id AS message_id, mf.folder_id, mf.uid, m.content_hash "
                    "FROM message_folders mf JOIN messages m ON m.id=mf.message_id "
                    "WHERE m.complete=0 AND mf.message_id IN (%s)"
                    % ",".join("?" * len(message_ids)),
                    [int(mid) for mid in message_ids]).fetchall()]
            client = engine._connect()
            try:
                for row in rows:
                    try:
                        client.select_folder(
                            engine._folder_imap_name(row["folder_id"]))
                        fetched = client.fetch([row["uid"]], ["BODY.PEEK[]"])
                        raw = engine._extract_raw(fetched, row["uid"])
                        if not raw:
                            continue
                        content_hash = hashlib.sha256(raw).hexdigest()
                        parsed = imap_sync.parse_message(raw, content_hash)
                        failed_atts = engine._write_files(raw, parsed)
                        if failed_atts:
                            # Keep the row incomplete: some payload files are
                            # still missing and the message stays retryable.
                            parsed["complete"] = False
                        with storage.ArchiveDB(paths["db"]) as db:
                            if db.complete_message(row["message_id"], parsed):
                                completed += 1
                            db.clear_sync_failure(row["folder_id"], row["uid"])
                    except Exception as exc:
                        logger.warning("attachment download failed for uid %s: %s",
                                       row.get("uid"), exc)
            finally:
                try:
                    client.logout()
                except Exception:
                    pass
        except imap_sync.SyncError as exc:
            logger.error("attachment download failed: %s", exc)
            result = {"error_key": exc.key}
            if exc.detail:
                result["error_detail"] = exc.detail
            return result
        except imaptls.CertificateRejected:
            # Trust decisions are handled by the synchronization flow; here
            # the user gets a plain explanation instead of protocol text.
            logger.error("attachment download failed: untrusted certificate for %s", host)
            return {"error_key": "sync.tlsError"}
        except (OSError, ssl.SSLError) as exc:
            failure = imap_sync._classify_connect_failure(exc, host, port)
            logger.error("attachment download failed: %s", exc)
            result = {"error_key": failure.key}
            if failure.detail:
                result["error_detail"] = failure.detail
            return result
        except Exception:
            logger.error("attachment download failed\n%s", traceback.format_exc())
            return {"error_key": "common.internalError"}
        finally:
            try:
                engine.db.close()
            except Exception:
                pass
        return {"ok": True, "completed": completed}

    # --------------------------------------------------------------- reporting

    @staticmethod
    def _parse_options(options_json):
        try:
            options = json.loads(options_json) if options_json else {}
        except ValueError:
            options = {}
        return options if isinstance(options, dict) else {}

    @requires_unlock
    @user_facing
    def reportFolders(self):
        """Folders of the active account, offered as report scope choices."""
        account, paths = self._active_paths()
        if account is None:
            return []
        with storage.ArchiveDB(paths["db"]) as db:
            return db.report_folders()

    @requires_unlock
    @user_facing
    def previewReportCount(self, options_json):
        """Approximate number of messages matching the configured scope.

        Shown in the report dialog before anything is generated, so the user
        can judge the scope without producing a file.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"count": 0}
        options = self._parse_options(options_json)
        scope = export.resolve_scope(options.get("scope") or {})
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return {"count": db.report_message_count(scope)}
        except Exception:
            logger.error("report preview failed\n%s", traceback.format_exc())
            return {"count": 0, "error_key": "export.failed"}

    @requires_unlock
    @user_facing
    def createReport(self, options_json):
        """Generate the configured Excel report (native Save As dialog)."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "export.failed"}
        options = self._parse_options(options_json)
        self.settings = config.load_settings()
        lang = (options.get("lang") or self.settings.get("language") or "en")
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        default = f"maildaan-report-{stamp}.xlsx"
        target = dialogs.save_dialog("MailDaan", default, extension="xlsx")
        if not target:
            return None
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                summary = export.build_report(db, options, lang, account, target)
        except Exception as exc:
            logger.error("report generation failed\n%s", traceback.format_exc())
            return {"error_key": "export.failed",
                    "error_detail": str(exc)}
        return summary

    # ------------------------------------------------------------- analytics

    def _analytics_lang(self, options):
        self.settings = config.load_settings()
        return (options.get("lang") or self.settings.get("language") or "en")

    @requires_unlock
    @user_facing
    def analyticsData(self, scope_json):
        """Aggregated analytics of the active account for one shared scope.

        Every figure is computed by SQLite over the archive of the active
        account only, reusing the approved definitions of the reports; see
        analytics.compute.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        options = self._parse_options(scope_json)
        lang = self._analytics_lang(options)
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return analytics.compute(
                    db, options, account, lang,
                    options.get("granularity") or "auto",
                    int(options.get("limit") or 10),
                    archive_root=paths["root"])
        except Exception as exc:
            logger.error("analytics computation failed\n%s",
                         traceback.format_exc())
            return {"error_key": "analytics.failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def analyticsExport(self, options_json):
        """Excel workbook of the current analytics scope (native Save As).

        Reuses the report builder's worksheet helpers and the exact scope
        wording, so the analytics workbook and the correspondence reports
        share one presentation layer.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "export.failed"}
        options = self._parse_options(options_json)
        # The workbook covers EVERY advanced section, not just the tab the
        # user happens to be looking at: the on-demand 'sections' key bounds
        # the live workspace, never the exported report.
        options.pop("sections", None)
        lang = self._analytics_lang(options)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        target = dialogs.save_dialog(
            "MailDaan", f"maildaan-analytics-{stamp}.xlsx", extension="xlsx")
        if not target:
            return None
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                payload = analytics.compute(
                    db, options, account, lang,
                    options.get("granularity") or "auto",
                    int(options.get("limit") or 10),
                    archive_root=paths["root"])
            summary = export.build_analytics_report(payload, lang, account,
                                                     target)
        except Exception as exc:
            logger.error("analytics export failed\n%s", traceback.format_exc())
            return {"error_key": "export.failed",
                    "error_detail": str(exc)}
        return summary

    @requires_unlock
    @user_facing
    def threadsStatus(self):
        """Pending thread metadata of the active account.

        Returns the count of archived messages whose recorded Message-ID,
        In-Reply-To and References headers have not been read yet. The
        analytics workspace withholds the conversation figures while this
        number is non-zero, so the user always knows why they are missing.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        snapshot = None
        if self.threads_state and \
                self.threads_state.account_id == account["id"]:
            snapshot = self.threads_state.snapshot()
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                pending = db.thread_pending_count(
                    analytics.THREAD_MISSING_RETRY_LIMIT)
        except Exception:
            logger.error("threads status failed\n%s", traceback.format_exc())
            return {"error_key": "analytics.failed"}
        if snapshot:
            snapshot["pending"] = pending
            return snapshot
        return {"running": False, "status": "idle", "pending": pending,
                "done": 0, "total": 0, "percent": 0.0, "linked": 0,
                "unreadable": 0, "parse_error": 0, "requeued": 0,
                "account_id": account["id"],
                "elapsed_seconds": 0.0, "error_key": ""}

    @requires_unlock
    @user_facing
    def threadsExtract(self):
        """Start the resumable thread-metadata extraction of the active
        account, or report that one is already running.

        The extraction reads each archived EML header block once, in
        batches, and persists the normalized linkage columns. It is
        restart-safe: every processed row is marked, so closing, cancelling
        or switching accounts only pauses the work — the next run continues
        with the first unprocessed message.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        if self.threads_running():
            return {"error_key": "analytics.threadsAlreadyRunning"}
        if self.sync_running() and self.sync_account_id == account["id"]:
            return {"error_key": "analytics.threadsSyncRunning"}
        self.threads_cancel = threading.Event()
        state = threads.ThreadExtractionState()
        state.begin(account["id"])
        self.threads_state = state
        self.threads_account_id = account["id"]

        def run():
            account_id = account["id"]
            try:
                with storage.ArchiveDB(paths["db"]) as db:
                    threads.extract_thread_metadata(
                        db, paths["root"], state,
                        cancel=self.threads_cancel,
                        abort_check=lambda: self._threads_abort_reason(
                            account_id))
            except Exception:
                logger.error("thread extraction crashed\n%s",
                             traceback.format_exc())
                state.finish("error", "analytics.threadsFailed")
            finally:
                self.threads_account_id = None

        self.threads_thread = threading.Thread(
            target=run, name="maildaan-threads", daemon=True)
        self.threads_thread.start()
        return {"ok": True}

    @requires_unlock
    def threadsCancel(self):
        self._abort_threads("user request")
        return {"ok": True}

    @requires_unlock
    @user_facing
    def threadsReparse(self, message_ids_json):
        """User-requested re-read of thread metadata (native, unbounded).

        Resets the given message rows (or the whole archive when none are
        given) back to pending and re-reads their stored EML header blocks
        in the background. Unlike the automatic retry of a missing payload
        file, an explicit user request is not bound by the attempt budget:
        every requested row is read again.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        if self.threads_running():
            return {"error_key": "analytics.threadsAlreadyRunning"}
        try:
            ids = json.loads(message_ids_json) if message_ids_json else None
            if isinstance(ids, list):
                ids = [int(i) for i in ids if i is not None]
            elif ids is not None:
                ids = None
        except ValueError:
            ids = None
        self.threads_cancel = threading.Event()
        state = threads.ThreadExtractionState()
        state.begin(account["id"])
        self.threads_state = state
        self.threads_account_id = account["id"]

        def run():
            account_id = account["id"]
            try:
                with storage.ArchiveDB(paths["db"]) as db:
                    threads.extract_thread_metadata(
                        db, paths["root"], state, message_ids=ids,
                        cancel=self.threads_cancel,
                        abort_check=lambda: self._threads_abort_reason(
                            account_id))
            except Exception:
                logger.error("thread re-parse crashed\n%s",
                             traceback.format_exc())
                state.finish("error", "analytics.threadsFailed")
            finally:
                self.threads_account_id = None

        self.threads_thread = threading.Thread(
            target=run, name="maildaan-threads-reparse", daemon=True)
        self.threads_thread.start()
        return {"ok": True}

    @requires_unlock
    @user_facing
    def saveChartDataUrl(self, data_url, suggested_name):
        """Save one chart image produced by ECharts (native Save As dialog).

        The frontend renders the chart and delivers a PNG data URL; the
        payload is decoded and written to the chosen path. Chart data is
        derived from the protected archive, so the endpoint stays locked.
        """
        if not data_url or not isinstance(data_url, str):
            return {"error_key": "analytics.invalidImage"}
        marker = ";base64,"
        if (not data_url.startswith("data:image/") or
                marker not in data_url):
            return {"error_key": "analytics.invalidImage"}
        try:
            import base64
            raw = base64.b64decode(data_url.split(marker, 1)[1])
        except Exception:
            return {"error_key": "analytics.invalidImage"}
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        name = (suggested_name or "chart") + "-" + stamp + ".png"
        target = dialogs.save_dialog("MailDaan", name, extension="png")
        if not target:
            return None
        try:
            with open(target, "wb") as fh:
                fh.write(raw)
        except OSError as exc:
            logger.error("chart image could not be saved\n%s", exc)
            return {"error_key": "export.failed",
                    "error_detail": str(exc)}
        return {"ok": True, "path": target}

    # ------------------------------------------ contacts & organizations
    #
    # The Contacts & Organizations workspace: one directory plus one profile
    # per entity (contact, email domain, explicitly stored organization),
    # the local organization directory edits and the bilingual entity
    # workbook. Every endpoint resolves the active account and aggregates
    # only its own archive under the app lock, so a figure can never cross
    # accounts; nothing touches IMAP and no message body is ever read.

    @staticmethod
    def _contact_inactive_days(settings):
        """Configured inactivity threshold (days, default 90)."""
        try:
            days = int((settings or {}).get("contact_inactive_days") or 90)
        except (TypeError, ValueError):
            days = 90
        return days if days > 0 else 90

    @requires_unlock
    @user_facing
    def contactsDirectory(self, options_json):
        """One page of the selected entity directory of the active account.

        The counts reuse the analytics scope (period, folders, direction,
        drafts handling) and the shared participant definition, so the
        directory reconciles with the analytics rankings of the same scope;
        see contacts.directory.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        options = self._parse_options(options_json)
        days = self._contact_inactive_days(config.load_settings())
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return contacts.directory(
                    db, account, options.get("scope") or {}, options,
                    inactive_days=days)
        except Exception as exc:
            logger.error("contacts directory failed\n%s",
                         traceback.format_exc())
            return {"error_key": "contacts.failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def contactsProfile(self, options_json):
        """One entity profile of the active account (overview plus the
        requested on-demand sections), see contacts.profile."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        options = self._parse_options(options_json)
        days = self._contact_inactive_days(config.load_settings())
        # The entity timeline follows the interface language exactly like the
        # analytics workspace: contacts.profile reads it out of the scope
        # configuration, so the request's top-level 'lang' (falling back to
        # the saved setting) is merged into the scope here.
        scope = dict(options.get("scope") or {})
        scope["lang"] = self._analytics_lang(options)
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return contacts.profile(
                    db, account, str(options.get("kind") or "contact"),
                    options.get("key") or "", scope,
                    sections=options.get("sections"),
                    archive_root=paths["root"], inactive_days=days,
                    limit=int(options.get("limit") or 10))
        except KeyError:
            return {"error_key": "contacts.notFound"}
        except ValueError as exc:
            return {"error_key": "contacts.invalidEntity",
                    "error_detail": str(exc)}
        except Exception as exc:
            logger.error("contacts profile failed\n%s",
                         traceback.format_exc())
            return {"error_key": "contacts.failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def contactsExport(self, options_json):
        """Excel workbook of one entity profile (native Save As).

        The workbook covers EVERY profile section, not just the tab the
        user happens to be viewing: the on-demand 'sections' key bounds the
        live profile, never the exported workbook.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "export.failed"}
        options = self._parse_options(options_json)
        options.pop("sections", None)
        lang = self._analytics_lang(options)
        days = self._contact_inactive_days(config.load_settings())
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        target = dialogs.save_dialog(
            "MailDaan", f"maildaan-contacts-{stamp}.xlsx", extension="xlsx")
        if not target:
            return None
        # Same language seam as the live profile: the workbook's activity
        # timeline aggregates by the Jalali calendar in Persian.
        scope = dict(options.get("scope") or {})
        scope["lang"] = lang
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                payload = contacts.profile(
                    db, account, str(options.get("kind") or "contact"),
                    options.get("key") or "", scope,
                    sections=None, archive_root=paths["root"],
                    inactive_days=days, limit=int(options.get("limit") or 10))
            summary = export.build_entity_report(payload, lang, account,
                                                 target)
        except KeyError:
            return {"error_key": "contacts.notFound"}
        except Exception as exc:
            logger.error("contacts export failed\n%s", traceback.format_exc())
            return {"error_key": "export.failed",
                    "error_detail": str(exc)}
        return summary

    @requires_unlock
    @user_facing
    def orgDirectoryCreate(self, name, note=""):
        """Create one explicitly associated organization."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return contacts.org_create(db, name, note)
        except Exception as exc:
            logger.error("org create failed\n%s", traceback.format_exc())
            return {"ok": False, "error": "failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def orgDirectoryUpdate(self, org_id, name, note=""):
        """Rename and/or re-note one organization."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return contacts.org_update(db, int(org_id or 0),
                                           name if name is not None else None,
                                           note)
        except Exception as exc:
            logger.error("org update failed\n%s", traceback.format_exc())
            return {"ok": False, "error": "failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def orgDirectoryDelete(self, org_id):
        """Delete one organization and ONLY its local associations.

        Archived messages, contacts and attachment records are never
        touched; the workspace refreshes its directories afterwards.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return contacts.org_delete(db, int(org_id or 0))
        except Exception as exc:
            logger.error("org delete failed\n%s", traceback.format_exc())
            return {"ok": False, "error": "failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def orgDirectoryAssociate(self, org_id, kind, value):
        """Store one domain or contact association. The account's own
        addresses and registered aliases are rejected as members."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return contacts.org_associate(db, int(org_id or 0),
                                              str(kind or ""), str(value or ""),
                                              account)
        except Exception as exc:
            logger.error("org associate failed\n%s", traceback.format_exc())
            return {"ok": False, "error": "failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def orgDirectoryDissociate(self, org_id, kind, value):
        """Remove one stored association; the matched messages stay."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return contacts.org_dissociate(db, int(org_id or 0),
                                                str(kind or ""),
                                                str(value or ""))
        except Exception as exc:
            logger.error("org dissociate failed\n%s", traceback.format_exc())
            return {"ok": False, "error": "failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def setContactInactiveDays(self, days):
        """Store the configured inactivity threshold of the workspace.

        The classification itself is recomputed on demand from the recorded
        dates, so the new threshold applies from the next directory or
        profile request; nothing needs to be invalidated on disk.
        """
        try:
            value = int(days)
        except (TypeError, ValueError):
            return {"error_key": "contacts.invalidThreshold"}
        if not (1 <= value <= 3650):
            return {"error_key": "contacts.invalidThreshold"}
        config.update_settings(lambda s: s.update(
            contact_inactive_days=value))
        return {"ok": True, "days": value}

    # --------------------------------------------------- topic & market insights
    #
    # Topic & Market Insights endpoints. Every endpoint resolves the active
    # account and works only on its own archive database, so topic data can
    # never cross accounts; all data stays local, nothing touches IMAP and
    # no external service is ever contacted — a topic is a stored local
    # research lens over the user's own archived correspondence, never a
    # claim about a verified market, demand, sentiment or intent.

    @requires_unlock
    @user_facing
    def topicsStatus(self):
        """Term-index coverage of the active account.

        Returns the extraction progress plus the counts of messages still
        pending, fully indexed, partially indexed (subject- or body-only
        text evidence) and without textual evidence. The workspace
        withholds or labels its figures while pending is non-zero, so the
        user always knows why a number covers only part of the archive.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        snapshot = None
        if self.topics_state and \
                self.topics_state.account_id == account["id"]:
            snapshot = self.topics_state.snapshot()
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                # Once-per-upgrade move of an old rowid term index to the
                # compact layout (~4x smaller). Only while nothing writes the
                # table; a failure leaves the old layout, which still works.
                if not self.topics_running():
                    db.topic_terms_migrate_layout()
                pending = db.topic_pending_count()
                coverage = db.topic_index_status()
                index = db.topic_terms_stats()
        except Exception:
            logger.error("topics status failed\n%s", traceback.format_exc())
            return {"error_key": "topics.failed"}
        if snapshot:
            snapshot["pending"] = pending
            snapshot["coverage"] = coverage
            snapshot["index"] = index
            return snapshot
        return {"running": False, "status": "idle", "pending": pending,
                "done": 0, "total": 0, "percent": 0.0, "terms": 0,
                "coverage": coverage, "index": index,
                "account_id": account["id"],
                "elapsed_seconds": 0.0, "error_key": ""}

    @requires_unlock
    @user_facing
    def topicsExtract(self):
        """Start the resumable term-index extraction of the active account,
        or report that one is already running.

        The extraction reads the stored subject and plain body of every
        archived message once, in batches, and persists the term index. It
        is restart-safe: every processed row is marked, so closing,
        cancelling or switching accounts only pauses the work — the next
        run continues with the first unprocessed message. Message bodies
        are never rescanned by the ordinary navigation afterwards: every
        figure is a SQL aggregation over the index.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        if self.topics_running():
            return {"error_key": "topics.alreadyRunning"}
        if self.sync_running() and self.sync_account_id == account["id"]:
            return {"error_key": "topics.syncRunning"}
        if self.threads_running() and \
                self.threads_account_id == account["id"]:
            return {"error_key": "topics.threadsRunning"}
        # An existing index may still sit in the old (rowid) layout: moving
        # it to the compact layout before writing makes the new batches land
        # in the smaller structure. Nothing else writes topic_terms here.
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                db.topic_terms_migrate_layout()
        except Exception:
            logger.error("topic layout migration before extraction failed\n%s",
                         traceback.format_exc())
        self.topics_cancel = threading.Event()
        state = topics.TopicExtractionState()
        state.begin(account["id"])
        self.topics_state = state
        self.topics_account_id = account["id"]

        def run():
            account_id = account["id"]
            try:
                with storage.ArchiveDB(paths["db"]) as db:
                    topics.extract_topic_index(
                        db, state,
                        cancel=self.topics_cancel,
                        abort_check=lambda: self._topics_abort_reason(
                            account_id))
            except Exception:
                logger.error("topic extraction crashed\n%s",
                             traceback.format_exc())
                state.finish("error", "topics.extractFailed")
            finally:
                self.topics_account_id = None

        self.topics_thread = threading.Thread(
            target=run, name="maildaan-topics", daemon=True)
        self.topics_thread.start()
        return {"ok": True}

    @requires_unlock
    def topicsCancel(self):
        """Cancel an ongoing term-index extraction. Already indexed
        messages stay marked; nothing is lost."""
        self._abort_topics("user request")
        return {"ok": True}

    @requires_unlock
    @user_facing
    def topicsReset(self):
        """Remove the derived term index of the active account and reclaim
        its database space.

        Only the derived index data is removed (topic_terms rows and the
        messages.topic_index lifecycle marks); archived messages,
        attachments, topic definitions, tags, notes and every other user
        datum stay untouched. Topic figures are unavailable afterwards and
        the index can be rebuilt at any time. The space is genuinely
        reclaimed: the result reports the database file size before and
        after a VACUUM, not a row count dressed up as disk space.
        """
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        if self.topics_running():
            return {"error_key": "topics.alreadyRunning"}
        if self.sync_running() and self.sync_account_id == account["id"]:
            return {"error_key": "topics.syncRunning"}
        if self.threads_running() and \
                self.threads_account_id == account["id"]:
            return {"error_key": "topics.threadsRunning"}
        db_path = paths["db"]
        try:
            before = os.path.getsize(db_path)
            with storage.ArchiveDB(db_path) as db:
                rows = db.topic_terms_stats()["rows"]
                db.topic_reparse()
                db.topic_vacuum()
            after = os.path.getsize(db_path)
        except Exception:
            logger.error("topic index removal failed\n%s",
                         traceback.format_exc())
            return {"error_key": "topics.resetFailed"}
        return {"ok": True, "rows_removed": rows,
                "db_bytes_before": before, "db_bytes_after": after,
                "reclaimed_bytes": max(0, before - after)}

    @requires_unlock
    @user_facing
    def topicsTerms(self, options_json):
        """Word and phrase frequency rankings of the active account, see
        topics.term_frequency."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        options = self._parse_options(options_json)
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return topics.term_frequency(db, account, options)
        except Exception as exc:
            logger.error("topics terms failed\n%s", traceback.format_exc())
            return {"error_key": "topics.failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def topicsList(self):
        """Every stored topic definition of the active account with its
        live message count."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return {"topics": topics.topic_list(db)}
        except Exception as exc:
            logger.error("topics list failed\n%s", traceback.format_exc())
            return {"error_key": "topics.failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def topicCreate(self, options_json):
        """Create one topic definition (validated before storage)."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        options = self._parse_options(options_json)
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return topics.create_topic(
                    db, options.get("name") or "",
                    str(options.get("match") or "any"),
                    str(options.get("sources") or "both"),
                    options.get("include") or [],
                    options.get("exclude") or [],
                    options.get("note") or "")
        except Exception as exc:
            logger.error("topic create failed\n%s", traceback.format_exc())
            return {"ok": False, "error_key": "topics.failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def topicUpdate(self, options_json):
        """Re-define one topic. The term index is definition-independent,
        so no re-indexing follows — the new definition is evaluated over
        the already indexed terms."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        options = self._parse_options(options_json)
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return topics.update_topic(
                    db, options.get("id") or 0,
                    options.get("name") or "",
                    str(options.get("match") or "any"),
                    str(options.get("sources") or "both"),
                    options.get("include") or [],
                    options.get("exclude") or [],
                    options.get("note") or "")
        except Exception as exc:
            logger.error("topic update failed\n%s", traceback.format_exc())
            return {"ok": False, "error_key": "topics.failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def topicDelete(self, options_json):
        """Delete one topic definition and only its keyword rows."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        options = self._parse_options(options_json)
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return topics.delete_topic(db, options.get("id") or 0)
        except Exception as exc:
            logger.error("topic delete failed\n%s", traceback.format_exc())
            return {"ok": False, "error_key": "topics.failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def topicStats(self, options_json):
        """Full statistics payload of one topic definition, see
        topics.topic_stats."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        options = self._parse_options(options_json)
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return topics.topic_stats(db, account,
                                          options.get("id") or 0, options)
        except Exception as exc:
            logger.error("topic stats failed\n%s", traceback.format_exc())
            return {"error_key": "topics.failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def topicsCompare(self, options_json):
        """Comparative analysis of the selected topics (exact pairwise
        overlap included), see topics.compare."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "accounts.none"}
        options = self._parse_options(options_json)
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                return topics.compare(db, account,
                                      options.get("topic_ids") or [],
                                      options)
        except Exception as exc:
            logger.error("topics compare failed\n%s", traceback.format_exc())
            return {"error_key": "topics.failed",
                    "error_detail": str(exc)}

    @requires_unlock
    @user_facing
    def topicsExport(self, options_json):
        """Excel workbook of the Topic & Market Insights workspace (native
        Save As). The workbook covers every topic of the request and the
        term-frequency rankings, never just the visible tab."""
        account, paths = self._active_paths()
        if account is None:
            return {"error_key": "export.failed"}
        options = self._parse_options(options_json)
        lang = self._analytics_lang(options)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        target = dialogs.save_dialog(
            "MailDaan", f"maildaan-topics-{stamp}.xlsx", extension="xlsx")
        if not target:
            return None
        try:
            with storage.ArchiveDB(paths["db"]) as db:
                payload = topics.export_payload(
                    db, account, options.get("topic_ids") or [], options)
            summary = export.build_topics_report(payload, lang, account,
                                                 target)
        except Exception as exc:
            logger.error("topics export failed\n%s", traceback.format_exc())
            return {"error_key": "export.failed",
                    "error_detail": str(exc)}
        return summary

    # ------------------------------------------------------- organization
    #
    # Local tags, starred messages, notes, saved searches and manual
    # collections. Every endpoint resolves the active account and works only
    # on its own archive database, so organization data can never cross
    # accounts; all data stays local and nothing touches IMAP.

    def _org_db(self):
        """Archive of the active account, or an error payload."""
        account, paths = self._active_paths()
        if account is None:
            return None, {"error_key": "accounts.none"}
        return storage.ArchiveDB(paths["db"]), None

    @staticmethod
    def _ids_json(value):
        """Parse a JSON list of message ids; a malformed payload matches
        nothing rather than raising."""
        try:
            data = json.loads(value) if value else []
        except ValueError:
            return []
        return [int(i) for i in data if i is not None] if isinstance(data, list) else []

    @requires_unlock
    @user_facing
    def listOrganization(self):
        db, err = self._org_db()
        if err:
            return err
        with db:
            return db.list_organization()

    @requires_unlock
    @user_facing
    def saveTag(self, name, color=""):
        db, err = self._org_db()
        if err:
            return err
        with db:
            tag_id = db.create_tag(name, color)
        if tag_id is None:
            return {"error_key": "org.nameEmptyOrTaken"}
        return {"id": tag_id}

    @requires_unlock
    @user_facing
    def updateTag(self, tag_id, name, color=""):
        db, err = self._org_db()
        if err:
            return err
        with db:
            ok = db.update_tag(int(tag_id), name, color)
        return {"ok": ok} if ok else {"error_key": "org.nameEmptyOrTaken"}

    @requires_unlock
    @user_facing
    def deleteTag(self, tag_id):
        db, err = self._org_db()
        if err:
            return err
        with db:
            ok = db.delete_tag(int(tag_id))
        return {"ok": ok}

    @requires_unlock
    @user_facing
    def tagMessages(self, message_ids_json, add_tags_json, remove_tags_json):
        db, err = self._org_db()
        if err:
            return err
        ids = self._ids_json(message_ids_json)
        try:
            adds = json.loads(add_tags_json) if add_tags_json else []
            rems = json.loads(remove_tags_json) if remove_tags_json else []
        except ValueError:
            return {"error_key": "common.internalError"}
        with db:
            applied = db.set_message_tags(ids, adds or [], rems or [])
        return {"applied": applied}

    @requires_unlock
    @user_facing
    def setStarred(self, message_ids_json, starred):
        db, err = self._org_db()
        if err:
            return err
        ids = self._ids_json(message_ids_json)
        with db:
            applied = db.set_starred(ids, bool(starred))
        return {"applied": applied}

    @requires_unlock
    @user_facing
    def saveNote(self, message_id, text):
        db, err = self._org_db()
        if err:
            return err
        body = text if isinstance(text, str) else (str(text) if text is not None else "")
        if len(body) > storage.NOTE_MAX:
            return {"error_key": "org.noteTooLong", "error_detail": str(storage.NOTE_MAX)}
        with db:
            ok = db.set_note(int(message_id), body)
        return {"ok": ok} if ok else {"error_key": "viewer.notFound"}

    @requires_unlock
    @user_facing
    def saveCollection(self, name):
        db, err = self._org_db()
        if err:
            return err
        with db:
            collection_id = db.create_collection(name)
        if collection_id is None:
            return {"error_key": "org.nameEmptyOrTaken"}
        return {"id": collection_id}

    @requires_unlock
    @user_facing
    def updateCollection(self, collection_id, name):
        db, err = self._org_db()
        if err:
            return err
        with db:
            ok = db.update_collection(int(collection_id), name)
        return {"ok": ok} if ok else {"error_key": "org.nameEmptyOrTaken"}

    @requires_unlock
    @user_facing
    def deleteCollection(self, collection_id):
        db, err = self._org_db()
        if err:
            return err
        with db:
            ok = db.delete_collection(int(collection_id))
        return {"ok": ok}

    @requires_unlock
    @user_facing
    def updateCollectionMembers(self, collection_id, add_ids_json, remove_ids_json):
        db, err = self._org_db()
        if err:
            return err
        try:
            adds = json.loads(add_ids_json) if add_ids_json else []
            rems = json.loads(remove_ids_json) if remove_ids_json else []
        except ValueError:
            return {"error_key": "common.internalError"}
        with db:
            applied = db.update_collection_members(int(collection_id), adds or [], rems or [])
        return {"applied": applied}

    @requires_unlock
    @user_facing
    def saveSearch(self, name, filters_json):
        db, err = self._org_db()
        if err:
            return err
        filters = {}
        try:
            parsed = json.loads(filters_json) if filters_json else {}
            if isinstance(parsed, dict):
                filters = parsed
        except ValueError:
            return {"error_key": "common.internalError"}
        with db:
            search_id = db.create_saved_search(name, filters)
        if search_id is None:
            return {"error_key": "org.nameEmptyOrTaken"}
        return {"id": search_id}

    @requires_unlock
    @user_facing
    def updateSearch(self, search_id, name, filters_json):
        db, err = self._org_db()
        if err:
            return err
        filters = {}
        try:
            parsed = json.loads(filters_json) if filters_json else {}
            if isinstance(parsed, dict):
                filters = parsed
        except ValueError:
            return {"error_key": "common.internalError"}
        with db:
            ok = db.update_saved_search(int(search_id), name, filters)
        return {"ok": ok} if ok else {"error_key": "org.nameEmptyOrTaken"}

    @requires_unlock
    @user_facing
    def deleteSearch(self, search_id):
        db, err = self._org_db()
        if err:
            return err
        with db:
            ok = db.delete_saved_search(int(search_id))
        return {"ok": ok}

    # ------------------------------------------------------------ external

    @requires_unlock
    def openExternal(self, url):
        if not url:
            return {"error": "no url"}
        if url != config.DEVELOPER_URL:
            return {"error": "blocked"}
        try:
            os.startfile(url)  # Windows: default browser
        except OSError as exc:
            return {"error": str(exc)}
        return {"ok": True}

    # ----------------------------------------------------------- updates

    def _push_update_state(self, payload):
        """Tell the frontend that update availability changed (badge update).

        Mirrors the sync-report push: the payload travels as a JSON string
        and maildaan.pushUpdateState() parses it. Called from the updater's
        background thread, so it must tolerate a frontend that is not there
        yet — bootstrapping pulls the state itself through getUpdateState().
        """
        try:
            data = json.dumps(payload, ensure_ascii=False)
            for window in webview.windows:
                window.evaluate_js(
                    "window.maildaan && maildaan.pushUpdateState('" +
                    data.replace("\\", "\\\\").replace("'", "\\'") + "')")
        except Exception:
            pass

    def checkForUpdates(self, force=False):
        return self.updater.check(force=force)

    def getUpdateState(self):
        return self.updater.result()

    def startUpdateDownload(self):
        return self.updater.start_download()

    def cancelUpdateDownload(self):
        return self.updater.cancel_download()

    def updateDownloadProgress(self):
        return self.updater.progress_state()

    @user_facing
    def installUpdate(self):
        return self.updater.install()

    def clearPendingUpdate(self):
        """Drop the pending-update record so the post-update notice is shown
        at most once. The restarted application calls this after it has
        presented (or deliberately not presented) the verification result."""
        try:
            config.update_settings(
                lambda s: s.pop("pending_update_version", None))
        except Exception:
            logger.info("could not clear the pending update record")
        return {"ok": True}


def log_startup_exception(exc):
    """Write a startup failure traceback to %LOCALAPPDATA%\\MailDaan\\logs.

    The packaged executable has no console and pywebview discards stderr,
    so otherwise these errors would be invisible. No user data is logged.
    """
    try:
        os.makedirs(config.get_log_dir(), exist_ok=True)
        path = os.path.join(config.get_log_dir(), "startup.log")
        with open(path, "a", encoding="utf-8") as fh:
            stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            fh.write(f"\n=== {stamp} startup failure ===\n")
            traceback.print_exc(file=fh)
    except OSError:
        pass


def show_startup_error(lang, message_key="startupFailed"):
    """Short localized dialog when the application window cannot start.

    The actual error is written to the application log by the caller; the
    dialog points the user at the log folder and (for the missing-runtime
    case) at the Microsoft WebView2 Runtime.
    """
    try:
        import ctypes
        try:
            locale_path = os.path.join(config.get_ui_dir(), "locales",
                                       (lang or "en") + ".json")
            with open(locale_path, "r", encoding="utf-8") as fh:
                message = json.load(fh).get("common", {}).get(message_key, "")
        except (OSError, ValueError):
            message = ""
        if not message:
            message = ("MailDaan could not start. The cause was recorded in "
                       "the MailDaan log folder.")
        ctypes.windll.user32.MessageBoxW(0, message, "MailDaan", 0x10)
    except Exception:
        pass


def webview2_runtime_present():
    """True when a usable Edge WebView2 runtime is installed.

    MailDaan uses the Microsoft Edge WebView2 Evergreen Runtime that is
    preinstalled on Windows 11 and distributed to Windows 10 through
    Windows Update. This probes Microsoft's documented Evergreen registry
    locations (per-machine and per-user installs) and, as a fallback that
    also recognizes less common layouts, the runtime's install folders on
    disk. Used for startup diagnostics and to refuse running without any
    usable runtime.
    """
    import winreg

    client_key = (r"Microsoft\EdgeUpdate\Clients"
                  "\\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}")
    locations = (
        # per-machine install, as documented for 64-bit Windows
        (winreg.HKEY_LOCAL_MACHINE,
         "SOFTWARE\\WOW6432Node\\" + client_key),
        # some builds register under the native key as well
        (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\" + client_key),
        # per-user install
        (winreg.HKEY_CURRENT_USER, "Software\\" + client_key),
    )
    for root, subkey in locations:
        try:
            with winreg.OpenKey(root, subkey) as handle:
                version, _ = winreg.QueryValueEx(handle, "pv")
        except OSError:
            continue
        if _version_greater_than_zero(str(version)):
            return True

    # Fallback: look for the runtime binaries themselves (covers layouts
    # that do not expose the documented registry key).
    pf = os.environ.get("ProgramFiles") or r"C:\Program Files"
    pf86 = os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
    for base in (pf, pf86, local):
        root = os.path.join(base, "Microsoft", "EdgeWebView", "Application")
        if os.path.isdir(root):
            for name in os.listdir(root):
                if os.path.exists(os.path.join(root, name, "msedgewebview2.exe")):
                    return True
    return False


def _version_greater_than_zero(version):
    """Microsoft's documented Evergreen test: `pv` > "0.0.0.0" means installed."""
    try:
        parts = [int(part) for part in str(version).strip().split(".")[:4]]
    except ValueError:
        return False
    return any(part > 0 for part in parts)


def configure_webview2_runtime():
    """Point pywebview and the WebView2 loader at a bundled runtime, if any.

    MailDaan normally runs on the system-installed Microsoft Edge WebView2
    Evergreen Runtime (preinstalled on Windows 11, distributed to Windows 10
    via Windows Update, and installed on demand by setup). If a Fixed Version
    runtime folder is present inside the application folder, it takes
    precedence. Must run before webview.start(): pywebview evaluates
    WEBVIEW2_RUNTIME_PATH once while loading its Windows backend.
    """
    runtime_dir = config.get_webview2_runtime_dir()
    if not runtime_dir:
        logger.info(
            "no bundled WebView2 runtime found under %s; MailDaan will use "
            "the system-installed Evergreen runtime",
            os.path.join(config._packaged_base(), "webview2_runtime"))
        return
    # Microsoft's documented variable for the Fixed Version runtime folder.
    os.environ.setdefault("WEBVIEW2_BROWSER_EXECUTABLE_FOLDER", runtime_dir)
    # pywebview's EdgeChromium backend maps this to the WinForms
    # CoreWebView2CreationProperties.BrowserExecutableFolder.
    webview.settings["WEBVIEW2_RUNTIME_PATH"] = runtime_dir
    logger.info("using bundled WebView2 Fixed Version runtime: %s", runtime_dir)


def ensure_webview2_runtime_available(lang=None):
    """Refuse to start when no usable WebView2 runtime is installed.

    pywebview's Windows backend silently falls back to the long-deprecated
    MSHTML (Trident/IE11) engine when it cannot detect a WebView2 runtime.
    That would render MailDaan's Persian RTL interface incorrectly and
    without any of the Chromium features the frontend relies on, so fail
    loudly with the localized message instead of starting a broken window.
    """
    if config.get_webview2_runtime_dir():
        return  # a Fixed Version runtime is bundled with this build
    if webview2_runtime_present():
        return  # the system Evergreen runtime is available
    logger.error(
        "no usable WebView2 runtime was found (neither a bundled runtime "
        "nor a system-installed Evergreen runtime); refusing to fall back "
        "to the legacy MSHTML engine")
    show_startup_error(lang, "webview2Missing")
    sys.exit(1)


def start_frontend_watchdog(api, timeout=30):
    """Replace a silently blank window with a clear, actionable message.

    WebView2 can fail to initialize after the native window has already
    opened. pywebview only logs the error, leaving a white window with no
    UI. If the frontend has not bootstrapped by `timeout` seconds, log the
    diagnosis (including which runtime was configured) and tell the user
    where to find it.
    """
    def watch():
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if api.bootstrapped:
                return
            time.sleep(1)
        if api.bootstrapped:
            return
        logger.error(
            "frontend did not bootstrap within %ss — the WebView2 runtime "
            "failed to initialize (renderer=%s, configured runtime=%s, "
            "system runtime files present=%s)",
            timeout, getattr(webview, "renderer", "unknown"),
            webview.settings.get("WEBVIEW2_RUNTIME_PATH") or "(system)",
            webview2_runtime_present())
        show_startup_error(api.settings.get("language"))

    threading.Thread(target=watch, name="maildaan-watchdog",
                     daemon=True).start()


# MailDaan must run exactly once per Windows session: an in-app update
# closes this process and the installer relaunches the app, and a user
# double-clicking the shortcut at the same instant must not open a second
# window over the same archive. The first process to start holds a named
# mutex for its whole lifetime; a later process finds it and exits quietly,
# leaving the running instance untouched.
_SINGLE_INSTANCE_MUTEX = None


def acquire_single_instance_lock():
    """Create the per-session single-instance mutex.

    Returns the mutex handle for the caller to keep alive for the whole
    process lifetime, or None when another MailDaan instance already holds
    it. The name is prefixed with 'Local\\' so the lock is per-session
    instead of spanning Terminal Services sessions.
    """
    import ctypes
    import ctypes.wintypes
    error_already_exists = 183
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [
        ctypes.wintypes.LPCVOID, ctypes.wintypes.BOOL, ctypes.wintypes.LPCWSTR]
    name = "Local\\MailDaan-instance-" + config.APP_ID
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle or kernel32.GetLastError() == error_already_exists:
        if handle:
            kernel32.CloseHandle(handle)
        return None
    return handle


def main():
    setup_logging()
    global _SINGLE_INSTANCE_MUTEX
    _SINGLE_INSTANCE_MUTEX = acquire_single_instance_lock()
    if _SINGLE_INSTANCE_MUTEX is None:
        logger.info("another MailDaan instance is already running; exiting")
        return
    logger.info("MailDaan %s starting", config.APP_VERSION)
    settings = config.load_settings()
    configure_webview2_runtime()
    logger.info("webview2 runtime: bundled=%s, system evergreen present=%s",
                webview.settings.get("WEBVIEW2_RUNTIME_PATH") or "(none)",
                webview2_runtime_present())
    ensure_webview2_runtime_available(settings.get("language"))

    icon_path = os.path.join(config.get_asset_dir(), "maildaan.ico")
    if not os.path.exists(icon_path):
        icon_path = None

    # Point at the entry HTML file itself: a directory URL resolves to the
    # server root "/", which pywebview's static route cannot serve
    # (asset() requires a file argument and fails with HTTP 500).
    index_path = os.path.join(config.get_ui_dir(), "index.html")
    if not os.path.exists(index_path):
        log_startup_exception(FileNotFoundError(index_path))
        show_startup_error(settings.get("language"))
        sys.exit(1)

    api = AppApi()
    try:
        window = webview.create_window(
            "MailDaan",
            url=index_path,
            js_api=api,
            width=1280,
            height=840,
            min_size=(960, 600),
            confirm_close=False,
            # pywebview disables text selection by default (it injects
            # 'body { user-select: none; cursor: default }'). MailDaan is an
            # email *reader*: the subject, addresses, date and message body
            # must be selectable and copyable, with a normal text cursor.
            text_select=True,
        )

        def on_closing():
            if api.sync_running():
                try:
                    window.evaluate_js(
                        "window.maildaan && maildaan.handleExitRequest();")
                except Exception:
                    pass
                return False  # JS will call exitApp() after confirmation
            return True

        window.events.closing += on_closing

        start_frontend_watchdog(api)
        webview.start(debug=False, http_server=True, icon=icon_path)
    except Exception:
        log_startup_exception(sys.exc_info()[1])
        show_startup_error(settings.get("language"))
        sys.exit(1)

    # Window closed — stop workers and finish cleanly.
    logger.info("window closed (renderer=%s)", getattr(webview, "renderer", "unknown"))
    if api.sync_running():
        if api.cancel_event:
            api.cancel_event.set()
        api.sync_thread.join(timeout=30)
    logging.shutdown()


if __name__ == "__main__":
    main()
