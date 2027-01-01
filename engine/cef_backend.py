"""CEF (cefpython3 147+) backend wrapped behind Qt widgets and signals for Aveor UI.

cefpython3==147.0.dev1324 API constraints documented by empirical verification:
- No V8 Isolated World execution API (PyFrame.ExecuteJavascript runs in Main World).
  Privileged actions must never be exposed on window, and page-action IPC verifies
  local file origins, browser identity, and per-call single-use nonces.
- No per-browser RequestContext API: true incognito storage/cache/HSTS isolation runs
  via a dedicated off-the-record subprocess (--incognito with empty root_cache_path,
  empty cache_path, persist_session_cookies=False), while in-process off-the-record views
  additionally enforce cookie blocking, SkipCache flags, Cookie header stripping, and
  disabled LocalStorage/Databases.
- No DownloadHandler (OnBeforeDownload/OnDownloadUpdated), PermissionHandler, AudioHandler
  (OnAudioStateChange/SetAudioMuted), or FindHandler (OnFindResult) bindings are exposed:
  downloads run through CEF's native WebRequest stack (plus attachment detection on
  ERR_ABORTED), audio mute operates only on same-origin DOM media elements, and site
  permission/live cache limits are explicitly surfaced to the UI.
"""
from __future__ import annotations

import atexit
import collections
import ctypes
from ctypes import wintypes
from enum import Enum, IntFlag
import hmac
from html import escape as html_escape
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
from urllib.parse import quote, unquote, urlparse
import urllib.request

from cefpython3 import cefpython as cef
from PySide6.QtCore import QObject, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import QWidget
import shiboken6

_ENGINE_INITIALIZED = False
_ENGINE_SHUTDOWN = False
_ENGINE_INCOGNITO = False
_IN_MESSAGE_LOOP = False
_PUMP_TIMER: QTimer | None = None
_ACTIVE_VIEWS: set["CefWebView"] = set()
_VIEWS_BY_BROWSER_ID: dict[int, "CefWebView"] = {}
_RECENT_REQUEST_CONTEXT: dict[str, collections.deque[tuple[int, bool, float]]] = {}
_REQUEST_CONTEXT_LOCK = threading.Lock()
_ACTIVE_WEB_REQUESTS: set[object] = set()
_CACHE_DIR: Path | None = None
_EPHEMERAL_INCOGNITO_DIR: Path | None = None
_DEVTOOLS_LOG = logging.getLogger("aveor.devtools")


class EngineWebAttribute(Enum):
    """Engine-agnostic web attribute flags replacing QtWebEngineSettings.WebAttribute."""

    JavascriptEnabled = 0
    LocalStorageEnabled = 1
    FullScreenSupportEnabled = 2
    DnsPrefetchEnabled = 3
    BackForwardCacheEnabled = 4
    HyperlinkAuditingEnabled = 5
    WebGLEnabled = 6
    Accelerated2dCanvasEnabled = 7
    ScrollAnimatorEnabled = 8
    PlaybackRequiresUserGesture = 9


class EngineLoadStatus(Enum):
    LoadStartedStatus = 0
    LoadStoppedStatus = 1
    LoadSucceededStatus = 2
    LoadFailedStatus = 3


class EngineErrorDomain(Enum):
    NoErrorDomain = 0
    InternalErrorDomain = 1
    ConnectionErrorDomain = 2
    CertificateErrorDomain = 3
    HttpErrorDomain = 4
    DnsErrorDomain = 5
    HttpStatusCodeDomain = 6


class EngineLifecycleState(Enum):
    Active = 0
    Frozen = 1
    Discarded = 2


class EngineRenderProcessTerminationStatus(Enum):
    NormalTerminationStatus = 0
    AbnormalTerminationStatus = 1
    CrashedTerminationStatus = 2
    KilledTerminationStatus = 3


class EngineFindFlag(IntFlag):
    FindBackward = 1
    FindCaseSensitively = 2


class EngineDestinationType(Enum):
    InNewWindow = 0
    InNewTab = 1
    InNewDialog = 2
    InNewBackgroundTab = 3


class EnginePermissionType(Enum):
    Unsupported = 0
    Notifications = 1
    Geolocation = 2
    MediaAudioCapture = 3
    MediaVideoCapture = 4
    MediaAudioVideoCapture = 5
    DesktopVideoCapture = 6
    DesktopAudioVideoCapture = 7
    ClipboardReadWrite = 8
    MouseLock = 9
    LocalFontsAccess = 10


class EnginePermissionState(Enum):
    Invalid = 0
    Ask = 1
    Granted = 2
    Denied = 3


class EnginePermission:
    """Engine-agnostic permission container replacing QWebEnginePermission."""

    PermissionType = EnginePermissionType
    State = EnginePermissionState

    def __init__(
        self,
        origin: QUrl | None = None,
        ptype: EnginePermissionType = EnginePermissionType.Unsupported,
        state: EnginePermissionState = EnginePermissionState.Ask,
    ):
        self._origin = origin or QUrl()
        self._ptype = ptype
        self._state = state
        self._valid = True

    def isValid(self) -> bool:
        return self._valid

    def origin(self) -> QUrl:
        return self._origin

    def permissionType(self) -> EnginePermissionType:
        return self._ptype

    def state(self) -> EnginePermissionState:
        return self._state

    def grant(self) -> None:
        self._state = EnginePermissionState.Granted

    def deny(self) -> None:
        self._state = EnginePermissionState.Denied

    def reset(self) -> None:
        self._state = EnginePermissionState.Ask


class EngineCertificateErrorType(Enum):
    CertificateAuthorityInvalid = -202
    CertificateCommonNameInvalid = -200
    CertificateDateInvalid = -201
    CertificateInvalid = -207
    CertificateRevoked = -206
    CertificateUnableToCheckRevocation = -205
    CertificateContainsErrors = -203


class CefCertificateError:
    """Certificate error wrapper bridging CEF OnCertificateError to Qt UI handlers."""

    Type = EngineCertificateErrorType

    _DESC_MAP = {
        -200: "Имя узла не совпадает с сертификатом",
        -201: "Срок действия сертификата истёк или ещё не наступил",
        -202: "Недоверенный центр сертификации",
        -203: "Сертификат содержит ошибки",
        -205: "Не удалось проверить отзыв сертификата",
        -206: "Сертификат был отозван",
        -207: "Недействительный сертификат",
    }

    def __init__(
        self,
        cert_error: int,
        request_url: str,
        callback=None,
        main_frame: bool = True,
    ):
        self._cert_error = int(cert_error)
        self._url = QUrl(request_url)
        self._callback = callback
        self._main_frame = bool(main_frame)
        self._deferred = False
        self._resolved = False
        self._accepted = False

    def isMainFrame(self) -> bool:
        return self._main_frame

    def isOverridable(self) -> bool:
        return self._cert_error != -206

    def url(self) -> QUrl:
        return self._url

    def description(self) -> str:
        return self._DESC_MAP.get(self._cert_error, f"Ошибка сертификата ({self._cert_error})")

    def type(self) -> EngineCertificateErrorType:
        for t in EngineCertificateErrorType:
            if t.value == self._cert_error:
                return t
        return EngineCertificateErrorType.CertificateInvalid

    def defer(self) -> None:
        self._deferred = True

    def acceptCertificate(self) -> None:
        if self._resolved:
            return
        self._resolved = True
        self._accepted = True
        if self._callback is not None:
            try:
                self._callback.Continue(True)
            except Exception:
                pass

    def rejectCertificate(self) -> None:
        if self._resolved:
            return
        self._resolved = True
        self._accepted = False
        if self._callback is not None:
            try:
                self._callback.Cancel()
            except Exception:
                pass


def _dt_log(msg: str) -> None:
    _DEVTOOLS_LOG.info(msg)
    if os.environ.get("AVEOR_DEVTOOLS_DEBUG") == "1":
        print(f"[AveorDevTools] {msg}", file=sys.stderr, flush=True)


def is_engine_initialized() -> bool:
    return _ENGINE_INITIALIZED and not _ENGINE_SHUTDOWN


def is_engine_incognito() -> bool:
    return _ENGINE_INITIALIZED and not _ENGINE_SHUTDOWN and _ENGINE_INCOGNITO


def _record_request_context(url_str: str, browser_id: int, is_main_frame: bool) -> None:
    req_norm = (url_str or "").strip()
    if not req_norm:
        return
    now = time.monotonic()
    with _REQUEST_CONTEXT_LOCK:
        q = _RECENT_REQUEST_CONTEXT.get(req_norm)
        if q is None:
            if len(_RECENT_REQUEST_CONTEXT) > 512:
                expired = [
                    k for k, dq in _RECENT_REQUEST_CONTEXT.items() if not dq or now - dq[-1][2] > 120.0
                ]
                for k in expired:
                    _RECENT_REQUEST_CONTEXT.pop(k, None)
                if len(_RECENT_REQUEST_CONTEXT) > 512:
                    _RECENT_REQUEST_CONTEXT.pop(next(iter(_RECENT_REQUEST_CONTEXT)), None)
            q = collections.deque(maxlen=8)
            _RECENT_REQUEST_CONTEXT[req_norm] = q
        q.append((int(browser_id), bool(is_main_frame), now))


def _on_global_certificate_error(
    cert_error: int = 0, request_url: str = "", callback=None, **_kwargs
) -> bool:
    """Route CEF global OnCertificateError to the originating CefWebView via browser_id."""
    req_norm = (request_url or "").strip()
    target_view: "CefWebView | None" = None
    is_main_frame = True
    now = time.monotonic()

    with _REQUEST_CONTEXT_LOCK:
        q = _RECENT_REQUEST_CONTEXT.get(req_norm)
        if q:
            while q:
                bid, is_main, ts = q.popleft()
                if now - ts > 120.0:
                    continue
                cand = _VIEWS_BY_BROWSER_ID.get(bid)
                if cand is not None and not cand._closed and shiboken6.isValid(cand):
                    target_view = cand
                    is_main_frame = is_main
                    break

    if target_view is None:
        for v in list(_ACTIVE_VIEWS):
            if v._closed or not shiboken6.isValid(v):
                continue
            if v._pending_url == req_norm or v._current_url.toString() == req_norm:
                target_view = v
                break

    if target_view is None:
        if callback is not None:
            try:
                callback.Cancel()
                return True
            except Exception:
                pass
        return False

    err_obj = CefCertificateError(cert_error, req_norm, callback=callback, main_frame=is_main_frame)
    target_view._page.certificateError.emit(err_obj)
    if err_obj._accepted or err_obj._deferred:
        return True
    if not err_obj._resolved:
        err_obj.rejectCertificate()
    return callback is not None


def _cleanup_ephemeral_incognito_dir(ephem_dir: Path | None = None) -> None:
    """Remove the process's ephemeral incognito directory and reap unlocked stale dirs."""
    targets: list[Path] = []
    if ephem_dir is not None:
        targets.append(ephem_dir)
    try:
        tmp_root = Path(tempfile.gettempdir())
        for candidate in tmp_root.glob("aveor_incognito_*"):
            if candidate.is_dir() and candidate not in targets:
                targets.append(candidate)
    except Exception:
        pass
    for target in targets:
        for _ in range(5):
            if not target.exists():
                break
            shutil.rmtree(target, ignore_errors=True)
            if not target.exists():
                break
            time.sleep(0.02)


def build_cef_init_settings(
    cache_dir: Path,
    *,
    safe_mode: bool = False,
    no_sandbox: bool = False,
    proxy: str = "",
    hardware_acceleration: bool = True,
    incognito: bool = False,
    incognito_root_dir: Path | None = None,
) -> tuple[dict[str, object], dict[str, str]]:
    """Build CEF Initialize settings and Chromium switches for normal or off-the-record mode."""
    if incognito:
        # Chromium 147 falls back to %LOCALAPPDATA%\\CEF\\User Data when root_cache_path is empty,
        # so incognito uses an isolated per-process ephemeral directory instead of cache_dir.
        ephem_root = (
            incognito_root_dir.resolve()
            if incognito_root_dir is not None
            else (Path(tempfile.gettempdir()) / f"aveor_incognito_{os.getpid()}").resolve()
        )
        settings: dict[str, object] = {
            "root_cache_path": str(ephem_root),
            "cache_path": "",
            "persist_session_cookies": False,
            "log_severity": cef.LOGSEVERITY_ERROR,
        }
    else:
        resolved_cache = cache_dir.resolve()
        resolved_cache.mkdir(parents=True, exist_ok=True)
        settings = {
            "root_cache_path": str(resolved_cache),
            "persist_session_cookies": True,
            "log_file": str(resolved_cache / "cef_debug.log"),
            "log_severity": cef.LOGSEVERITY_ERROR,
        }
    if getattr(sys, "frozen", False):
        candidate_dirs = []
        if hasattr(sys, "_MEIPASS"):
            candidate_dirs.append(Path(sys._MEIPASS).resolve())
        candidate_dirs.append(Path(sys.executable).resolve().parent)
        for base_dir in candidate_dirs:
            sub_exe = base_dir / "subprocess.exe"
            if sub_exe.is_file() and "browser_subprocess_path" not in settings:
                settings["browser_subprocess_path"] = str(sub_exe)
            if (base_dir / "resources.pak").is_file() and "resources_dir_path" not in settings:
                settings["resources_dir_path"] = str(base_dir)
            locales_dir = base_dir / "locales"
            if locales_dir.is_dir() and "locales_dir_path" not in settings:
                settings["locales_dir_path"] = str(locales_dir)
    switches: dict[str, str] = {
        "autoplay-policy": "no-user-gesture-required",
    }
    if incognito:
        switches["incognito"] = ""
    if safe_mode or not hardware_acceleration:
        switches["disable-gpu"] = ""
        switches["disable-gpu-compositing"] = ""
    if safe_mode:
        switches["disable-d3d11"] = ""
    if no_sandbox:
        switches["no-sandbox"] = ""
    if proxy and proxy.strip():
        switches["proxy-server"] = proxy.strip()
    return settings, switches


def init_engine(
    cache_dir: Path,
    *,
    safe_mode: bool = False,
    no_sandbox: bool = False,
    proxy: str = "",
    hardware_acceleration: bool = True,
    incognito: bool = False,
) -> None:
    """Initialize CEF once for the process; keeps Chromium sandbox enabled unless no_sandbox=True."""
    global _ENGINE_INITIALIZED, _ENGINE_SHUTDOWN, _ENGINE_INCOGNITO, _CACHE_DIR, _EPHEMERAL_INCOGNITO_DIR
    if _ENGINE_INITIALIZED:
        return
    _ENGINE_INCOGNITO = bool(incognito)
    if _ENGINE_INCOGNITO:
        _cleanup_ephemeral_incognito_dir(None)
        _EPHEMERAL_INCOGNITO_DIR = Path(tempfile.mkdtemp(prefix="aveor_incognito_")).resolve()
        _CACHE_DIR = None
    else:
        _EPHEMERAL_INCOGNITO_DIR = None
        _CACHE_DIR = cache_dir.resolve()
    settings, switches = build_cef_init_settings(
        cache_dir,
        safe_mode=safe_mode,
        no_sandbox=no_sandbox,
        proxy=proxy,
        hardware_acceleration=hardware_acceleration,
        incognito=_ENGINE_INCOGNITO,
        incognito_root_dir=_EPHEMERAL_INCOGNITO_DIR,
    )

    cef.Initialize(settings=settings, switches=switches)
    try:
        cef.SetGlobalClientCallback("OnCertificateError", _on_global_certificate_error)
    except Exception:
        pass
    _ENGINE_INITIALIZED = True
    _ENGINE_SHUTDOWN = False
    atexit.register(shutdown_engine)


def process_engine_events() -> None:
    global _IN_MESSAGE_LOOP
    if not _ENGINE_INITIALIZED or _ENGINE_SHUTDOWN or _IN_MESSAGE_LOOP:
        return
    _IN_MESSAGE_LOOP = True
    try:
        cef.MessageLoopWork()
    finally:
        _IN_MESSAGE_LOOP = False


def start_message_loop_pump(interval_ms: int = 10) -> None:
    global _PUMP_TIMER
    if _PUMP_TIMER is None:
        _PUMP_TIMER = QTimer()
        _PUMP_TIMER.timeout.connect(process_engine_events)
    if not _PUMP_TIMER.isActive():
        _PUMP_TIMER.start(interval_ms)


def stop_message_loop_pump() -> None:
    if _PUMP_TIMER is not None and _PUMP_TIMER.isActive():
        _PUMP_TIMER.stop()


def shutdown_engine() -> None:
    global _ENGINE_SHUTDOWN, _EPHEMERAL_INCOGNITO_DIR, _CACHE_DIR
    if not _ENGINE_INITIALIZED or _ENGINE_SHUTDOWN:
        return
    _ENGINE_SHUTDOWN = True
    stop_message_loop_pump()
    for view in list(_ACTIVE_VIEWS):
        try:
            view._close_cef_browser()
        except Exception:
            pass
    for _ in range(15):
        if not _VIEWS_BY_BROWSER_ID:
            break
        try:
            cef.MessageLoopWork()
        except Exception:
            break
        time.sleep(0.01)
    _ACTIVE_VIEWS.clear()
    _VIEWS_BY_BROWSER_ID.clear()
    _ACTIVE_WEB_REQUESTS.clear()
    with _REQUEST_CONTEXT_LOCK:
        _RECENT_REQUEST_CONTEXT.clear()
    try:
        cef.Shutdown()
    except Exception:
        pass
    _CACHE_DIR = None
    ephem_dir = _EPHEMERAL_INCOGNITO_DIR
    _EPHEMERAL_INCOGNITO_DIR = None
    if ephem_dir is not None:
        _cleanup_ephemeral_incognito_dir(ephem_dir)


def clear_browsing_data() -> None:
    """Clear global CEF cookies if engine is initialized."""
    if not is_engine_initialized():
        return
    try:
        mgr = cef.CookieManager.GetGlobalManager()
        if mgr is not None:
            mgr.DeleteCookies("", "")
            mgr.FlushStore()
    except Exception:
        pass


def get_chromium_version() -> str:
    """Return actual CEF Chromium version without importing QtWebEngine."""
    try:
        ver = cef.GetVersion()
        if isinstance(ver, dict):
            return str(ver.get("chrome_version") or ver.get("cef_version") or ver.get("version") or "CEF")
    except Exception:
        pass
    return "CEF"


class CefHistoryAdapter:
    """Minimal history adapter matching canGoBack/canGoForward."""

    def __init__(self, view: "CefWebView"):
        self._view = view

    def canGoBack(self) -> bool:
        return self._view._can_go_back

    def canGoForward(self) -> bool:
        return self._view._can_go_forward


class CefWebSettingsAdapter:
    """Stores per-view WebAttribute flags for UI compatibility."""

    WebAttribute = EngineWebAttribute

    def __init__(self):
        self._attrs: dict[object, bool] = {}

    def setAttribute(self, attr: object, on: bool) -> None:
        self._attrs[attr] = bool(on)

    def testAttribute(self, attr: object) -> bool:
        return self._attrs.get(attr, True)


class _CefScriptsAdapter:
    def __init__(self):
        self._scripts: list[object] = []

    def clear(self) -> None:
        self._scripts.clear()

    def insert(self, script) -> None:
        self._scripts.append(script)

    def toList(self) -> list[object]:
        return list(self._scripts)


class DownloadState(Enum):
    """Download lifecycle states matching QWebEngineDownloadRequest.DownloadState."""

    DownloadRequested = 0
    DownloadInProgress = 1
    DownloadCompleted = 2
    DownloadCancelled = 3
    DownloadInterrupted = 4


_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _sanitize_download_filename(name: str, fallback_url: str = "") -> str:
    raw = str(name or "").strip()
    if not raw and fallback_url:
        raw = unquote(urlparse(fallback_url).path or "").rstrip("/")
    raw = unquote(raw).replace("\\", "/")
    base = raw.rsplit("/", 1)[-1].strip()
    base = _INVALID_FILENAME_CHARS_RE.sub("_", base).strip(". ")
    if not base or base in (".", ".."):
        return "download"
    return base[:200]


def _extract_content_disposition_filename(header_val: str) -> str:
    if not header_val:
        return ""
    m_star = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')?([^;\r\n]+)", header_val)
    if m_star:
        cand = m_star.group(1).strip().strip('"').strip("'")
        return _sanitize_download_filename(cand)
    m_plain = re.search(r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;\r\n]+)', header_val, re.IGNORECASE)
    if m_plain:
        cand = (m_plain.group(1) or m_plain.group(2) or "").strip().strip('"').strip("'")
        return _sanitize_download_filename(cand)
    return ""


class _CefDownloadWebRequestClient:
    """CEF WebRequestClient streaming a download directly via Chromium's network stack."""

    def __init__(self, req_obj: "CefDownloadRequest", target: Path):
        self._req = req_obj
        self._target = target
        self._tmp = target.with_name(f".{target.name}.part")
        self._fh = None
        self._had_data = False

    def _close_fh(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None

    def OnDownloadData(self, web_request=None, data: bytes = b"", **_kwargs) -> None:
        if self._req._cancelled:
            self._close_fh()
            if web_request is not None:
                try:
                    web_request.Cancel()
                except Exception:
                    pass
            return
        if not data:
            return
        try:
            if self._fh is None:
                self._target.parent.mkdir(parents=True, exist_ok=True)
                self._fh = self._tmp.open("wb")
            self._fh.write(data)
            self._had_data = True
        except OSError as exc:
            self._req._error_text = str(exc)
            self._close_fh()
            if web_request is not None:
                try:
                    web_request.Cancel()
                except Exception:
                    pass

    def OnDownloadProgress(self, web_request=None, current: int = 0, total: int = 0, **_kwargs) -> None:
        if self._req._cancelled:
            return
        if total >= 0:
            self._req._total_bytes = int(total)
        if current >= 0:
            self._req._received_bytes = int(current)
        self._req.receivedBytesChanged.emit()

    def OnRequestComplete(self, web_request=None, **_kwargs) -> None:
        self._close_fh()
        self._req._web_request = None
        self._req._wr_client = None
        _ACTIVE_WEB_REQUESTS.discard(self)

        status = cef.WebRequest.Status["Failed"]
        err = 0
        http_status = 0
        if web_request is not None:
            try:
                status = int(web_request.GetRequestStatus())
                err = int(web_request.GetRequestError())
                resp = web_request.GetResponse()
                if resp is not None:
                    http_status = int(resp.GetStatus())
            except Exception:
                pass

        if self._req._cancelled or status == cef.WebRequest.Status["Canceled"]:
            self._tmp.unlink(missing_ok=True)
            self._req._set_terminal_state(DownloadState.DownloadCancelled)
            return

        if status != cef.WebRequest.Status["Success"] or err != 0 or (http_status >= 400):
            self._tmp.unlink(missing_ok=True)
            if not self._req._error_text:
                if http_status >= 400:
                    self._req._error_text = f"HTTP {http_status}"
                elif err:
                    self._req._error_text = f"Ошибка сети ({err})"
            self._req._set_terminal_state(DownloadState.DownloadInterrupted)
            return

        try:
            self._target.parent.mkdir(parents=True, exist_ok=True)
            if not self._had_data and not self._tmp.exists():
                self._tmp.write_bytes(b"")
            os.replace(self._tmp, self._target)
            self._req._set_terminal_state(DownloadState.DownloadCompleted)
        except OSError as exc:
            self._tmp.unlink(missing_ok=True)
            self._req._error_text = str(exc)
            self._req._set_terminal_state(DownloadState.DownloadInterrupted)

    def OnUploadProgress(self, **_kwargs) -> None:
        pass


class CefDownloadRequest(QObject):
    """Download request backed by CEF WebRequest (with path-traversal guards)."""

    receivedBytesChanged = Signal()
    stateChanged = Signal(object)
    _worker_progress = Signal()
    _worker_state = Signal(object)

    def __init__(
        self,
        url: str,
        suggested_name: str = "download",
        proxy: str = "",
        incognito: bool = False,
    ):
        super().__init__()
        self._url = url
        self._suggested_name = _sanitize_download_filename(suggested_name, fallback_url=url)
        self._proxy = (proxy or "").strip()
        self._incognito = bool(incognito)
        self._directory = ""
        self._file_name = self._suggested_name
        self._total_bytes = 0
        self._received_bytes = 0
        self._state = DownloadState.DownloadRequested
        self._cancelled = False
        self._error_text = ""
        self._web_request = None
        self._wr_client = None
        self._worker_progress.connect(self.receivedBytesChanged, Qt.ConnectionType.QueuedConnection)
        self._worker_state.connect(self._on_worker_state, Qt.ConnectionType.QueuedConnection)

    def _on_worker_state(self, state: DownloadState) -> None:
        self._state = state
        self.stateChanged.emit(state)

    def _set_terminal_state(self, state: DownloadState) -> None:
        if self._state != state:
            self._state = state
            self.stateChanged.emit(state)

    def errorString(self) -> str:
        return self._error_text

    def suggestedFileName(self) -> str:
        return self._suggested_name

    def setDownloadDirectory(self, directory: str) -> None:
        self._directory = directory

    def setDownloadFileName(self, name: str) -> None:
        if name:
            self._file_name = _sanitize_download_filename(name, fallback_url=self._url)

    def totalBytes(self) -> int:
        return self._total_bytes

    def receivedBytes(self) -> int:
        return self._received_bytes

    def _resolve_safe_target(self) -> Path | None:
        if not self._directory:
            return None
        try:
            base_dir = Path(self._directory).resolve()
            safe_name = _sanitize_download_filename(self._file_name, fallback_url=self._url)
            target = (base_dir / safe_name).resolve()
        except (OSError, ValueError):
            return None
        if target == base_dir or not target.is_relative_to(base_dir):
            return None
        return target

    def accept(self) -> None:
        target = self._resolve_safe_target()
        if target is None:
            self._error_text = "Некорректный путь загрузки"
            self._worker_state.emit(DownloadState.DownloadInterrupted)
            return
        parsed = urlparse(self._url)
        if parsed.scheme.lower() not in ("http", "https"):
            if not self._cancelled:
                self._error_text = "Неподдерживаемая схема URL"
                self._worker_state.emit(DownloadState.DownloadInterrupted)
            return
        self._state = DownloadState.DownloadInProgress
        if is_engine_initialized():
            try:
                req = cef.Request.CreateRequest()
                req.SetUrl(self._url)
                req.SetMethod("GET")
                flags = (
                    int(cef.Request.Flags["SkipCache"])
                    if self._incognito
                    else int(cef.Request.Flags["AllowStoredCredentials"])
                )
                req.SetFlags(flags)
                client = _CefDownloadWebRequestClient(self, target)
                self._wr_client = client
                _ACTIVE_WEB_REQUESTS.add(client)
                self._web_request = cef.WebRequest.Create(req, client)
                return
            except Exception as exc:
                if self._wr_client is not None:
                    _ACTIVE_WEB_REQUESTS.discard(self._wr_client)
                    self._wr_client = None
                self._error_text = str(exc)
                self._worker_state.emit(DownloadState.DownloadInterrupted)
                return
        # Offline/uninitialized unit-test fallback only (normal browser always uses CEF WebRequest).
        threading.Thread(target=self._worker, args=(target,), daemon=True).start()

    def cancel(self) -> None:
        self._cancelled = True
        self._state = DownloadState.DownloadCancelled
        wr = self._web_request
        if wr is not None:
            try:
                wr.Cancel()
            except Exception:
                pass
        QTimer.singleShot(0, lambda: self.stateChanged.emit(DownloadState.DownloadCancelled))

    def _worker(self, target: Path) -> None:
        parsed = urlparse(self._url)
        if parsed.scheme.lower() not in ("http", "https"):
            if not self._cancelled:
                self._worker_state.emit(DownloadState.DownloadInterrupted)
            return
        tmp_target = target.with_name(f".{target.name}.part")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(
                self._url,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
                    )
                },
            )
            if self._proxy:
                proxy_url = self._proxy if "://" in self._proxy else f"http://{self._proxy}"
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
                )
            else:
                opener = urllib.request.build_opener()
            with opener.open(req, timeout=30) as resp:
                cl = resp.headers.get("Content-Length")
                self._total_bytes = int(cl) if cl and cl.isdigit() else 0
                with tmp_target.open("wb") as fh:
                    while not self._cancelled:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        fh.write(chunk)
                        self._received_bytes += len(chunk)
                        self._worker_progress.emit()
            if self._cancelled:
                tmp_target.unlink(missing_ok=True)
                return
            os.replace(tmp_target, target)
            self._worker_state.emit(DownloadState.DownloadCompleted)
        except Exception:
            tmp_target.unlink(missing_ok=True)
            if not self._cancelled:
                self._worker_state.emit(DownloadState.DownloadInterrupted)


class _CefCookieStoreAdapter:
    """Adapter for QWebEngineCookieStore delegating to CEF CookieManager."""

    def __init__(self, incognito: bool = False):
        self._incognito = bool(incognito)

    def deleteAllCookies(self) -> None:
        if not self._incognito or _ENGINE_INCOGNITO:
            clear_browsing_data()


class CefProfileAdapter(QObject):
    """Lightweight profile adapter replacing QWebEngineProfile when running on CEF."""

    clearHttpCacheCompleted = Signal()
    downloadRequested = Signal(object)

    def __init__(self, storage_dir: Path, incognito: bool = False):
        super().__init__()
        self._storage_dir = storage_dir
        self._incognito = incognito
        self._settings = CefWebSettingsAdapter()
        self._scripts = _CefScriptsAdapter()
        self._cookie_store = _CefCookieStoreAdapter(incognito=incognito)
        self._interceptor = None
        self.last_cache_clear_partial = False

    def supports_site_permissions(self) -> bool:
        return False

    def supports_live_cache_clear(self) -> bool:
        return not is_engine_initialized()

    def settings(self) -> CefWebSettingsAdapter:
        return self._settings

    def scripts(self) -> _CefScriptsAdapter:
        return self._scripts

    def setUrlRequestInterceptor(self, interceptor) -> None:
        self._interceptor = interceptor

    def clearHttpCache(self) -> None:
        if self._incognito and not _ENGINE_INCOGNITO:
            self.last_cache_clear_partial = False
            QTimer.singleShot(0, self.clearHttpCacheCompleted.emit)
            return
        if is_engine_initialized() and not _ENGINE_INCOGNITO:
            # cefpython3 147 does not expose Chromium ClearCache IPC; deleting files from
            # an open Cache_Data directory risks tearing the active Chromium cache index.
            self.last_cache_clear_partial = True
            QTimer.singleShot(0, self.clearHttpCacheCompleted.emit)
            return
        roots = {self._storage_dir}
        if _CACHE_DIR is not None:
            roots.add(_CACHE_DIR)
        cache_subdirs = ("Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache", "DawnWebGPUCache")
        partial = False
        for root in roots:
            for base in (root, root / "Default", root / "cache"):
                if not base.exists():
                    continue
                for sub in cache_subdirs:
                    target = base / sub
                    if target.exists():
                        shutil.rmtree(target, ignore_errors=True)
                        if target.exists():
                            partial = True
        self.last_cache_clear_partial = partial
        QTimer.singleShot(0, self.clearHttpCacheCompleted.emit)

    def cookieStore(self) -> _CefCookieStoreAdapter:
        return self._cookie_store

    def setHttpCacheMaximumSize(self, _size: int) -> None:
        pass

    def isOffTheRecord(self) -> bool:
        return self._incognito

    def persistentStoragePath(self) -> str:
        return "" if self._incognito else str(self._storage_dir / "storage")

    def cachePath(self) -> str:
        return "" if self._incognito else str(self._storage_dir / "cache")

    def listAllPermissions(self) -> list:
        return []

    def listPermissionsForOrigin(self, _origin) -> list:
        return []

    def httpUserAgent(self) -> str:
        return (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
        )


class CefLoadingInfo:
    """Minimal loading error info compatible with BrowserNavigationMixin._on_loading_changed."""

    Status = EngineLoadStatus
    ErrorDomain = EngineErrorDomain

    def __init__(
        self,
        status,
        url: QUrl,
        error_code: int = 0,
        error_str: str = "",
        error_domain: EngineErrorDomain | None = None,
    ):
        self._status = status
        self._url = url
        self._error_code = error_code
        self._error_str = error_str
        self._error_domain = error_domain or self._infer_domain(error_code)

    @staticmethod
    def _infer_domain(code: int) -> EngineErrorDomain:
        if -299 <= code <= -200:
            return EngineErrorDomain.CertificateErrorDomain
        if code == -105:
            return EngineErrorDomain.DnsErrorDomain
        if code == 429 or (400 <= code <= 599):
            return EngineErrorDomain.HttpStatusCodeDomain
        return EngineErrorDomain.ConnectionErrorDomain

    def status(self):
        return self._status

    def url(self) -> QUrl:
        return self._url

    def isDownload(self) -> bool:
        return False

    def errorCode(self) -> int:
        return self._error_code

    def errorString(self) -> str:
        return self._error_str

    def errorDomain(self):
        return self._error_domain


class _NewWindowRequest:
    """Minimal new-window request adapter for BrowserTabsMixin._on_new_window_requested."""

    DestinationType = EngineDestinationType

    def __init__(
        self,
        url: QUrl,
        view: "CefWebView",
        destination: EngineDestinationType = EngineDestinationType.InNewTab,
        user_initiated: bool = False,
    ):
        self._url = url
        self._view = view
        self._destination = destination
        self._user_initiated = bool(user_initiated)

    def requestedUrl(self) -> QUrl:
        return self._url

    def destination(self) -> EngineDestinationType:
        return self._destination

    def isUserInitiated(self) -> bool:
        return self._user_initiated

    def openIn(self, page: "CefWebPage") -> None:
        if page is not None and hasattr(page, "setUrl"):
            page.setUrl(self._url)


class _FullscreenRequest:
    def __init__(self, toggle_on: bool, browser=None):
        self._on = bool(toggle_on)
        self._browser = browser

    def toggleOn(self) -> bool:
        return self._on

    def accept(self) -> None:
        if not self._on and self._browser is not None:
            try:
                if self._browser.IsFullscreen():
                    self._browser.ToggleFullscreen()
            except Exception:
                pass


_NON_EXPR_KW_RE = re.compile(
    r"^(?:var|let|const|function|class|if|for|while|do|switch|try|throw|return|break|continue|debugger)\b"
)
_ASI_CONT_END_RE = re.compile(
    r"(?:\b(?:return|throw|typeof|void|delete|new|in|instanceof|await|else|do)|[+\-*/%=<>&|^!~?:.,(\[{])$"
)
_ASI_CONT_START_RE = re.compile(
    r"^(?:else|catch|finally|while\b|[+*/%=<>&|^?:.,)\]}])"
)


def _split_js_top_level(code: str) -> list[str]:
    """Split JS source into top-level statements without eval(), respecting quotes/comments/regex/brackets."""
    stmts: list[str] = []
    n = len(code)
    i = 0
    start = 0
    depth = 0
    state = "code"  # code | sq | dq | tpl | line_c | block_c | regex
    tpl_brace_stack: list[int] = []
    regex_class = False
    last_sig = ""

    def _push(end_idx: int) -> None:
        nonlocal start
        seg = code[start:end_idx].strip()
        if seg:
            stmts.append(seg)
        start = end_idx + 1

    while i < n:
        ch = code[i]
        nxt = code[i + 1] if i + 1 < n else ""

        if state == "line_c":
            if ch == "\n":
                state = "code"
            i += 1
            continue
        if state == "block_c":
            if ch == "*" and nxt == "/":
                state = "code"
                i += 2
            else:
                i += 1
            continue
        if state == "sq":
            if ch == "\\":
                i += 2
                continue
            if ch == "'":
                state = "code"
                last_sig = "'"
            i += 1
            continue
        if state == "dq":
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                state = "code"
                last_sig = '"'
            i += 1
            continue
        if state == "regex":
            if ch == "\\":
                i += 2
                continue
            if ch == "[" and not regex_class:
                regex_class = True
            elif ch == "]" and regex_class:
                regex_class = False
            elif ch == "/" and not regex_class:
                state = "code"
                last_sig = "rx"
            i += 1
            continue
        if state == "tpl":
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                state = "code"
                last_sig = "`"
                i += 1
                continue
            if ch == "$" and nxt == "{":
                tpl_brace_stack.append(depth)
                depth += 1
                state = "code"
                last_sig = "{"
                i += 2
                continue
            i += 1
            continue

        # state == "code"
        if ch == "/" and nxt == "/":
            state = "line_c"
            i += 2
            continue
        if ch == "/" and nxt == "*":
            state = "block_c"
            i += 2
            continue
        if ch == "'":
            state = "sq"
            i += 1
            continue
        if ch == '"':
            state = "dq"
            i += 1
            continue
        if ch == "`":
            state = "tpl"
            i += 1
            continue
        if ch == "/":
            if last_sig in ("", "(", "[", "{", ",", ";", ":", "=", "!", "&", "|", "?", "~", "+", "-", "*", "%", "<", ">", "\n") or last_sig == "kw":
                state = "regex"
                regex_class = False
                i += 1
                continue

        if ch in ("(", "[", "{"):
            depth += 1
            last_sig = ch
        elif ch in (")", "]", "}"):
            depth = max(0, depth - 1)
            if ch == "}" and tpl_brace_stack and depth == tpl_brace_stack[-1]:
                tpl_brace_stack.pop()
                state = "tpl"
                i += 1
                continue
            last_sig = ch
        elif ch == ";" and depth == 0:
            _push(i)
            last_sig = ";"
        elif ch == "\n" and depth == 0:
            cur_seg = code[start:i].strip()
            rest = code[i + 1 :].lstrip()
            if cur_seg and rest and not _ASI_CONT_END_RE.search(cur_seg) and not _ASI_CONT_START_RE.match(rest):
                _push(i)
            last_sig = "\n"
        elif not ch.isspace():
            if ch.isalpha() or ch in ("_", "$"):
                j = i + 1
                while j < n and (code[j].isalnum() or code[j] in ("_", "$")):
                    j += 1
                word = code[i:j]
                if word in ("return", "throw", "else", "case", "typeof", "void", "delete", "in", "instanceof", "await"):
                    last_sig = "kw"
                else:
                    last_sig = "id"
                i = j
                continue
            last_sig = ch
        i += 1

    tail = code[start:].strip()
    if tail:
        stmts.append(tail)
    return stmts


def _wrap_js_for_return(js: str, console_prefix_js: str) -> str:
    """Wrap single or multi-statement JS inside a static CSP-safe function and send JSON via console."""
    stmts = _split_js_top_level(js or "")
    if not stmts:
        return f"console.info({console_prefix_js}+'null');"
    last = stmts[-1].rstrip(";").strip()
    prefix = "\n".join(s if s.endswith((";", "}")) else f"{s};" for s in stmts[:-1])
    if last.startswith("{") or _NON_EXPR_KW_RE.match(last):
        body = f"{prefix}\n{stmts[-1]}" if prefix else stmts[-1]
    else:
        ret_stmt = f"return (\n{last}\n);"
        body = f"{prefix}\n{ret_stmt}" if prefix else ret_stmt
    return (
        "(function(){"
        "var __send=function(p){"
        f"console.info({console_prefix_js}+p);"
        "};"
        "try{"
        f"var __r=(function(){{\n{body}\n}})();"
        "__send(JSON.stringify(__r===undefined?null:__r));"
        "}catch(e){"
        "__send('null');"
        "}"
        "})();"
    )


def _build_mute_js(muted: bool) -> str:
    flag = "true" if muted else "false"
    return (
        "(function(){"
        f"var __m={flag};"
        "window.__aveorMuted=__m;"
        "var __apply=function(root){"
        "if(!root||!root.querySelectorAll)return;"
        "try{"
        "root.querySelectorAll('video,audio').forEach(function(el){try{el.muted=__m;}catch(_e){}});"
        "root.querySelectorAll('*').forEach(function(el){if(el.shadowRoot){__apply(el.shadowRoot);}});"
        "}catch(_e){}"
        "};"
        "__apply(document);"
        "if(__m&&!window.__aveorMuteObserver&&typeof MutationObserver==='function'){"
        "try{"
        "window.__aveorMuteObserver=new MutationObserver(function(){if(window.__aveorMuted){__apply(document);}});"
        "var tgt=document.documentElement||document;"
        "if(tgt){window.__aveorMuteObserver.observe(tgt,{childList:true,subtree:true});}"
        "}catch(_e){}"
        "}else if(!__m&&window.__aveorMuteObserver){"
        "try{window.__aveorMuteObserver.disconnect();}catch(_e){}"
        "window.__aveorMuteObserver=null;"
        "}"
        "})();"
    )


class CefWebPage(QObject):
    """Page abstraction over a CEF browser instance."""

    LifecycleState = EngineLifecycleState
    RenderProcessTerminationStatus = EngineRenderProcessTerminationStatus
    FindFlag = EngineFindFlag

    fullScreenRequested = Signal(object)
    permissionRequested = Signal(object)
    newWindowRequested = Signal(object)
    certificateError = Signal(object)
    loadingChanged = Signal(object)
    renderProcessTerminated = Signal(object, int)
    linkHovered = Signal(str)
    recentlyAudibleChanged = Signal(bool)
    internalNavigationRequested = Signal(object)
    consoleActionMessage = Signal(str)
    passwordSubmitted = Signal(str, str)
    _pw_raw_submitted = Signal(str, str)
    _js_raw_result = Signal(str, str)

    def __init__(self, view: "CefWebView", profile: CefProfileAdapter | None = None):
        super().__init__(view)
        self._view = view
        self._profile = profile
        self._settings = CefWebSettingsAdapter()
        self._muted = False
        self._recently_audible = False
        self._lifecycle_state = EngineLifecycleState.Active
        self._bg_color_argb: int | None = None
        self._devtools_target_page = None
        self._devtools_attach_token = 0
        self._last_devtools_closed = 0.0
        self._js_seq = 0
        self._js_nav_gen = 0
        self._js_token = secrets.token_hex(16)
        self._js_callbacks: dict[str, object] = {}
        self._js_call_meta: dict[str, tuple[str, int, QTimer | None]] = {}
        self._pw_token = secrets.token_hex(16)
        self._pw_armed = False
        self._pw_submit_times: list[float] = []
        self._pw_raw_submitted.connect(self.passwordSubmitted, Qt.ConnectionType.QueuedConnection)
        self._js_raw_result.connect(self._deliver_js_result, Qt.ConnectionType.QueuedConnection)

    def arm_password_helper(self) -> str:
        """Issue a per-navigation token for the password submit helper strictly on non-incognito HTTPS."""
        if self._profile is not None and self._profile.isOffTheRecord():
            self._reset_pw_helper_state()
            return ""
        if self.url().scheme().lower() != "https":
            self._reset_pw_helper_state()
            return ""
        self._pw_token = secrets.token_hex(16)
        self._pw_armed = True
        return self._pw_token

    def _reset_pw_helper_state(self) -> None:
        self._pw_armed = False
        self._pw_token = secrets.token_hex(16)
        self._pw_submit_times.clear()

    def _handle_native_pw_submit(self, token: str, username: str, password: str) -> None:
        if self._view._closed or not shiboken6.isValid(self._view) or not shiboken6.isValid(self):
            return
        if self._profile is not None and self._profile.isOffTheRecord():
            return
        if not self._pw_armed or self.url().scheme().lower() != "https":
            return
        if not hmac.compare_digest(str(token or ""), self._pw_token):
            return
        now = time.monotonic()
        self._pw_submit_times = [t for t in self._pw_submit_times if now - t < 5.0]
        if len(self._pw_submit_times) >= 5:
            return
        self._pw_submit_times.append(now)
        self._pw_raw_submitted.emit(str(username or ""), str(password or ""))

    def _verify_js_token(self, req_id: str, token: str) -> bool:
        rid = str(req_id or "")
        tok = str(token or "")
        meta = self._js_call_meta.get(rid)
        if meta is not None:
            expected_nonce, expected_gen, _timer = meta
            return expected_gen == self._js_nav_gen and hmac.compare_digest(tok, expected_nonce)
        if rid in self._js_callbacks:
            return hmac.compare_digest(tok, self._js_token)
        return False

    def _on_js_timeout(self, req_id: str, expected_gen: int) -> None:
        meta = self._js_call_meta.pop(req_id, None)
        if meta is not None and meta[2] is not None:
            meta[2].deleteLater()
        cb = self._js_callbacks.pop(req_id, None)
        if expected_gen != self._js_nav_gen:
            return
        if cb is not None and callable(cb) and not self._view._closed and shiboken6.isValid(self._view):
            try:
                cb(None)
            except Exception:
                pass

    def _cancel_pending_js(self, invoke_none: bool = True) -> None:
        self._js_nav_gen += 1
        meta_items = list(self._js_call_meta.values())
        self._js_call_meta.clear()
        for _nonce, _gen, timer in meta_items:
            if timer is not None:
                timer.stop()
                timer.deleteLater()
        pending = list(self._js_callbacks.values())
        self._js_callbacks.clear()
        if invoke_none and not self._view._closed and shiboken6.isValid(self._view) and shiboken6.isValid(self):
            for cb in pending:
                if callable(cb):
                    try:
                        cb(None)
                    except Exception:
                        pass

    def _deliver_js_result(self, req_id: str, raw_json: str) -> None:
        meta = self._js_call_meta.pop(req_id, None)
        if meta is not None:
            _nonce, expected_gen, timer = meta
            if timer is not None:
                timer.stop()
                timer.deleteLater()
            if expected_gen != self._js_nav_gen:
                self._js_callbacks.pop(req_id, None)
                return
        cb = self._js_callbacks.pop(req_id, None)
        if cb is None or not callable(cb):
            return
        try:
            val = json.loads(raw_json)
        except Exception:
            val = None
        cb(val)

    def setProfile(self, profile: CefProfileAdapter | None) -> None:
        self._profile = profile

    def profile(self) -> CefProfileAdapter | None:
        return self._profile

    def url(self) -> QUrl:
        return self._view.url()

    def setUrl(self, url: QUrl) -> None:
        self._view.setUrl(url)

    def load(self, url: QUrl) -> None:
        self._view.load(url)

    def setHtml(self, html_text: str, baseUrl: QUrl | None = None) -> None:
        self._view.setHtml(html_text, baseUrl=baseUrl)

    def title(self) -> str:
        return self._view.title()

    def settings(self) -> CefWebSettingsAdapter:
        return self._settings

    def supportsAudioDetection(self) -> bool:
        return False

    def supportsNativeMute(self) -> bool:
        return False

    def isAudioMuted(self) -> bool:
        return self._muted

    def recentlyAudible(self) -> bool:
        return self._recently_audible

    def setAudioMuted(self, muted: bool) -> None:
        self._muted = bool(muted)
        self.runJavaScript(_build_mute_js(self._muted))

    def isVisible(self) -> bool:
        return self._view.isVisible()

    def setWebChannel(self, _channel, _world_id=None) -> None:
        pass

    def setBackgroundColor(self, color) -> None:
        if isinstance(color, QColor) and color.isValid():
            self._bg_color_argb = int(color.rgba()) & 0xFFFFFFFF

    def setInspectedPage(self, _other) -> None:
        pass

    def lifecycleState(self):
        return self._lifecycle_state

    def recommendedState(self):
        return (
            EngineLifecycleState.Frozen
            if not self.isVisible() and not self._recently_audible
            else EngineLifecycleState.Active
        )

    def setLifecycleState(self, state) -> None:
        self._lifecycle_state = state
        browser = self._view._cef_browser
        if browser is not None:
            try:
                browser.WasHidden(state != EngineLifecycleState.Active)
            except Exception:
                pass

    def hasDevTools(self) -> bool:
        browser = self._view._cef_browser
        if browser is None:
            return False
        try:
            return bool(browser.HasDevTools())
        except Exception:
            return False

    def setDevToolsPage(self, dev_page, _retry: int = 0) -> None:
        if _retry == 0:
            self._devtools_attach_token += 1
        token = self._devtools_attach_token
        browser = self._view._cef_browser
        if dev_page is None:
            _dt_log(f"detach token={token}")
            prev_page = self._devtools_target_page
            self._devtools_target_page = None
            prev_view = getattr(prev_page, "_view", None)
            if prev_view is not None and shiboken6.isValid(prev_view):
                prev_view._embedded_hwnd = 0
            if browser is not None:
                try:
                    if browser.HasDevTools():
                        browser.CloseDevTools()
                        self._last_devtools_closed = time.monotonic()
                        _dt_log("CloseDevTools() called")
                except Exception as exc:
                    _dt_log(f"CloseDevTools() error: {exc}")
            if shiboken6.isValid(self._view) and not self._view._closed:
                QTimer.singleShot(0, lambda v=self._view: v._sync_bounds() if shiboken6.isValid(v) and not v._closed else None)
            return

        dev_view = getattr(dev_page, "_view", None)
        if dev_view is None or not shiboken6.isValid(dev_view) or dev_view._closed:
            return
        dev_view._is_devtools_host = True
        if dev_view._cef_browser is not None:
            dev_view._close_cef_browser()
        self._devtools_target_page = dev_page

        # Defer the actual ShowDevTools() call on retry==0 so modal loops (e.g. QMenu.exec) exit first
        if _retry == 0:
            _dt_log(f"schedule ShowDevTools token={token}")
            QTimer.singleShot(
                0,
                lambda t=token, dp=dev_page: (
                    self.setDevToolsPage(dp, _retry=1) if self._devtools_attach_token == t else None
                ),
            )
            return

        if browser is None:
            if _retry < 30:
                QTimer.singleShot(
                    40,
                    lambda t=token, dp=dev_page, r=_retry + 1: (
                        self.setDevToolsPage(dp, _retry=r) if self._devtools_attach_token == t else None
                    ),
                )
            else:
                _dt_log(f"aborted token={token}: target browser still None")
            return

        try:
            if browser.HasDevTools():
                browser.CloseDevTools()
                self._last_devtools_closed = time.monotonic()
                _dt_log("closed previous DevTools before reopen")
        except Exception:
            pass
        elapsed = time.monotonic() - self._last_devtools_closed
        if elapsed < 0.15 and _retry < 8:
            wait_ms = max(35, int((0.15 - elapsed) * 1000))
            _dt_log(f"waiting {wait_ms}ms after CloseDevTools before ShowDevTools (token={token})")
            QTimer.singleShot(
                wait_ms,
                lambda t=token, dp=dev_page, r=_retry + 1: (
                    self.setDevToolsPage(dp, _retry=r) if self._devtools_attach_token == t else None
                ),
            )
            return
        before_hwnds = _find_devtools_hwnds()
        _dt_log(f"calling ShowDevTools() token={token}, before_hwnds={before_hwnds}")
        try:
            browser.ShowDevTools()
        except Exception as exc:
            _dt_log(f"ShowDevTools() failed: {exc}")
            return
        self._poll_and_embed_devtools(token, browser, dev_view, before_hwnds, attempt=0)

    def _poll_and_embed_devtools(
        self, token: int, browser, dev_view: "CefWebView", before_hwnds: set[int], attempt: int
    ) -> None:
        if (
            token != self._devtools_attach_token
            or not shiboken6.isValid(self._view)
            or self._view._closed
            or self._view._cef_browser is not browser
        ):
            return
        if not shiboken6.isValid(dev_view) or dev_view._closed:
            try:
                if browser.HasDevTools():
                    browser.CloseDevTools()
                    self._last_devtools_closed = time.monotonic()
            except Exception:
                pass
            return
        new_hwnds = _find_devtools_hwnds() - before_hwnds
        if new_hwnds:
            dt_hwnd = next(iter(new_hwnds))
            parent_hwnd = int(dev_view.winId())
            _dt_log(f"found DevTools hwnd={dt_hwnd} on attempt={attempt}, embedding into parent={parent_hwnd}")
            if parent_hwnd:
                _embed_hwnd(dt_hwnd, parent_hwnd, dev_view.width(), dev_view.height())
                dev_view._embedded_hwnd = dt_hwnd
                QTimer.singleShot(
                    50,
                    lambda dv=dev_view: dv._sync_bounds() if shiboken6.isValid(dv) and not dv._closed else None,
                )
                dev_view._emit_if_alive(lambda: (dev_view.loadProgress.emit(100), dev_view.loadFinished.emit(True)))
            return
        if attempt < 160:
            QTimer.singleShot(
                25,
                lambda: self._poll_and_embed_devtools(token, browser, dev_view, before_hwnds, attempt + 1),
            )
        else:
            _dt_log(f"DevTools HWND not found after {attempt} attempts (token={token})")

    def runJavaScript(self, js: str, *args) -> None:
        cb = None
        for a in args:
            if callable(a):
                cb = a
        browser = self._view._cef_browser
        if browser is None:
            if cb is not None:
                QTimer.singleShot(0, lambda: cb(None))
            return
        if cb is None:
            try:
                browser.ExecuteJavascript(js)
            except Exception:
                pass
            return
        expr = (js or "").strip().rstrip(";").strip()
        if not expr:
            QTimer.singleShot(0, lambda: cb(None))
            return
        self._js_seq += 1
        req_id = str(self._js_seq)
        call_nonce = secrets.token_hex(16)
        nav_gen = self._js_nav_gen
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda rid=req_id, gen=nav_gen: self._on_js_timeout(rid, gen))
        self._js_callbacks[req_id] = cb
        self._js_call_meta[req_id] = (call_nonce, nav_gen, timer)
        timer.start(10000)
        console_prefix = json.dumps(f"__AVEOR_JS_RES__:{call_nonce}:{req_id}:")
        wrapped = _wrap_js_for_return(expr, console_prefix)
        try:
            browser.ExecuteJavascript(wrapped)
        except Exception:
            meta = self._js_call_meta.pop(req_id, None)
            if meta is not None and meta[2] is not None:
                meta[2].stop()
                meta[2].deleteLater()
            self._js_callbacks.pop(req_id, None)
            QTimer.singleShot(0, lambda: cb(None))

    def triggerAction(self, _action, _checked: bool = False) -> None:
        pass

    def download(self, url: QUrl | str, filename: str = "", proxy: str = "") -> None:
        url_str = url.toString() if isinstance(url, QUrl) else str(url)
        suggested = _sanitize_download_filename(filename, fallback_url=url_str)
        incognito = bool(self._profile is not None and self._profile.isOffTheRecord())
        req = CefDownloadRequest(url_str, suggested_name=suggested, proxy=proxy, incognito=incognito)
        if self._profile is not None:
            self._profile.downloadRequested.emit(req)


class _CefClientHandler:
    """Routes CEF callbacks to CefWebView Qt signals."""

    def __init__(self, view: "CefWebView"):
        self._view = view

    def _is_incognito(self) -> bool:
        profile = self._view._page.profile()
        return bool(profile is not None and profile.isOffTheRecord())

    def CanSendCookie(self, browser=None, frame=None, request=None, cookie=None, **_kwargs) -> bool:
        return True if _ENGINE_INCOGNITO else not self._is_incognito()

    def CanSaveCookie(self, browser=None, frame=None, request=None, response=None, cookie=None, **_kwargs) -> bool:
        return True if _ENGINE_INCOGNITO else not self._is_incognito()

    def OnAddressChange(self, browser=None, frame=None, url: str = "", **_kwargs) -> None:
        if frame is not None and frame.IsMain():
            self._view._on_cef_address_change(url)

    def OnTitleChange(self, browser=None, title: str = "", **_kwargs) -> None:
        self._view._on_cef_title_change(title)

    def OnLoadingProgressChange(self, browser=None, progress: float = 0.0, **_kwargs) -> None:
        val = max(0.0, min(1.0, float(progress)))
        pct = int(round(val * 100))
        self._view._emit_if_alive(lambda p=pct: self._view.loadProgress.emit(p))

    def OnLoadingStateChange(
        self,
        browser=None,
        is_loading: bool = False,
        can_go_back: bool = False,
        can_go_forward: bool = False,
        **_kwargs,
    ) -> None:
        self._view._on_cef_loading_state(is_loading, can_go_back, can_go_forward)

    def OnLoadError(
        self,
        browser=None,
        frame=None,
        error_code: int = 0,
        error_text: str = "",
        failed_url: str = "",
        **_kwargs,
    ) -> None:
        if frame is not None and frame.IsMain():
            self._view._on_cef_load_error(error_code, error_text, failed_url)

    def OnRendererProcessTerminated(self, browser=None, status: int = 0, **_kwargs) -> None:
        if status == getattr(cef, "TS_PROCESS_WAS_KILLED", -1):
            mapped = EngineRenderProcessTerminationStatus.KilledTerminationStatus
        elif status in (
            getattr(cef, "TS_PROCESS_CRASHED", -1),
            getattr(cef, "TS_PROCESS_OOM", -1),
        ):
            mapped = EngineRenderProcessTerminationStatus.CrashedTerminationStatus
        else:
            mapped = EngineRenderProcessTerminationStatus.AbnormalTerminationStatus
        self._view._emit_if_alive(
            lambda m=mapped, code=int(status): self._view._page.renderProcessTerminated.emit(m, code)
        )

    def OnStatusMessage(self, browser=None, value: str = "", **_kwargs) -> None:
        self._view._page.linkHovered.emit(value or "")

    def OnBeforeClose(self, browser=None, **_kwargs) -> None:
        if browser is not None:
            try:
                _VIEWS_BY_BROWSER_ID.pop(browser.GetIdentifier(), None)
            except Exception:
                pass
        self._view._cef_browser = None

    def OnBeforeResourceLoad(self, browser=None, frame=None, request=None, **_kwargs) -> bool:
        if request is not None and browser is not None:
            try:
                is_main = bool(frame.IsMain()) if frame is not None else True
                _record_request_context(request.GetUrl() or "", browser.GetIdentifier(), is_main)
            except Exception:
                pass
        if request is not None and self._is_incognito() and not _ENGINE_INCOGNITO:
            try:
                headers = request.GetHeaderMap() or {}
                filtered = {k: v for k, v in headers.items() if str(k).lower() != "cookie"}
                if len(filtered) != len(headers):
                    request.SetHeaderMap(filtered)
            except Exception:
                pass
            try:
                req_flags = int(request.GetFlags() or 0)
                skip_cache = int(cef.Request.Flags["SkipCache"])
                allow_creds = int(cef.Request.Flags["AllowStoredCredentials"])
                request.SetFlags((req_flags | skip_cache) & ~allow_creds)
            except Exception:
                pass
        profile = self._view._page.profile()
        interceptor = getattr(profile, "_interceptor", None) if profile is not None else None
        if interceptor is not None and request is not None and hasattr(interceptor, "should_block_url"):
            req_url = request.GetUrl() or ""
            first_party = ""
            try:
                first_party = request.GetFirstPartyForCookies() or ""
            except Exception:
                first_party = ""
            if not first_party and browser is not None:
                try:
                    first_party = browser.GetUrl() or ""
                except Exception:
                    first_party = ""
            if interceptor.should_block_url(req_url, first_party):
                return True
        return False

    def OnResourceRedirect(self, browser=None, frame=None, request=None, new_url: str = "", **_kwargs) -> None:
        if new_url:
            try:
                is_main = bool(frame.IsMain()) if frame is not None else True
                if browser is not None:
                    _record_request_context(new_url, browser.GetIdentifier(), is_main)
                if is_main:
                    self._view._last_browsed_url = new_url
                    self._view._active_nav_url = new_url
            except Exception:
                pass

    def OnBeforeBrowse(self, browser=None, frame=None, request=None, **_kwargs) -> bool:
        if request is not None:
            url_str = request.GetUrl() or ""
            if browser is not None:
                try:
                    is_main = bool(frame.IsMain()) if frame is not None else True
                    _record_request_context(url_str, browser.GetIdentifier(), is_main)
                except Exception:
                    pass
            if frame is not None and frame.IsMain():
                self._view._last_browsed_url = url_str
                self._view._active_nav_url = url_str
            if url_str.startswith(("aveor://", "zenith://")):
                if frame is not None and frame.IsMain():
                    target_url = QUrl(url_str)
                    self._view._emit_if_alive(
                        lambda u=target_url: self._view._page.internalNavigationRequested.emit(u)
                    )
                return True
        return False

    def OnLoadStart(self, browser=None, frame=None, **_kwargs) -> None:
        if frame is not None and frame.IsMain():
            if not self._view._closed and shiboken6.isValid(self._view) and shiboken6.isValid(self._view._page):
                self._view._page._cancel_pending_js(invoke_none=True)
                self._view._page._reset_pw_helper_state()
            self._view._on_cef_load_start()

    def OnLoadEnd(self, browser=None, frame=None, http_status_code: int = 0, **_kwargs) -> None:
        if browser is None or frame is None or not frame.IsMain():
            return
        if self._view._closed or not shiboken6.isValid(self._view):
            return
        frame_url = ""
        try:
            frame_url = frame.GetUrl() or ""
        except Exception:
            frame_url = self._view._current_url.toString()
        scheme = urlparse(frame_url).scheme.lower()
        profile = self._view._page.profile()
        if profile is not None and scheme in ("http", "https"):
            interceptor = getattr(profile, "_interceptor", None)
            is_whitelisted = (
                interceptor is not None
                and hasattr(interceptor, "is_whitelisted_url")
                and interceptor.is_whitelisted_url(frame_url)
            )
            rules_mgr = getattr(profile, "_domain_rules", None)
            domain_rule = None
            if rules_mgr is not None and hasattr(rules_mgr, "match"):
                domain_rule = rules_mgr.match(urlparse(frame_url).hostname or "")
            dark_policy = domain_rule.get("dark_mode", "default") if domain_rule else "default"
            adblock_policy = domain_rule.get("adblock", "default") if domain_rule else "default"
            injected_adblock = False
            for script in profile.scripts().toList():
                sname = script.name() if hasattr(script, "name") else ""
                if sname == "adblock_lite":
                    if is_whitelisted and adblock_policy != "strict":
                        continue
                    injected_adblock = True
                if sname == "force_dark" and dark_policy == "off":
                    continue
                code = script.sourceCode() if hasattr(script, "sourceCode") else ""
                if code:
                    try:
                        frame.ExecuteJavascript(code)
                    except Exception:
                        pass
            if adblock_policy == "strict" and not injected_adblock:
                try:
                    from extensions import BUILTIN_EXTENSIONS

                    ad_entry = BUILTIN_EXTENSIONS.get("adblock_lite.js")
                    if ad_entry and len(ad_entry) >= 4:
                        frame.ExecuteJavascript(ad_entry[3])
                except Exception:
                    pass
        if self._view._page.isAudioMuted():
            try:
                frame.ExecuteJavascript(_build_mute_js(True))
            except Exception:
                pass
        if scheme in ("http", "https") and http_status_code < 400:
            self._view._request_favicon_refresh(frame_url)
        self._view._on_cef_load_end()

    def OnConsoleMessage(self, browser=None, message: str = "", source: str = "", **_kwargs) -> bool:
        if not message:
            return False
        if browser is not None and self._view._cef_browser is not None:
            try:
                if browser.GetIdentifier() != self._view._cef_browser.GetIdentifier():
                    return False
            except Exception:
                return False
        if message.startswith("__AVEOR_JS_RES__:"):
            parts = message.split(":", 3)
            if (
                len(parts) == 4
                and not self._view._closed
                and shiboken6.isValid(self._view)
                and shiboken6.isValid(self._view._page)
            ):
                tok, req_id, payload = parts[1], parts[2], parts[3]
                if self._view._page._verify_js_token(req_id, tok):
                    self._view._page._js_raw_result.emit(req_id, payload)
            return True
        if message.startswith(
            ("__AVEOR_SUGGEST__:", "__ZENITH_SUGGEST__:", "__AVEOR_NAV__:", "__ZENITH_NAV__:")
        ):
            if source:
                src_qurl = QUrl(source)
                if not src_qurl.isLocalFile() or not self._view._current_url.isLocalFile():
                    return True
            self._view._emit_if_alive(
                lambda msg=message: self._view._page.consoleActionMessage.emit(msg)
            )
            return True
        return False

    def OnBeforePopup(self, browser=None, frame=None, target_url: str = "", **_kwargs) -> bool:
        if target_url:
            disp = _kwargs.get("target_disposition")
            if disp == getattr(cef, "CEF_WOD_NEW_BACKGROUND_TAB", None):
                dest = EngineDestinationType.InNewBackgroundTab
            elif disp == getattr(cef, "CEF_WOD_NEW_WINDOW", None):
                dest = EngineDestinationType.InNewWindow
            else:
                dest = EngineDestinationType.InNewTab
            user_init = bool(_kwargs.get("user_gesture", False))
            req = _NewWindowRequest(QUrl(target_url), self._view, destination=dest, user_initiated=user_init)
            self._view._emit_if_alive(
                lambda r=req: self._view._page.newWindowRequested.emit(r)
            )
            return True
        return False


def _resize_hwnd(hwnd: int, w: int, h: int) -> None:
    if sys.platform == "win32" and hwnd:
        try:
            ctypes.windll.user32.MoveWindow(hwnd, 0, 0, max(1, w), max(1, h), True)
        except Exception:
            pass


def _measure_devtools_insets(dt_hwnd: int) -> tuple[int, int, int, int]:
    """Return (left, top, right, bottom) non-client Views chrome insets around Chrome_RenderWidgetHostHWND."""
    if sys.platform != "win32" or not dt_hwnd:
        return (0, 0, 0, 0)
    user32 = ctypes.windll.user32
    r_dt = wintypes.RECT()
    if not user32.GetWindowRect(dt_hwnd, ctypes.byref(r_dt)):
        return (7, 30, 7, 7)
    found: list[tuple[int, int, int, int]] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _cb(ch, _lparam):
        cls_buf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(ch, cls_buf, 64)
        if cls_buf.value == "Chrome_RenderWidgetHostHWND":
            r_ch = wintypes.RECT()
            if user32.GetWindowRect(ch, ctypes.byref(r_ch)):
                pad_l = max(0, r_ch.left - r_dt.left)
                pad_t = max(0, r_ch.top - r_dt.top)
                pad_r = max(0, r_dt.right - r_ch.right)
                pad_b = max(0, r_dt.bottom - r_ch.bottom)
                if pad_t >= 20:
                    found.append((pad_l, pad_t, pad_r, pad_b))
                    return False
        return True

    user32.EnumChildWindows(dt_hwnd, WNDENUMPROC(_cb), 0)
    return found[0] if found else (7, 30, 7, 7)


def _resize_embedded_devtools(dt_hwnd: int, view_w: int, view_h: int) -> None:
    if sys.platform != "win32" or not dt_hwnd:
        return
    try:
        pad_l, pad_t, pad_r, pad_b = _measure_devtools_insets(dt_hwnd)
        ctypes.windll.user32.MoveWindow(
            dt_hwnd,
            -pad_l,
            -pad_t,
            max(1, view_w + pad_l + pad_r),
            max(1, view_h + pad_t + pad_b),
            True,
        )
    except Exception:
        pass


def _find_devtools_hwnds() -> set[int]:
    """Return top-level DevTools window HWNDs owned by the current process."""
    if sys.platform != "win32":
        return set()
    found: set[int] = set()
    pid = os.getpid()
    user32 = ctypes.windll.user32
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _cb(hwnd, _lparam):
        proc_id = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
        if proc_id.value == pid:
            cls_buf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cls_buf, 64)
            if cls_buf.value != "Chrome_WidgetWin_1":
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if buf.value in ("DevToolsApp", "DevTools") or buf.value.startswith("DevTools - "):
                    found.add(int(hwnd))
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return found


def _embed_hwnd(child_hwnd: int, parent_hwnd: int, width: int, height: int) -> None:
    """Reparent a top-level Win32 window as a borderless WS_CHILD inside parent_hwnd."""
    if sys.platform != "win32" or not child_hwnd or not parent_hwnd:
        return
    user32 = ctypes.windll.user32
    SW_HIDE = 0
    SW_SHOWNA = 8
    GWL_STYLE = -16
    WS_CHILD = 0x40000000
    WS_CLIPSIBLINGS = 0x04000000
    WS_VISIBLE = 0x10000000
    WS_POPUP = 0x80000000
    WS_CAPTION = 0x00C00000
    WS_THICKFRAME = 0x00040000
    WS_MINIMIZEBOX = 0x00020000
    WS_MAXIMIZEBOX = 0x00010000
    WS_SYSMENU = 0x00080000
    SWP_NOZORDER = 0x0004
    SWP_NOACTIVATE = 0x0010
    SWP_FRAMECHANGED = 0x0020

    user32.ShowWindow(child_hwnd, SW_HIDE)
    style = user32.GetWindowLongW(child_hwnd, GWL_STYLE)
    style = (
        (style & ~(WS_POPUP | WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU))
        | WS_CHILD
        | WS_CLIPSIBLINGS
        | WS_VISIBLE
    )
    user32.SetWindowLongW(child_hwnd, GWL_STYLE, style)
    user32.SetParent(child_hwnd, parent_hwnd)
    user32.SetWindowPos(
        child_hwnd,
        0,
        0,
        0,
        max(1, width),
        max(1, height),
        SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )
    _resize_embedded_devtools(child_hwnd, width, height)
    user32.ShowWindow(child_hwnd, SW_SHOWNA)


class CefWebView(QWidget):
    """QWidget hosting an embedded CEF browser child HWND."""

    urlChanged = Signal(QUrl)
    titleChanged = Signal(str)
    iconChanged = Signal(QIcon)
    loadStarted = Signal()
    loadProgress = Signal(int)
    loadFinished = Signal(bool)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self._page = CefWebPage(self)
        self._history = CefHistoryAdapter(self)
        self._cef_browser = None
        self._handler = _CefClientHandler(self)
        self._pending_url: str = "about:blank"
        self._current_url: QUrl = QUrl("about:blank")
        self._title: str = "Новая вкладка"
        self._icon: QIcon = QIcon()
        self._zoom_factor: float = 1.0
        self._can_go_back: bool = False
        self._can_go_forward: bool = False
        self._was_loading: bool = False
        self._load_finished_emitted: bool = False
        self._load_seq: int = 0
        self._is_devtools_host: bool = False
        self._embedded_hwnd: int = 0
        self._closed: bool = False
        self._closing_browser: bool = False
        self._user_stopped: bool = False
        self._last_browsed_url: str = ""
        self._active_nav_url: str = ""
        self._was_fullscreen: bool = False
        self._favicon_url: str = ""
        self._probed_downloads: dict[str, float] = {}
        self._fs_timer = QTimer(self)
        self._fs_timer.setInterval(350)
        self._fs_timer.timeout.connect(self._poll_fullscreen_state)
        _ACTIVE_VIEWS.add(self)

    def _emit_if_alive(self, fn) -> None:
        if self._closed or not shiboken6.isValid(self):
            return

        def _run():
            if self._closed or not shiboken6.isValid(self) or not shiboken6.isValid(self._page):
                return
            fn()

        QTimer.singleShot(0, _run)

    def _ensure_browser(self) -> None:
        if self._is_devtools_host or self._closed or self._cef_browser is not None or not is_engine_initialized():
            return
        hwnd = int(self.winId())
        if not hwnd:
            return
        wi = cef.WindowInfo()
        wi.SetAsChild(hwnd, [0, 0, max(1, self.width()), max(1, self.height())])

        profile = self._page.profile()
        p_settings = profile.settings() if profile is not None else CefWebSettingsAdapter()
        is_incognito = bool(profile is not None and profile.isOffTheRecord())
        fallback_incognito = is_incognito and not _ENGINE_INCOGNITO
        browser_settings: dict[str, object] = {
            "local_storage_disabled": fallback_incognito
            or not p_settings.testAttribute(EngineWebAttribute.LocalStorageEnabled),
            "databases_disabled": fallback_incognito,
            "webgl_disabled": not p_settings.testAttribute(EngineWebAttribute.WebGLEnabled),
        }
        if not self._page.settings().testAttribute(EngineWebAttribute.JavascriptEnabled):
            browser_settings["javascript_disabled"] = True
        elif not p_settings.testAttribute(EngineWebAttribute.JavascriptEnabled):
            browser_settings["javascript_disabled"] = True
        if self._page._bg_color_argb is not None:
            browser_settings["background_color"] = self._page._bg_color_argb

        browser = cef.CreateBrowserSync(window_info=wi, url=self._pending_url, settings=browser_settings)
        if browser is not None:
            try:
                _VIEWS_BY_BROWSER_ID[browser.GetIdentifier()] = self
            except Exception:
                pass
            browser.SetClientHandler(self._handler)
            if not is_incognito:
                # Restrict password capture binding strictly to non-incognito main frames (never subframes/popups).
                bindings = cef.JavascriptBindings(bindToFrames=False, bindToPopups=False)
                bindings.SetFunction("__aveor_pw_submit", self._page._handle_native_pw_submit)
                browser.SetJavascriptBindings(bindings)
            self._cef_browser = browser
            self._sync_bounds()
            if self.isVisible() and not self._fs_timer.isActive():
                self._fs_timer.start()

    def _sync_bounds(self) -> None:
        if self._embedded_hwnd:
            _resize_embedded_devtools(self._embedded_hwnd, self.width(), self.height())
            return
        if self._cef_browser is None:
            return
        try:
            hwnd = self._cef_browser.GetWindowHandle()
            _resize_hwnd(hwnd, self.width(), self.height())
            self._cef_browser.NotifyMoveOrResizeStarted()
        except Exception:
            pass

    def _poll_fullscreen_state(self) -> None:
        if self._closed or not shiboken6.isValid(self) or self._cef_browser is None:
            self._fs_timer.stop()
            return
        try:
            is_fs = bool(self._cef_browser.IsFullscreen())
        except Exception:
            return
        if is_fs != self._was_fullscreen:
            self._was_fullscreen = is_fs
            req = _FullscreenRequest(is_fs, self._cef_browser)
            self._page.fullScreenRequested.emit(req)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._cef_browser is None:
            QTimer.singleShot(0, self._ensure_browser)
        else:
            try:
                self._cef_browser.WasHidden(False)
            except Exception:
                pass
            self._page.setLifecycleState(EngineLifecycleState.Active)
            self._sync_bounds()
            if not self._fs_timer.isActive():
                self._fs_timer.start()

    def hideEvent(self, event) -> None:
        self._fs_timer.stop()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_bounds()

    def page(self) -> CefWebPage:
        return self._page

    def setPage(self, page: CefWebPage) -> None:
        self._page = page
        if hasattr(page, "_view"):
            page._view = self

    def history(self) -> CefHistoryAdapter:
        return self._history

    def url(self) -> QUrl:
        return self._current_url

    def title(self) -> str:
        return self._title

    def icon(self) -> QIcon:
        return self._icon

    def setUrl(self, url: QUrl) -> None:
        self.load(url)

    def load(self, url: QUrl) -> None:
        url_str = url.toString() if isinstance(url, QUrl) else str(url)
        self._user_stopped = False
        if shiboken6.isValid(self._page):
            self._page._cancel_pending_js(invoke_none=True)
            self._page._reset_pw_helper_state()
        self._pending_url = url_str
        self._active_nav_url = url_str
        self._current_url = QUrl(url_str)
        self._load_finished_emitted = False
        if self._cef_browser is not None:
            self._cef_browser.LoadUrl(url_str)
        elif self.isVisible() or url_str != "about:blank":
            QTimer.singleShot(0, self._ensure_browser)

    def setHtml(self, html_text: str, baseUrl: QUrl | None = None) -> None:
        out_html = html_text or ""
        if (
            baseUrl is not None
            and baseUrl.isValid()
            and baseUrl.scheme().lower() in ("http", "https", "file", "aveor")
            and not re.search(r"<base\b", out_html, re.IGNORECASE)
        ):
            base_tag = f'<base href="{html_escape(baseUrl.toString(), quote=True)}">'
            if re.search(r"<head\b[^>]*>", out_html, re.IGNORECASE):
                out_html = re.sub(r"(<head\b[^>]*>)", rf"\1{base_tag}", out_html, count=1, flags=re.IGNORECASE)
            else:
                out_html = f"<head>{base_tag}</head>{out_html}"
        data_url = "data:text/html;charset=utf-8," + quote(out_html, safe="")
        self.load(QUrl(data_url))

    def back(self) -> None:
        if self._cef_browser is not None and self._can_go_back:
            self._user_stopped = False
            self._cef_browser.GoBack()

    def forward(self) -> None:
        if self._cef_browser is not None and self._can_go_forward:
            self._user_stopped = False
            self._cef_browser.GoForward()

    def reload(self) -> None:
        if self._cef_browser is not None:
            self._user_stopped = False
            self._cef_browser.Reload()

    def stop(self) -> None:
        if self._cef_browser is not None:
            self._user_stopped = True
            self._cef_browser.StopLoad()

    def zoomFactor(self) -> float:
        return self._zoom_factor

    def setZoomFactor(self, factor: float) -> None:
        clamped = max(0.25, min(5.0, float(factor)))
        self._zoom_factor = clamped
        if self._cef_browser is not None:
            cef_level = math.log(clamped, 1.2)
            self._cef_browser.SetZoomLevel(cef_level)

    def supportsFindCount(self) -> bool:
        return False

    def findText(self, sub_string: str, flags=0, callback=None) -> None:
        if self._cef_browser is None:
            if callable(callback):
                callback(False)
            return
        if not sub_string:
            self._last_find_text = ""
            self._cef_browser.StopFinding(True)
            if callable(callback):
                callback(True)
            return
        try:
            forward = not bool(int(flags) & int(EngineFindFlag.FindBackward))
            match_case = bool(int(flags) & int(EngineFindFlag.FindCaseSensitively))
        except (TypeError, ValueError):
            forward = True
            match_case = False
        find_next = bool(getattr(self, "_last_find_text", "") == sub_string)
        self._last_find_text = sub_string
        self._cef_browser.Find(sub_string, forward, match_case, find_next)
        if callable(callback):
            needle_js = json.dumps(sub_string)
            mc_js = "true" if match_case else "false"
            js = (
                "(function(){"
                "var txt=(document.body&&(document.body.innerText||document.body.textContent))||'';"
                f"var q={needle_js};"
                f"if({mc_js}){{return txt.indexOf(q)!==-1;}}"
                "return txt.toLowerCase().indexOf(q.toLowerCase())!==-1;"
                "})()"
            )
            self._page.runJavaScript(js, lambda res: callback(bool(res)))

    def _request_favicon_refresh(self, page_url: str) -> None:
        if not is_engine_initialized() or self._closed or not shiboken6.isValid(self):
            return
        seq_at_start = self._load_seq
        parsed = urlparse(page_url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            return
        default_icon = f"{parsed.scheme}://{parsed.netloc}/favicon.ico"
        js = (
            "(function(){"
            "var el=document.querySelector(\"link[rel='icon'],link[rel='shortcut icon'],link[rel~='icon']\");"
            f"return (el&&el.href)?el.href:{json.dumps(default_icon)};"
            "})()"
        )

        def _on_icon_url(icon_url):
            if self._closed or not shiboken6.isValid(self) or self._load_seq != seq_at_start:
                return
            icon_str = str(icon_url or "").strip()
            if not icon_str or icon_str == self._favicon_url:
                return
            self._favicon_url = icon_str
            ip = urlparse(icon_str)
            if ip.scheme.lower() not in ("http", "https"):
                return
            self._fetch_favicon_via_cef(icon_str, seq_at_start)

        self._page.runJavaScript(js, _on_icon_url)

    def _fetch_favicon_via_cef(self, icon_url: str, seq_at_start: int) -> None:
        view_ref = self
        profile = self._page.profile()
        incognito = bool(profile is not None and profile.isOffTheRecord())

        class _FaviconClient:
            def __init__(self):
                self._buf = bytearray()
                self._wr = None

            def OnDownloadData(self, web_request=None, data: bytes = b"", **_kwargs):
                if not data:
                    return
                if len(self._buf) + len(data) > 512 * 1024:
                    if web_request is not None:
                        try:
                            web_request.Cancel()
                        except Exception:
                            pass
                    return
                self._buf.extend(data)

            def OnDownloadProgress(self, **_kwargs):
                pass

            def OnUploadProgress(self, **_kwargs):
                pass

            def OnRequestComplete(self, web_request=None, **_kwargs):
                self._wr = None
                _ACTIVE_WEB_REQUESTS.discard(self)
                if (
                    view_ref._closed
                    or not shiboken6.isValid(view_ref)
                    or view_ref._load_seq != seq_at_start
                    or not self._buf
                ):
                    return
                status = 0
                http_status = 0
                if web_request is not None:
                    try:
                        status = int(web_request.GetRequestStatus())
                        resp = web_request.GetResponse()
                        if resp is not None:
                            http_status = int(resp.GetStatus())
                    except Exception:
                        pass
                if status != cef.WebRequest.Status["Success"] or http_status >= 400:
                    return
                pix = QPixmap()
                if pix.loadFromData(bytes(self._buf)) and not pix.isNull():
                    icon = QIcon(pix)
                    view_ref._icon = icon
                    view_ref._emit_if_alive(lambda ic=icon: view_ref.iconChanged.emit(ic))

        try:
            req = cef.Request.CreateRequest()
            req.SetUrl(icon_url)
            req.SetMethod("GET")
            req.SetFlags(
                int(cef.Request.Flags["SkipCache"])
                if incognito
                else int(cef.Request.Flags["AllowStoredCredentials"])
            )
            client = _FaviconClient()
            _ACTIVE_WEB_REQUESTS.add(client)
            client._wr = cef.WebRequest.Create(req, client)
        except Exception:
            pass

    def _probe_aborted_download(self, url_str: str) -> None:
        if not is_engine_initialized() or self._closed or not shiboken6.isValid(self):
            return
        now = time.monotonic()
        last_ts = self._probed_downloads.get(url_str, 0.0)
        if now - last_ts < 2.0:
            return
        self._probed_downloads[url_str] = now
        if len(self._probed_downloads) > 32:
            self._probed_downloads.clear()

        view_ref = self
        profile = self._page.profile()
        incognito = bool(profile is not None and profile.isOffTheRecord())

        class _AttachmentProbeClient:
            def __init__(self):
                self._decided = False
                self._wr = None

            def _inspect_and_trigger(self, web_request) -> bool:
                if self._decided or web_request is None or view_ref._closed or not shiboken6.isValid(view_ref):
                    return False
                resp = None
                try:
                    resp = web_request.GetResponse()
                except Exception:
                    resp = None
                if resp is None:
                    return False
                try:
                    http_status = int(resp.GetStatus())
                except Exception:
                    http_status = 0
                if http_status < 200 or http_status >= 400:
                    return False
                cd = ""
                mime = ""
                try:
                    cd = str(resp.GetHeaderByName("Content-Disposition") or "")
                    mime = str(resp.GetMimeType() or "").split(";", 1)[0].strip().lower()
                except Exception:
                    pass
                is_attachment = "attachment" in cd.lower()
                is_bin_mime = mime in (
                    "application/octet-stream",
                    "application/zip",
                    "application/x-zip-compressed",
                    "application/x-gzip",
                    "application/x-tar",
                    "application/x-7z-compressed",
                    "application/x-msdownload",
                    "application/vnd.microsoft.portable-executable",
                )
                if is_attachment or is_bin_mime:
                    self._decided = True
                    disp_name = _extract_content_disposition_filename(cd)
                    if not disp_name:
                        disp_name = _sanitize_download_filename("", fallback_url=url_str)
                    view_ref._emit_if_alive(
                        lambda u=url_str, fn=disp_name: view_ref._page.download(QUrl(u), filename=fn)
                    )
                    return True
                return False

            def OnDownloadData(self, web_request=None, data: bytes = b"", **_kwargs):
                self._inspect_and_trigger(web_request)
                if web_request is not None:
                    try:
                        web_request.Cancel()
                    except Exception:
                        pass

            def OnDownloadProgress(self, web_request=None, **_kwargs):
                if self._inspect_and_trigger(web_request) and web_request is not None:
                    try:
                        web_request.Cancel()
                    except Exception:
                        pass

            def OnUploadProgress(self, **_kwargs):
                pass

            def OnRequestComplete(self, web_request=None, **_kwargs):
                self._wr = None
                _ACTIVE_WEB_REQUESTS.discard(self)
                if not self._decided:
                    self._inspect_and_trigger(web_request)

        try:
            req = cef.Request.CreateRequest()
            req.SetUrl(url_str)
            req.SetMethod("GET")
            req.SetFlags(
                int(cef.Request.Flags["SkipCache"])
                if incognito
                else int(cef.Request.Flags["AllowStoredCredentials"])
            )
            client = _AttachmentProbeClient()
            _ACTIVE_WEB_REQUESTS.add(client)
            client._wr = cef.WebRequest.Create(req, client)
        except Exception:
            pass

    def _on_cef_address_change(self, url_str: str) -> None:
        qurl = QUrl(url_str)
        self._current_url = qurl
        self._emit_if_alive(lambda u=qurl: self.urlChanged.emit(u))

    def _on_cef_title_change(self, title: str) -> None:
        self._title = title or ""
        t = self._title
        self._emit_if_alive(lambda s=t: self.titleChanged.emit(s))

    def _on_cef_load_start(self) -> None:
        self._was_loading = True
        self._load_finished_emitted = False
        self._user_stopped = False
        self._load_seq += 1
        self._favicon_url = ""
        if not self._icon.isNull():
            self._icon = QIcon()
            self._emit_if_alive(lambda: self.iconChanged.emit(QIcon()))
        start_info = CefLoadingInfo(CefLoadingInfo.Status.LoadStartedStatus, QUrl(self._current_url))
        self._emit_if_alive(
            lambda si=start_info: (
                self.loadStarted.emit(),
                self.loadProgress.emit(5),
                self._page.loadingChanged.emit(si),
            )
        )

    def _on_cef_loading_state(self, is_loading: bool, can_go_back: bool, can_go_forward: bool) -> None:
        self._can_go_back = bool(can_go_back)
        self._can_go_forward = bool(can_go_forward)
        if is_loading and not self._was_loading:
            self._was_loading = True
            self._load_finished_emitted = False
            start_info = CefLoadingInfo(CefLoadingInfo.Status.LoadStartedStatus, QUrl(self._current_url))
            self._emit_if_alive(
                lambda si=start_info: (
                    self.loadStarted.emit(),
                    self.loadProgress.emit(5),
                    self._page.loadingChanged.emit(si),
                )
            )
        elif not is_loading and self._was_loading:
            self._was_loading = False
            if not self._load_finished_emitted:
                self._load_finished_emitted = True
                self._active_nav_url = ""
                ok_info = CefLoadingInfo(CefLoadingInfo.Status.LoadSucceededStatus, QUrl(self._current_url))
                self._emit_if_alive(
                    lambda oi=ok_info: (
                        self.loadProgress.emit(100),
                        self.loadFinished.emit(True),
                        self._page.loadingChanged.emit(oi),
                    )
                )

    def _on_cef_load_end(self) -> None:
        self._active_nav_url = ""
        if not self._load_finished_emitted:
            self._was_loading = False
            self._load_finished_emitted = True
            ok_info = CefLoadingInfo(CefLoadingInfo.Status.LoadSucceededStatus, QUrl(self._current_url))
            self._emit_if_alive(
                lambda oi=ok_info: (
                    self.loadProgress.emit(100),
                    self.loadFinished.emit(True),
                    self._page.loadingChanged.emit(oi),
                )
            )

    def _on_cef_load_error(self, error_code: int, error_text: str, failed_url: str) -> None:
        if error_code == -3:  # ERR_ABORTED
            # cefpython3 147 has no OnBeforeDownload; attachment downloads abort navigation with -3.
            f_norm = (failed_url or "").strip()
            matches_nav = (
                f_norm == self._active_nav_url
                if self._active_nav_url
                else (not self._pending_url or self._pending_url == f_norm or self._last_browsed_url == f_norm)
            )
            if f_norm.startswith(("http://", "https://")) and not self._user_stopped and matches_nav:
                self._active_nav_url = ""
                self._probe_aborted_download(f_norm)
            return
        self._active_nav_url = ""
        self._was_loading = False
        self._load_finished_emitted = True
        info = CefLoadingInfo(CefLoadingInfo.Status.LoadFailedStatus, QUrl(failed_url), error_code, error_text)
        self._emit_if_alive(lambda i=info: (self.loadFinished.emit(False), self._page.loadingChanged.emit(i)))

    def _close_cef_browser(self) -> None:
        if self._closing_browser:
            return
        self._closing_browser = True
        self._load_seq += 1
        self._embedded_hwnd = 0
        self._fs_timer.stop()
        if shiboken6.isValid(self._page):
            self._page._cancel_pending_js(invoke_none=False)
            self._page._reset_pw_helper_state()
        if self._cef_browser is not None:
            b = self._cef_browser
            try:
                _VIEWS_BY_BROWSER_ID.pop(b.GetIdentifier(), None)
            except Exception:
                pass
            try:
                if b.HasDevTools():
                    b.CloseDevTools()
            except Exception:
                pass
            try:
                b.ParentWindowWillClose()
            except Exception:
                pass
            try:
                b.CloseBrowser(True)
            except Exception:
                pass
            self._cef_browser = None

    def closeEvent(self, event) -> None:
        self._closed = True
        _ACTIVE_VIEWS.discard(self)
        self._close_cef_browser()
        super().closeEvent(event)

    def deleteLater(self) -> None:
        self._closed = True
        _ACTIVE_VIEWS.discard(self)
        self._close_cef_browser()
        super().deleteLater()
