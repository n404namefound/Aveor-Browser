"""CEF (cefpython3 147+) backend wrapped behind Qt widgets and signals for Aveor UI."""
from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes
from enum import Enum
import json
import logging
import math
import os
from pathlib import Path
import secrets
import sys
import threading
import time
from urllib.parse import quote, unquote, urlparse
import urllib.request

from cefpython3 import cefpython as cef
from PySide6.QtCore import QObject, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWebEngineCore import QWebEngineLoadingInfo, QWebEnginePage, QWebEngineSettings
from PySide6.QtWidgets import QWidget
import shiboken6

_ENGINE_INITIALIZED = False
_ENGINE_SHUTDOWN = False
_IN_MESSAGE_LOOP = False
_PUMP_TIMER: QTimer | None = None
_ACTIVE_VIEWS: set["CefWebView"] = set()
_DEVTOOLS_LOG = logging.getLogger("aveor.devtools")


def _dt_log(msg: str) -> None:
    _DEVTOOLS_LOG.info(msg)
    if os.environ.get("AVEOR_DEVTOOLS_DEBUG") == "1":
        print(f"[AveorDevTools] {msg}", file=sys.stderr, flush=True)


def is_engine_initialized() -> bool:
    return _ENGINE_INITIALIZED and not _ENGINE_SHUTDOWN


def init_engine(
    cache_dir: Path,
    *,
    safe_mode: bool = False,
    no_sandbox: bool = False,
    proxy: str = "",
    hardware_acceleration: bool = True,
) -> None:
    """Initialize CEF once for the process; keeps Chromium sandbox enabled unless no_sandbox=True."""
    global _ENGINE_INITIALIZED, _ENGINE_SHUTDOWN
    if _ENGINE_INITIALIZED:
        return
    cache_dir.mkdir(parents=True, exist_ok=True)
    settings: dict[str, object] = {
        "root_cache_path": str(cache_dir),
        "persist_session_cookies": True,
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
    if safe_mode or not hardware_acceleration:
        switches["disable-gpu"] = ""
        switches["disable-gpu-compositing"] = ""
    if safe_mode:
        switches["disable-d3d11"] = ""
    if no_sandbox:
        switches["no-sandbox"] = ""
    if proxy and proxy.strip():
        switches["proxy-server"] = proxy.strip()

    cef.Initialize(settings=settings, switches=switches)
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
    global _ENGINE_SHUTDOWN
    if not _ENGINE_INITIALIZED or _ENGINE_SHUTDOWN:
        return
    _ENGINE_SHUTDOWN = True
    stop_message_loop_pump()
    for view in list(_ACTIVE_VIEWS):
        try:
            view._close_cef_browser()
        except Exception:
            pass
    _ACTIVE_VIEWS.clear()
    try:
        cef.Shutdown()
    except Exception:
        pass


def clear_browsing_data() -> None:
    """Clear global CEF cookies if engine is initialized."""
    if not is_engine_initialized():
        return
    try:
        mgr = cef.CookieManager.GetGlobalManager()
        if mgr is not None:
            mgr.DeleteCookies("", "")
    except Exception:
        pass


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

    WebAttribute = QWebEngineSettings.WebAttribute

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


class CefDownloadRequest(QObject):
    """Download request adapter with progress and state signals for DownloadsDialog."""

    receivedBytesChanged = Signal()
    stateChanged = Signal(object)
    _worker_progress = Signal()
    _worker_state = Signal(object)

    def __init__(self, url: str, suggested_name: str = "download"):
        super().__init__()
        self._url = url
        self._suggested_name = suggested_name or "download"
        self._directory = ""
        self._file_name = self._suggested_name
        self._total_bytes = 0
        self._received_bytes = 0
        self._state = DownloadState.DownloadRequested
        self._cancelled = False
        self._worker_progress.connect(self.receivedBytesChanged, Qt.ConnectionType.QueuedConnection)
        self._worker_state.connect(self._on_worker_state, Qt.ConnectionType.QueuedConnection)

    def _on_worker_state(self, state: DownloadState) -> None:
        self._state = state
        self.stateChanged.emit(state)

    def suggestedFileName(self) -> str:
        return self._suggested_name

    def setDownloadDirectory(self, directory: str) -> None:
        self._directory = directory

    def setDownloadFileName(self, name: str) -> None:
        if name:
            self._file_name = name

    def totalBytes(self) -> int:
        return self._total_bytes

    def receivedBytes(self) -> int:
        return self._received_bytes

    def accept(self) -> None:
        if not self._directory:
            return
        self._state = DownloadState.DownloadInProgress
        target = Path(self._directory) / self._file_name
        threading.Thread(target=self._worker, args=(target,), daemon=True).start()

    def cancel(self) -> None:
        self._cancelled = True
        self._state = DownloadState.DownloadCancelled
        QTimer.singleShot(0, lambda: self.stateChanged.emit(DownloadState.DownloadCancelled))

    def _worker(self, target: Path) -> None:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(self._url)
            with urllib.request.urlopen(req, timeout=30) as resp:
                cl = resp.headers.get("Content-Length")
                self._total_bytes = int(cl) if cl and cl.isdigit() else 0
                with target.open("wb") as fh:
                    while not self._cancelled:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        fh.write(chunk)
                        self._received_bytes += len(chunk)
                        self._worker_progress.emit()
            if self._cancelled:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
                return
            self._worker_state.emit(DownloadState.DownloadCompleted)
        except Exception:
            if not self._cancelled:
                self._worker_state.emit(DownloadState.DownloadInterrupted)


class _CefCookieStoreAdapter:
    """Adapter for QWebEngineCookieStore delegating to CEF CookieManager."""

    def deleteAllCookies(self) -> None:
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
        self._cookie_store = _CefCookieStoreAdapter()
        self._interceptor = None

    def settings(self) -> CefWebSettingsAdapter:
        return self._settings

    def scripts(self) -> _CefScriptsAdapter:
        return self._scripts

    def setUrlRequestInterceptor(self, interceptor) -> None:
        self._interceptor = interceptor

    def clearHttpCache(self) -> None:
        QTimer.singleShot(0, self.clearHttpCacheCompleted.emit)

    def cookieStore(self) -> _CefCookieStoreAdapter:
        return self._cookie_store

    def setHttpCacheMaximumSize(self, _size: int) -> None:
        pass

    def isOffTheRecord(self) -> bool:
        return self._incognito

    def persistentStoragePath(self) -> str:
        return str(self._storage_dir / "storage")

    def cachePath(self) -> str:
        return str(self._storage_dir / "cache")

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

    Status = QWebEngineLoadingInfo.LoadStatus

    def __init__(self, status, url: QUrl, error_code: int = 0, error_str: str = ""):
        self._status = status
        self._url = url
        self._error_code = error_code
        self._error_str = error_str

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
        return QWebEngineLoadingInfo.ErrorDomain.ConnectionErrorDomain


class _NewWindowRequest:
    """Minimal new-window request adapter for BrowserTabsMixin._on_new_window_requested."""

    def __init__(self, url: QUrl, view: "CefWebView"):
        self._url = url
        self._view = view

    def requestedUrl(self) -> QUrl:
        return self._url

    def isUserInitiated(self) -> bool:
        return False

    def openIn(self, page: "CefWebPage") -> None:
        if page is not None and hasattr(page, "setUrl"):
            page.setUrl(self._url)


class _FullscreenRequest:
    def __init__(self, toggle_on: bool):
        self._on = toggle_on

    def toggleOn(self) -> bool:
        return self._on

    def accept(self) -> None:
        pass


class CefWebPage(QObject):
    """Page abstraction over a CEF browser instance."""

    fullScreenRequested = Signal(object)
    permissionRequested = Signal(object)
    newWindowRequested = Signal(object)
    certificateError = Signal(object)
    loadingChanged = Signal(object)
    renderProcessTerminated = Signal(int, int)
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
        self._lifecycle_state = QWebEnginePage.LifecycleState.Active
        self._devtools_target_page = None
        self._devtools_attach_token = 0
        self._last_devtools_closed = 0.0
        self._js_seq = 0
        self._js_token = secrets.token_hex(8)
        self._js_callbacks: dict[str, object] = {}
        self._pw_raw_submitted.connect(self.passwordSubmitted, Qt.ConnectionType.QueuedConnection)
        self._js_raw_result.connect(self._deliver_js_result, Qt.ConnectionType.QueuedConnection)

    def _deliver_js_result(self, req_id: str, raw_json: str) -> None:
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

    def isAudioMuted(self) -> bool:
        return self._muted

    def recentlyAudible(self) -> bool:
        return self._recently_audible

    def setAudioMuted(self, muted: bool) -> None:
        self._muted = bool(muted)
        js = f"document.querySelectorAll('video,audio').forEach(el => {{ el.muted = {'true' if muted else 'false'}; }});"
        self.runJavaScript(js)

    def isVisible(self) -> bool:
        return self._view.isVisible()

    def setWebChannel(self, _channel, _world_id=None) -> None:
        pass

    def setBackgroundColor(self, _color) -> None:
        pass

    def setInspectedPage(self, _other) -> None:
        pass

    def lifecycleState(self):
        return self._lifecycle_state

    def recommendedState(self):
        return QWebEnginePage.LifecycleState.Active

    def setLifecycleState(self, state) -> None:
        self._lifecycle_state = state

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
        self._js_callbacks[req_id] = cb
        console_prefix = json.dumps(f"__AVEOR_JS_RES__:{self._js_token}:{req_id}:")
        req_id_js = json.dumps(req_id)
        wrapped = (
            "(function(){"
            "var __send=function(p){"
            f"if(typeof window.__aveor_js_res==='function'){{window.__aveor_js_res({req_id_js},p);}}"
            f"else{{console.info({console_prefix}+p);}}"
            "};"
            "try{"
            f"var __r=(\n{expr}\n);"
            "__send(JSON.stringify(__r===undefined?null:__r));"
            "}catch(e){"
            "__send('null');"
            "}"
            "})();"
        )
        try:
            browser.ExecuteJavascript(wrapped)
        except Exception:
            self._js_callbacks.pop(req_id, None)
            QTimer.singleShot(0, lambda: cb(None))

    def triggerAction(self, _action, _checked: bool = False) -> None:
        pass

    def download(self, url: QUrl | str, filename: str = "") -> None:
        url_str = url.toString() if isinstance(url, QUrl) else str(url)
        suggested = filename.strip()
        if not suggested:
            path_part = unquote(urlparse(url_str).path or "").rstrip("/")
            suggested = Path(path_part).name if path_part else "download"
        req = CefDownloadRequest(url_str, suggested_name=suggested or "download")
        if self._profile is not None:
            self._profile.downloadRequested.emit(req)


class _CefClientHandler:
    """Routes CEF callbacks to CefWebView Qt signals."""

    def __init__(self, view: "CefWebView"):
        self._view = view

    def OnAddressChange(self, browser=None, frame=None, url: str = "", **_kwargs) -> None:
        if frame is not None and frame.IsMain():
            self._view._on_cef_address_change(url)

    def OnTitleChange(self, browser=None, title: str = "", **_kwargs) -> None:
        self._view._on_cef_title_change(title)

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

    def OnStatusMessage(self, browser=None, value: str = "", **_kwargs) -> None:
        self._view._page.linkHovered.emit(value or "")

    def OnBeforeClose(self, browser=None, **_kwargs) -> None:
        self._view._cef_browser = None

    def OnBeforeResourceLoad(self, browser=None, frame=None, request=None, **_kwargs) -> bool:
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

    def OnBeforeBrowse(self, browser=None, frame=None, request=None, **_kwargs) -> bool:
        if request is not None:
            url_str = request.GetUrl() or ""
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
            self._view._on_cef_load_start()

    def OnLoadEnd(self, browser=None, frame=None, http_status_code: int = 0, **_kwargs) -> None:
        if browser is None or frame is None or not frame.IsMain():
            return
        if self._view._closed or not shiboken6.isValid(self._view):
            return
        profile = self._view._page.profile()
        if profile is not None:
            for script in profile.scripts().toList():
                code = script.sourceCode() if hasattr(script, "sourceCode") else ""
                if code:
                    try:
                        browser.ExecuteJavascript(code)
                    except Exception:
                        pass
        self._view._on_cef_load_end()

    def OnConsoleMessage(self, browser=None, message: str = "", **_kwargs) -> None:
        if not message:
            return
        if message.startswith("__AVEOR_JS_RES__:"):
            parts = message.split(":", 3)
            if len(parts) == 4 and parts[1] == self._view._page._js_token:
                req_id, payload = parts[2], parts[3]
                if not self._view._closed and shiboken6.isValid(self._view) and shiboken6.isValid(self._view._page):
                    self._view._page._js_raw_result.emit(req_id, payload)
            return
        if message.startswith(
            ("__AVEOR_SUGGEST__:", "__ZENITH_SUGGEST__:", "__AVEOR_NAV__:", "__ZENITH_NAV__:")
        ):
            self._view._emit_if_alive(
                lambda msg=message: self._view._page.consoleActionMessage.emit(msg)
            )

    def OnBeforePopup(self, browser=None, frame=None, target_url: str = "", **_kwargs) -> bool:
        if target_url:
            req = _NewWindowRequest(QUrl(target_url), self._view)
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
        if self._is_devtools_host or self._cef_browser is not None or not is_engine_initialized():
            return
        hwnd = int(self.winId())
        if not hwnd:
            return
        wi = cef.WindowInfo()
        wi.SetAsChild(hwnd, [0, 0, max(1, self.width()), max(1, self.height())])
        browser = cef.CreateBrowserSync(window_info=wi, url=self._pending_url)
        if browser is not None:
            browser.SetClientHandler(self._handler)
            bindings = cef.JavascriptBindings()
            bindings.SetFunction(
                "__aveor_pw_submit",
                lambda u, p: (
                    self._page._pw_raw_submitted.emit(str(u or ""), str(p or ""))
                    if not self._closed and shiboken6.isValid(self) and shiboken6.isValid(self._page)
                    else None
                ),
            )
            bindings.SetFunction(
                "__aveor_js_res",
                lambda rid, raw: (
                    self._page._js_raw_result.emit(str(rid), str(raw or "null"))
                    if not self._closed and shiboken6.isValid(self) and shiboken6.isValid(self._page)
                    else None
                ),
            )
            browser.SetJavascriptBindings(bindings)
            self._cef_browser = browser
            self._sync_bounds()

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

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._cef_browser is None:
            QTimer.singleShot(0, self._ensure_browser)
        else:
            self._sync_bounds()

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
        self._pending_url = url_str
        self._current_url = QUrl(url_str)
        self._load_finished_emitted = False
        if self._cef_browser is not None:
            self._cef_browser.LoadUrl(url_str)
        elif self.isVisible() or url_str != "about:blank":
            QTimer.singleShot(0, self._ensure_browser)

    def setHtml(self, html_text: str, baseUrl: QUrl | None = None) -> None:
        data_url = "data:text/html;charset=utf-8," + quote(html_text, safe="")
        self.load(QUrl(data_url))

    def back(self) -> None:
        if self._cef_browser is not None and self._can_go_back:
            self._cef_browser.GoBack()

    def forward(self) -> None:
        if self._cef_browser is not None and self._can_go_forward:
            self._cef_browser.GoForward()

    def reload(self) -> None:
        if self._cef_browser is not None:
            self._cef_browser.Reload()

    def stop(self) -> None:
        if self._cef_browser is not None:
            self._cef_browser.StopLoad()

    def zoomFactor(self) -> float:
        return self._zoom_factor

    def setZoomFactor(self, factor: float) -> None:
        clamped = max(0.25, min(5.0, float(factor)))
        self._zoom_factor = clamped
        if self._cef_browser is not None:
            cef_level = math.log(clamped, 1.2)
            self._cef_browser.SetZoomLevel(cef_level)

    def findText(self, sub_string: str, _flags=0, callback=None) -> None:
        if self._cef_browser is None:
            if callable(callback):
                callback(False)
            return
        if not sub_string:
            self._cef_browser.StopFinding(True)
            if callable(callback):
                callback(True)
            return
        self._cef_browser.Find(1, sub_string, True, False, False)
        if callable(callback):
            callback(True)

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
        self._load_seq += 1
        seq = self._load_seq
        self._emit_if_alive(lambda: (self.loadStarted.emit(), self.loadProgress.emit(25)))

        def _tick(pct: int, expected_seq: int = seq) -> None:
            if (
                self._closed
                or not shiboken6.isValid(self)
                or self._load_seq != expected_seq
                or self._load_finished_emitted
            ):
                return
            self.loadProgress.emit(pct)

        QTimer.singleShot(350, lambda: _tick(45))
        QTimer.singleShot(950, lambda: _tick(80))

    def _on_cef_loading_state(self, is_loading: bool, can_go_back: bool, can_go_forward: bool) -> None:
        self._can_go_back = bool(can_go_back)
        self._can_go_forward = bool(can_go_forward)
        if is_loading and not self._was_loading:
            self._was_loading = True
            self._load_finished_emitted = False
            self._emit_if_alive(lambda: (self.loadStarted.emit(), self.loadProgress.emit(25)))
        elif not is_loading and self._was_loading:
            self._was_loading = False
            if not self._load_finished_emitted:
                self._load_finished_emitted = True
                self._emit_if_alive(lambda: (self.loadProgress.emit(100), self.loadFinished.emit(True)))

    def _on_cef_load_end(self) -> None:
        if not self._load_finished_emitted:
            self._was_loading = False
            self._load_finished_emitted = True
            self._emit_if_alive(lambda: (self.loadProgress.emit(100), self.loadFinished.emit(True)))

    def _on_cef_load_error(self, error_code: int, error_text: str, failed_url: str) -> None:
        if error_code == -3:  # ERR_ABORTED
            return
        self._was_loading = False
        info = CefLoadingInfo(CefLoadingInfo.Status.LoadFailedStatus, QUrl(failed_url), error_code, error_text)
        self._emit_if_alive(lambda i=info: (self.loadFinished.emit(False), self._page.loadingChanged.emit(i)))

    def _close_cef_browser(self) -> None:
        self._load_seq += 1
        self._embedded_hwnd = 0
        if self._cef_browser is not None:
            b = self._cef_browser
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
            for _ in range(50):
                if self._cef_browser is None:
                    break
                process_engine_events()
                import time
                time.sleep(0.01)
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
