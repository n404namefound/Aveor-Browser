import json
import os
import re
import shutil
import sys
import traceback
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, quote, quote_plus

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QFile,
    QObject,
    QPoint,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    QUrl,
    QUrlQuery,
    Signal,
    Slot,
)
from PySide6.QtGui import QAction, QColor, QCursor, QFont, QIcon, QKeySequence, QPainterPath, QPixmap, QRegion, QShortcut
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import (
    QWebEngineCertificateError,
    QWebEngineLoadingInfo,
    QWebEngineNewWindowRequest,
    QWebEnginePage,
    QWebEnginePermission,
    QWebEngineProfile,
    QWebEngineScript,
    QWebEngineSettings,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from addons import Addons
from chrome_extensions import enable_extensions
from config import PROFILE_RESET_MARKER_NAME
from config import (
    NEWTAB_WALLPAPERS,
    SEARCH_ENGINES,
    BrowserConfig,
    apply_pending_profile_reset,
    load_session,
    save_session,
    schedule_profile_reset,
)
import config as app_config
from downloads_dialog import DownloadsDialog
from extensions import ExtensionManager
from history_dialog import HistoryDialog, HistoryPageWidget
from i18n import tr, translate_ui_text
from power_tools import APP_VERSION, AutomationManager, SiteScheduler, StatsManager
from security_data import DomainRulesManager, PasswordManager, format_https_origin, normalize_https_origin
from settings_dialog import OnboardingDialog, OnboardingPageWidget, SettingsDialog, SettingsPageWidget
from suggestions import HistoryManager, SuggestWorker, get_cached_suggestions
from zenit_search import (
    build_local_payload,
    build_zenit_google_page_js,
    build_zenit_overlay_js,
    fetch_zenit_web_results,
    try_eval_math,
    try_parse_color,
    zenit_backend_url,
)
from theme import (
    apply_windows_dwm_style,
    build_m3_palette,
    build_stylesheet,
    get_shape_tokens,
    load_app_font,
    load_m3_icon,
    load_m3_pixmap,
)
from widgets import (
    Author404Overlay,
    AveorDevToolsPanel,
    AveorDevToolsWindow,
    CommandPalette,
    CrashRecoveryBanner,
    DraggableTabListWidget,
    ExtensionsPopover,
    HorizontalTabStrip,
    PasswordSaveBanner,
    PawOverlayWidget,
    PermissionBanner,
    PopupBlockedBanner,
    RoundedWebContainer,
    SettingsOverlay,
    SideDrawer,
    SiteShieldPopup,
    SuggestPopup,
    TabPaneContainer,
    ToastNotification,
    ZenTabRow,
    permission_request_phrase,
)

BASE_DIR = app_config.BUNDLE_DIR
ALLOWED_PROFILE_ROOT = app_config.DATA_DIR
PROFILE_DIR = app_config.DATA_DIR / "profile_data"
NEWTAB_HTML = app_config.BUNDLE_DIR / "newtab.html"
SEARCH_HTML = app_config.BUNDLE_DIR / "search.html"
_NEWTAB_RESOLVED = NEWTAB_HTML.resolve()
_SEARCH_RESOLVED = SEARCH_HTML.resolve()
_OPEN_WINDOWS: list["BrowserWindow"] = []
_CLOSED_WINDOWS: list[dict] = []


def _session_dirty_path() -> Path:
    return app_config.DATA_DIR / ".session_dirty"


def _build_app_icon() -> QIcon:
    ico = QIcon()
    png_p = BASE_DIR / "icons" / "aveor_logo.png"
    ico_p = BASE_DIR / "icons" / "aveor.ico"
    if png_p.exists():
        ico.addFile(str(png_p))
    if ico_p.exists():
        ico.addFile(str(ico_p))
    return ico


def is_local_newtab_url(url: QUrl) -> bool:
    """Return True only when url points to this project's local newtab.html file."""
    if not url.isValid() or not url.isLocalFile():
        return False
    local_file = url.toLocalFile()
    if not local_file:
        return False
    try:
        return Path(local_file).resolve() == _NEWTAB_RESOLVED
    except (OSError, ValueError):
        return False


def is_local_search_url(url: QUrl) -> bool:
    """Return True only when url points to this project's local search.html file."""
    if not url.isValid() or not url.isLocalFile():
        return False
    local_file = url.toLocalFile()
    if not local_file:
        return False
    try:
        return Path(local_file).resolve() == _SEARCH_RESOLVED
    except (OSError, ValueError):
        return False

READER_MODE_JS = """
(() => {
  const existing = document.getElementById('aveor-reader-overlay');
  if (existing) {
    existing.remove();
    document.documentElement.style.overflow = '';
    return false;
  }
  const cand = document.querySelector('article, main, [role="main"], .post-content, .article-body') || document.body;
  if (!cand) return false;
  const clone = cand.cloneNode(true);
  clone.querySelectorAll('script, style, noscript, nav, aside, footer, header, form, iframe, object, embed, .ad, [class*="banner"]').forEach(el => el.remove());

  const urlAttrs = new Set(['href', 'src', 'xlink:href', 'action', 'formaction', 'data', 'poster']);
  for (const el of [clone, ...clone.querySelectorAll('*')]) {
    if (!el.attributes) continue;
    for (const attr of Array.from(el.attributes)) {
      const name = attr.name.toLowerCase();
      if (name.startsWith('on')) {
        el.removeAttribute(attr.name);
        continue;
      }
      if (urlAttrs.has(name)) {
        const normalized = (attr.value || '').replace(/[\\u0000-\\u0020\\s]+/g, '').toLowerCase();
        if (normalized.startsWith('javascript:') || normalized.startsWith('vbscript:')) {
          el.removeAttribute(attr.name);
        }
      }
    }
  }

  const title = (document.querySelector('h1')?.innerText || document.title || '').trim();
  const overlay = document.createElement('div');
  overlay.id = 'aveor-reader-overlay';
  Object.assign(overlay.style, {
    position: 'fixed', inset: '0', zIndex: '2147483647',
    overflowY: 'auto', background: '__BG__', color: '__FG__'
  });

  const container = document.createElement('div');
  container.style.cssText = "max-width:720px;margin:0 auto;padding:56px 24px 96px;font-family:Georgia,'Google Sans','Segoe UI',serif;line-height:1.75;font-size:19px;";

  const header = document.createElement('div');
  header.style.cssText = "display:flex;justify-content:space-between;align-items:center;margin-bottom:28px;font-family:'Google Sans','Segoe UI',sans-serif;font-size:13px;opacity:0.7;";
  const label = document.createElement('span');
  label.textContent = 'Режим чтения — Aveor';
  const exitBtn = document.createElement('button');
  exitBtn.id = 'aveor-reader-exit';
  exitBtn.textContent = 'Выйти (Alt+R)';
  exitBtn.style.cssText = 'padding:6px 14px;border-radius:999px;border:1px solid currentColor;background:transparent;color:inherit;cursor:pointer;';
  exitBtn.onclick = () => {
    overlay.remove();
    document.documentElement.style.overflow = '';
  };
  header.appendChild(label);
  header.appendChild(exitBtn);

  const h1 = document.createElement('h1');
  h1.style.cssText = "font-size:34px;line-height:1.25;margin-bottom:24px;font-family:'Google Sans','Segoe UI',sans-serif;";
  h1.textContent = title;

  const contentWrap = document.createElement('div');
  while (clone.firstChild) {
    contentWrap.appendChild(clone.firstChild);
  }

  container.appendChild(header);
  container.appendChild(h1);
  container.appendChild(contentWrap);
  overlay.appendChild(container);

  document.documentElement.style.overflow = 'hidden';
  document.body.appendChild(overlay);
  overlay.querySelectorAll('img').forEach(img => { img.style.maxWidth = '100%'; img.style.height = 'auto'; img.style.borderRadius = '12px'; });
  overlay.querySelectorAll('a').forEach(a => { a.style.color = '__ACCENT__'; });
  return true;
})()
"""


class ZenitSearchWorker(QThread):
    """Fetches fast non-CAPTCHA public API results for built-in Zenit search."""

    results_ready = Signal(str, dict)

    def __init__(self, query: str, parent=None):
        super().__init__(parent)
        self.query = query

    def run(self):
        try:
            data = fetch_zenit_web_results(self.query)
        except Exception:
            data = {"card": None, "results": []}
        self.results_ready.emit(self.query, data)


_QWEBCHANNEL_JS_CACHE: str | None = None


def _get_qwebchannel_js() -> str:
    global _QWEBCHANNEL_JS_CACHE
    if _QWEBCHANNEL_JS_CACHE is None:
        f = QFile(":/qtwebchannel/qwebchannel.js")
        if f.open(QFile.OpenModeFlag.ReadOnly):
            _QWEBCHANNEL_JS_CACHE = bytes(f.readAll()).decode("utf-8", errors="replace")
            f.close()
        else:
            _QWEBCHANNEL_JS_CACHE = ""
    return _QWEBCHANNEL_JS_CACHE


class _PasswordBridge(QObject):
    """QWebChannel bridge exposed ONLY in UserWorld for password form capture."""

    def __init__(self, page: QWebEnginePage, browser_window: "BrowserWindow"):
        super().__init__(page)
        self._page = page
        self._browser_window = browser_window

    @Slot(str, str)
    def submitPassword(self, username: str, password: str):
        self._browser_window.on_password_submitted_from_page(self._page, username, password)


class BrowserWebPage(QWebEnginePage):
    """Custom QWebEnginePage handling popups and internal aveor:// actions."""

    def __init__(self, profile: QWebEngineProfile, browser_window: "BrowserWindow"):
        super().__init__(profile, browser_window)
        self.browser_window = browser_window
        self._pw_channel = QWebChannel(self)
        self._pw_bridge = _PasswordBridge(self, browser_window)
        self._pw_channel.registerObject("aveorPwBridge", self._pw_bridge)
        self.setWebChannel(self._pw_channel, QWebEngineScript.ScriptWorldId.UserWorld)

    def _dispatch_aveor_url(self, url: QUrl):
        if url.scheme() not in ("aveor", "zenith"):
            return
        host = url.host()
        if host == "search" and (is_local_newtab_url(self.url()) or is_local_search_url(self.url())):
            self.browser_window.handle_search_navigation(QUrl(url), source_page=self)
        elif host == "newtab" and (is_local_newtab_url(self.url()) or is_local_search_url(self.url())):
            target = self.browser_window._new_tab_url()
            QTimer.singleShot(
                0,
                lambda p=self, u=target, w=self.browser_window: (
                    p.setUrl(u) if getattr(w, "_page_still_alive", lambda _x: False)(p) else None
                ),
            )
        elif is_local_newtab_url(self.url()):
            self.browser_window.handle_aveor_action(url, source_page=self)

    def acceptNavigationRequest(self, url: QUrl, nav_type, is_main_frame: bool) -> bool:
        if url.scheme() in ("aveor", "zenith"):
            if is_main_frame:
                self._dispatch_aveor_url(url)
            return False
        return super().acceptNavigationRequest(url, nav_type, is_main_frame)

    def javaScriptConsoleMessage(self, level, message: str, line_number: int, source_id: str):
        for prefix in ("__AVEOR_SUGGEST__:", "__ZENITH_SUGGEST__:"):
            if message.startswith(prefix) and is_local_newtab_url(self.url()):
                payload = message[len(prefix) :]
                self.browser_window.handle_newtab_suggest(payload, self)
                return
        for prefix in ("__AVEOR_NAV__:", "__ZENITH_NAV__:"):
            if message.startswith(prefix) and (
                is_local_newtab_url(self.url()) or is_local_search_url(self.url())
            ):
                if not source_id or is_local_newtab_url(QUrl(source_id)) or is_local_search_url(QUrl(source_id)):
                    self._dispatch_aveor_url(QUrl(message[len(prefix) :]))
                return
        super().javaScriptConsoleMessage(level, message, line_number, source_id)


class BrowserWindow(QMainWindow):
    """Aveor / Material 3 Expressive browser with rounded frameless chrome and Split View."""

    RESIZE_MARGIN = 12

    def __init__(
        self,
        start_url: str | None = None,
        incognito: bool = False,
        first_run: bool = False,
        no_sandbox: bool = False,
    ):
        super().__init__()
        self.incognito = incognito
        self.no_sandbox = bool(
            no_sandbox
            or os.environ.get("QTWEBENGINE_DISABLE_SANDBOX") == "1"
            or "--no-sandbox" in os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
        )
        self.config = BrowserConfig.load()
        self.history_mgr = HistoryManager()
        self.password_mgr = PasswordManager()
        self.domain_rules = DomainRulesManager()
        self._startup_data_warnings: list[str] = [
            msg
            for msg in (
                getattr(app_config, "LAST_CONFIG_LOAD_ERROR", ""),
                getattr(self.password_mgr, "load_error", ""),
                getattr(self.domain_rules, "load_error", ""),
            )
            if msg
        ]
        if self._startup_data_warnings:
            QTimer.singleShot(350, self._notify_startup_data_warnings)
        self.automation_mgr = AutomationManager()
        self.scheduler = SiteScheduler()
        self.stats_mgr = StatsManager()
        self.downloads_dlg = DownloadsDialog(self)

        self._pinned: set[QWebEngineView] = set()
        self._closed_tabs: list[str] = []
        self._pane_workspace: dict[TabPaneContainer, str] = {}
        self._pending_tab_urls: dict[TabPaneContainer, QUrl] = {}
        self._zenit_queries: dict[QWebEnginePage, str] = {}
        self._zenit_injected_stage: dict[QWebEnginePage, tuple[str, int]] = {}
        self._zenit_fallback_attempted: set[tuple[QWebEnginePage, str]] = set()
        self._blocked_by_host: dict[str, int] = {}
        self._pending_permissions: list[tuple[QWebEnginePage, QWebEnginePermission]] = []
        self._pending_cert_errors: dict[QWebEngineView, QWebEngineCertificateError] = {}
        self._suppress_fail_urls: dict[QWebEngineView, set[str]] = {}
        self._blocked_popups: dict[QWebEnginePage, list[QUrl]] = {}
        self.current_workspace = self.config.workspaces[0]
        self._ws_buttons: dict[str, QPushButton] = {}
        self._devtools_windows: list[AveorDevToolsWindow] = []
        self._onboarding_host: OnboardingPageWidget | None = None
        self._syncing_tabs = False
        self._is_loading = False
        self._mini_player = False
        self._always_on_top = False
        self._floating_mode = False
        self._floating_prev_geometry = None
        self._floating_prev_maximized = False
        self._crash_recovery_data: dict | None = None
        self._reset_in_progress = False
        self._manage_session = not incognito

        self._applied_font_key: tuple | None = None
        self._applied_style_key: tuple | None = None
        self._applied_palette_key: tuple | None = None
        self._applied_container_key: tuple | None = None
        self._applied_layout_key: tuple | None = None
        self._last_is_vertical: bool | None = None
        self._last_mask_key: tuple | None = None
        self._current_qss: str = ""

        self._active_workers: list[SuggestWorker] = []
        self._search_workers: list[ZenitSearchWorker] = []
        self._suggest_timer = QTimer(self)
        self._suggest_timer.setSingleShot(True)
        self._suggest_timer.setInterval(110)
        self._suggest_timer.timeout.connect(self._fetch_suggestions)

        self._notes_timer = QTimer(self)
        self._notes_timer.setSingleShot(True)
        self._notes_timer.setInterval(450)
        self._notes_timer.timeout.connect(lambda: self.config.save())

        self._session_debounce_timer = QTimer(self)
        self._session_debounce_timer.setSingleShot(True)
        self._session_debounce_timer.setInterval(1500)
        self._session_debounce_timer.timeout.connect(self._save_current_session)

        self._autosave_timer = QTimer(self)
        self._autosave_timer.setInterval(25000)
        self._autosave_timer.timeout.connect(self._save_current_session)
        if self._manage_session:
            self._autosave_timer.start()
            self.stats_mgr.record_launch()

        self._scheduler_timer = QTimer(self)
        self._scheduler_timer.setInterval(15000)
        self._scheduler_timer.timeout.connect(self._check_scheduled_sites)
        if self._manage_session:
            self._scheduler_timer.start()

        self.setAcceptDrops(True)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
        )
        self.setMouseTracking(True)
        self.resize(1440, 900)
        title_suffix = " (Инкогнито)" if incognito else ""
        self.setWindowTitle(f"Aveor Browser{title_suffix}")
        app_ico = _build_app_icon()
        if not app_ico.isNull():
            self.setWindowIcon(app_ico)

        self._setup_profile()
        self.ext_manager = ExtensionManager(self.profile, on_blocked=self._on_request_blocked)
        self._setup_ui()
        self._setup_shortcuts()
        self.apply_config(self.config)

        was_dirty_crash = False
        if self._manage_session and not any(not w.incognito for w in _OPEN_WINDOWS):
            dirty_p = _session_dirty_path()
            was_dirty_crash = dirty_p.exists()
            try:
                dirty_p.parent.mkdir(parents=True, exist_ok=True)
                dirty_p.write_text(datetime.now().isoformat(), encoding="utf-8")
            except OSError:
                pass

        restored = False
        if self._manage_session and self.config.restore_session:
            restored = self._restore_saved_session()
            if restored and was_dirty_crash:
                QTimer.singleShot(300, lambda: self._show_toast("Сессия восстановлена после сбоя", "restore"))
        elif self._manage_session and was_dirty_crash:
            crash_snap = load_session()
            if isinstance(crash_snap.get("tabs"), list) and crash_snap["tabs"]:
                self._crash_recovery_data = crash_snap

        if start_url:
            self.add_new_tab(QUrl.fromUserInput(start_url), label="Вкладка")
        elif not restored:
            initial = (
                self._new_tab_url().toString()
                if self.config.use_custom_newtab or not self.config.home_url.strip()
                else self.config.home_url
            )
            self.add_new_tab(QUrl(initial), label="Новая вкладка")

        self.addons = Addons(self)
        if self._crash_recovery_data is not None and hasattr(self, "crash_banner"):
            self.crash_banner.show_recovery(
                len(self._crash_recovery_data.get("tabs", [])),
                self.config.theme_mode,
                self.config.accent_color,
            )
        if first_run:
            self.show_onboarding()

        _OPEN_WINDOWS.append(self)

    def _update_window_mask(self, shape_style: str | None = None):
        if self.isMaximized() or self.isFullScreen():
            if self._last_mask_key != ("cleared",):
                self._last_mask_key = ("cleared",)
                self.clearMask()
            return
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        active_shape = shape_style or self.config.shape_style
        mask_key = (w, h, active_shape)
        if mask_key == self._last_mask_key:
            return
        self._last_mask_key = mask_key
        rad = float(get_shape_tokens(active_shape).get("window", 16))
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, w, h), rad, rad)
        self.setMask(QRegion(path.toFillPolygon().toPolygon()))

    def showEvent(self, event):
        super().showEvent(event)
        apply_windows_dwm_style(int(self.winId()), self.config.theme_mode == "dark")
        self._update_window_mask()

    def changeEvent(self, event):
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "window_frame"):
            is_max = self.isMaximized()
            self.window_frame.setProperty("maximized", "true" if is_max else "false")
            self.window_frame.style().unpolish(self.window_frame)
            self.window_frame.style().polish(self.window_frame)
            p = build_m3_palette(self.config.theme_mode, self.config.accent_color)
            self.btn_win_max.setIcon(
                load_m3_icon("restore" if is_max else "maximize", p["on_surface_variant"], 14)
            )
            self._update_window_mask()
        super().changeEvent(event)

    def closeEvent(self, event):
        if hasattr(self, "settings_overlay"):
            self.settings_overlay.close_overlay()
        if hasattr(self, "devtools_panel"):
            self.devtools_panel.detach()
        for dt_win in list(self._devtools_windows):
            try:
                dt_win.close()
            except RuntimeError:
                pass
        self._devtools_windows.clear()
        for w in list(self._active_workers) + list(self._search_workers):
            try:
                w.results_ready.disconnect()
            except (RuntimeError, TypeError):
                pass
            if w.isRunning():
                w.wait(400)
        for view in list(self._pending_cert_errors):
            self._reject_pending_cert(view)
        if not self._reset_in_progress:
            if hasattr(self, "history_mgr"):
                self.history_mgr.flush()
            if hasattr(self, "stats_mgr"):
                self.stats_mgr.flush()
            if self._notes_timer.isActive():
                self._notes_timer.stop()
                self.config.save()
            if self._session_debounce_timer.isActive():
                self._session_debounce_timer.stop()
            if self._autosave_timer.isActive():
                self._autosave_timer.stop()
            if not self.incognito:
                snap = self._collect_session_snapshot()
                if snap is not None and snap.get("tabs"):
                    snap["closed_at"] = datetime.now().strftime("%H:%M")
                    snap["title"] = self.windowTitle()
                    _CLOSED_WINDOWS.append(snap)
                    if len(_CLOSED_WINDOWS) > 15:
                        del _CLOSED_WINDOWS[0]
            if self._manage_session and self.config.restore_session:
                self._save_current_session()
        if self in _OPEN_WINDOWS:
            _OPEN_WINDOWS.remove(self)
        if self._manage_session and not self._reset_in_progress:
            if not any(not w.incognito for w in _OPEN_WINDOWS):
                try:
                    _session_dirty_path().unlink(missing_ok=True)
                except OSError:
                    pass
        super().closeEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_window_mask()
        if hasattr(self, "suggest_popup") and self.suggest_popup.isVisible():
            self.suggest_popup.hide()
        if hasattr(self, "command_palette") and self.command_palette.isVisible():
            self.command_palette.setGeometry(0, 0, self.window_frame.width(), self.window_frame.height())

    def moveEvent(self, event):
        super().moveEvent(event)
        if hasattr(self, "suggest_popup") and self.suggest_popup.isVisible():
            self.suggest_popup.hide()

    def _schedule_session_save(self):
        if self._manage_session and not self._reset_in_progress:
            self._session_debounce_timer.start()

    def _collect_session_snapshot(self) -> dict | None:
        tabs_data = []
        for i in range(self.stack.count()):
            pane = self.stack.widget(i)
            if not isinstance(pane, TabPaneContainer) or pane.is_internal():
                continue
            pending = self._pending_tab_urls.get(pane)
            if pending is not None and pending.isValid():
                url = "aveor://internal_newtab" if is_local_newtab_url(pending) else pending.toString()
            else:
                raw_url = pane.primary_view.url().toString()
                if not raw_url or raw_url == "about:blank":
                    continue
                url = "aveor://internal_newtab" if is_local_newtab_url(pane.primary_view.url()) else raw_url
            lbl_title = (
                pane.primary_view.title()
                or (self.h_tab_strip.pills[i].title_lbl.text().strip() if i < len(self.h_tab_strip.pills) else "")
                or "Вкладка"
            )
            tabs_data.append(
                {
                    "url": url,
                    "title": lbl_title or "Вкладка",
                    "workspace": self._pane_workspace.get(pane, self.config.workspaces[0]),
                    "pinned": pane.primary_view in self._pinned,
                }
            )
        if not tabs_data:
            return None
        return {
            "workspace": self.current_workspace,
            "active_index": self.stack.currentIndex(),
            "tabs": tabs_data,
        }

    def _save_current_session(self):
        snap = self._collect_session_snapshot()
        if snap is not None:
            save_session(snap)

    def _restore_saved_session(self) -> bool:
        return self._restore_session_data(load_session())

    def _restore_session_data(self, data: dict) -> bool:
        tabs = data.get("tabs")
        if not isinstance(tabs, list) or not tabs:
            return False
        saved_ws = data.get("workspace", self.config.workspaces[0])
        if saved_ws in self.config.workspaces:
            self.current_workspace = saved_ws
        target_active = int(data.get("active_index", 0))
        if not (0 <= target_active < len(tabs)):
            target_active = 0

        for idx_entry, entry in enumerate(tabs):
            raw_url = entry.get("url", "")
            qurl = (
                self._new_tab_url()
                if raw_url in ("aveor://internal_newtab", "zenith://internal_newtab")
                else QUrl(raw_url)
            )
            ws = entry.get("workspace", self.config.workspaces[0])
            if ws not in self.config.workspaces:
                ws = self.config.workspaces[0]
            self.current_workspace = ws
            # Lazy restore: load only the active tab on startup to save RAM, GPU, and boot time
            load_now = idx_entry == target_active
            self.add_new_tab(
                qurl if load_now else None,
                label=entry.get("title", "Вкладка"),
                switch=False,
                lazy_url=None if load_now else qurl,
            )
            if entry.get("pinned"):
                self._toggle_pin_tab(self.stack.count() - 1)
        if saved_ws in self.config.workspaces:
            self.current_workspace = saved_ws
        self._apply_workspace_visibility()
        if 0 <= target_active < self.stack.count():
            self._select_tab(target_active)
        elif self.stack.count() > 0:
            self._select_tab(0)
        return self.stack.count() > 0

    def _setup_profile(self):
        if self.incognito:
            self.profile = QWebEngineProfile(self)
            self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
            self.profile.setPersistentCookiesPolicy(
                QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies
            )
            self.profile.setPersistentPermissionsPolicy(
                QWebEngineProfile.PersistentPermissionsPolicy.StoreInMemory
            )
        else:
            apply_pending_profile_reset(PROFILE_DIR, ALLOWED_PROFILE_ROOT)
            PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            self.profile = QWebEngineProfile("AveorProfile", self)
            self.profile.setPersistentStoragePath(str(PROFILE_DIR / "storage"))
            self.profile.setCachePath(str(PROFILE_DIR / "cache"))
            self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.DiskHttpCache)
            self.profile.setHttpCacheMaximumSize(128 * 1024 * 1024)
            self.profile.setPersistentCookiesPolicy(
                QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
            )
            self.profile.setPersistentPermissionsPolicy(
                QWebEngineProfile.PersistentPermissionsPolicy.StoreOnDisk
            )
            QTimer.singleShot(800, self.profile, lambda p=self.profile: enable_extensions(p))
        # Без пометки QtWebEngine + фирменная подпись Aveor в User-Agent
        base_ua = re.sub(r"QtWebEngine/\S+ ", "", self.profile.httpUserAgent()).strip()
        if "Aveor/" not in base_ua:
            base_ua = f"{base_ua} Aveor/{APP_VERSION}"
        self.profile.setHttpUserAgent(base_ua)
        self.profile.downloadRequested.connect(self._handle_download)
        self._apply_web_settings()

    def _apply_web_settings(self):
        settings = self.profile.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, not self.incognito)
        settings.setAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.DnsPrefetchEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.BackForwardCacheEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.HyperlinkAuditingEnabled, False)
        use_gpu = bool(self.config.hardware_acceleration and self.config.performance_mode != "eco")
        settings.setAttribute(QWebEngineSettings.WebAttribute.WebGLEnabled, use_gpu)
        settings.setAttribute(QWebEngineSettings.WebAttribute.Accelerated2dCanvasEnabled, use_gpu)
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.ScrollAnimatorEnabled,
            self.config.smooth_scrolling,
        )
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture,
            not self.config.autoplay,
        )

    def _make_icon_btn(self, tooltip: str, slot, size: int = 17) -> QPushButton:
        btn = QPushButton("", self)
        btn.setObjectName("IconBtn")
        btn.setIconSize(QSize(size, size))
        btn.setToolTip(tooltip)
        btn.clicked.connect(slot)
        return btn

    def _setup_ui(self):
        self.window_frame = QFrame(self)
        self.window_frame.setObjectName("WindowFrame")
        self.window_frame.setProperty("maximized", "false")
        self.window_frame.setMouseTracking(True)

        root = QVBoxLayout(self.window_frame)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Custom Integrated Title Header (horizontal tab mode)
        self.title_header = QFrame(self.window_frame)
        self.title_header.setObjectName("TitleHeader")
        self.title_header.setFixedHeight(42)
        self.th_lay = QHBoxLayout(self.title_header)
        self.th_lay.setContentsMargins(10, 4, 8, 4)
        self.th_lay.setSpacing(8)

        self.btn_brand_ws = QPushButton(" Основное", self.title_header)
        self.btn_brand_ws.setObjectName("WorkspacePill")
        self.btn_brand_ws.setProperty("active", "true")
        self.btn_brand_ws.setIconSize(QSize(14, 14))
        self.btn_brand_ws.setToolTip("Переключить рабочее пространство")
        self.btn_brand_ws.clicked.connect(self._open_workspace_menu)
        self.th_lay.addWidget(self.btn_brand_ws)

        self.h_tab_strip = HorizontalTabStrip(
            self.config.theme_mode, self.config.accent_color, self.title_header
        )
        self.h_tab_strip.tab_selected.connect(self._on_h_tab_selected)
        self.h_tab_strip.tab_close_requested.connect(self.close_tab)
        self.h_tab_strip.tab_mute_requested.connect(self._on_h_tab_mute)
        self.h_tab_strip.tab_context_requested.connect(self._on_h_tab_context_menu)
        self.h_tab_strip.tab_move_requested.connect(self._move_tab)
        self.h_tab_strip.new_tab_requested.connect(
            lambda: self.add_new_tab(self._new_tab_url())
        )
        self.th_lay.addWidget(self.h_tab_strip, 1)

        self.lbl_zen_title = QLabel("Aveor Browser", self.title_header)
        self.lbl_zen_title.setObjectName("MutedText")
        self.lbl_zen_title.setVisible(False)
        self.th_lay.addWidget(self.lbl_zen_title, 1)

        self.lbl_incognito = QLabel("Инкогнито", self.window_frame)
        self.lbl_incognito.setObjectName("PinBadge")
        self.lbl_incognito.setVisible(self.incognito)
        self.th_lay.addWidget(self.lbl_incognito)

        self.btn_win_min = QPushButton("", self.window_frame)
        self.btn_win_min.setObjectName("WinBtn")
        self.btn_win_min.setIconSize(QSize(14, 14))
        self.btn_win_min.setToolTip("Свернуть")
        self.btn_win_min.clicked.connect(self.showMinimized)

        self.btn_win_max = QPushButton("", self.window_frame)
        self.btn_win_max.setObjectName("WinBtn")
        self.btn_win_max.setIconSize(QSize(13, 13))
        self.btn_win_max.setToolTip("Развернуть / Восстановить")
        self.btn_win_max.clicked.connect(self._toggle_maximize)

        self.btn_win_close = QPushButton("", self.window_frame)
        self.btn_win_close.setObjectName("WinCloseBtn")
        self.btn_win_close.setIconSize(QSize(14, 14))
        self.btn_win_close.setToolTip("Закрыть окно")
        self.btn_win_close.clicked.connect(self.close)

        for wb in (self.btn_win_min, self.btn_win_max, self.btn_win_close):
            self.th_lay.addWidget(wb)
        root.addWidget(self.title_header)

        # Main Body (Left Zen Sidebar + Right Column [Top Toolbar + Bookmarks + Viewport + Side Drawer])
        body_host = QWidget(self.window_frame)
        self.body_layout = QHBoxLayout(body_host)
        self.body_layout.setContentsMargins(10, 10, 10, 10)
        self.body_layout.setSpacing(10)

        self.sidebar = QFrame(body_host)
        self.sidebar.setObjectName("ZenSidebar")
        side_layout = QVBoxLayout(self.sidebar)
        self._side_layout = side_layout
        side_layout.setContentsMargins(14, 16, 14, 14)
        side_layout.setSpacing(10)

        brand_host = QWidget(self.sidebar)
        self._brand_host = brand_host
        brand_lay = QHBoxLayout(brand_host)
        self._brand_lay = brand_lay
        brand_lay.setContentsMargins(4, 0, 4, 0)
        brand_lay.setSpacing(10)
        self.side_brand_icon = QLabel(brand_host)
        self.side_brand_icon.setObjectName("BrandIconTile")
        self.side_brand_icon.setFixedSize(36, 36)
        self.side_brand_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.side_brand_title = QLabel("Aveor", brand_host)
        self.side_brand_title.setObjectName("BrandTitle")
        brand_lay.addWidget(self.side_brand_icon)
        brand_lay.addWidget(self.side_brand_title, 1)
        side_layout.addWidget(brand_host)
        side_layout.addSpacing(8)

        self.btn_new_tab_side = QPushButton(" Новая вкладка", self.sidebar)
        self.btn_new_tab_side.setObjectName("SidebarNewTabBtn")
        self.btn_new_tab_side.setProperty("compact", "false")
        self.btn_new_tab_side.setIconSize(QSize(18, 18))
        self.btn_new_tab_side.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new_tab_side.clicked.connect(
            lambda: self.add_new_tab(self._new_tab_url())
        )
        side_layout.addWidget(self.btn_new_tab_side)
        side_layout.addSpacing(8)

        self.tabs_head_host = QWidget(self.sidebar)
        tabs_head_lay = QHBoxLayout(self.tabs_head_host)
        tabs_head_lay.setContentsMargins(8, 2, 8, 0)
        tabs_head_lay.setSpacing(6)
        self.lbl_tabs = QLabel("Вкладки", self.tabs_head_host)
        self.lbl_tabs.setObjectName("SidebarHeader")
        self.lbl_tab_count = QLabel("0", self.tabs_head_host)
        self.lbl_tab_count.setObjectName("MutedText")
        tabs_head_lay.addWidget(self.lbl_tabs)
        tabs_head_lay.addStretch(1)
        tabs_head_lay.addWidget(self.lbl_tab_count)
        side_layout.addWidget(self.tabs_head_host)

        self.v_tab_list = DraggableTabListWidget(self.sidebar)
        self.v_tab_list.setObjectName("ZenTabList")
        self.v_tab_list.setSpacing(0)
        self.v_tab_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.v_tab_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.v_tab_list.customContextMenuRequested.connect(self._on_v_tab_context_menu)
        self.v_tab_list.currentRowChanged.connect(self._on_v_tab_selected)
        self.v_tab_list.tab_move_requested.connect(self._move_tab)
        self.v_tab_list.viewport().installEventFilter(self)
        side_layout.addWidget(self.v_tab_list, 1)

        self.ws_host = QWidget(self.sidebar)
        self.ws_layout = QVBoxLayout(self.ws_host)
        self.ws_layout.setContentsMargins(0, 4, 0, 0)
        self.ws_layout.setSpacing(8)

        self.ws_hairline = QFrame(self.ws_host)
        self.ws_hairline.setObjectName("Hairline")
        self.ws_layout.addWidget(self.ws_hairline)

        self.lbl_ws_header = QLabel("Пространство", self.ws_host)
        self.lbl_ws_header.setObjectName("SidebarHeader")
        self.lbl_ws_header.setContentsMargins(8, 4, 8, 0)
        self.ws_layout.addWidget(self.lbl_ws_header)

        self.btn_ws_switcher = QPushButton("", self.ws_host)
        self.btn_ws_switcher.setObjectName("WorkspaceSwitcherBtn")
        self.btn_ws_switcher.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ws_switcher.setToolTip("Переключить рабочее пространство")
        self.btn_ws_switcher.clicked.connect(lambda: self._open_workspace_menu(from_sidebar=True))
        ws_btn_lay = QHBoxLayout(self.btn_ws_switcher)
        self._ws_btn_lay = ws_btn_lay
        ws_btn_lay.setContentsMargins(10, 8, 12, 8)
        ws_btn_lay.setSpacing(10)
        self.lbl_ws_icon = QLabel(self.btn_ws_switcher)
        self.lbl_ws_icon.setObjectName("WorkspaceIconBadge")
        self.lbl_ws_icon.setFixedSize(32, 32)
        self.lbl_ws_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_ws_name = QLabel(self.current_workspace, self.btn_ws_switcher)
        self.lbl_ws_name.setObjectName("WorkspaceName")
        self.lbl_ws_chevrons = QLabel(self.btn_ws_switcher)
        self.lbl_ws_chevrons.setFixedSize(16, 16)
        self.lbl_ws_chevrons.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ws_btn_lay.addWidget(self.lbl_ws_icon)
        ws_btn_lay.addWidget(self.lbl_ws_name, 1)
        ws_btn_lay.addWidget(self.lbl_ws_chevrons)
        self.ws_layout.addWidget(self.btn_ws_switcher)
        side_layout.addWidget(self.ws_host)

        right_col = QWidget(body_host)
        right_lay = QVBoxLayout(right_col)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(8)

        # Navigation Toolbar
        self.top_bar = QFrame(right_col)
        self.top_bar.setObjectName("NavToolbar")
        self.top_bar.setFixedHeight(40)
        self.nav_row = QHBoxLayout(self.top_bar)
        self.nav_row.setContentsMargins(2, 2, 2, 2)
        self.nav_row.setSpacing(4)

        self.btn_sidebar = self._make_icon_btn("Панель вкладок (Ctrl+B)", self._toggle_sidebar)
        self.btn_back = self._make_icon_btn("Назад (Alt+Left)", lambda: self.current_view().back())
        self.btn_forward = self._make_icon_btn("Вперёд (Alt+Right)", lambda: self.current_view().forward())
        self.btn_reload = self._make_icon_btn("Обновить (F5)", self._reload_or_stop)
        self.btn_home = self._make_icon_btn("Домой", self._go_home)

        self.omnibox = QFrame(self.top_bar)
        self.omnibox.setObjectName("Omnibox")
        omni_lay = QHBoxLayout(self.omnibox)
        omni_lay.setContentsMargins(10, 0, 10, 0)
        omni_lay.setSpacing(6)

        self.btn_security = QPushButton("", self.omnibox)
        self.btn_security.setObjectName("SecurityPill")
        self.btn_security.setIconSize(QSize(14, 14))
        self.btn_security.setToolTip("Информация о сайте и AdBlock Shield")
        self.btn_security.clicked.connect(self._open_site_shield)

        self.url_bar = QLineEdit(self.omnibox)
        self.url_bar.setObjectName("UrlInput")
        self.url_bar.setPlaceholderText("Поиск или адрес")
        self.url_bar.returnPressed.connect(self._on_url_entered)
        self.url_bar.textEdited.connect(self._on_url_edited)
        self.url_bar.installEventFilter(self)

        self.btn_reader = QPushButton("", self.omnibox)
        self.btn_reader.setObjectName("OmniActionBtn")
        self.btn_reader.setIconSize(QSize(15, 15))
        self.btn_reader.setToolTip("Режим чтения (Alt+R)")
        self.btn_reader.clicked.connect(self.toggle_reader_mode)

        self.btn_passwords = QPushButton("", self.omnibox)
        self.btn_passwords.setObjectName("OmniActionBtn")
        self.btn_passwords.setIconSize(QSize(15, 15))
        self.btn_passwords.setToolTip("Сохранённые пароли")
        self.btn_passwords.setVisible(False)
        self.btn_passwords.clicked.connect(self._open_password_autofill_menu)

        self.btn_zoom = QPushButton("100%", self.omnibox)
        self.btn_zoom.setObjectName("ZoomBadge")
        self.btn_zoom.setToolTip("Сбросить масштаб (Ctrl+0)")
        self.btn_zoom.setVisible(False)
        self.btn_zoom.clicked.connect(self._reset_zoom)

        self.btn_bookmark = QPushButton("", self.omnibox)
        self.btn_bookmark.setObjectName("OmniActionBtn")
        self.btn_bookmark.setIconSize(QSize(15, 15))
        self.btn_bookmark.setToolTip("Добавить / удалить закладку")
        self.btn_bookmark.clicked.connect(self._toggle_current_bookmark)

        self.lbl_kbd_hint = QLabel("Ctrl K", self.omnibox)
        self.lbl_kbd_hint.setObjectName("KbdBadge")
        self.lbl_kbd_hint.setVisible(False)

        omni_lay.addWidget(self.btn_security)
        omni_lay.addWidget(self.url_bar, 1)
        omni_lay.addWidget(self.btn_passwords)
        omni_lay.addWidget(self.btn_reader)
        omni_lay.addWidget(self.btn_zoom)
        omni_lay.addWidget(self.btn_bookmark)
        omni_lay.addWidget(self.lbl_kbd_hint)

        self.suggest_popup = SuggestPopup(self)
        self.suggest_popup.itemClicked.connect(self._on_suggestion_clicked)

        self.site_shield_popup = SiteShieldPopup(self)
        self.site_shield_popup.toggle_whitelist.connect(self._toggle_site_whitelist)
        self.site_shield_popup.permission_reset.connect(self._reset_site_permission)
        self.site_shield_popup.toggle_mute.connect(lambda: self._toggle_mute_view(self.current_view()))
        self.site_shield_popup.zoom_delta.connect(self._zoom_by)
        self.site_shield_popup.zoom_reset.connect(self._reset_zoom)
        self.site_shield_popup.toggle_reader.connect(self.toggle_reader_mode)
        self.site_shield_popup.take_screenshot.connect(self.take_screenshot)
        self.site_shield_popup.open_devtools.connect(self.open_devtools)

        self.ext_popover = ExtensionsPopover(self)
        self.ext_popover.extension_toggled.connect(self._on_quick_ext_toggle)
        self.ext_popover.open_settings_requested.connect(lambda: self._open_settings("extensions"))

        self.btn_new_tab_top = self._make_icon_btn(
            "Новая вкладка (Ctrl+T)", lambda: self.add_new_tab(self._new_tab_url())
        )
        self.btn_split = self._make_icon_btn("Split View — два окна (Ctrl+Alt+S)", self.toggle_split_view)
        self.btn_palette = self._make_icon_btn("Командная палитра (Ctrl+K)", self.open_command_palette)
        self.btn_shot = self._make_icon_btn("Скриншот страницы (Ctrl+Shift+S)", self.take_screenshot)
        self.btn_drawer = self._make_icon_btn("Боковые заметки и мини-панель", self.toggle_side_drawer)
        self.btn_downloads = self._make_icon_btn("Загрузки (Ctrl+J)", self._open_downloads)
        self.btn_extensions = self._make_icon_btn("Расширения и скрипты", self._open_extensions_popover)
        self.btn_settings = self._make_icon_btn("Настройки (Ctrl+,)", self._open_settings)
        self.btn_menu = self._make_icon_btn("Главное меню", self._open_chrome_menu)

        self.top_bar_divider = QFrame(self.top_bar)
        self.top_bar_divider.setObjectName("TopBarDivider")

        for w in (self.btn_sidebar, self.btn_back, self.btn_forward, self.btn_reload, self.btn_home):
            self.nav_row.addWidget(w)
        self.nav_row.addSpacing(8)
        self.nav_row.addWidget(self.omnibox, 1)
        self.nav_row.addSpacing(8)
        for w in (
            self.btn_new_tab_top,
            self.btn_split,
            self.btn_palette,
            self.btn_shot,
            self.btn_drawer,
            self.btn_downloads,
            self.btn_extensions,
            self.btn_settings,
            self.btn_menu,
            self.top_bar_divider,
        ):
            self.nav_row.addWidget(w)

        right_lay.addWidget(self.top_bar)

        # Optional Bookmarks Strip
        self.bookmarks_bar = QFrame(right_col)
        self.bookmarks_bar.setObjectName("BookmarksBar")
        self.bm_bar_lay = QHBoxLayout(self.bookmarks_bar)
        self.bm_bar_lay.setContentsMargins(6, 2, 6, 2)
        self.bm_bar_lay.setSpacing(4)
        right_lay.addWidget(self.bookmarks_bar)

        viewport_row = QHBoxLayout()
        viewport_row.setContentsMargins(0, 0, 0, 0)
        viewport_row.setSpacing(8)

        self.web_container = RoundedWebContainer(right_col)
        web_layout = QVBoxLayout(self.web_container)
        web_layout.setContentsMargins(0, 0, 0, 0)
        web_layout.setSpacing(0)

        self.progress_bar = QProgressBar(self.web_container)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        web_layout.addWidget(self.progress_bar)

        self.sandbox_warning_banner = QLabel(
            "⚠ Песочница Chromium отключена (--no-sandbox). Изоляция сайтов и безопасность снижены.",
            self.web_container,
        )
        self.sandbox_warning_banner.setStyleSheet(
            "background: #7f1d1d; color: #fef2f2; padding: 6px 12px; font-weight: 600;"
        )
        self.sandbox_warning_banner.setWordWrap(True)
        self.sandbox_warning_banner.setVisible(self.no_sandbox)
        web_layout.addWidget(self.sandbox_warning_banner)

        # Find Bar (Ctrl+F)
        self.find_bar = QFrame(self.web_container)
        self.find_bar.setObjectName("FindBar")
        self.find_bar.setVisible(False)
        find_lay = QHBoxLayout(self.find_bar)
        find_lay.setContentsMargins(12, 6, 12, 6)
        find_lay.setSpacing(6)
        self.find_input = QLineEdit(self.find_bar)
        self.find_input.setPlaceholderText("Найти на странице…")
        self.find_input.textChanged.connect(lambda t: self._find_text(t, forward=True))
        self.find_input.returnPressed.connect(
            lambda: self._find_text(self.find_input.text(), forward=True)
        )
        btn_prev = QPushButton("↑", self.find_bar)
        btn_prev.setObjectName("TabCloseBtn")
        btn_prev.clicked.connect(lambda: self._find_text(self.find_input.text(), forward=False))
        btn_next = QPushButton("↓", self.find_bar)
        btn_next.setObjectName("TabCloseBtn")
        btn_next.clicked.connect(lambda: self._find_text(self.find_input.text(), forward=True))
        self.btn_find_close = QPushButton("", self.find_bar)
        self.btn_find_close.setObjectName("TabCloseBtn")
        self.btn_find_close.clicked.connect(self._close_find_bar)
        find_lay.addWidget(self.find_input, 1)
        find_lay.addWidget(btn_prev)
        find_lay.addWidget(btn_next)
        find_lay.addWidget(self.btn_find_close)
        web_layout.addWidget(self.find_bar)

        self.permission_banner = PermissionBanner(self.web_container)
        self.permission_banner.allow_clicked.connect(lambda: self._resolve_current_permission(True))
        self.permission_banner.deny_clicked.connect(lambda: self._resolve_current_permission(False))
        self.permission_banner.dismiss_clicked.connect(lambda: self._resolve_current_permission(None))
        web_layout.addWidget(self.permission_banner)

        self.popup_banner = PopupBlockedBanner(self.web_container)
        self.popup_banner.open_clicked.connect(self._open_blocked_popup)
        self.popup_banner.dismiss_clicked.connect(self._dismiss_blocked_popup)
        web_layout.addWidget(self.popup_banner)

        self.crash_banner = CrashRecoveryBanner(self.web_container)
        self.crash_banner.restore_clicked.connect(self._restore_after_crash)
        self.crash_banner.dismiss_clicked.connect(self._dismiss_crash_banner)
        web_layout.addWidget(self.crash_banner)

        self.password_banner = PasswordSaveBanner(self.web_container)
        self.password_banner.save_clicked.connect(self._save_submitted_password)
        web_layout.addWidget(self.password_banner)

        self.stack = QStackedWidget(self.web_container)
        self.viewport_stack = QStackedWidget(self.web_container)
        self.viewport_stack.addWidget(self.stack)
        web_layout.addWidget(self.viewport_stack, 1)
        self.web_container.set_clip_target(self.viewport_stack)

        self.status_bubble = QLabel("", self.web_container)
        self.status_bubble.setObjectName("StatusBubble")
        self.status_bubble.hide()

        self.toast = ToastNotification(self.web_container)
        self.settings_overlay = SettingsOverlay(self.web_container)
        self.author_404_overlay = Author404Overlay(self.web_container)
        self.paw_overlay = PawOverlayWidget(self.window_frame)

        self.devtools_panel = AveorDevToolsPanel(self.config.theme_mode, self.config.accent_color, right_col)
        self.devtools_panel.popout_requested.connect(self._popout_devtools)

        self.viewport_splitter = QSplitter(Qt.Orientation.Horizontal, right_col)
        self.viewport_splitter.setHandleWidth(4)
        self.viewport_splitter.addWidget(self.web_container)
        self.viewport_splitter.addWidget(self.devtools_panel)
        self.viewport_splitter.setStretchFactor(0, 1)
        self.viewport_splitter.setStretchFactor(1, 0)

        self.side_drawer = SideDrawer(self.profile, right_col)
        self.side_drawer.notes_edit.setPlainText(self.config.notes_text)
        self.side_drawer.panel_url.setText(self.config.side_panel_url)
        self.side_drawer.notes_changed.connect(self._on_notes_changed)
        self.side_drawer.panel_url_changed.connect(self._on_panel_url_changed)
        self.side_drawer.open_in_main_tab.connect(lambda u: self.add_new_tab(QUrl(u)))
        panel_page = self.side_drawer.panel_web.page()
        panel_page.permissionRequested.connect(
            lambda perm, p=panel_page: self._on_permission_requested(p, perm)
        )
        panel_page.newWindowRequested.connect(
            lambda req, p=panel_page: self._on_new_window_requested(req, p)
        )

        viewport_row.addWidget(self.viewport_splitter, 1)
        viewport_row.addWidget(self.side_drawer)
        right_lay.addLayout(viewport_row, 1)

        self.body_layout.addWidget(self.sidebar)
        self.body_layout.addWidget(right_col, 1)
        root.addWidget(body_host, 1)

        self.command_palette = CommandPalette(self.window_frame)
        self.command_palette.action_triggered.connect(self._on_command_action)

        self.title_header.installEventFilter(self)
        self.top_bar.installEventFilter(self)
        self.setCentralWidget(self.window_frame)

    def _detect_resize_edges(self, pos: QPoint) -> Qt.Edge:
        if self.isMaximized() or self.isFullScreen():
            return Qt.Edge(0)
        m = self.RESIZE_MARGIN
        edges = Qt.Edge(0)
        if pos.x() <= m:
            edges |= Qt.Edge.LeftEdge
        elif pos.x() >= self.width() - m:
            edges |= Qt.Edge.RightEdge
        if pos.y() <= m:
            edges |= Qt.Edge.TopEdge
        elif pos.y() >= self.height() - m:
            edges |= Qt.Edge.BottomEdge
        return edges

    def mouseMoveEvent(self, event):
        edges = self._detect_resize_edges(event.pos())
        if edges in (Qt.Edge.LeftEdge | Qt.Edge.TopEdge, Qt.Edge.RightEdge | Qt.Edge.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif edges in (Qt.Edge.RightEdge | Qt.Edge.TopEdge, Qt.Edge.LeftEdge | Qt.Edge.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        elif edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif edges & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            edges = self._detect_resize_edges(event.pos())
            if edges and self.windowHandle() is not None:
                self.windowHandle().startSystemResize(edges)
                event.accept()
                return
        super().mousePressEvent(event)

    def _toggle_maximize(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _new_tab_url(self) -> QUrl:
        if (self.config.use_custom_newtab or not self.config.home_url.strip()) and NEWTAB_HTML.exists():
            url = QUrl.fromLocalFile(str(NEWTAB_HTML))
            url.setQuery(
                f"accent={quote(self.config.accent_color)}&mode={self.config.theme_mode}"
            )
            return url
        if self.config.home_url.strip():
            return QUrl(self.config.home_url)
        return QUrl("about:blank")

    def _go_home(self):
        if self.config.home_url.strip():
            self.navigate_to(self.config.home_url)
        elif self.current_view() is not None:
            self.current_view().setUrl(self._new_tab_url())

    def _setup_shortcuts(self):
        QShortcut(QKeySequence("Ctrl+T"), self, lambda: self.add_new_tab(self._new_tab_url()))
        QShortcut(QKeySequence("Ctrl+Shift+T"), self, self.reopen_closed_tab)
        QShortcut(QKeySequence("Ctrl+Shift+D"), self, lambda: self.clone_tab())
        QShortcut(QKeySequence("Ctrl+N"), self, lambda: self._open_new_window(incognito=False))
        QShortcut(QKeySequence("Ctrl+Shift+N"), self, lambda: self._open_new_window(incognito=True))
        QShortcut(QKeySequence("Ctrl+Alt+N"), self, lambda: self.reopen_closed_window())
        QShortcut(QKeySequence("Ctrl+Alt+F"), self, self._toggle_floating_mode)
        QShortcut(QKeySequence("Ctrl+W"), self, lambda: self.close_tab(self.stack.currentIndex()))
        QShortcut(QKeySequence("Ctrl+L"), self, self._focus_url_bar)
        QShortcut(QKeySequence("Alt+D"), self, self._focus_url_bar)
        QShortcut(QKeySequence("Ctrl+F"), self, self._open_find_bar)
        QShortcut(QKeySequence("Ctrl+K"), self, self.open_command_palette)
        QShortcut(QKeySequence("Ctrl+B"), self, self._toggle_sidebar)
        QShortcut(QKeySequence("Ctrl+Shift+B"), self, self._toggle_bookmarks_bar)
        QShortcut(QKeySequence("Ctrl+Alt+S"), self, self.toggle_split_view)
        QShortcut(QKeySequence("Ctrl+Shift+S"), self, self.take_screenshot)
        QShortcut(QKeySequence("Alt+R"), self, self.toggle_reader_mode)
        QShortcut(QKeySequence("Ctrl+,"), self, self._open_settings)
        QShortcut(QKeySequence("Ctrl+H"), self, self._open_history)
        QShortcut(QKeySequence("Ctrl+J"), self, self._open_downloads)
        QShortcut(QKeySequence("Ctrl+Shift+P"), self, self._toggle_always_on_top)
        QShortcut(QKeySequence("Ctrl+Shift+M"), self, self._toggle_mini_player)
        QShortcut(QKeySequence("F5"), self, lambda: self.current_view().reload())
        QShortcut(QKeySequence("Ctrl+R"), self, lambda: self.current_view().reload())
        QShortcut(QKeySequence("Alt+Left"), self, lambda: self.current_view().back())
        QShortcut(QKeySequence("Alt+Right"), self, lambda: self.current_view().forward())
        QShortcut(QKeySequence("F11"), self, self._toggle_fullscreen)
        QShortcut(QKeySequence("F12"), self, self.open_devtools)
        QShortcut(QKeySequence("Ctrl+Shift+I"), self, self.open_devtools)
        QShortcut(QKeySequence("Ctrl+="), self, lambda: self._zoom_by(0.1))
        QShortcut(QKeySequence("Ctrl+-"), self, lambda: self._zoom_by(-0.1))
        QShortcut(QKeySequence("Ctrl+0"), self, self._reset_zoom)
        QShortcut(QKeySequence("Ctrl+Tab"), self, lambda: self._cycle_tab(1))
        QShortcut(QKeySequence("Ctrl+Shift+Tab"), self, lambda: self._cycle_tab(-1))
        for n in range(1, 10):
            QShortcut(QKeySequence(f"Ctrl+{n}"), self, lambda num=n: self._jump_to_tab(num))

    def _jump_to_tab(self, num: int):
        visible_indices = [
            i for i in range(self.stack.count())
            if self._pane_workspace.get(self.stack.widget(i)) == self.current_workspace
        ]
        if not visible_indices:
            return
        if num == 9:
            self._select_tab(visible_indices[-1])
        elif num - 1 < len(visible_indices):
            self._select_tab(visible_indices[num - 1])

    def _cycle_tab(self, step: int):
        visible_indices = [
            i for i in range(self.stack.count())
            if self._pane_workspace.get(self.stack.widget(i)) == self.current_workspace
        ]
        if len(visible_indices) <= 1:
            return
        cur = self.stack.currentIndex()
        pos = visible_indices.index(cur) if cur in visible_indices else 0
        self._select_tab(visible_indices[(pos + step) % len(visible_indices)])

    def _open_chrome_menu(self):
        lang = getattr(self.config, "language", "ru")
        menu = QMenu(self)
        menu.addAction(f"{tr('command_palette', lang)} (Ctrl+K)", self.open_command_palette)
        menu.addAction(f"{tr('new_tab', lang)} (Ctrl+T)", lambda: self.add_new_tab(self._new_tab_url()))
        menu.addAction(f"{tr('clone_tab', lang)} (Ctrl+Shift+D)", lambda: self.clone_tab())
        menu.addAction(f"{tr('new_window', lang)} (Ctrl+N)", lambda: self._open_new_window(False))
        menu.addAction(f"{tr('incognito_window', lang)} (Ctrl+Shift+N)", lambda: self._open_new_window(True))
        menu.addAction(f"{tr('reopen_tab', lang)} (Ctrl+Shift+T)", self.reopen_closed_tab)
        closed_win_menu = menu.addMenu(tr("closed_windows", lang))
        if _CLOSED_WINDOWS:
            for rev_i in range(len(_CLOSED_WINDOWS) - 1, -1, -1):
                entry = _CLOSED_WINDOWS[rev_i]
                cnt = len(entry.get("tabs", []))
                tm = entry.get("closed_at", "")
                closed_win_menu.addAction(
                    f"Window ({cnt}) — {tm}" if lang == "en" else f"Окно ({cnt} вкл.) — {tm}",
                    lambda _=False, wi=rev_i: self.reopen_closed_window(wi),
                )
        else:
            empty_act = closed_win_menu.addAction(tr("no_closed_windows", lang))
            empty_act.setEnabled(False)
        menu.addAction(tr("home", lang), self._go_home)
        menu.addSeparator()
        menu.addAction(f"{tr('split_view', lang)} (Ctrl+Alt+S)", self.toggle_split_view)
        menu.addAction(f"{tr('reader_mode', lang)} (Alt+R)", self.toggle_reader_mode)
        menu.addAction(f"{tr('screenshot', lang)} (Ctrl+Shift+S)", self.take_screenshot)
        menu.addAction(tr("notes_panel", lang), self.toggle_side_drawer)
        menu.addSeparator()
        menu.addAction(f"{tr('history', lang)} (Ctrl+H)", self._open_history)
        menu.addAction(f"{tr('downloads', lang)} (Ctrl+J)", self._open_downloads)
        menu.addAction("Find (Ctrl+F)" if lang == "en" else "Найти на странице (Ctrl+F)", self._open_find_bar)
        menu.addAction(f"{tr('sidebar_toggle', lang)} (Ctrl+B)", self._toggle_sidebar)
        menu.addAction(f"{tr('bookmarks_bar', lang)} (Ctrl+Shift+B)", self._toggle_bookmarks_bar)
        menu.addSeparator()
        menu.addAction(tr("toggle_layout", lang), self._toggle_tab_layout)
        menu.addAction(tr("toggle_theme", lang), self._toggle_theme_mode)
        menu.addAction(f"{tr('always_on_top', lang)} (Ctrl+Shift+P)", self._toggle_always_on_top)
        menu.addAction(f"{tr('floating_mode', lang)} (Ctrl+Alt+F)", self._toggle_floating_mode)
        menu.addAction(f"{tr('mini_player', lang)} (Ctrl+Shift+M)", self._toggle_mini_player)
        menu.addSeparator()
        menu.addAction(f"{tr('devtools', lang)} (F12)", self.open_devtools)
        menu.addAction(f"{tr('settings', lang)} (Ctrl+,)", self._open_settings)
        pos = self.btn_menu.mapToGlobal(QPoint(-210, self.btn_menu.height() + 6))
        menu.exec(pos)

    def _open_new_window(self, incognito: bool = False):
        win = BrowserWindow(incognito=incognito)
        win.show()

    def reopen_closed_tab(self):
        if not self._closed_tabs:
            return
        url = self._closed_tabs.pop()
        self.add_new_tab(QUrl(url), label="Восстановлено")

    def clone_tab(self, index: int | None = None) -> QWebEngineView | None:
        if index is None:
            index = self.stack.currentIndex()
        pane = self.stack.widget(index)
        if not isinstance(pane, TabPaneContainer) or pane.is_internal():
            return None
        src_view = pane.primary_view
        src_url = src_view.url()
        if not src_url.isValid() or src_url.toString() == "about:blank":
            src_url = self._new_tab_url()
        src_ws = self._pane_workspace.get(pane, self.current_workspace)
        prev_ws = self.current_workspace
        self.current_workspace = src_ws
        new_view = self.add_new_tab(src_url, label=src_view.title() or "Копия", switch=True)
        new_view.setZoomFactor(src_view.zoomFactor())
        new_idx = self._find_pane_index_for_view(new_view)
        if new_idx != -1 and index + 1 < new_idx:
            self._move_tab(new_idx, index + 1)
        if prev_ws != src_ws:
            self.current_workspace = src_ws
            self._rebuild_workspaces()
            self._apply_workspace_visibility()
        return new_view

    def reopen_closed_window(self, index: int = -1) -> "BrowserWindow | None":
        if not _CLOSED_WINDOWS:
            self._show_toast("Нет недавно закрытых окон", "restore")
            return None
        if index < 0:
            index = len(_CLOSED_WINDOWS) - 1
        if not (0 <= index < len(_CLOSED_WINDOWS)):
            return None
        snap = _CLOSED_WINDOWS.pop(index)
        win = BrowserWindow(start_url=None, incognito=False, first_run=False)
        for i in range(win.stack.count() - 1, -1, -1):
            win._dispose_pane(i)
        if win._restore_session_data(snap):
            win.show()
            win._show_toast("Закрытое окно восстановлено", "restore")
            return win
        win.close()
        return None

    def _restore_after_crash(self):
        data = self._crash_recovery_data
        self._crash_recovery_data = None
        if hasattr(self, "crash_banner"):
            self.crash_banner.hide()
        if not data:
            return
        cur_empty = (
            self.stack.count() == 1
            and isinstance(self.stack.widget(0), TabPaneContainer)
            and is_local_newtab_url(self.stack.widget(0).primary_view.url())
        )
        if self._restore_session_data(data):
            if cur_empty and self.stack.count() > 1:
                self._dispose_pane(0)
                self._apply_workspace_visibility()
            self._show_toast("Сессия восстановлена после сбоя", "restore")

    def _dismiss_crash_banner(self):
        self._crash_recovery_data = None
        if hasattr(self, "crash_banner"):
            self.crash_banner.hide()

    def toggle_split_view(self):
        pane = self.current_pane()
        if pane is None:
            return
        if pane.is_split():
            pane.close_split()
            self._show_toast("Split View закрыт", "split")
        else:
            sec = self._create_web_view()
            sec.setUrl(self._new_tab_url())
            pane.enable_split(sec)
            self._show_toast("Split View активирован", "split")
        self._update_split_btn_state()

    def _update_split_btn_state(self):
        pane = self.current_pane()
        active = pane is not None and pane.is_split()
        self.btn_split.setProperty("active", "true" if active else "false")
        self.btn_split.style().unpolish(self.btn_split)
        self.btn_split.style().polish(self.btn_split)

    def toggle_reader_mode(self):
        v = self.current_view()
        if v is None:
            return
        p = build_m3_palette(self.config.theme_mode, self.config.accent_color)
        script = (
            READER_MODE_JS.replace("__BG__", p["surface"])
            .replace("__FG__", p["on_surface"])
            .replace("__ACCENT__", p["primary"])
        )
        v.page().runJavaScript(
            script,
            lambda active: self._show_toast(
                "Режим чтения включён" if active else "Обычный режим страницы",
                "reader",
            ),
        )

    def take_screenshot(self):
        v = self.current_view()
        if v is None:
            return
        pixmap = v.grab()
        QApplication.clipboard().setPixmap(pixmap)
        shots_dir = Path.home() / "Pictures" / "Zenith Screenshots"
        shots_dir.mkdir(parents=True, exist_ok=True)
        fname = f"zenith_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        out_path = shots_dir / fname
        pixmap.save(str(out_path), "PNG")
        self._show_toast(f"Скриншот скопирован и сохранён ({fname})", "camera")

    def toggle_side_drawer(self):
        vis = self.side_drawer.isHidden()
        self.side_drawer.setVisible(vis)
        self.btn_drawer.setProperty("active", "true" if vis else "false")
        self.btn_drawer.style().unpolish(self.btn_drawer)
        self.btn_drawer.style().polish(self.btn_drawer)

    def _on_notes_changed(self, text: str):
        self.config.notes_text = text
        self._notes_timer.start()

    def _on_panel_url_changed(self, url: str):
        self.config.side_panel_url = url
        self.config.save()

    def open_command_palette(self):
        entries: list[tuple[str, str, str, str]] = []
        for i in range(self.stack.count()):
            pane = self.stack.widget(i)
            if isinstance(pane, TabPaneContainer):
                ws = self._pane_workspace.get(pane, "")
                t = pane.primary_view.title() or "Вкладка"
                entries.append(("globe", f"Вкладка [{ws}]: {t}", "tab", str(i)))

        actions = [
            ("split", "Переключить Split View (два окна рядом)", "action", "split"),
            ("reader", "Включить / выключить режим чтения (Alt+R)", "action", "reader"),
            ("camera", "Сделать скриншот страницы (Ctrl+Shift+S)", "action", "screenshot"),
            ("notes", "Открыть / скрыть заметки и мини-панель", "action", "drawer"),
            ("plus", "Открыть новую вкладку (Ctrl+T)", "action", "new_tab"),
            ("copy", "Клонировать текущую вкладку (Ctrl+Shift+D)", "action", "clone_tab"),
            ("restore", "Восстановить закрытое окно (Ctrl+Alt+N)", "action", "reopen_window"),
            ("incognito", "Открыть окно инкогнито (Ctrl+Shift+N)", "action", "incognito"),
            ("layers", "Переключить макет вкладок (Zen / Chrome)", "action", "toggle_layout"),
            ("moon" if self.config.theme_mode == "dark" else "sun", "Переключить тему (Тёмная / Светлая)", "action", "toggle_theme"),
            ("history", "Открыть историю посещений (Ctrl+H)", "action", "history"),
            ("download", "Открыть загрузки (Ctrl+J)", "action", "downloads"),
            ("settings", "Открыть настройки (Ctrl+,)", "action", "settings"),
            ("pip", "Плавающий режим окна (Ctrl+Alt+F)", "action", "floating_mode"),
            ("pip", "Режим мини-плеера (Ctrl+Shift+M)", "action", "mini_player"),
            ("command", "Открыть DevTools (F12)", "action", "devtools"),
        ]
        entries.extend(actions)

        for bm in self.config.bookmarks:
            entries.append(("star_filled", f"Закладка: {bm.get('title', '')} — {bm.get('url', '')}", "navigate", bm.get("url", "")))
        for h in self.history_mgr.match("", limit=12):
            entries.append(("history", f"История: {h.get('title', '')[:42]} — {h.get('url', '')}", "navigate", h.get("url", "")))

        self.command_palette.open_palette(entries, self.config.theme_mode, self.config.accent_color)

    def _on_command_action(self, kind: str, payload: str):
        if kind == "tab":
            self._select_tab(int(payload))
        elif kind == "navigate":
            self.navigate_to(payload)
        elif kind == "action":
            dispatch = {
                "split": self.toggle_split_view,
                "reader": self.toggle_reader_mode,
                "screenshot": self.take_screenshot,
                "drawer": self.toggle_side_drawer,
                "new_tab": lambda: self.add_new_tab(self._new_tab_url()),
                "clone_tab": lambda: self.clone_tab(),
                "reopen_window": lambda: self.reopen_closed_window(),
                "incognito": lambda: self._open_new_window(True),
                "toggle_layout": self._toggle_tab_layout,
                "toggle_theme": self._toggle_theme_mode,
                "history": self._open_history,
                "downloads": self._open_downloads,
                "settings": self._open_settings,
                "floating_mode": self._toggle_floating_mode,
                "mini_player": self._toggle_mini_player,
                "devtools": self.open_devtools,
            }
            fn = dispatch.get(payload)
            if fn:
                fn()

    def _toggle_tab_layout(self):
        self.config.tab_layout = "vertical" if self.config.tab_layout == "horizontal" else "horizontal"
        self.config.save()
        self.apply_config(self.config)

    def _toggle_theme_mode(self):
        self.config.theme_mode = "light" if self.config.theme_mode == "dark" else "dark"
        self.config.save()
        self.apply_config(self.config)

    def _toggle_bookmarks_bar(self):
        self.config.show_bookmarks_bar = not self.config.show_bookmarks_bar
        self.config.save()
        self.bookmarks_bar.setVisible(self.config.show_bookmarks_bar and not self._mini_player)

    def _open_find_bar(self):
        self.find_bar.setVisible(True)
        self.find_input.setFocus()
        self.find_input.selectAll()

    def _close_find_bar(self):
        self.find_bar.hide()
        v = self.current_view()
        if v is not None:
            v.findText("")

    def _find_text(self, text: str, forward: bool = True):
        v = self.current_view()
        if v is None:
            return
        flags = QWebEnginePage.FindFlag(0)
        if not forward:
            flags |= QWebEnginePage.FindFlag.FindBackward
        v.findText(text, flags)

    def open_devtools(self):
        v = self.current_view()
        if v is None:
            return
        if not self.devtools_panel.isHidden() and self.devtools_panel._target_page is v.page():
            self.devtools_panel.detach()
            return
        self.devtools_panel.attach(v.page(), v.title())
        total = max(840, self.viewport_splitter.width())
        dt_w = max(360, int(total * 0.38))
        self.viewport_splitter.setSizes([max(400, total - dt_w), dt_w])

    def _popout_devtools(self):
        target_page = self.devtools_panel._target_page
        if target_page is None:
            v = self.current_view()
            target_page = v.page() if v is not None else None
            title = v.title() if v is not None else "Страница"
        else:
            title = self.devtools_panel.lbl_title.text().removeprefix("DevTools — ")
        self.devtools_panel.detach()
        if target_page is None:
            return
        dt_win = AveorDevToolsWindow(
            target_page,
            title,
            self.config.theme_mode,
            self.config.accent_color,
            self.config.shape_style,
        )
        dt_win.dock_requested.connect(self._dock_devtools_window)
        self._devtools_windows.append(dt_win)
        dt_win.destroyed.connect(
            lambda _=None, w=dt_win: self._devtools_windows.remove(w) if w in self._devtools_windows else None
        )
        dt_win.show()

    def _dock_devtools_window(self, dt_win: AveorDevToolsWindow):
        target_page = dt_win._target_page
        title = dt_win.lbl_title.text().removeprefix("DevTools — ")
        dt_win.close()
        if dt_win in self._devtools_windows:
            self._devtools_windows.remove(dt_win)
        if target_page is not None and self._page_still_alive(target_page):
            self.devtools_panel.attach(target_page, title)
            total = max(840, self.viewport_splitter.width())
            dt_w = max(360, int(total * 0.38))
            self.viewport_splitter.setSizes([max(400, total - dt_w), dt_w])

    def _zoom_by(self, delta: float):
        v = self.current_view()
        if v is not None:
            factor = max(0.3, min(3.0, round(v.zoomFactor() + delta, 2)))
            v.setZoomFactor(factor)
            self._update_zoom_badge(factor)

    def _reset_zoom(self):
        v = self.current_view()
        if v is not None:
            v.setZoomFactor(1.0)
            self._update_zoom_badge(1.0)

    def _update_zoom_badge(self, factor: float):
        pct = int(round(factor * 100))
        self.btn_zoom.setText(f"{pct}%")
        self.btn_zoom.setVisible(pct != 100)

    def _show_toast(self, message: str, icon_name: str = "sparkles"):
        self.toast.show_toast(message, icon_name, self.config.theme_mode, self.config.accent_color)

    def _apply_visual_theme(self, cfg: BrowserConfig):
        """Apply visual styling, rounded window mask, and layout chrome without saving config."""
        app_inst = QApplication.instance()
        font_family = load_app_font()
        font_key = (font_family, int(cfg.font_size))
        if app_inst is not None and font_key != self._applied_font_key:
            self._applied_font_key = font_key
            app_inst.setFont(QFont(font_family, int(cfg.font_size)))

        style_key = (
            cfg.theme_mode,
            cfg.accent_color.lower(),
            cfg.shape_style,
            cfg.density,
            int(cfg.font_size),
        )
        if style_key != self._applied_style_key:
            self._applied_style_key = style_key
            ss = build_stylesheet(*style_key)
            self._current_qss = ss
            if app_inst is not None:
                app_inst.setStyleSheet(ss)
                if self.styleSheet():
                    self.setStyleSheet("")
            else:
                self.setStyleSheet(ss)
                self.downloads_dlg.setStyleSheet(ss)
                self.suggest_popup.setStyleSheet(ss)
                self.site_shield_popup.setStyleSheet(ss)
                self.ext_popover.setStyleSheet(ss)

        p = build_m3_palette(cfg.theme_mode, cfg.accent_color)
        palette_key = (cfg.theme_mode, cfg.accent_color.lower())
        if palette_key != self._applied_palette_key:
            self._applied_palette_key = palette_key
            self._apply_icons_for(cfg.theme_mode, cfg.accent_color)
            apply_windows_dwm_style(int(self.winId()), cfg.theme_mode == "dark")
            if hasattr(self, "settings_overlay"):
                self.settings_overlay.update_theme(cfg.theme_mode, cfg.accent_color)
            if hasattr(self, "devtools_panel"):
                self.devtools_panel.update_theme(cfg.theme_mode, cfg.accent_color)
            for dt_win in list(self._devtools_windows):
                dt_win.update_theme(cfg.theme_mode, cfg.accent_color, cfg.shape_style)

            bg_col = QColor(p["surface"])
            for i in range(self.stack.count()):
                pane = self.stack.widget(i)
                if isinstance(pane, TabPaneContainer):
                    pane.primary_view.page().setBackgroundColor(bg_col)
                    if pane.secondary_view is not None:
                        pane.secondary_view.page().setBackgroundColor(bg_col)
            if hasattr(self, "side_drawer"):
                self.side_drawer.panel_web.page().setBackgroundColor(bg_col)
                self.side_drawer.update_theme(cfg.theme_mode, cfg.accent_color)

            self.h_tab_strip.update_theme(cfg.theme_mode, cfg.accent_color)
            for i in range(self.v_tab_list.count()):
                item = self.v_tab_list.item(i)
                w = self.v_tab_list.itemWidget(item)
                if isinstance(w, ZenTabRow):
                    w.update_theme(cfg.theme_mode, cfg.accent_color)
                pane = self.stack.widget(i)
                if isinstance(pane, TabPaneContainer):
                    pane.update_theme(cfg.theme_mode, cfg.accent_color)

        container_key = (cfg.theme_mode, cfg.accent_color.lower(), cfg.shape_style)
        if container_key != self._applied_container_key:
            self._applied_container_key = container_key
            viewport_radius = get_shape_tokens(cfg.shape_style)["viewport"]
            self.web_container.set_theme_colors(
                viewport_radius, p["shell"], p["outline_variant"]
            )

        is_vertical = cfg.tab_layout == "vertical"
        compact = cfg.sidebar_compact
        layout_key = (
            cfg.tab_layout,
            bool(cfg.sidebar_visible),
            bool(compact),
            int(cfg.sidebar_width),
            bool(cfg.show_bookmarks_bar),
            bool(self._mini_player),
            cfg.shape_style,
        )
        if layout_key != self._applied_layout_key:
            self._applied_layout_key = layout_key

            self.title_header.setVisible(not is_vertical and not self._mini_player)
            self.sidebar.setVisible(is_vertical and cfg.sidebar_visible and not self._mini_player)
            self.h_tab_strip.setVisible(not is_vertical)
            self.lbl_zen_title.setVisible(False)
            self.btn_new_tab_top.setVisible(False)
            self.btn_sidebar.setVisible(False)
            self.btn_home.setVisible(not is_vertical)
            self.btn_split.setVisible(not is_vertical)
            self.btn_palette.setVisible(not is_vertical)
            self.btn_shot.setVisible(not is_vertical)
            self.btn_drawer.setVisible(not is_vertical)
            self.btn_settings.setVisible(not self._mini_player)
            self.top_bar_divider.setVisible(is_vertical)
            self.bookmarks_bar.setVisible(cfg.show_bookmarks_bar and not self._mini_player)

            if is_vertical != self._last_is_vertical:
                self._last_is_vertical = is_vertical
                win_widgets = (self.lbl_incognito, self.btn_win_min, self.btn_win_max, self.btn_win_close)
                if is_vertical:
                    for w in win_widgets:
                        self.th_lay.removeWidget(w)
                        self.nav_row.addWidget(w)
                    self.body_layout.setContentsMargins(10, 10, 10, 10)
                else:
                    for w in win_widgets:
                        self.nav_row.removeWidget(w)
                        self.th_lay.addWidget(w)
                    self.body_layout.setContentsMargins(8, 4, 8, 8)

            self.sidebar.setFixedWidth(72 if compact else cfg.sidebar_width)
            self.side_brand_title.setVisible(not compact)
            self.tabs_head_host.setVisible(not compact)
            self.ws_hairline.setVisible(not compact)
            self.lbl_ws_header.setVisible(not compact)
            self.lbl_ws_name.setVisible(not compact)
            self.lbl_ws_chevrons.setVisible(not compact)
            if compact:
                self._brand_lay.setContentsMargins(0, 0, 0, 0)
                self._brand_lay.setSpacing(0)
                self._brand_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self.side_brand_icon.setFixedSize(44, 44)
                self.btn_new_tab_side.setFixedSize(44, 44)
                self._ws_btn_lay.setContentsMargins(0, 0, 0, 0)
                self._ws_btn_lay.setSpacing(0)
                self._ws_btn_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self.lbl_ws_icon.setStyleSheet("background: transparent; border: none;")
                self.btn_ws_switcher.setFixedSize(44, 44)
                self.ws_layout.setAlignment(self.btn_ws_switcher, Qt.AlignmentFlag.AlignHCenter)
            else:
                self._brand_lay.setContentsMargins(4, 0, 4, 0)
                self._brand_lay.setSpacing(10)
                self._brand_lay.setAlignment(Qt.AlignmentFlag.AlignVCenter)
                self.side_brand_icon.setFixedSize(36, 36)
                self.btn_new_tab_side.setMinimumSize(0, 38)
                self.btn_new_tab_side.setMaximumSize(16777215, 38)
                self._ws_btn_lay.setContentsMargins(10, 8, 12, 8)
                self._ws_btn_lay.setSpacing(10)
                self._ws_btn_lay.setAlignment(Qt.AlignmentFlag.AlignVCenter)
                self.lbl_ws_icon.setStyleSheet("")
                self.btn_ws_switcher.setMinimumSize(0, 44)
                self.btn_ws_switcher.setMaximumSize(16777215, 44)
                self.ws_layout.setAlignment(self.btn_ws_switcher, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.btn_new_tab_side.setProperty("compact", "true" if compact else "false")
            self.btn_new_tab_side.style().unpolish(self.btn_new_tab_side)
            self.btn_new_tab_side.style().polish(self.btn_new_tab_side)
            self.btn_new_tab_side.setText("" if compact else " Новая вкладка")

            for i in range(self.v_tab_list.count()):
                item = self.v_tab_list.item(i)
                w = self.v_tab_list.itemWidget(item)
                if isinstance(w, ZenTabRow):
                    w.set_compact(compact)
            self._update_window_mask(cfg.shape_style)

    def apply_config(self, cfg: BrowserConfig):
        self.config = cfg
        if self.current_workspace not in cfg.workspaces:
            self.current_workspace = cfg.workspaces[0]
        had_tabs = self.stack.count() > 0
        self._cleanup_orphan_workspaces()

        self._apply_web_settings()
        self.ext_manager.apply(cfg.enabled_extensions, self._effective_adblock_whitelist(cfg))
        self._apply_visual_theme(cfg)
        self._apply_ui_builder_and_locale(cfg)

        self._rebuild_bookmarks()
        self._rebuild_workspaces()
        self._apply_workspace_visibility()
        if had_tabs:
            remaining_tabs = self._workspace_tab_indices(self.current_workspace)
            if not remaining_tabs:
                self.add_new_tab(self._new_tab_url(), label="Новая вкладка")
            elif self.stack.currentIndex() not in remaining_tabs:
                self._select_tab(remaining_tabs[0])
        self._update_bookmark_star()
        for i in range(self.stack.count()):
            pane = self.stack.widget(i)
            if isinstance(pane, TabPaneContainer) and not pane.is_internal():
                if is_local_newtab_url(pane.primary_view.url()):
                    self._push_newtab_data(pane.primary_view)
        if hasattr(self, "addons"):
            self.addons.apply_proxy()

    def _apply_icons_for(self, mode: str, accent: str):
        p = build_m3_palette(mode, accent)
        fg = p["on_surface"]
        muted = p["on_surface_variant"]

        self.btn_brand_ws.setIcon(load_m3_icon("layers", accent, 14))
        self.btn_win_min.setIcon(load_m3_icon("minimize", muted, 14))
        self.btn_win_max.setIcon(
            load_m3_icon("restore" if self.isMaximized() else "maximize", muted, 13)
        )
        self.btn_win_close.setIcon(load_m3_icon("close", muted, 14))

        self.btn_sidebar.setIcon(load_m3_icon("sidebar", fg))
        self.btn_back.setIcon(load_m3_icon("back", fg))
        self.btn_forward.setIcon(load_m3_icon("forward", fg))
        self.btn_reload.setIcon(load_m3_icon("close" if self._is_loading else "refresh", fg))
        self.btn_home.setIcon(load_m3_icon("home", fg))
        self.btn_reader.setIcon(load_m3_icon("reader", muted, 15))
        if hasattr(self, "btn_passwords"):
            self.btn_passwords.setIcon(load_m3_icon("key", muted, 15))
        self.btn_new_tab_top.setIcon(load_m3_icon("plus", fg))
        self.btn_split.setIcon(load_m3_icon("split", fg))
        self.btn_palette.setIcon(load_m3_icon("command", fg))
        self.btn_shot.setIcon(load_m3_icon("camera", fg))
        self.btn_drawer.setIcon(load_m3_icon("notes", fg))
        self.btn_downloads.setIcon(load_m3_icon("download", fg))
        self.btn_extensions.setIcon(load_m3_icon("puzzle", fg))
        self.btn_settings.setIcon(load_m3_icon("settings", fg))
        self.btn_menu.setIcon(load_m3_icon("more", fg))
        self.btn_find_close.setIcon(load_m3_icon("close", muted, 12))
        logo_path = BASE_DIR / "icons" / "aveor_logo.png"
        if logo_path.exists():
            pix = QPixmap(str(logo_path)).scaled(
                24, 24, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            self.side_brand_icon.setPixmap(pix)
        else:
            self.side_brand_icon.setPixmap(load_m3_pixmap("spark", fg, 19))
        self.btn_new_tab_side.setIcon(load_m3_icon("plus", p["on_primary"], 18))
        self.lbl_ws_icon.setPixmap(load_m3_pixmap("layers", muted, 17))
        self.lbl_ws_chevrons.setPixmap(load_m3_pixmap("chevrons", muted, 15))
        self._update_security_pill()

    def _apply_icons(self):
        self._apply_icons_for(self.config.theme_mode, self.config.accent_color)

    def _workspace_tab_indices(self, ws_name: str) -> list[int]:
        default_ws = self.config.workspaces[0]
        return [
            i for i in range(self.stack.count())
            if self._pane_workspace.get(self.stack.widget(i), default_ws) == ws_name
        ]

    def _dispose_pane(self, index: int):
        pane = self.stack.widget(index)
        if not isinstance(pane, TabPaneContainer):
            return
        self._pending_tab_urls.pop(pane, None)
        if pane.internal_kind == "downloads" and pane.internal_widget is not None:
            pane.pri_stack.removeWidget(pane.internal_widget)
            pane.internal_widget.hide()
            pane.internal_widget.setParent(self.downloads_dlg)
            if self.downloads_dlg.layout() is not None:
                self.downloads_dlg.layout().addWidget(pane.internal_widget)
            pane.internal_widget = None
            pane.internal_kind = ""
        elif pane.internal_kind == "settings" and isinstance(pane.internal_widget, SettingsPageWidget):
            pane.internal_widget.cleanup()
        for view in (pane.primary_view, pane.secondary_view):
            if view is None:
                continue
            if hasattr(self, "devtools_panel") and self.devtools_panel._target_page is view.page():
                self.devtools_panel.detach()
            self._pinned.discard(view)
            self._reject_pending_cert(view, suppress=True)
            self._purge_page_permissions(view.page())
            self._blocked_popups.pop(view.page(), None)
            if hasattr(self, "addons"):
                self.addons.forget_page(view.page())
            self._zenit_injected_stage.pop(view.page(), None)
        self.stack.removeWidget(pane)
        self.h_tab_strip.remove_tab(index)
        self.v_tab_list.takeItem(index)
        self._pane_workspace.pop(pane, None)
        pane.deleteLater()

    def _cleanup_orphan_workspaces(self):
        valid = set(self.config.workspaces)
        self._syncing_tabs = True
        try:
            for i in range(self.stack.count() - 1, -1, -1):
                pane = self.stack.widget(i)
                ws = self._pane_workspace.get(pane, self.config.workspaces[0])
                if ws not in valid:
                    self._dispose_pane(i)
        finally:
            self._syncing_tabs = False

    def _build_workspace_menu(self) -> QMenu:
        lang = getattr(self.config, "language", "ru")
        p = build_m3_palette(self.config.theme_mode, self.config.accent_color)
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        for ws in self.config.workspaces:
            prefix = "✓ " if ws == self.current_workspace else "    "
            menu.addAction(f"{prefix}{ws}", lambda _=False, name=ws: self.switch_workspace(name))

        menu.addSeparator()
        act_new = menu.addAction(
            load_m3_icon("plus", p["primary"], 14),
            translate_ui_text("Создать пространство…", lang),
            self._prompt_create_workspace,
        )
        act_new.setToolTip("Add new workspace" if lang == "en" else "Добавить новое рабочее пространство")

        if len(self.config.workspaces) > 1:
            del_menu = menu.addMenu(
                load_m3_icon("trash", p["danger"], 14),
                translate_ui_text("Удалить пространство", lang),
            )
            for ws in self.config.workspaces:
                cur_tag = " (current)" if lang == "en" else " (текущее)"
                label = f"{ws}{cur_tag}" if ws == self.current_workspace else ws
                del_menu.addAction(
                    label,
                    lambda _=False, name=ws: self.delete_workspace(name, confirm=True),
                )
        else:
            act_del = menu.addAction(
                load_m3_icon("trash", p["on_surface_variant"], 14),
                translate_ui_text("Удалить пространство", lang),
            )
            act_del.setEnabled(False)
            act_del.setToolTip("At least one workspace must remain" if lang == "en" else "Должно остаться хотя бы одно пространство")
        return menu

    def _open_workspace_menu(self, _checked: bool = False, from_sidebar: bool = False):
        menu = self._build_workspace_menu()
        if from_sidebar and hasattr(self, "btn_ws_switcher"):
            menu.setMinimumWidth(max(200, self.btn_ws_switcher.width()))
            hint_h = menu.sizeHint().height()
            pos = self.btn_ws_switcher.mapToGlobal(QPoint(0, -hint_h - 6))
        else:
            pos = self.btn_brand_ws.mapToGlobal(QPoint(0, self.btn_brand_ws.height() + 4))
        menu.exec(pos)

    def create_workspace(self, name: str) -> bool:
        clean = name.strip()
        if not clean:
            return False
        if clean not in self.config.workspaces:
            self.config.workspaces.append(clean)
            self.config.save()
        self.switch_workspace(clean)
        self._show_toast(f"Пространство «{clean}» готово", "layers")
        return True

    def _prompt_create_workspace(self):
        name, ok = QInputDialog.getText(
            self,
            "Новое пространство",
            "Название рабочего пространства:",
        )
        if ok:
            self.create_workspace(name)

    def delete_workspace(self, ws_name: str, confirm: bool = False) -> bool:
        if len(self.config.workspaces) <= 1 or ws_name not in self.config.workspaces:
            return False

        tab_indices = self._workspace_tab_indices(ws_name)
        if confirm:
            tab_note = f"\nОткрытые в нём вкладки ({len(tab_indices)}) будут закрыты." if tab_indices else ""
            ans = QMessageBox.question(
                self,
                "Удалить пространство",
                f"Удалить пространство «{ws_name}»?{tab_note}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return False

        self.config.workspaces = [w for w in self.config.workspaces if w != ws_name]
        self.config.save()
        self._cleanup_orphan_workspaces()

        if self.current_workspace not in self.config.workspaces:
            self.current_workspace = self.config.workspaces[0]

        remaining_tabs = self._workspace_tab_indices(self.current_workspace)
        self._rebuild_workspaces()
        self._apply_workspace_visibility()
        if not remaining_tabs:
            self.add_new_tab(self._new_tab_url(), label="Новая вкладка")
        elif self.stack.currentIndex() not in remaining_tabs:
            self._select_tab(remaining_tabs[0])

        if self._manage_session and self.config.restore_session:
            self._save_current_session()
        self._show_toast(f"Пространство «{ws_name}» удалено", "layers")
        return True

    def _rebuild_workspaces(self):
        self.btn_brand_ws.setText(f" {self.current_workspace}")
        if hasattr(self, "lbl_ws_name"):
            self.lbl_ws_name.setText(self.current_workspace)
        if hasattr(self, "btn_ws_switcher"):
            self.btn_ws_switcher.setToolTip(f"Пространство: {self.current_workspace}")

    def _apply_workspace_visibility(self):
        visible_count = 0
        for i in range(self.stack.count()):
            pane = self.stack.widget(i)
            in_ws = self._pane_workspace.get(pane, self.config.workspaces[0]) == self.current_workspace
            if in_ws:
                visible_count += 1
            if i < self.v_tab_list.count():
                self.v_tab_list.item(i).setHidden(not in_ws)
            self.h_tab_strip.set_tab_visible(i, in_ws)
        if hasattr(self, "lbl_tab_count"):
            self.lbl_tab_count.setText(str(visible_count))

    def switch_workspace(self, ws_name: str):
        self.current_workspace = ws_name
        self._rebuild_workspaces()
        self._apply_workspace_visibility()
        first_match = -1
        for i in range(self.stack.count()):
            pane = self.stack.widget(i)
            if self._pane_workspace.get(pane, self.config.workspaces[0]) == ws_name:
                first_match = i
                break
        if first_match != -1:
            self._select_tab(first_match)
        else:
            self.add_new_tab(self._new_tab_url(), label="Новая вкладка")

    def _rebuild_bookmarks(self):
        while self.bm_bar_lay.count():
            item = self.bm_bar_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        p = build_m3_palette(self.config.theme_mode, self.config.accent_color)
        for idx, bm in enumerate(self.config.bookmarks):
            title = bm.get("title", "Link")
            url = bm.get("url", self.config.home_url)
            icon_name = "play" if "youtube" in url.lower() else "globe"

            # Horizontal Bookmarks Bar chip
            chip = QPushButton(f" {title[:22]}", self.bookmarks_bar)
            chip.setObjectName("BookmarkChip")
            chip.setIcon(load_m3_icon(icon_name, p["primary"], 13))
            chip.setIconSize(QSize(13, 13))
            chip.setToolTip(url)
            chip.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            chip.customContextMenuRequested.connect(
                lambda pos, b=chip, i=idx, u=url: self._on_bookmark_context_menu(b, i, u, pos)
            )
            chip.clicked.connect(lambda _=False, u=url: self.navigate_to(u))
            self.bm_bar_lay.addWidget(chip)

        self.bm_bar_lay.addStretch(1)
        btn_hist = QPushButton(" История", self.bookmarks_bar)
        btn_hist.setObjectName("BookmarkChip")
        btn_hist.setIcon(load_m3_icon("history", p["on_surface_variant"], 13))
        btn_hist.setIconSize(QSize(13, 13))
        btn_hist.clicked.connect(self._open_history)
        self.bm_bar_lay.addWidget(btn_hist)

    def _on_bookmark_context_menu(self, btn: QPushButton, idx: int, url: str, pos: QPoint):
        menu = QMenu(self)
        menu.addAction("Открыть в новой вкладке", lambda: self.add_new_tab(QUrl(url)))
        menu.addAction("Удалить закладку", lambda: self._delete_bookmark(idx))
        menu.exec(btn.mapToGlobal(pos))

    def _delete_bookmark(self, idx: int):
        if 0 <= idx < len(self.config.bookmarks):
            self.config.bookmarks.pop(idx)
            self.config.save()
            self._rebuild_bookmarks()
            self._update_bookmark_star()

    def _toggle_sidebar(self):
        if self.config.tab_layout != "vertical":
            return
        self.config.sidebar_visible = not self.config.sidebar_visible
        self.sidebar.setVisible(self.config.sidebar_visible)
        self.config.save()

    def _toggle_always_on_top(self):
        self._always_on_top = not self._always_on_top
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self._always_on_top)
        self.show()
        self._show_toast("Поверх всех окон: вкл" if self._always_on_top else "Поверх всех окон: выкл")

    def _toggle_mini_player(self):
        self._mini_player = not self._mini_player
        is_vert = self.config.tab_layout == "vertical"
        self.title_header.setVisible(not is_vert and not self._mini_player)
        self.top_bar.setVisible(not self._mini_player)
        self.bookmarks_bar.setVisible(self.config.show_bookmarks_bar and not self._mini_player)
        self.sidebar.setVisible(is_vert and self.config.sidebar_visible and not self._mini_player)

    def _toggle_floating_mode(self):
        self._floating_mode = not self._floating_mode
        if self._floating_mode:
            self._floating_prev_maximized = self.isMaximized()
            if self._floating_prev_maximized:
                self.showNormal()
            self._floating_prev_geometry = self.geometry()
            self._always_on_top = True
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            self.sidebar.setVisible(False)
            self.bookmarks_bar.setVisible(False)
            self.title_header.setVisible(False)
            self.top_bar.setVisible(True)
            self.resize(560, 380)
            self.show()
            self._update_window_mask()
            self._show_toast("Плавающий режим включён (Ctrl+Alt+F для выхода)", "pip")
        else:
            self._always_on_top = False
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, False)
            is_vert = self.config.tab_layout == "vertical"
            self.title_header.setVisible(not is_vert)
            self.sidebar.setVisible(is_vert and self.config.sidebar_visible)
            self.bookmarks_bar.setVisible(self.config.show_bookmarks_bar)
            if self._floating_prev_geometry is not None:
                self.setGeometry(self._floating_prev_geometry)
            self.show()
            if self._floating_prev_maximized:
                self.showMaximized()
            self._update_window_mask()
            self._show_toast("Плавающий режим выключен", "pip")

    @staticmethod
    def _extract_dropped_urls(mime_data) -> list[QUrl]:
        urls: list[QUrl] = []
        if mime_data.hasUrls():
            for u in mime_data.urls():
                if u.isValid() and (u.scheme() in ("http", "https", "file") or u.isLocalFile()):
                    urls.append(QUrl(u))
        elif mime_data.hasText():
            raw = mime_data.text().strip()
            for line in raw.splitlines():
                part = line.strip()
                if not part:
                    continue
                if part.startswith(("http://", "https://", "file://")):
                    urls.append(QUrl(part))
                elif Path(part).exists():
                    urls.append(QUrl.fromLocalFile(str(Path(part).resolve())))
        return urls

    def dragEnterEvent(self, event):
        if self._extract_dropped_urls(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        urls = self._extract_dropped_urls(event.mimeData())
        if urls:
            for u in urls:
                self.add_new_tab(u, switch=True)
            event.acceptProposedAction()
            self._show_toast(f"Открыто через перетаскивание: {len(urls)}", "external")
            return
        super().dropEvent(event)

    def _find_internal_tab(self, kind: str) -> int:
        for i in range(self.stack.count()):
            pane = self.stack.widget(i)
            if isinstance(pane, TabPaneContainer) and pane.internal_kind == kind:
                return i
        return -1

    def open_internal_tab(self, kind: str, section: str = ""):
        """Open Settings, History, and Downloads as overlays over the active tab."""
        if kind == "settings":
            self._open_settings(section)
            return
        if kind == "history":
            self._open_history()
            return
        if kind == "downloads":
            self._open_downloads()
            return
        existing_idx = self._find_internal_tab(kind)
        if existing_idx != -1:
            pane = self.stack.widget(existing_idx)
            ws = self._pane_workspace.get(pane, self.config.workspaces[0])
            if ws != self.current_workspace and ws in self.config.workspaces:
                self.current_workspace = ws
                self._rebuild_workspaces()
                self._apply_workspace_visibility()
            if isinstance(pane, TabPaneContainer):
                if kind == "settings" and isinstance(pane.internal_widget, SettingsPageWidget) and section:
                    pane.internal_widget.select_section(section)
                elif kind == "history" and isinstance(pane.internal_widget, HistoryPageWidget):
                    pane.internal_widget.refresh()
            self._select_tab(existing_idx)
            return

        titles = {"settings": "Настройки", "history": "История", "downloads": "Загрузки"}
        icons = {"settings": "settings", "history": "history", "downloads": "download"}
        urls = {"settings": "aveor://settings", "history": "aveor://history", "downloads": "aveor://downloads"}
        title = titles.get(kind, "Aveor")
        icon_name = icons.get(kind, "spark")
        url_label = urls.get(kind, f"aveor://{kind}")

        self.add_new_tab(None, label=title, switch=False)
        idx = self.stack.count() - 1
        pane = self.stack.widget(idx)
        if not isinstance(pane, TabPaneContainer):
            return

        if kind == "settings":
            widget = SettingsPageWidget(self.config, self.ext_manager, pane)
            widget.config_applied.connect(self.apply_config)
            widget.proxy_changed.connect(self.addons.apply_proxy)
            widget.factory_reset_requested.connect(self.perform_factory_reset)
            if section:
                widget.select_section(section)
        elif kind == "history":
            widget = HistoryPageWidget(self.history_mgr, pane)
            widget.open_url.connect(lambda u: self.add_new_tab(QUrl(u), switch=True))
        elif kind == "downloads":
            widget = self.downloads_dlg.page_widget
            if self.downloads_dlg.layout() is not None:
                self.downloads_dlg.layout().removeWidget(widget)
            widget.show()
        else:
            return

        pane.set_internal_page(widget, kind, url_label)
        p = build_m3_palette(self.config.theme_mode, self.config.accent_color)
        ico = load_m3_icon(icon_name, p["primary"], 14)
        self.h_tab_strip.set_tab_icon(idx, ico)
        item = self.v_tab_list.item(idx)
        if item is not None:
            w = self.v_tab_list.itemWidget(item)
            if isinstance(w, ZenTabRow):
                w.set_favicon(ico)
        self._select_tab(idx)

    def show_onboarding(self):
        """Show first-run interactive setup inside the main browser viewport with hover live preview."""
        if self._onboarding_host is not None:
            self.viewport_stack.setCurrentWidget(self._onboarding_host)
            return
        wiz = OnboardingPageWidget(self.config, self.viewport_stack)
        wiz.live_preview_changed.connect(self._preview_onboarding_patch)
        wiz.completed.connect(self._finish_onboarding)
        wiz.skipped_all.connect(self._finish_onboarding)
        self._onboarding_host = wiz
        self.viewport_stack.addWidget(wiz)
        self.viewport_stack.setCurrentWidget(wiz)

    def _preview_onboarding_patch(self, patch: dict):
        if self._onboarding_host is None:
            return
        if "language" in patch:
            self.config.language = patch["language"]
            self._apply_ui_builder_and_locale(self.config)
            return
        preview_cfg = BrowserConfig(**vars(self.config))
        for k in ("theme_mode", "accent_color", "tab_layout", "shape_style"):
            val = patch.get(k)
            if val:
                setattr(preview_cfg, k, val)
        self._apply_visual_theme(preview_cfg)

    def _finish_onboarding(self):
        if self._onboarding_host is not None:
            self.viewport_stack.removeWidget(self._onboarding_host)
            self._onboarding_host.deleteLater()
            self._onboarding_host = None
        self.viewport_stack.setCurrentWidget(self.stack)
        self.apply_config(self.config)
        view = self.current_view()
        if view is not None and is_local_newtab_url(view.url()):
            view.setUrl(self._new_tab_url())
        self._show_toast("Aveor настроен и готов к работе", "sparkles")

    def _open_settings(self, section: str = ""):
        sec = section if isinstance(section, str) else ""
        if (
            not self.settings_overlay.isHidden()
            and self.settings_overlay.current_kind == "settings"
            and isinstance(self.settings_overlay.settings_widget, SettingsPageWidget)
        ):
            if sec:
                self.settings_overlay.settings_widget.select_section(sec)
            self.settings_overlay.raise_()
            return
        widget = SettingsPageWidget(self.config, self.ext_manager, self.settings_overlay.card, dialog_mode=True)
        widget.config_applied.connect(self.apply_config)
        widget.proxy_changed.connect(self.addons.apply_proxy)
        widget.factory_reset_requested.connect(
            lambda: (self.settings_overlay.close_overlay(), self.perform_factory_reset())
        )
        widget.macro_run_requested.connect(self.run_automation_macro)
        widget.close_requested.connect(self.settings_overlay.close_overlay)
        if sec:
            widget.select_section(sec)
        self.settings_overlay.open_panel(
            "settings",
            tr("settings_title", getattr(self.config, "language", "ru")),
            widget,
            self.config.theme_mode,
            self.config.accent_color,
        )

    def perform_factory_reset(self, run_onboarding: bool = True):
        """Reset settings, session, bookmarks, history, downloads list, permissions, cookies, cache, and schedule profile wipe."""
        self._reset_in_progress = True
        if hasattr(self, "settings_overlay"):
            self.settings_overlay.close_overlay()
        if self._notes_timer.isActive():
            self._notes_timer.stop()

        # 1. Clear session, history, downloads list (downloaded files and user extensions stay untouched)
        app_config.SESSION_PATH.unlink(missing_ok=True)
        self._closed_tabs.clear()
        self._blocked_by_host.clear()
        self._pending_tab_urls.clear()
        self.history_mgr.clear()
        self.downloads_dlg.clear_history()

        # 2. Reset site permissions, cookies, and HTTP cache
        for perm in self.profile.listAllPermissions():
            if perm.isValid():
                perm.reset()
        self.profile.cookieStore().deleteAllCookies()
        self.profile.clearHttpCache()

        # 3. Schedule deletion of locked Chromium profile files inside project root for next launch
        if not self.incognito:
            schedule_profile_reset(PROFILE_DIR, ALLOWED_PROFILE_ROOT)

        # 4. Reset config to factory defaults
        self.config = BrowserConfig(setup_completed=False)
        self.config.save()
        if hasattr(self, "addons"):
            self.addons.apply_proxy()

        # 5. Reset UI tabs & side drawer
        self.side_drawer.notes_edit.setPlainText("")
        self.side_drawer.panel_url.setText("")
        self.side_drawer.panel_web.setUrl(QUrl("about:blank"))
        self._pinned.clear()

        self._syncing_tabs = True
        try:
            for i in range(self.stack.count() - 1, 0, -1):
                self._dispose_pane(i)
            first_pane = self.stack.widget(0)
            if isinstance(first_pane, TabPaneContainer) and first_pane.is_internal():
                self._dispose_pane(0)
        finally:
            self._syncing_tabs = False

        if self.stack.count() == 0:
            self.add_new_tab(self._new_tab_url(), label="Новая вкладка")
        else:
            first_pane = self.stack.widget(0)
            if isinstance(first_pane, TabPaneContainer):
                if first_pane.is_split():
                    first_pane.close_split()
                self._pane_workspace[first_pane] = self.config.workspaces[0]
                self.current_workspace = self.config.workspaces[0]
                first_pane.primary_view.setUrl(self._new_tab_url())
        self._select_tab(0)

        self.apply_config(self.config)
        self._reset_in_progress = False
        if run_onboarding:
            self.show_onboarding()
        self._show_toast("Сброшено до заводских (кэш профиля очистится при перезапуске)", "sparkles")

    def _open_history(self):
        if (
            not self.settings_overlay.isHidden()
            and self.settings_overlay.current_kind == "history"
            and isinstance(self.settings_overlay.content_widget, HistoryPageWidget)
        ):
            self.settings_overlay.content_widget.refresh()
            self.settings_overlay.raise_()
            return
        lang = getattr(self.config, "language", "ru")
        widget = HistoryPageWidget(self.history_mgr, self.settings_overlay.card)
        self._translate_widget_tree(widget, lang)
        widget.open_url.connect(
            lambda u: (self.settings_overlay.close_overlay(), self.add_new_tab(QUrl(u), switch=True))
        )
        self.settings_overlay.open_panel(
            "history", tr("history", lang), widget, self.config.theme_mode, self.config.accent_color
        )

    def _return_downloads_widget(self, widget: QWidget):
        widget.setParent(self.downloads_dlg)
        if self.downloads_dlg.layout() is not None:
            self.downloads_dlg.layout().addWidget(widget)
        widget.hide()

    def _open_downloads(self):
        if not self.settings_overlay.isHidden() and self.settings_overlay.current_kind == "downloads":
            self.settings_overlay.raise_()
            return
        lang = getattr(self.config, "language", "ru")
        widget = self.downloads_dlg.page_widget
        if self.downloads_dlg.layout() is not None:
            self.downloads_dlg.layout().removeWidget(widget)
        self._translate_widget_tree(widget, lang)
        self.settings_overlay.open_panel(
            "downloads",
            tr("downloads", lang),
            widget,
            self.config.theme_mode,
            self.config.accent_color,
            keep_on_close=True,
            on_close=self._return_downloads_widget,
        )

    def _open_site_shield(self):
        v = self.current_view()
        if v is None:
            return
        url = v.url()
        host = url.host().lower()
        clean_host = host.removeprefix("www.")
        blocked_site = self._blocked_by_host.get(host, 0) + self._blocked_by_host.get(clean_host, 0)
        whitelisted = any(
            clean_host == w.lower().removeprefix("www.")
            or clean_host.endswith("." + w.lower().removeprefix("www."))
            for w in self.config.adblock_whitelist
        ) if clean_host else False

        perms = self.profile.listPermissionsForOrigin(url) if not url.isLocalFile() else []
        self.site_shield_popup.populate(
            scheme="" if url.isLocalFile() else url.scheme(),
            host=host,
            blocked_site=blocked_site,
            blocked_total=self.ext_manager.interceptor.total_blocked,
            whitelisted=whitelisted,
            muted=v.page().isAudioMuted(),
            zoom_pct=int(round(v.zoomFactor() * 100)),
            mode=self.config.theme_mode,
            accent=self.config.accent_color,
            permissions=perms,
        )
        if QApplication.instance() is None:
            self.site_shield_popup.setStyleSheet(self._current_qss or self.styleSheet())
        pos = self.btn_security.mapToGlobal(QPoint(-6, self.btn_security.height() + 10))
        self.site_shield_popup.move(pos)
        self.site_shield_popup.show()

    def _reset_site_permission(self, perm: QWebEnginePermission):
        if perm.isValid():
            perm.reset()
        self.site_shield_popup.hide()
        self._show_toast("Разрешение сайта сброшено", "shield")

    def _toggle_site_whitelist(self, host: str):
        clean = host.lower().removeprefix("www.")
        if not clean:
            return
        if clean in self.config.adblock_whitelist:
            self.config.adblock_whitelist.remove(clean)
            self._show_toast(f"AdBlock включён на {clean}", "shield")
        else:
            self.config.adblock_whitelist.append(clean)
            self._show_toast(f"AdBlock отключён на {clean}", "shield")
        self.config.save()
        self.ext_manager.apply(self.config.enabled_extensions, self.config.adblock_whitelist)
        self.site_shield_popup.hide()
        self.current_view().reload()

    def _translate_widget_tree(self, root_widget: QWidget, lang: str):
        for w in root_widget.findChildren(QWidget):
            if isinstance(w, (QLabel, QPushButton)):
                orig = w.property("_ru_text")
                if orig is None:
                    orig = w.text()
                    if orig:
                        w.setProperty("_ru_text", orig)
                if orig:
                    w.setText(translate_ui_text(orig, lang))
            elif isinstance(w, QLineEdit):
                orig_ph = w.property("_ru_ph")
                if orig_ph is None:
                    orig_ph = w.placeholderText()
                    if orig_ph:
                        w.setProperty("_ru_ph", orig_ph)
                if orig_ph:
                    w.setPlaceholderText(translate_ui_text(orig_ph, lang))

    def _open_extensions_popover(self):
        self.ext_popover.set_lang(getattr(self.config, "language", "ru"))
        self.ext_popover.populate(self.ext_manager.list_extensions(), self.config.enabled_extensions)
        if QApplication.instance() is None:
            self.ext_popover.setStyleSheet(self._current_qss or self.styleSheet())
        self.ext_popover.adjustSize()
        pos = self.btn_extensions.mapToGlobal(
            QPoint(-self.ext_popover.width() + self.btn_extensions.width() + 12, self.btn_extensions.height() + 6)
        )
        self.ext_popover.move(pos)
        self.ext_popover.show()

    def _on_quick_ext_toggle(self, ext_id: str, enabled: bool):
        if enabled and ext_id not in self.config.enabled_extensions:
            self.config.enabled_extensions.append(ext_id)
        elif not enabled and ext_id in self.config.enabled_extensions:
            self.config.enabled_extensions.remove(ext_id)
        self.config.save()
        self.ext_manager.apply(self.config.enabled_extensions, self.config.adblock_whitelist)
        self._show_toast("Расширения обновлены (перезагрузите страницу)", "puzzle")

    def _toggle_current_bookmark(self):
        view = self.current_view()
        if view is None or view.url().isLocalFile():
            return
        url = view.url().toString()
        existing_idx = next(
            (i for i, b in enumerate(self.config.bookmarks) if b.get("url") == url), -1
        )
        if existing_idx >= 0:
            self.config.bookmarks.pop(existing_idx)
            self._show_toast("Удалено из закладок", "star")
        else:
            title = (view.title() or view.url().host() or url)[:32]
            self.config.bookmarks.append({"title": title, "url": url})
            self._show_toast("Добавлено в закладки", "star_filled")
        self.config.save()
        self._rebuild_bookmarks()
        self._update_bookmark_star()

    def _update_bookmark_star(self):
        view = self.current_view()
        p = build_m3_palette(self.config.theme_mode, self.config.accent_color)
        if view is None:
            self.btn_bookmark.setIcon(load_m3_icon("star", p["on_surface_variant"], 15))
            self._update_password_button()
            return
        url = view.url().toString()
        is_bm = any(b.get("url") == url for b in self.config.bookmarks)
        self.btn_bookmark.setIcon(
            load_m3_icon("star_filled" if is_bm else "star", p["primary"] if is_bm else p["on_surface_variant"], 15)
        )
        self._update_password_button()

    def _update_password_button(self):
        if not hasattr(self, "btn_passwords"):
            return
        view = self.current_view()
        if (
            self.incognito
            or not getattr(self.config, "password_autofill", True)
            or not hasattr(self, "password_mgr")
            or view is None
            or view.url().scheme().lower() != "https"
        ):
            self.btn_passwords.setVisible(False)
            return
        matches = self.password_mgr.match_origin(view.url().toString())
        self.btn_passwords.setVisible(bool(matches))

    def _open_password_autofill_menu(self):
        view = self.current_view()
        if (
            self.incognito
            or not getattr(self.config, "password_autofill", True)
            or not hasattr(self, "password_mgr")
            or view is None
        ):
            return
        url = view.url()
        if url.scheme().lower() != "https":
            return
        matches = self.password_mgr.match_origin(url.toString())
        if not matches:
            return
        port = url.port()
        expected_origin = f"https://{url.host()}" if port in (-1, 443) else f"https://{url.host()}:{port}"
        menu = QMenu(self)
        for m in matches:
            uname = m.get("username", "")
            pw = m.get("password", "")
            act = menu.addAction(f"{uname}")
            act.triggered.connect(
                lambda _checked=False, u=uname, p=pw, v=view, eo=expected_origin: self._fill_credentials_on_view(
                    v, eo, u, p
                )
            )
        menu.exec(self.btn_passwords.mapToGlobal(QPoint(0, self.btn_passwords.height())))

    def _fill_credentials_on_view(self, view: QWebEngineView, expected_origin: str, username: str, password: str):
        if view is None or view.url().scheme().lower() != "https":
            return
        if normalize_https_origin(view.url().toString()) != normalize_https_origin(expected_origin):
            return
        eo_json = json.dumps(expected_origin.lower(), ensure_ascii=False)
        u_json = json.dumps(username, ensure_ascii=False)
        p_json = json.dumps(password, ensure_ascii=False)
        js = f"""(function() {{
  if (location.protocol !== 'https:' || (location.origin || '').toLowerCase() !== {eo_json}) return;
  const pwInputs = Array.from(document.querySelectorAll('input[type="password"]'));
  if (!pwInputs.length) return;
  const setVal = (el, val) => {{
    if (!el) return;
    el.value = val;
    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
  }};
  pwInputs.forEach((pw) => {{
    setVal(pw, {p_json});
    const form = pw.form || pw.closest('form') || document;
    const userField = form.querySelector('input[type="email"],input[type="text"],input[name*="user" i],input[name*="login" i],input[name*="mail" i]');
    if (userField) setVal(userField, {u_json});
  }});
}})();"""
        view.page().runJavaScript(js, QWebEngineScript.ScriptWorldId.UserWorld)

    def _focus_url_bar(self):
        self.url_bar.setFocus()
        self.url_bar.selectAll()

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def current_pane(self) -> TabPaneContainer | None:
        w = self.stack.currentWidget()
        return w if isinstance(w, TabPaneContainer) else None

    def current_view(self) -> QWebEngineView:
        pane = self.current_pane()
        if pane is not None:
            return pane.active_view()
        return None  # type: ignore

    def _create_web_view(self) -> QWebEngineView:
        view = QWebEngineView(self)
        page = BrowserWebPage(self.profile, self)
        p = build_m3_palette(self.config.theme_mode, self.config.accent_color)
        page.setBackgroundColor(QColor(p["surface"]))
        view.setPage(page)

        page.fullScreenRequested.connect(self._on_fullscreen_requested)
        page.permissionRequested.connect(lambda perm, p=page: self._on_permission_requested(p, perm))
        page.newWindowRequested.connect(lambda req, p=page: self._on_new_window_requested(req, p))
        page.certificateError.connect(lambda err, v=view: self._on_certificate_error(err, v))
        page.loadingChanged.connect(lambda info, v=view: self._on_loading_changed(info, v))
        page.renderProcessTerminated.connect(
            lambda status, code, v=view: self._on_render_process_terminated(status, code, v)
        )
        page.linkHovered.connect(self._on_link_hovered)
        page.recentlyAudibleChanged.connect(lambda audible, v=view: self._on_audible_changed(audible, v))
        view.urlChanged.connect(lambda url, v=view: self._on_url_changed(url, v))
        view.titleChanged.connect(lambda title, v=view: self._on_title_changed(title, v))
        view.iconChanged.connect(lambda icon, v=view: self._on_icon_changed(icon, v))
        view.loadStarted.connect(lambda v=view: self._on_load_started(v))
        view.loadProgress.connect(lambda prog, v=view: self._on_load_progress(prog, v))
        view.loadFinished.connect(lambda ok, v=view: self._on_load_finished(ok, v))
        return view

    def add_new_tab(
        self,
        qurl: QUrl | None = None,
        label: str = "Новая вкладка",
        switch: bool = True,
        lazy_url: QUrl | None = None,
    ) -> QWebEngineView:
        view = self._create_web_view()
        pane = TabPaneContainer(view, self.stack)
        pane.update_theme(self.config.theme_mode, self.config.accent_color)
        pane.active_view_changed.connect(self._on_pane_active_view_changed)
        pane.crash_reload_requested.connect(self._reload_crashed_view)
        pane.crash_home_requested.connect(self._home_crashed_view)
        pane.error_retry_requested.connect(self._retry_error_view)
        pane.error_back_requested.connect(self._back_error_view)
        pane.error_home_requested.connect(self._home_error_view)
        pane.error_proceed_unsafe_requested.connect(self._proceed_unsafe_error_view)
        pane.split_closing.connect(
            lambda v: (
                self._reject_pending_cert(v, suppress=True),
                self._purge_page_permissions(v.page()),
                self._blocked_popups.pop(v.page(), None),
                self.addons.forget_page(v.page()) if hasattr(self, "addons") else None,
            )
        )

        self._syncing_tabs = True
        self._pane_workspace[pane] = self.current_workspace
        if lazy_url is not None and lazy_url.isValid():
            self._pending_tab_urls[pane] = lazy_url
        idx = self.stack.addWidget(pane)
        self.h_tab_strip.add_tab(label)

        item = QListWidgetItem()
        item.setSizeHint(QSize(0, 44))
        row_widget = ZenTabRow(
            label,
            self.config.theme_mode,
            self.config.accent_color,
            lambda _=False, p_ref=pane: self.close_tab(self.stack.indexOf(p_ref)),
            lambda _=False, p_ref=pane: self._toggle_mute_view(p_ref.primary_view),
        )
        row_widget.set_compact(self.config.sidebar_compact)
        self.v_tab_list.addItem(item)
        self.v_tab_list.setItemWidget(item, row_widget)
        self._syncing_tabs = False
        self._apply_workspace_visibility()

        if switch:
            self._select_tab(idx)
        if qurl is not None:
            view.setUrl(qurl)
        self._schedule_session_save()
        return view

    def _on_pane_active_view_changed(self, view: QWebEngineView):
        if view == self.current_view():
            pane = self._find_pane_for_view(view)
            if pane is not None and pane.is_error_shown(view):
                self.url_bar.setText(pane.error_url_for(view))
                self.url_bar.setCursorPosition(0)
                self._update_security_pill("error")
            else:
                self._update_omnibox_state(view.url())
            self._update_nav_buttons(view)
            self._update_zoom_badge(view.zoomFactor())
            self._update_bookmark_star()
            self._refresh_permission_banner()
            self._refresh_popup_banner()

    def _on_new_window_requested(
        self, request: QWebEngineNewWindowRequest, source_page: QWebEnginePage
    ):
        rule = self.domain_rules.match(source_page.url().host()) if hasattr(self, "domain_rules") else None
        popup_policy = rule.get("popups", "default") if rule else "default"
        if popup_policy == "allow" or (popup_policy != "block" and request.isUserInitiated()):
            switch = (
                request.destination()
                != QWebEngineNewWindowRequest.DestinationType.InNewBackgroundTab
            )
            new_view = self.add_new_tab(switch=switch)
            request.openIn(new_view.page())
            return

        blocked_url = request.requestedUrl()
        items = self._blocked_popups.setdefault(source_page, [])
        items.append(QUrl(blocked_url))
        self._refresh_popup_banner()
        self._show_toast("Всплывающее окно заблокировано", "shield")

    def _refresh_popup_banner(self):
        if not hasattr(self, "popup_banner"):
            return
        v = self.current_view()
        active_page = v.page() if v is not None else None
        items = self._blocked_popups.get(active_page) if active_page is not None else None
        if not items:
            self.popup_banner.hide()
            return
        self.popup_banner.show_blocked(
            items[-1], len(items), self.config.theme_mode, self.config.accent_color
        )

    def _open_blocked_popup(self, url: QUrl):
        v = self.current_view()
        if v is not None:
            self._blocked_popups.pop(v.page(), None)
        self.popup_banner.hide()
        if url.isValid() and url.scheme() in ("http", "https"):
            self.add_new_tab(url, switch=True)

    def _dismiss_blocked_popup(self):
        v = self.current_view()
        if v is not None:
            self._blocked_popups.pop(v.page(), None)
        self.popup_banner.hide()

    def _on_permission_requested(self, page: QWebEnginePage, permission: QWebEnginePermission):
        if not permission.isValid():
            return
        ptype = permission.permissionType()
        if ptype == QWebEnginePermission.PermissionType.Unsupported:
            permission.deny()
            return
        perm_key_map = {
            QWebEnginePermission.PermissionType.Notifications: "notifications",
            QWebEnginePermission.PermissionType.Geolocation: "geolocation",
            QWebEnginePermission.PermissionType.MediaVideoCapture: "camera",
            QWebEnginePermission.PermissionType.MediaAudioCapture: "microphone",
            QWebEnginePermission.PermissionType.ClipboardReadWrite: "clipboard",
        }
        p_key = perm_key_map.get(ptype)
        if p_key:
            default_policy = getattr(self.config, "permission_defaults", {}).get(p_key, "ask")
            if default_policy == "deny":
                permission.deny()
                return
            if default_policy == "allow":
                permission.grant()
                return
        origin = permission.origin().toString()
        for existing_page, existing_perm in self._pending_permissions:
            if (
                existing_page is page
                and existing_perm.origin().toString() == origin
                and existing_perm.permissionType() == ptype
            ):
                return
        self._pending_permissions.append((page, permission))
        self._refresh_permission_banner()

    def _active_pending_permission_index(self) -> int:
        v = self.current_view()
        active_page = v.page() if v is not None else None
        panel_page = self.side_drawer.panel_web.page() if hasattr(self, "side_drawer") else None
        self._pending_permissions = [
            (pg, pm) for pg, pm in self._pending_permissions
            if pm.isValid() and (pg is panel_page or self._page_still_alive(pg))
        ]
        for idx, (pg, _) in enumerate(self._pending_permissions):
            if pg is active_page:
                return idx
        if panel_page is not None and hasattr(self, "side_drawer") and self.side_drawer.isVisible():
            for idx, (pg, _) in enumerate(self._pending_permissions):
                if pg is panel_page:
                    return idx
        return -1

    def _refresh_permission_banner(self):
        if not hasattr(self, "permission_banner"):
            return
        idx = self._active_pending_permission_index()
        if idx < 0:
            self.permission_banner.hide()
            return
        _, perm = self._pending_permissions[idx]
        origin = perm.origin()
        host = origin.host() or origin.toString() or "локальный документ"
        phrase = permission_request_phrase(perm.permissionType())
        self.permission_banner.show_request(
            host, phrase, self.config.theme_mode, self.config.accent_color
        )

    def _resolve_current_permission(self, allow: bool | None):
        idx = self._active_pending_permission_index()
        if idx < 0:
            self.permission_banner.hide()
            return
        _, perm = self._pending_permissions.pop(idx)
        if perm.isValid():
            if allow is True:
                perm.grant()
                self._show_toast("Разрешение предоставлено", "shield")
            elif allow is False:
                perm.deny()
                self._show_toast("Доступ запрещён", "shield")
            else:
                perm.reset()
        self._refresh_permission_banner()

    def _purge_page_permissions(self, page: QWebEnginePage):
        kept = []
        for pg, pm in self._pending_permissions:
            if pg is page:
                if pm.isValid():
                    pm.reset()
            else:
                kept.append((pg, pm))
        self._pending_permissions = kept
        self._refresh_permission_banner()

    def _move_tab(self, from_idx: int, to_idx: int):
        if from_idx == to_idx or self._syncing_tabs:
            return
        if not (0 <= from_idx < self.stack.count()) or not (0 <= to_idx < self.stack.count()):
            return
        self._syncing_tabs = True
        pane = self.stack.widget(from_idx)
        self.stack.removeWidget(pane)
        self.stack.insertWidget(to_idx, pane)
        self.h_tab_strip.move_tab(from_idx, to_idx)

        v_item = self.v_tab_list.takeItem(from_idx)
        old_w = self.v_tab_list.itemWidget(v_item)
        self.v_tab_list.insertItem(to_idx, v_item)
        if isinstance(pane, TabPaneContainer):
            row_w = ZenTabRow(
                pane.primary_view.title() or "Вкладка",
                self.config.theme_mode,
                self.config.accent_color,
                lambda _=False, p_ref=pane: self.close_tab(self.stack.indexOf(p_ref)),
                lambda _=False, p_ref=pane: self._toggle_mute_view(p_ref.primary_view),
            )
            row_w.set_pinned(pane.primary_view in self._pinned)
            row_w.set_muted(pane.primary_view.page().isAudioMuted())
            row_w.set_favicon(pane.primary_view.icon())
            row_w.set_compact(self.config.sidebar_compact)
            self.v_tab_list.setItemWidget(v_item, row_w)
        if old_w is not None:
            old_w.deleteLater()
        self._syncing_tabs = False
        self._select_tab(to_idx)

    def _find_pane_index_for_view(self, view: QWebEngineView) -> int:
        for i in range(self.stack.count()):
            pane = self.stack.widget(i)
            if isinstance(pane, TabPaneContainer) and pane.primary_view is view:
                return i
        return -1

    def _on_audible_changed(self, audible: bool, view: QWebEngineView):
        idx = self._find_pane_index_for_view(view)
        if idx == -1:
            return
        muted = view.page().isAudioMuted()
        self.h_tab_strip.set_tab_audio(idx, audible, muted)
        item = self.v_tab_list.item(idx)
        if item is not None:
            w = self.v_tab_list.itemWidget(item)
            if isinstance(w, ZenTabRow):
                w.set_audible(audible)

    def _on_h_tab_mute(self, index: int):
        pane = self.stack.widget(index)
        if isinstance(pane, TabPaneContainer):
            self._toggle_mute_view(pane.primary_view)

    def _toggle_mute_view(self, view: QWebEngineView):
        if view is None:
            return
        muted = not view.page().isAudioMuted()
        view.page().setAudioMuted(muted)
        idx = self._find_pane_index_for_view(view)
        if idx != -1:
            audible = view.page().recentlyAudible()
            self.h_tab_strip.set_tab_audio(idx, audible, muted)
            item = self.v_tab_list.item(idx)
            if item is not None:
                w = self.v_tab_list.itemWidget(item)
                if isinstance(w, ZenTabRow):
                    w.set_muted(muted)

    def _on_v_tab_context_menu(self, pos: QPoint):
        item = self.v_tab_list.itemAt(pos)
        if item is None:
            return
        idx = self.v_tab_list.row(item)
        self._show_tab_context_menu(idx, self.v_tab_list.mapToGlobal(pos))

    def _on_h_tab_context_menu(self, index: int, global_pos: QPoint):
        self._show_tab_context_menu(index, global_pos)

    def _show_tab_context_menu(self, index: int, global_pos: QPoint):
        pane = self.stack.widget(index)
        if not isinstance(pane, TabPaneContainer):
            return
        view = pane.primary_view
        is_pinned = view in self._pinned
        is_muted = view.page().isAudioMuted()

        lang = getattr(self.config, "language", "ru")
        menu = QMenu(self)
        menu.addAction(
            tr("unpin_tab", lang) if is_pinned else tr("pin_tab", lang),
            lambda: self._toggle_pin_tab(index),
        )
        menu.addAction(
            tr("clone_tab", lang),
            lambda: self.clone_tab(index),
        )
        menu.addAction(
            tr("open_split", lang),
            lambda: (self._select_tab(index), self.toggle_split_view()),
        )
        menu.addAction(
            tr("unmute_tab", lang) if is_muted else tr("mute_tab", lang),
            lambda: self._toggle_mute_view(view),
        )
        menu.addAction(tr("reload", lang), view.reload)
        menu.addSeparator()

        if len(self.config.workspaces) > 1:
            ws_menu = menu.addMenu(tr("move_to_ws", lang))
            for ws in self.config.workspaces:
                if ws != self._pane_workspace.get(pane):
                    ws_menu.addAction(ws, lambda _=False, p=pane, target=ws: self._move_to_workspace(p, target))

        act_close = QAction(tr("close_tab", lang), menu)
        act_close.setEnabled(not is_pinned)
        act_close.triggered.connect(lambda: self.close_tab(self.stack.indexOf(pane)))
        menu.addAction(act_close)
        menu.addAction(tr("close_others", lang), lambda: self._close_other_tabs(pane))
        menu.exec(global_pos)

    def _move_to_workspace(self, pane: TabPaneContainer, target_ws: str):
        self._pane_workspace[pane] = target_ws
        self._apply_workspace_visibility()
        self._show_toast(f"Перемещено в «{target_ws}»", "layers")

    def _toggle_pin_tab(self, index: int):
        pane = self.stack.widget(index)
        if not isinstance(pane, TabPaneContainer):
            return
        view = pane.primary_view
        pinned = view not in self._pinned
        if pinned:
            self._pinned.add(view)
        else:
            self._pinned.discard(view)

        self.h_tab_strip.set_tab_pinned(index, pinned)
        item = self.v_tab_list.item(index)
        if item is not None:
            w = self.v_tab_list.itemWidget(item)
            if isinstance(w, ZenTabRow):
                w.set_pinned(pinned)

    def _close_other_tabs(self, keep_pane: TabPaneContainer):
        for i in range(self.stack.count() - 1, -1, -1):
            p = self.stack.widget(i)
            if isinstance(p, TabPaneContainer) and p is not keep_pane and p.primary_view not in self._pinned:
                self.close_tab(i)

    def _select_tab(self, index: int):
        if index < 0 or index >= self.stack.count():
            return
        self._syncing_tabs = True
        self.stack.setCurrentIndex(index)
        self.h_tab_strip.set_current_index(index)
        self.v_tab_list.setCurrentRow(index)
        for i in range(self.v_tab_list.count()):
            item = self.v_tab_list.item(i)
            w = self.v_tab_list.itemWidget(item) if item is not None else None
            if isinstance(w, ZenTabRow):
                w.set_active(i == index)
        self._syncing_tabs = False

        pane = self.stack.widget(index)
        if isinstance(pane, TabPaneContainer):
            pending_url = self._pending_tab_urls.pop(pane, None)
            if pending_url is not None and not pane.is_internal():
                pane.primary_view.setUrl(pending_url)
            if pane.is_internal():
                self.url_bar.setText(pane.internal_url)
                self.url_bar.setCursorPosition(0)
                if hasattr(self, "lbl_kbd_hint"):
                    self.lbl_kbd_hint.setVisible(False)
                self._update_security_pill("internal")
                self.btn_back.setEnabled(False)
                self.btn_forward.setEnabled(False)
                self._update_zoom_badge(1.0)
                self._refresh_permission_banner()
                self._refresh_popup_banner()
                label = pane.internal_url
                if index < len(self.h_tab_strip.pills):
                    label = self.h_tab_strip.pills[index].title_lbl.text().strip() or label
                self.lbl_zen_title.setText(label)
                self.setWindowTitle(f"{label} — Aveor")
                return

        view = self.current_view()
        if view is not None:
            pane = self._find_pane_for_view(view)
            if pane is not None and pane.is_error_shown(view):
                self.url_bar.setText(pane.error_url_for(view))
                self.url_bar.setCursorPosition(0)
                self._update_security_pill("error")
            else:
                self._update_omnibox_state(view.url())
            self._update_nav_buttons(view)
            self._update_zoom_badge(view.zoomFactor())
            self._update_bookmark_star()
            self._update_split_btn_state()
            self._refresh_permission_banner()
            self._refresh_popup_banner()
            self.lbl_zen_title.setText(view.title() or "Aveor Browser")
            self.setWindowTitle(f"{view.title() or 'Aveor Browser'} — Aveor")

    def _update_security_pill(self, scheme: str = ""):
        p = build_m3_palette(self.config.theme_mode, self.config.accent_color)
        total = self.ext_manager.interceptor.total_blocked
        if scheme == "https":
            self.btn_security.setIcon(load_m3_icon("lock", p["success"], 14))
            self.btn_security.setText(f" {total}" if total > 0 else "")
            self.btn_security.setToolTip("Защищённое HTTPS-соединение • Нажмите для подробностей")
        elif scheme == "http":
            self.btn_security.setIcon(load_m3_icon("alert", p["warning"], 14))
            self.btn_security.setText(" HTTP")
            self.btn_security.setToolTip("Незащищённый HTTP • Нажмите для подробностей")
        elif scheme == "error":
            self.btn_security.setIcon(load_m3_icon("alert", p["danger"], 14))
            self.btn_security.setText(" Ошибка")
            self.btn_security.setToolTip("Проблема с соединением или сертификатом")
        else:
            self.btn_security.setIcon(load_m3_icon("globe", p["on_surface_variant"], 14))
            self.btn_security.setText(f" {total}" if total > 0 else "")
            self.btn_security.setToolTip("Встроенная защита • Нажмите для подробностей")

    def _update_omnibox_state(self, url: QUrl):
        url_str = "" if url.isLocalFile() else url.toString()
        self.url_bar.setText(url_str)
        self.url_bar.setCursorPosition(0)
        if hasattr(self, "lbl_kbd_hint"):
            self.lbl_kbd_hint.setVisible(False)
        self._update_security_pill("" if url.isLocalFile() else url.scheme())

    def _on_v_tab_selected(self, row: int):
        if not self._syncing_tabs:
            self._select_tab(row)

    def _on_h_tab_selected(self, index: int):
        if not self._syncing_tabs:
            self._select_tab(index)

    def close_tab(self, index: int):
        if index < 0 or index >= self.stack.count():
            return
        pane = self.stack.widget(index)
        if not isinstance(pane, TabPaneContainer):
            return
        if pane.primary_view in self._pinned:
            return
        url_str = pane.primary_view.url().toString()
        if url_str and not url_str.startswith("file://"):
            self._closed_tabs.append(url_str)

        if self.stack.count() <= 1:
            self.close()
            return

        self._syncing_tabs = True
        try:
            self._dispose_pane(index)
        finally:
            self._syncing_tabs = False
        self._apply_workspace_visibility()
        self._schedule_session_save()

        remaining = [
            i for i in range(self.stack.count())
            if self._pane_workspace.get(self.stack.widget(i)) == self.current_workspace
        ]
        if remaining:
            target = min(remaining, key=lambda i: abs(i - index))
            self._select_tab(target)
        elif self.stack.count() > 0:
            self._select_tab(min(index, self.stack.count() - 1))
        else:
            self.add_new_tab(self._new_tab_url())

    def _local_search_url(self, query: str) -> QUrl:
        url = QUrl.fromLocalFile(str(SEARCH_HTML))
        url.setQuery(
            f"q={quote_plus(query)}&accent={quote_plus(self.config.accent_color)}&mode={quote_plus(self.config.theme_mode)}"
        )
        return url

    def _zenit_fallback_serp_url(self, query: str) -> QUrl:
        if self.config.search_engine in SEARCH_ENGINES and self.config.search_engine != "Zenit":
            return QUrl(SEARCH_ENGINES[self.config.search_engine].format(query=quote_plus(query)))
        backend = getattr(self.config, "zenit_backend", "auto")
        if backend == "yandex" and not self.config.yandex_to_google:
            return QUrl(zenit_backend_url(query, "yandex"))
        if backend == "duckduckgo":
            return QUrl(zenit_backend_url(query, "duckduckgo"))
        return QUrl(zenit_backend_url(query, "google"))

    def _search_url(self, query: str, page: QWebEnginePage | None = None) -> QUrl:
        backend = getattr(self.config, "zenit_backend", "auto")
        if backend == "auto" and self.config.yandex_to_google:
            backend = "google"
        if page is not None:
            self._zenit_queries[page] = query
        ext = zenit_backend_url(query, backend)
        if ext is not None:
            return QUrl(ext)
        return self._local_search_url(query)

    @staticmethod
    def _extract_serp_query(url: QUrl) -> str:
        qs = parse_qs(url.query(QUrl.ComponentFormattingOption.FullyEncoded))
        return (qs.get("q", [""])[0] or qs.get("text", [""])[0]).strip()

    @staticmethod
    def _is_google_serp_url(url: QUrl) -> bool:
        host = url.host().lower()
        return (
            url.path().startswith("/search")
            and (
                host == "google.com"
                or host.endswith(".google.com")
                or host == "google.ru"
                or host.endswith(".google.ru")
            )
        )

    @staticmethod
    def _is_google_sorry_url(url: QUrl) -> bool:
        host = url.host().lower()
        return (
            url.path().startswith("/sorry")
            and (
                host == "google.com"
                or host.endswith(".google.com")
                or host == "google.ru"
                or host.endswith(".google.ru")
            )
        )

    @classmethod
    def _extract_sorry_query(cls, url: QUrl) -> str:
        qs = parse_qs(url.query(QUrl.ComponentFormattingOption.FullyEncoded))
        cont = (qs.get("continue", [""])[0] or "").strip()
        if not cont:
            return ""
        return cls._extract_serp_query(QUrl(cont))

    @staticmethod
    def _is_serp_url(url: QUrl) -> bool:
        host = url.host().lower()
        return any(
            host == d or host.endswith("." + d)
            for d in ("ya.ru", "yandex.ru", "yandex.com", "google.com", "google.ru", "duckduckgo.com")
        )

    def _is_zenit_google_active(self, page: QWebEnginePage, url: QUrl) -> bool:
        if not self._is_google_serp_url(url):
            return False
        if page in self._zenit_queries:
            return True
        return (
            self.config.search_engine == "Zenit"
            and getattr(self.config, "zenit_backend", "auto") in ("auto", "google")
        )

    def _inject_zenit_bar(self, view: QWebEngineView, query: str):
        local_payload = build_local_payload(query, self.config.bookmarks, self.history_mgr.items)
        if self._is_google_serp_url(view.url()):
            js = build_zenit_google_page_js(
                query,
                self.config.theme_mode,
                self.config.accent_color,
                local_payload,
            )
        else:
            js = build_zenit_overlay_js(
                query,
                self.config.theme_mode,
                self.config.accent_color,
                local_payload,
            )
        view.page().runJavaScript(js, QWebEngineScript.ScriptWorldId.ApplicationWorld)

    def navigate_to(self, text: str):
        text = text.strip()
        if not text:
            return
        lower = text.lower()
        if (
            hasattr(self, "settings_overlay")
            and not self.settings_overlay.isHidden()
            and not lower.startswith(("aveor://settings", "aveor://history", "aveor://downloads"))
        ):
            self.settings_overlay.close_overlay()
        if lower.startswith("aveor://"):
            u = QUrl(text)
            h = u.host()
            if h == "settings":
                sec = parse_qs(u.query()).get("section", [""])[0]
                self._open_settings(sec)
                return
            if h == "history":
                self._open_history()
                return
            if h == "downloads":
                self._open_downloads()
                return
            if h == "newtab":
                url = self._new_tab_url()
                pane = self.current_pane()
                if pane is not None and pane.is_internal():
                    self.add_new_tab(url)
                elif self.current_view() is not None:
                    self.current_view().setUrl(url)
                return
            if h == "search":
                q = parse_qs(u.query(QUrl.ComponentFormattingOption.FullyEncoded)).get("q", [""])[0]
                if q:
                    pane = self.current_pane()
                    if pane is not None and pane.is_internal():
                        v = self.add_new_tab(None)
                        v.setUrl(self._search_url(q, v.page()))
                    elif self.current_view() is not None:
                        v = self.current_view()
                        v.setUrl(self._search_url(q, v.page()))
                return

        if " " in text or ("." not in text and not text.startswith(("http://", "https://", "file://", "localhost"))):
            if self.config.search_engine == "Zenit":
                pane = self.current_pane()
                if pane is not None and pane.is_internal():
                    v = self.add_new_tab(None)
                    v.setUrl(self._search_url(text, v.page()))
                    return
                v = self.current_view()
                if v is not None:
                    self._reject_pending_cert(v, suppress=True)
                    if pane is not None:
                        pane.hide_error(v)
                        pane.hide_crash(v)
                    v.setUrl(self._search_url(text, v.page()))
                return
            else:
                tmpl = SEARCH_ENGINES.get(self.config.search_engine, SEARCH_ENGINES["Google"])
                url = QUrl(tmpl.format(query=quote_plus(text)))
        elif not text.startswith(("http://", "https://", "file://")):
            url = QUrl("https://" + text)
        else:
            url = QUrl(text)

        pane = self.current_pane()
        if pane is not None and pane.is_internal():
            self.add_new_tab(url)
            return

        view = self.current_view()
        if view is not None:
            self._reject_pending_cert(view, suppress=True)
            if pane is not None:
                pane.hide_error(view)
                pane.hide_crash(view)
            view.setUrl(url)

    def _on_url_entered(self):
        self.suggest_popup.hide()
        raw = self.url_bar.text().strip()
        if self._handle_search_command(raw):
            return
        self.navigate_to(raw)

    def _on_url_edited(self, text: str):
        q = text.strip()
        if hasattr(self, "lbl_kbd_hint"):
            self.lbl_kbd_hint.setVisible(False)
        if not q:
            self._update_local_suggestions("")
            return
        cached = get_cached_suggestions(q, self.config.search_engine)
        if cached is not None:
            self._update_local_suggestions(q, cached)
            return
        self._update_local_suggestions(q)
        self._suggest_timer.start()

    def _update_local_suggestions(self, query: str, web_suggestions: list[str] | None = None):
        self.suggest_popup.clear()
        p = build_m3_palette(self.config.theme_mode, self.config.accent_color)
        star_icon = load_m3_icon("star_filled", p["primary"], 14)
        hist_icon = load_m3_icon("history", p["on_surface_variant"], 14)
        search_icon = load_m3_icon("search", p["on_surface_variant"], 14)
        globe_icon = load_m3_icon("globe", p["primary"], 14)

        q_clean = query.strip()
        q_low = q_clean.lower()
        seen_urls: set[str] = set()

        if q_clean:
            is_url_like = "." in q_clean and " " not in q_clean
            action_label = (
                f"Перейти на {q_clean}"
                if is_url_like
                else f"Найти «{q_clean}» в {self.config.search_engine}"
            )
            top_item = QListWidgetItem(globe_icon if is_url_like else search_icon, action_label)
            top_item.setData(Qt.ItemDataRole.UserRole, q_clean)
            self.suggest_popup.addItem(top_item)

            math_res = try_eval_math(q_clean)
            if math_res is not None:
                m_item = QListWidgetItem(star_icon, f"Zenit: = {math_res}")
                m_item.setData(Qt.ItemDataRole.UserRole, q_clean)
                self.suggest_popup.addItem(m_item)
            else:
                col_info = try_parse_color(q_clean)
                if col_info is not None:
                    c_item = QListWidgetItem(star_icon, f"Zenit: {col_info['hex']} • {col_info['rgb']}")
                    c_item.setData(Qt.ItemDataRole.UserRole, q_clean)
                    self.suggest_popup.addItem(c_item)

        for bm in self.config.bookmarks:
            title = bm.get("title", "")
            url = bm.get("url", "")
            if not q_low or q_low in title.lower() or q_low in url.lower():
                item = QListWidgetItem(star_icon, f"{title} — {url}")
                item.setData(Qt.ItemDataRole.UserRole, url)
                self.suggest_popup.addItem(item)
                seen_urls.add(url)
                if not q_low and self.suggest_popup.count() >= 4:
                    break

        for hist in self.history_mgr.match(query, limit=4):
            url = hist.get("url", "")
            if url in seen_urls:
                continue
            title = hist.get("title", url)
            item = QListWidgetItem(hist_icon, f"{title[:38]} — {url}")
            item.setData(Qt.ItemDataRole.UserRole, url)
            self.suggest_popup.addItem(item)
            seen_urls.add(url)

        for s in web_suggestions or []:
            if s.lower() == q_low:
                continue
            item = QListWidgetItem(search_icon, s)
            item.setData(Qt.ItemDataRole.UserRole, s)
            self.suggest_popup.addItem(item)

        if self.suggest_popup.count() > 0 and self.url_bar.hasFocus():
            pos = self.omnibox.mapToGlobal(QPoint(0, self.omnibox.height() + 4))
            h = min(310, self.suggest_popup.count() * 34 + 12)
            self.suggest_popup.set_popup_geometry(pos, self.omnibox.width(), h)
            if QApplication.instance() is None:
                self.suggest_popup.setStyleSheet(self._current_qss or self.styleSheet())
            self.suggest_popup.show()
        else:
            self.suggest_popup.hide()

    def _spawn_suggest_worker(self, query: str, engine: str, callback):
        worker = SuggestWorker(query, engine, self)
        self._active_workers.append(worker)
        worker.results_ready.connect(callback)
        worker.finished.connect(
            lambda w=worker: (
                self._active_workers.remove(w) if w in self._active_workers else None,
                w.deleteLater(),
            )
        )
        worker.start()

    def _fetch_suggestions(self):
        q = self.url_bar.text().strip()
        if not q:
            return
        self._spawn_suggest_worker(q, self.config.search_engine, self._on_web_suggestions)

    def _on_web_suggestions(self, query: str, suggestions: list):
        if query == self.url_bar.text().strip() and self.url_bar.hasFocus():
            self._update_local_suggestions(query, suggestions)

    def _build_newtab_suggest_items(self, query: str, web_suggestions: list[str] | None) -> list[dict[str, str]]:
        q_low = query.lower().strip()
        items: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        math_res = try_eval_math(query)
        if math_res is not None:
            items.append({"type": "search", "title": f"= {math_res}", "sub": "Калькулятор Zenit", "value": query})
        else:
            col_info = try_parse_color(query)
            if col_info is not None:
                items.append({"type": "search", "title": f"{col_info['hex']} • {col_info['rgb']}", "sub": "Цвет Zenit", "value": query})
        for bm in self.config.bookmarks:
            title = bm.get("title", "")
            url = bm.get("url", "")
            if q_low in title.lower() or q_low in url.lower():
                items.append({"type": "bookmark", "title": title, "sub": url, "value": url})
                seen_urls.add(url)
                if len(items) >= 3:
                    break
        for hist in self.history_mgr.match(query, limit=3):
            url = hist.get("url", "")
            if url in seen_urls:
                continue
            items.append(
                {"type": "history", "title": str(hist.get("title", url))[:46], "sub": url, "value": url}
            )
            seen_urls.add(url)
        for s in web_suggestions or []:
            if s.lower() == q_low:
                continue
            items.append({"type": "search", "title": s, "sub": "", "value": s})
            if len(items) >= 9:
                break
        return items

    def _page_still_alive(self, page: QWebEnginePage) -> bool:
        for i in range(self.stack.count()):
            pane = self.stack.widget(i)
            if isinstance(pane, TabPaneContainer):
                if pane.primary_view.page() is page:
                    return True
                if pane.secondary_view is not None and pane.secondary_view.page() is page:
                    return True
        return False

    def handle_newtab_suggest(self, payload_json: str, page: QWebEnginePage):
        try:
            data = json.loads(payload_json)
        except json.JSONDecodeError:
            return
        q = str(data.get("q", "")).strip()
        engine = str(data.get("engine", self.config.search_engine)) or self.config.search_engine
        if not q:
            return

        cached = get_cached_suggestions(q, engine)
        initial_items = self._build_newtab_suggest_items(q, cached)
        if self._page_still_alive(page):
            page.runJavaScript(
                f"window.onAveorSuggestions && window.onAveorSuggestions({json.dumps(q)}, {json.dumps(initial_items, ensure_ascii=False)});"
            )
        if cached is not None:
            return

        def on_ready(res_q: str, web_list: list):
            if not self._page_still_alive(page):
                return
            merged = self._build_newtab_suggest_items(res_q, web_list)
            page.runJavaScript(
                f"window.onAveorSuggestions && window.onAveorSuggestions({json.dumps(res_q)}, {json.dumps(merged, ensure_ascii=False)});"
            )

        self._spawn_suggest_worker(q, engine, on_ready)

    def _on_suggestion_clicked(self, item: QListWidgetItem):
        target = item.data(Qt.ItemDataRole.UserRole) or item.text()
        self.suggest_popup.hide()
        self.url_bar.setText(target)
        self.navigate_to(target)

    def eventFilter(self, obj, event):
        v_list = getattr(self, "v_tab_list", None)
        if v_list is not None and obj is v_list.viewport() and event.type() == QEvent.Type.MouseButtonPress:
            if event.button() == Qt.MouseButton.MiddleButton:
                item = v_list.itemAt(event.pos())
                if item is not None:
                    self.close_tab(v_list.row(item))
                    return True
        if obj in (getattr(self, "title_header", None), getattr(self, "top_bar", None)):
            if event.type() == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton:
                child = obj.childAt(event.pos())
                if not isinstance(child, (QPushButton, QLineEdit)):
                    self._toggle_maximize()
                    return True
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                edges = self._detect_resize_edges(obj.mapTo(self, event.pos()))
                if edges and self.windowHandle() is not None:
                    self.windowHandle().startSystemResize(edges)
                    return True
                child = obj.childAt(event.pos())
                if (
                    child is None
                    or child is self.lbl_zen_title
                    or child is self.h_tab_strip
                    or child is self.h_tab_strip.scroll
                    or child is self.h_tab_strip.scroll.viewport()
                    or child is self.h_tab_strip.container
                ):
                    if self.windowHandle() is not None:
                        self.windowHandle().startSystemMove()
                        return True

        if obj is getattr(self, "url_bar", None):
            if event.type() == QEvent.Type.FocusOut:
                if self.suggest_popup.isVisible() and not self.suggest_popup.geometry().contains(QCursor.pos()):
                    self.suggest_popup.hide()
            elif event.type() == QEvent.Type.MouseButtonPress and not self.url_bar.text().strip():
                QTimer.singleShot(0, lambda: self._update_local_suggestions(""))
            elif event.type() == QEvent.Type.KeyPress:
                key = event.key()
                if not self.suggest_popup.isVisible() and key == Qt.Key.Key_Down:
                    self._update_local_suggestions(self.url_bar.text())
                    if self.suggest_popup.count() > 0:
                        self.suggest_popup.setCurrentRow(0)
                    return True
                if self.suggest_popup.isVisible():
                    if key == Qt.Key.Key_Down:
                        row = (self.suggest_popup.currentRow() + 1) % self.suggest_popup.count()
                        self.suggest_popup.setCurrentRow(row)
                        return True
                    if key == Qt.Key.Key_Up:
                        row = (self.suggest_popup.currentRow() - 1) % self.suggest_popup.count()
                        self.suggest_popup.setCurrentRow(row)
                        return True
                    if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                        cur = self.suggest_popup.currentItem()
                        if cur is not None:
                            self._on_suggestion_clicked(cur)
                            return True
                    if key == Qt.Key.Key_Escape:
                        self.suggest_popup.hide()
                        return True
        return super().eventFilter(obj, event)

    def _on_request_blocked(self, site_key: str, req_host: str):
        self._blocked_by_host[site_key] = self._blocked_by_host.get(site_key, 0) + 1
        if hasattr(self, "stats_mgr"):
            self.stats_mgr.record_blocked(1)
        QTimer.singleShot(0, self._refresh_shield_counter_safe)

    def _refresh_shield_counter_safe(self):
        v = self.current_view()
        if v is not None:
            url = v.url()
            self._update_security_pill("" if url.isLocalFile() else url.scheme())

    def handle_search_navigation(self, url: QUrl, source_page: QWebEnginePage | None = None):
        if source_page is None:
            view = self.current_view()
            source_page = view.page() if view is not None else None
        if source_page is None:
            return
        if not (is_local_newtab_url(source_page.url()) or is_local_search_url(source_page.url())):
            return
        q = parse_qs(url.query(QUrl.ComponentFormattingOption.FullyEncoded)).get("q", [""])[0].strip()
        if self._handle_search_command(q, source_page=source_page):
            return
        target = self._search_url(q, source_page) if q else self._new_tab_url()
        # Defer setUrl until after acceptNavigationRequest returns False so Chromium does not abort the new navigation.
        QTimer.singleShot(
            0,
            lambda p=source_page, t=target: p.setUrl(t) if self._page_still_alive(p) else None,
        )

    def _handle_search_command(self, query: str, source_page: QWebEnginePage | None = None) -> bool:
        cmd = (query or "").strip().lower()
        if cmd not in ("404", "matrix", "flip", "disco", "shut fuck up", "antigravity", "poli"):
            return False

        view = self.current_view()
        target_page = source_page or (view.page() if view is not None else None)

        if cmd == "shut fuck up":
            for win in list(_OPEN_WINDOWS):
                win.close()
            app = QApplication.instance()
            if app is not None:
                QTimer.singleShot(50, app.quit)
            return True

        if cmd == "404":
            img_path = BASE_DIR / "icons" / "author_404.png"
            if hasattr(self, "author_404_overlay"):
                self.author_404_overlay.show_image(str(img_path))
            return True

        if cmd == "poli":
            if hasattr(self, "paw_overlay"):
                self.paw_overlay.start_paws(self.config.accent_color)
            return True

        if cmd == "disco":
            self._start_disco_mode()
            return True

        if target_page is None:
            return True

        if cmd == "flip":
            target_page.runJavaScript(
                "(function(){const r=document.documentElement;r.style.transition='transform 1.1s ease-in-out';"
                "r.style.transform='rotate(360deg)';setTimeout(()=>{r.style.transition='';r.style.transform='';},1200);})();"
            )
            return True

        if cmd == "antigravity":
            target_page.runJavaScript(
                "(function(){const els=document.querySelectorAll('div,p,a,img,h1,h2,h3,button,input,section,span');"
                "els.forEach((el,i)=>{el.style.transition='transform 1.6s cubic-bezier(.2,.8,.2,1), opacity 1.5s';"
                "const dx=(Math.sin(i*1.7)*260).toFixed(0);const rot=(Math.cos(i*2.3)*65).toFixed(0);"
                "el.style.transform=`translate(${dx}px, -110vh) rotate(${rot}deg)`;el.style.opacity='0.1';});"
                "setTimeout(()=>{els.forEach(el=>{el.style.transform='';el.style.opacity='';});},3200);})();"
            )
            self._show_toast("Antigravity!", "spark")
            return True

        if cmd == "matrix":
            target_page.runJavaScript(
                "(function(){if(document.getElementById('aveor-matrix'))return;"
                "const c=document.createElement('canvas');c.id='aveor-matrix';"
                "Object.assign(c.style,{position:'fixed',inset:'0',width:'100vw',height:'100vh',zIndex:'999999',pointerEvents:'auto'});"
                "c.width=window.innerWidth;c.height=window.innerHeight;document.body.appendChild(c);"
                "const ctx=c.getContext('2d');const cols=Math.floor(c.width/14);const drops=Array(cols).fill(1);"
                "const iv=setInterval(()=>{ctx.fillStyle='rgba(0,0,0,0.08)';ctx.fillRect(0,0,c.width,c.height);"
                "ctx.fillStyle='#22c55e';ctx.font='14px monospace';drops.forEach((y,i)=>{const ch=String.fromCharCode(0x30A0+Math.random()*96);"
                "ctx.fillText(ch,i*14,y*14);if(y*14>c.height&&Math.random()>0.975)drops[i]=0;drops[i]++;});},45);"
                "const stop=()=>{clearInterval(iv);c.remove();};c.onclick=stop;setTimeout(stop,9000);})();"
            )
            return True
        return False

    def _start_disco_mode(self):
        colors = ["#ff2e63", "#38bdf8", "#a78bfa", "#34d399", "#fbbf24", "#d8c8fa"]
        orig_accent = self.config.accent_color
        state = {"step": 0}
        if hasattr(self, "_disco_timer") and self._disco_timer.isActive():
            self._disco_timer.stop()
        self._disco_timer = QTimer(self)
        self._disco_timer.setInterval(200)

        def _tick():
            if state["step"] >= 24:
                self._disco_timer.stop()
                self.config.accent_color = orig_accent
                self._apply_visual_theme(self.config)
                return
            self.config.accent_color = colors[state["step"] % len(colors)]
            self._apply_visual_theme(self.config)
            state["step"] += 1

        self._disco_timer.timeout.connect(_tick)
        self._disco_timer.start()

    def handle_aveor_action(self, url: QUrl, source_page: QWebEnginePage | None = None):
        if source_page is None:
            view = self.current_view()
            source_page = view.page() if view is not None else None
        if source_page is None or not is_local_newtab_url(source_page.url()):
            return
        host = url.host()
        qs = parse_qs(url.query())
        if host == "add_bookmark":
            title = (qs.get("title", [""])[0] or "Ссылка")[:32]
            b_url = qs.get("url", [""])[0]
            if b_url and b_url.startswith(("http://", "https://")) and not any(b.get("url") == b_url for b in self.config.bookmarks):
                self.config.bookmarks.append({"title": title, "url": b_url})
                self.config.save()
                self._rebuild_bookmarks()
                self._push_newtab_data(self.current_view())
                self._show_toast(f"Закладка «{title}» добавлена", "star_filled")
        elif host == "remove_bookmark":
            b_url = qs.get("url", [""])[0]
            self.config.bookmarks = [b for b in self.config.bookmarks if b.get("url") != b_url]
            self.config.save()
            self._rebuild_bookmarks()
            self._push_newtab_data(self.current_view())
        elif host == "set_engine":
            name = qs.get("name", ["Zenit"])[0]
            if name in SEARCH_ENGINES:
                self.config.search_engine = name
                self.config.save()
                self._show_toast(f"Поисковик: {name}", "search")
        elif host == "set_wallpaper":
            wp = qs.get("name", ["aurora"])[0]
            if wp in NEWTAB_WALLPAPERS:
                self.config.newtab_wallpaper = wp
                self.config.save()
        elif host == "open_settings":
            section = qs.get("section", [""])[0]
            self._open_settings(section)

    handle_zenith_action = handle_aveor_action

    def _push_newtab_data(self, view: QWebEngineView):
        if view is None or not is_local_newtab_url(view.url()):
            return
        payload = {
            "searchEngine": self.config.search_engine,
            "wallpaper": self.config.newtab_wallpaper,
            "bgColor": self.config.newtab_bg_color,
            "bgImage": self.config.newtab_bg_image,
            "bgDim": getattr(self.config, "newtab_bg_dim", 28),
            "bgBlur": getattr(self.config, "newtab_bg_blur", 0),
            "bgFit": getattr(self.config, "newtab_bg_fit", "cover"),
            "showClock": self.config.newtab_show_clock,
            "showBookmarks": self.config.newtab_show_bookmarks,
            "animations": self.config.animations_enabled,
            "blockedTotal": self.ext_manager.interceptor.total_blocked,
            "bookmarks": self.config.bookmarks,
            "recentSites": self.history_mgr.top_sites(limit=5),
            "accent": self.config.accent_color,
            "mode": self.config.theme_mode,
            "lang": getattr(self.config, "language", "ru"),
        }
        view.page().runJavaScript(f"window.renderAveorData && window.renderAveorData({json.dumps(payload, ensure_ascii=False)});")

    def _push_zenit_search_data(self, view: QWebEngineView):
        if view is None or not is_local_search_url(view.url()):
            return
        q = parse_qs(view.url().query(QUrl.ComponentFormattingOption.FullyEncoded)).get("q", [""])[0].strip()
        local_payload = build_local_payload(q, self.config.bookmarks, self.history_mgr.items)
        page = view.page()
        self._zenit_queries[page] = q
        page.runJavaScript(
            f"window.__ZENIT_SET_LOCAL__ && window.__ZENIT_SET_LOCAL__({json.dumps(local_payload, ensure_ascii=False)});"
        )
        if not q:
            return
        worker = ZenitSearchWorker(q, self)
        self._search_workers.append(worker)

        def on_live(res_q: str, data: dict):
            if not self._page_still_alive(page) or not is_local_search_url(view.url()):
                return
            cur_q = parse_qs(view.url().query(QUrl.ComponentFormattingOption.FullyEncoded)).get("q", [""])[0].strip()
            if cur_q != res_q:
                return
            if (
                not data.get("card")
                and not data.get("results")
                and not local_payload.get("math")
                and not local_payload.get("color")
            ):
                fallback_url = self._zenit_fallback_serp_url(res_q)
                self._zenit_queries[page] = res_q
                view.setUrl(fallback_url)
                return
            page.runJavaScript(
                f"window.__ZENIT_SET_LIVE__ && window.__ZENIT_SET_LIVE__({json.dumps(data, ensure_ascii=False)});"
            )

        worker.results_ready.connect(on_live)
        worker.finished.connect(
            lambda w=worker: (
                self._search_workers.remove(w) if w in self._search_workers else None,
                w.deleteLater(),
            )
        )
        worker.start()

    def _on_link_hovered(self, url: str):
        if url:
            short = (url[:80] + "…") if len(url) > 81 else url
            self.status_bubble.setText(short)
            self.status_bubble.adjustSize()
            self.status_bubble.move(
                4, self.web_container.height() - self.status_bubble.height() - 4
            )
            self.status_bubble.show()
            self.status_bubble.raise_()
        else:
            self.status_bubble.hide()

    def _reload_or_stop(self):
        view = self.current_view()
        if self._is_loading:
            view.stop()
        else:
            view.reload()

    def _on_url_changed(self, url: QUrl, view: QWebEngineView):
        page = view.page()
        new_origin = (url.scheme().lower(), url.host().lower(), url.port(-1))
        kept = []
        for pg, pm in self._pending_permissions:
            perm_orig = pm.origin()
            old_origin = (perm_orig.scheme().lower(), perm_orig.host().lower(), perm_orig.port(-1))
            if pg is page and old_origin != new_origin:
                if pm.isValid():
                    pm.reset()
            else:
                kept.append((pg, pm))
        if len(kept) != len(self._pending_permissions):
            self._pending_permissions = kept
            self._refresh_permission_banner()
        if view == self.current_view():
            self._update_omnibox_state(url)
            self._update_nav_buttons(view)
            self._update_bookmark_star()

    def _on_title_changed(self, title: str, view: QWebEngineView):
        idx = self._find_pane_index_for_view(view)
        if idx != -1:
            clean = title or "Новая вкладка"
            self.h_tab_strip.set_tab_title(idx, clean)
            item = self.v_tab_list.item(idx)
            if item is not None:
                item.setToolTip(clean)
                w = self.v_tab_list.itemWidget(item)
                if isinstance(w, ZenTabRow):
                    short = (clean[:20] + "…") if len(clean) > 21 else clean
                    w.label.setText(short)
        if view == self.current_view():
            pane = self._find_pane_for_view(view)
            if pane is not None and pane.is_internal():
                return
            self.lbl_zen_title.setText(title or "Aveor Browser")
            self.setWindowTitle(f"{title or 'Aveor Browser'} — Aveor")

    def _on_icon_changed(self, icon: QIcon, view: QWebEngineView):
        idx = self._find_pane_index_for_view(view)
        if idx == -1:
            return
        self.h_tab_strip.set_tab_icon(idx, icon)
        item = self.v_tab_list.item(idx)
        if item is not None:
            w = self.v_tab_list.itemWidget(item)
            if isinstance(w, ZenTabRow):
                w.set_favicon(icon)

    def _find_pane_for_view(self, view: QWebEngineView) -> TabPaneContainer | None:
        for i in range(self.stack.count()):
            pane = self.stack.widget(i)
            if isinstance(pane, TabPaneContainer) and (
                pane.primary_view is view or pane.secondary_view is view
            ):
                return pane
        return None

    def _on_render_process_terminated(
        self,
        status: QWebEnginePage.RenderProcessTerminationStatus,
        exit_code: int,
        view: QWebEngineView,
    ):
        if status == QWebEnginePage.RenderProcessTerminationStatus.NormalTerminationStatus:
            return
        reason_map = {
            QWebEnginePage.RenderProcessTerminationStatus.AbnormalTerminationStatus: "Процесс вкладки завершился некорректно",
            QWebEnginePage.RenderProcessTerminationStatus.CrashedTerminationStatus: "Процесс вкладки аварийно завершился",
            QWebEnginePage.RenderProcessTerminationStatus.KilledTerminationStatus: "Процесс вкладки был принудительно остановлен",
        }
        reason = reason_map.get(status, "Вкладка потеряла связь с процессом отрисовки")
        pane = self._find_pane_for_view(view)
        if pane is not None:
            pane.show_crash(view, reason, exit_code, self.config.theme_mode, self.config.accent_color)
        if view == self.current_view():
            self._is_loading = False
            self.progress_bar.setValue(0)
            self.progress_bar.setVisible(False)
            p = build_m3_palette(self.config.theme_mode, self.config.accent_color)
            self.btn_reload.setIcon(load_m3_icon("refresh", p["on_surface"]))

    def _reload_crashed_view(self, view: QWebEngineView):
        if view is None:
            return
        pane = self._find_pane_for_view(view)
        if pane is not None:
            pane.hide_crash(view)
        view.reload()

    def _home_crashed_view(self, view: QWebEngineView):
        if view is None:
            return
        pane = self._find_pane_for_view(view)
        if pane is not None:
            pane.hide_crash(view)
        view.setUrl(self._new_tab_url())

    def _reject_pending_cert(self, view: QWebEngineView, suppress: bool = False):
        cert_err = self._pending_cert_errors.pop(view, None)
        if cert_err is not None:
            if suppress:
                self._suppress_fail_urls.setdefault(view, set()).add(cert_err.url().toString())
            cert_err.rejectCertificate()

    def _on_certificate_error(self, cert_err: QWebEngineCertificateError, view: QWebEngineView):
        if not cert_err.isMainFrame():
            cert_err.rejectCertificate()
            return
        failed_url = cert_err.url().toString()
        host = cert_err.url().host() or failed_url
        if view in self._suppress_fail_urls:
            self._suppress_fail_urls[view].discard(failed_url)
        overridable = cert_err.isOverridable()
        desc = (
            f"Не удалось проверить сертификат безопасности для «{host}». "
            "Злоумышленники могут попытаться перехватить ваши данные."
        )
        tech = f"Ошибка: {cert_err.description()} ({cert_err.type().name})\nАдрес: {failed_url}"
        if overridable:
            self._reject_pending_cert(view, suppress=True)
            cert_err.defer()
            self._pending_cert_errors[view] = cert_err
        else:
            cert_err.rejectCertificate()

        pane = self._find_pane_for_view(view)
        if pane is not None:
            pane.show_error(
                view,
                "Подключение не защищено",
                desc,
                tech,
                failed_url,
                True,
                overridable,
                view.history().canGoBack(),
                self.config.theme_mode,
                self.config.accent_color,
            )
        if view == self.current_view():
            self._is_loading = False
            self.progress_bar.setValue(0)
            self.progress_bar.setVisible(False)
            self.url_bar.setText(failed_url)
            self._update_security_pill("error")

    @staticmethod
    def _describe_loading_error(info: QWebEngineLoadingInfo) -> tuple[str, str, bool]:
        domain = info.errorDomain()
        code = info.errorCode()
        if domain == QWebEngineLoadingInfo.ErrorDomain.CertificateErrorDomain:
            return (
                "Подключение не защищено",
                "Сертификат сервера не прошёл проверку безопасности.",
                True,
            )
        if domain == QWebEngineLoadingInfo.ErrorDomain.DnsErrorDomain or code == -105:
            return (
                "Не удаётся найти сайт",
                "Сервер не найден. Проверьте адрес, DNS или подключение к сети.",
                False,
            )
        if domain == QWebEngineLoadingInfo.ErrorDomain.ConnectionErrorDomain:
            conn_msgs = {
                -106: ("Нет подключения к интернету", "Проверьте Wi-Fi, сетевой кабель или настройки прокси."),
                -102: ("Сервер отклонил подключение", "Удалённый сервер отказал в соединении или недоступен."),
                -118: ("Превышено время ожидания", "Сервер слишком долго не отвечает на запрос."),
                -7: ("Превышено время ожидания", "Сервер слишком долго не отвечает на запрос."),
                -101: ("Соединение сброшено", "Соединение с сервером было неожиданно разорвано."),
                -100: ("Соединение закрыто", "Сервер закрыл соединение до завершения ответа."),
                -109: ("Сеть недоступна", "Не удалось установить маршрут к указанному адресу."),
            }
            t, d = conn_msgs.get(code, ("Ошибка соединения", "Не удалось установить безопасное или стабильное соединение с сервером."))
            return (t, d, False)
        if domain in (
            QWebEngineLoadingInfo.ErrorDomain.HttpErrorDomain,
            QWebEngineLoadingInfo.ErrorDomain.HttpStatusCodeDomain,
        ):
            if code == 429:
                return (
                    "Слишком много запросов (429)",
                    "Сервер временно ограничил запросы (капча или лимит). Попробуйте другой поисковик или повторите позже.",
                    False,
                )
            return (
                "Ошибка ответа сервера",
                "Сервер вернул ошибку при загрузке запрошенной страницы.",
                False,
            )
        return ("Не удалось открыть страницу", "Во время загрузки страницы произошла ошибка.", False)

    def _on_loading_changed(self, info: QWebEngineLoadingInfo, view: QWebEngineView):
        status = info.status()
        url_str = info.url().toString()
        pane = self._find_pane_for_view(view)
        if status == QWebEngineLoadingInfo.LoadStatus.LoadStartedStatus:
            if pane is not None and pane.is_error_shown(view):
                pane.hide_error(view)
            return
        if status == QWebEngineLoadingInfo.LoadStatus.LoadSucceededStatus:
            self._pending_cert_errors.pop(view, None)
            if pane is not None and pane.is_error_shown(view):
                pane.hide_error(view)
            return
        if status != QWebEngineLoadingInfo.LoadStatus.LoadFailedStatus:
            return
        if info.isDownload() or info.errorCode() == -3:
            return
        suppressed = self._suppress_fail_urls.get(view)
        if suppressed and url_str in suppressed:
            suppressed.discard(url_str)
            return
        if view in self._pending_cert_errors:
            return

        title, desc, is_cert = self._describe_loading_error(info)
        is_google_err = self._is_google_serp_url(info.url()) or self._is_google_sorry_url(info.url())
        if (
            not is_cert
            and (
                is_google_err
                or (view.page() in self._zenit_queries and self._is_serp_url(info.url()))
            )
            and (
                view.page() in self._zenit_queries
                or (self.config.search_engine == "Zenit" and self._is_google_sorry_url(info.url()))
            )
        ):
            fb_q = (
                self._extract_serp_query(info.url())
                or self._extract_sorry_query(info.url())
                or self._zenit_queries.get(view.page(), "")
            )
            if fb_q:
                if (view.page(), fb_q) not in self._zenit_fallback_attempted:
                    self._zenit_fallback_attempted.add((view.page(), fb_q))
                    self._suppress_fail_urls.setdefault(view, set()).add(url_str)
                    view.setUrl(QUrl(zenit_backend_url(fb_q, "duckduckgo")))
                    return
                if (view.page(), fb_q, "local") not in self._zenit_fallback_attempted:
                    self._zenit_fallback_attempted.add((view.page(), fb_q, "local"))
                    self._suppress_fail_urls.setdefault(view, set()).add(url_str)
                    view.setUrl(self._local_search_url(fb_q))
                    return
        host = info.url().host() or url_str
        if host and not is_cert:
            desc = f"{desc}\nРесурс: {host}"
        tech = f"Код: {info.errorString() or 'ERROR'} ({info.errorCode()})\nАдрес: {url_str}"
        if pane is not None:
            pane.show_error(
                view,
                title,
                desc,
                tech,
                url_str,
                is_cert,
                False,
                view.history().canGoBack(),
                self.config.theme_mode,
                self.config.accent_color,
            )
        if view == self.current_view():
            self._is_loading = False
            self.progress_bar.setValue(0)
            self.progress_bar.setVisible(False)
            self.url_bar.setText(url_str)
            self._update_security_pill("error")

    def _retry_error_view(self, view: QWebEngineView, failed_url: str):
        if view is None:
            return
        self._reject_pending_cert(view, suppress=True)
        pane = self._find_pane_for_view(view)
        if pane is not None:
            pane.hide_error(view)
        if failed_url:
            view.setUrl(QUrl(failed_url))
        else:
            view.reload()

    def _back_error_view(self, view: QWebEngineView):
        if view is None:
            return
        self._reject_pending_cert(view, suppress=True)
        pane = self._find_pane_for_view(view)
        if pane is not None:
            pane.hide_error(view)
        if view.history().canGoBack():
            view.back()
        else:
            view.setUrl(self._new_tab_url())

    def _home_error_view(self, view: QWebEngineView):
        if view is None:
            return
        self._reject_pending_cert(view, suppress=True)
        pane = self._find_pane_for_view(view)
        if pane is not None:
            pane.hide_error(view)
        view.setUrl(self._new_tab_url())

    def _proceed_unsafe_error_view(self, view: QWebEngineView):
        if view is None:
            return
        cert_err = self._pending_cert_errors.pop(view, None)
        pane = self._find_pane_for_view(view)
        if pane is not None:
            pane.hide_error(view)
        if cert_err is not None and cert_err.isOverridable():
            cert_err.acceptCertificate()
            self._show_toast("Предупреждение: небезопасное подключение", "alert")

    def _on_load_started(self, view: QWebEngineView):
        self._zenit_injected_stage.pop(view.page(), None)
        if self._blocked_popups.pop(view.page(), None) is not None:
            self._refresh_popup_banner()
        pane = self._find_pane_for_view(view)
        if pane is not None and pane.is_crashed(view):
            pane.hide_crash(view)
        if view == self.current_view():
            self._is_loading = True
            p = build_m3_palette(self.config.theme_mode, self.config.accent_color)
            self.btn_reload.setIcon(load_m3_icon("close", p["on_surface"]))
            self.progress_bar.setVisible(True)
            self.progress_bar.setValue(12)

    def _on_load_progress(self, progress: int, view: QWebEngineView):
        if view == self.current_view():
            self.progress_bar.setVisible(True)
            self.progress_bar.setValue(progress)
        page = view.page()
        cur_url = view.url()
        if progress >= 35 and self._is_zenit_google_active(page, cur_url):
            stage = 2 if progress >= 75 else 1
            url_str = cur_url.toString()
            prev = self._zenit_injected_stage.get(page)
            if prev is None or prev[0] != url_str or prev[1] < stage:
                self._zenit_injected_stage[page] = (url_str, stage)
                live_q = self._extract_serp_query(cur_url) or self._zenit_queries.get(page, "")
                if live_q:
                    self._zenit_queries[page] = live_q
                self._inject_zenit_bar(view, live_q)

    def _on_load_finished(self, ok: bool, view: QWebEngineView):
        if ok:
            page = view.page()
            cur_url = view.url()
            if is_local_newtab_url(cur_url):
                self._zenit_queries.pop(page, None)
                self._push_newtab_data(view)
            elif is_local_search_url(cur_url):
                self._push_zenit_search_data(view)
            elif self._is_zenit_google_active(page, cur_url) or (
                page in self._zenit_queries and self._is_serp_url(cur_url)
            ):
                live_q = self._extract_serp_query(cur_url) or self._zenit_queries.get(page, "")
                if live_q:
                    self._zenit_queries[page] = live_q
                self._inject_zenit_bar(view, live_q)
            else:
                self._zenit_queries.pop(page, None)
            if not is_local_newtab_url(cur_url) and not is_local_search_url(cur_url) and not self.incognito:
                self.history_mgr.add(view.title(), cur_url.toString())
                if cur_url.scheme() in ("http", "https") and hasattr(self, "stats_mgr"):
                    self.stats_mgr.record_page(cur_url.host())
            if cur_url.scheme() in ("http", "https"):
                self._apply_domain_rule_to_view(view)
                if not self.incognito and getattr(self.config, "password_autofill", True):
                    self._inject_password_helper(view)
        if view == self.current_view():
            pane = self._find_pane_for_view(view)
            if pane is not None and pane.is_internal():
                return
            self._is_loading = False
            p = build_m3_palette(self.config.theme_mode, self.config.accent_color)
            self.btn_reload.setIcon(load_m3_icon("refresh", p["on_surface"]))
            self.progress_bar.setValue(0)
            self.progress_bar.setVisible(False)
            self._update_nav_buttons(view)
            self._update_bookmark_star()

    def _effective_adblock_whitelist(self, cfg: BrowserConfig | None = None) -> list[str]:
        base = list((cfg or self.config).adblock_whitelist)
        if hasattr(self, "domain_rules"):
            for dom, rule in self.domain_rules.list_rules().items():
                if rule.get("adblock") == "allow" and dom not in base:
                    base.append(dom.lstrip("*."))
        return base

    def _apply_domain_rule_to_view(self, view: QWebEngineView):
        if not hasattr(self, "domain_rules") or view is None:
            return
        host = view.url().host()
        rule = self.domain_rules.match(host)
        page = view.page()
        if rule is None:
            page.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
            return
        page.settings().setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptEnabled,
            bool(rule.get("js_enabled", True)),
        )
        zoom = float(rule.get("zoom", 1.0))
        if abs(view.zoomFactor() - zoom) > 0.01:
            view.setZoomFactor(zoom)
            if view == self.current_view():
                self._update_zoom_badge(zoom)
        dark_mode = rule.get("dark_mode", "default")
        if dark_mode == "force":
            page.runJavaScript(
                "document.documentElement.style.filter='invert(0.92) hue-rotate(180deg)';"
                "document.documentElement.style.background='#111';"
            )
        elif dark_mode == "off":
            page.runJavaScript("document.documentElement.style.filter='';")

    def _inject_password_helper(self, view: QWebEngineView):
        if (
            self.incognito
            or not getattr(self.config, "password_autofill", True)
            or not hasattr(self, "password_mgr")
            or view is None
        ):
            return
        if view.url().scheme().lower() != "https":
            return
        qwc_js = _get_qwebchannel_js()
        hook_js = """
(function() {
  if (window.__aveorPwHooked) return;
  window.__aveorPwHooked = true;
  let bridgeObj = null;
  if (typeof QWebChannel === 'function' && typeof qt !== 'undefined' && qt.webChannelTransport) {
    new QWebChannel(qt.webChannelTransport, function(channel) {
      bridgeObj = channel.objects.aveorPwBridge || null;
    });
  }
  document.addEventListener('submit', function(ev) {
    if (location.protocol !== 'https:') return;
    const form = ev.target;
    if (!form || !form.querySelector) return;
    const pw = form.querySelector('input[type="password"]');
    if (!pw || !pw.value) return;
    const userField = form.querySelector('input[type="email"],input[type="text"],input[name*="user" i],input[name*="login" i],input[name*="mail" i]');
    const u = userField ? (userField.value || '').trim() : '';
    if (!u || !bridgeObj) return;
    bridgeObj.submitPassword(u, pw.value);
  }, true);
})();
"""
        view.page().runJavaScript(qwc_js + "\n" + hook_js, QWebEngineScript.ScriptWorldId.UserWorld)

    def on_password_submitted_from_page(self, source_page: QWebEnginePage, username: str, password: str):
        if self.incognito or not hasattr(self, "password_banner") or source_page is None:
            return
        origin_key = normalize_https_origin(source_page.url().toString())
        if origin_key is None:
            return
        dom = origin_key[1]
        canon_origin = format_https_origin(origin_key)
        user = (username or "").strip()
        pw = password or ""
        if not dom or not user or not pw:
            return
        for existing in self.password_mgr.match_origin(canon_origin):
            if existing.get("username") == user and existing.get("password") == pw:
                return
        self._pending_pw_origin = canon_origin
        self.password_banner.show_prompt(dom, user, pw, self.config.theme_mode, self.config.accent_color)

    def on_password_submitted(self, raw_json: str, source_page: QWebEnginePage):
        if self.incognito or not hasattr(self, "password_banner") or source_page is None:
            return
        try:
            data = json.loads(raw_json)
        except Exception:
            return
        if not isinstance(data, dict):
            return
        self.on_password_submitted_from_page(source_page, str(data.get("username") or ""), str(data.get("password") or ""))

    def _save_submitted_password(self, domain: str, username: str, password: str):
        try:
            origin = getattr(self, "_pending_pw_origin", "")
            self._pending_pw_origin = ""
            self.password_mgr.add_or_update(domain, username, password, origin=origin)
            self._update_password_button()
            self._show_toast(f"Пароль для {domain} сохранён", "lock")
        except Exception as exc:
            self._show_toast(f"Ошибка сохранения пароля: {exc}", "alert")

    def _notify_startup_data_warnings(self):
        warnings = getattr(self, "_startup_data_warnings", None)
        if not warnings:
            return
        self._startup_data_warnings = []
        for msg in warnings:
            self._show_toast(msg, "alert")

    def _check_scheduled_sites(self):
        if not hasattr(self, "scheduler"):
            return
        self.scheduler.load()
        for task in self.scheduler.due_tasks():
            url = task.get("url", "")
            if url:
                self.add_new_tab(QUrl.fromUserInput(url), label=task.get("title") or "Расписание", switch=True)
                self._show_toast(f"По расписанию: {task.get('title') or url}", "spark")

    def run_automation_macro(self, macro: dict):
        view = self.current_view()
        if view is None or not macro:
            return
        target = (macro.get("target_url") or "").strip()
        steps = macro.get("steps") or []
        js = AutomationManager.build_steps_js(steps)
        if target and not view.url().toString().startswith(target):
            def _after_load(ok: bool):
                try:
                    view.loadFinished.disconnect(_after_load)
                except (RuntimeError, TypeError):
                    pass
                if ok:
                    view.page().runJavaScript(js)
            view.loadFinished.connect(_after_load)
            view.setUrl(QUrl.fromUserInput(target))
        else:
            view.page().runJavaScript(js)
        self._show_toast(f"Сценарий запущен: {macro.get('name', '')}", "play")

    def _apply_ui_builder_and_locale(self, cfg: BrowserConfig):
        lang = getattr(cfg, "language", "ru")
        if hasattr(self, "url_bar"):
            self.url_bar.setPlaceholderText(tr("search_placeholder", lang))
        if hasattr(self, "btn_new_tab_side"):
            self.btn_new_tab_side.setText("" if cfg.sidebar_compact else f" {tr('new_tab', lang)}")
        if hasattr(self, "lbl_tabs"):
            self.lbl_tabs.setText(tr("tabs_title", lang))
        if hasattr(self, "lbl_ws_header"):
            self.lbl_ws_header.setText(tr("workspace_title", lang))
        if hasattr(self, "btn_back"):
            self.btn_sidebar.setToolTip(f"{tr('sidebar_toggle', lang)} (Ctrl+B)")
            self.btn_back.setToolTip(f"{tr('back', lang)} (Alt+Left)")
            self.btn_forward.setToolTip(f"{tr('forward', lang)} (Alt+Right)")
            self.btn_reload.setToolTip(f"{tr('reload', lang)} (F5)")
            self.btn_home.setToolTip(tr("home", lang))
            self.btn_new_tab_top.setToolTip(f"{tr('new_tab', lang)} (Ctrl+T)")
            self.btn_split.setToolTip(f"{tr('split_view', lang)} (Ctrl+Alt+S)")
            self.btn_palette.setToolTip(f"{tr('command_palette', lang)} (Ctrl+K)")
            self.btn_shot.setToolTip(f"{tr('screenshot', lang)} (Ctrl+Shift+S)")
            self.btn_drawer.setToolTip(tr("notes_panel", lang))
            self.btn_downloads.setToolTip(f"{tr('downloads', lang)} (Ctrl+J)")
            self.btn_extensions.setToolTip(tr("extensions", lang))
            self.btn_settings.setToolTip(f"{tr('settings', lang)} (Ctrl+,)")
            self.btn_menu.setToolTip(tr("menu", lang))

        if hasattr(self, "settings_overlay") and isinstance(
            getattr(self.settings_overlay, "settings_widget", None), SettingsPageWidget
        ):
            self.settings_overlay.settings_widget.retranslate_ui(lang)

        # Sidebar left / right placement
        pos = getattr(cfg, "sidebar_position", "left")
        if hasattr(self, "body_layout") and hasattr(self, "sidebar"):
            idx = self.body_layout.indexOf(self.sidebar)
            want_idx = 0 if pos == "left" else 1
            if idx != -1 and idx != want_idx:
                self.body_layout.removeWidget(self.sidebar)
                self.body_layout.insertWidget(want_idx, self.sidebar)

        # Toolbar button order and visibility
        btn_map = {
            "back": getattr(self, "btn_back", None),
            "forward": getattr(self, "btn_forward", None),
            "reload": getattr(self, "btn_reload", None),
            "home": getattr(self, "btn_home", None),
            "new_tab": getattr(self, "btn_new_tab_top", None),
            "split": getattr(self, "btn_split", None),
            "palette": getattr(self, "btn_palette", None),
            "screenshot": getattr(self, "btn_shot", None),
            "notes": getattr(self, "btn_drawer", None),
            "downloads": getattr(self, "btn_downloads", None),
            "extensions": getattr(self, "btn_extensions", None),
            "settings": getattr(self, "btn_settings", None),
            "menu": getattr(self, "btn_menu", None),
        }
        order = list(getattr(cfg, "toolbar_buttons", list(btn_map.keys())))
        enabled = set(order)
        left_keys = {"back", "forward", "reload", "home"}
        if hasattr(self, "nav_row") and hasattr(self, "omnibox"):
            while self.nav_row.count():
                self.nav_row.takeAt(0)
            if self.btn_sidebar is not None:
                self.nav_row.addWidget(self.btn_sidebar)
            ordered_all = [k for k in order if k in btn_map] + [k for k in btn_map if k not in order]
            for k in ordered_all:
                if k in left_keys and btn_map[k] is not None:
                    self.nav_row.addWidget(btn_map[k])
            self.nav_row.addSpacing(8)
            self.nav_row.addWidget(self.omnibox, 1)
            self.nav_row.addSpacing(8)
            for k in ordered_all:
                if k not in left_keys and btn_map[k] is not None:
                    self.nav_row.addWidget(btn_map[k])
            if hasattr(self, "top_bar_divider"):
                self.nav_row.addWidget(self.top_bar_divider)
            if cfg.tab_layout == "vertical":
                for win_w in (
                    getattr(self, "lbl_incognito", None),
                    getattr(self, "btn_win_min", None),
                    getattr(self, "btn_win_max", None),
                    getattr(self, "btn_win_close", None),
                ):
                    if win_w is not None:
                        self.nav_row.addWidget(win_w)
        for key, widget in btn_map.items():
            if widget is not None:
                widget.setVisible(key in enabled)

    def _update_nav_buttons(self, view: QWebEngineView):
        history = view.history()
        self.btn_back.setEnabled(history.canGoBack())
        self.btn_forward.setEnabled(history.canGoForward())

    def _on_fullscreen_requested(self, request):
        request.accept()
        is_vert = self.config.tab_layout == "vertical"
        if request.toggleOn():
            self.title_header.hide()
            self.top_bar.hide()
            self.bookmarks_bar.hide()
            self.sidebar.hide()
            self.showFullScreen()
        else:
            self.title_header.setVisible(not is_vert)
            self.top_bar.show()
            self.bookmarks_bar.setVisible(self.config.show_bookmarks_bar)
            if is_vert and self.config.sidebar_visible:
                self.sidebar.show()
            self.showNormal()

    def _handle_download(self, download):
        suggested = download.suggestedFileName()
        downloads_dir = str(Path.home() / "Downloads" / suggested)
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить файл", downloads_dir)
        if path:
            file_path = Path(path)
            download.setDownloadDirectory(str(file_path.parent))
            download.setDownloadFileName(file_path.name)
            download.accept()
            self.downloads_dlg.add_download(download, file_path)
            self._open_downloads()
        else:
            download.cancel()


INSTANCE_NAME = "aveor-browser-" + os.environ.get("USERNAME", "user")


def send_to_running(url: str) -> bool:
    """Передать ссылку уже запущенному браузеру."""
    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_NAME)
    if not sock.waitForConnected(150):
        return False
    sock.write((url + "\n").encode("utf-8"))
    sock.waitForBytesWritten(800)
    sock.disconnectFromServer()
    return True


def listen_for_links(window: "BrowserWindow") -> QLocalServer:
    server = QLocalServer(window)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)

    def accept():
        sock = server.nextPendingConnection()

        def read():
            if not sock.canReadLine():
                return
            url = bytes(sock.readLine()).decode("utf-8", "ignore").strip()
            if url:
                parsed = QUrl.fromUserInput(url)
                if parsed.isValid() and parsed.scheme().lower() in ("http", "https", "file"):
                    window.add_new_tab(parsed, label="Вкладка")
            if window.isMinimized():
                window.showNormal()
            window.raise_()
            window.activateWindow()

        sock.readyRead.connect(read)
        sock.disconnected.connect(sock.deleteLater)
        read()

    server.newConnection.connect(accept)
    QLocalServer.removeServer(INSTANCE_NAME)
    server.listen(INSTANCE_NAME)
    return server


def _build_chromium_flags(cfg: BrowserConfig, safe_mode: bool = False, no_sandbox: bool = False) -> str:
    flags = ["--autoplay-policy=no-user-gesture-required"]
    if safe_mode:
        flags.extend([
            "--disable-gpu",
            "--disable-gpu-compositing",
            "--disable-d3d11",
            "--num-raster-threads=1",
        ])
    elif not cfg.hardware_acceleration:
        flags.extend(["--disable-gpu", "--disable-gpu-compositing", "--num-raster-threads=1"])
    elif cfg.performance_mode == "eco":
        flags.extend(["--renderer-process-limit=2", "--num-raster-threads=1"])
    if no_sandbox:
        flags.append("--no-sandbox")
    if cfg.proxy_enabled and cfg.proxy.strip():
        flags.append(f"--proxy-server={cfg.proxy.strip()}")
    return " ".join(flags)


def _append_startup_log(text: str):
    try:
        app_config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        log_path = app_config.DATA_DIR / "startup.log"
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {text.rstrip()}\n")
    except OSError:
        pass


def _parse_startup_args(argv: list[str]) -> tuple[list[str], bool, bool]:
    """Parse CLI arguments safely, isolating --untrusted-args from trusted flags."""
    args = argv[1:]
    if "--untrusted-args" in args:
        idx = args.index("--untrusted-args")
        trusted = args[:idx]
        untrusted = args[idx + 1 :]
        safe_mode = "--safe-mode" in trusted
        force_no_sandbox = "--no-sandbox" in trusted
        cli_args: list[str] = []
        if len(untrusted) == 1:
            raw_target = untrusted[0].strip()
            parsed = QUrl(raw_target)
            if not parsed.scheme() and os.path.exists(raw_target):
                parsed = QUrl.fromLocalFile(os.path.abspath(raw_target))
            if parsed.isValid() and parsed.scheme().lower() in ("http", "https", "file"):
                cli_args = [parsed.toString()]
        return cli_args, safe_mode, force_no_sandbox

    cli_args = [a for a in args if not a.startswith("--")]
    safe_mode = "--safe-mode" in args
    force_no_sandbox = "--no-sandbox" in args
    return cli_args, safe_mode, force_no_sandbox


def main():
    cli_args, safe_mode, force_no_sandbox = _parse_startup_args(sys.argv)

    app_config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    pending_marker = app_config.DATA_DIR / ".startup_pending"
    if pending_marker.exists() and not safe_mode:
        safe_mode = True
        _append_startup_log("Detected previous unclean startup; switching to software safe mode.")

    _append_startup_log(f"Startup mode: {'safe mode' if safe_mode else 'normal'}")

    is_first = BrowserConfig.is_first_run()
    cfg = BrowserConfig.load()

    if safe_mode:
        os.environ["QT_OPENGL"] = "software"
    if force_no_sandbox:
        os.environ["QTWEBENGINE_DISABLE_SANDBOX"] = "1"

    os.environ.setdefault(
        "QTWEBENGINE_CHROMIUM_FLAGS",
        _build_chromium_flags(cfg, safe_mode=safe_mode, no_sandbox=force_no_sandbox),
    )
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Aveor Browser")
    if send_to_running(cli_args[0] if cli_args else ""):
        return

    def _on_unhandled_exc(exc_type, exc_val, exc_tb):
        err_text = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
        _append_startup_log(err_text)
        try:
            QMessageBox.critical(
                None,
                "Aveor Browser — Ошибка запуска",
                f"Произошла непредвиденная ошибка.\nЛог сохранён в:\n{app_config.DATA_DIR / 'startup.log'}\n\n{exc_val}",
            )
        except Exception:
            pass
        sys.__excepthook__(exc_type, exc_val, exc_tb)

    sys.excepthook = _on_unhandled_exc

    app_ico = _build_app_icon()
    if not app_ico.isNull():
        app.setWindowIcon(app_ico)
    app.setFont(QFont(load_app_font(), cfg.font_size))
    apply_pending_profile_reset(PROFILE_DIR, ALLOWED_PROFILE_ROOT)

    try:
        pending_marker.write_text("starting", encoding="utf-8")
    except OSError:
        pass

    start_url = cli_args[0] if cli_args else None
    window = BrowserWindow(
        start_url=start_url,
        first_run=(start_url is None and is_first),
        no_sandbox=force_no_sandbox,
    )
    window.show()
    QTimer.singleShot(2500, lambda: pending_marker.unlink(missing_ok=True))
    listen_for_links(window)
    rc = app.exec()
    pending_marker.unlink(missing_ok=True)
    sys.exit(rc)


if __name__ == "__main__":
    main()
