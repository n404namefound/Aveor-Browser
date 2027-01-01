"""Заморозка фоновых вкладок, прокси из настроек и быстрый поиск в Google."""
import time
from urllib.parse import quote_plus

from PySide6.QtCore import QObject, QTimer, QUrl, QUrlQuery
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtNetwork import QNetworkProxy

import config as app_config
from engine import CefWebPage, EngineLifecycleState


class Addons(QObject):
    """Background tab memory freezer, runtime proxy controller, and search helper."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.hidden_since: dict[CefWebPage, float] = {}
        self._redirected_urls: dict[CefWebPage, tuple[str, float]] = {}
        self.apply_proxy()

        QShortcut(QKeySequence("Ctrl+Shift+G"), window, self.search_google)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self.tick)
        self._timer.start(1000)

    def forget_page(self, page: CefWebPage | None):
        if page is not None:
            self.hidden_since.pop(page, None)
            self._redirected_urls.pop(page, None)
            if hasattr(self.window, "_zenit_queries"):
                self.window._zenit_queries.pop(page, None)

    def cleanup(self):
        """Stop timers cleanly when owning BrowserWindow closes."""
        if hasattr(self, "_timer") and self._timer is not None:
            self._timer.stop()
        self.hidden_since.clear()
        self._redirected_urls.clear()

    def apply_proxy(self):
        """Apply proxy settings configured in Settings without toolbar clutter."""
        cfg = self.window.config
        app_config.set_runtime_proxy(cfg.proxy_enabled, cfg.proxy)
        if not cfg.proxy_enabled:
            QNetworkProxy.setApplicationProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
            return
        raw = cfg.proxy.strip()
        address = QUrl(raw if "://" in raw else f"http://{raw}") if raw else QUrl()
        if not address.host() or address.port() <= 0:
            QNetworkProxy.setApplicationProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
            return
        kind = (
            QNetworkProxy.ProxyType.Socks5Proxy
            if address.scheme().lower().startswith("socks")
            else QNetworkProxy.ProxyType.HttpProxy
        )
        proxy = QNetworkProxy(
            kind, address.host(), address.port(), address.userName(), address.password()
        )
        QNetworkProxy.setApplicationProxy(proxy)

    def search_google(self):
        """Открыть текущий поисковый запрос в Google."""
        view = self.window.current_view()
        if view is None:
            return
        query = QUrlQuery(view.url())
        text = query.queryItemValue("q") or query.queryItemValue("text")
        if text:
            view.load(QUrl("https://www.google.com/search?q=" + quote_plus(text)))

    def tick(self):
        self.freeze_background()

    def freeze_background(self):
        delay = int(getattr(self.window.config, "tab_sleep_seconds", 20))
        if delay <= 0:
            self.hidden_since.clear()
            return
        if getattr(self.window.config, "performance_mode", "balanced") == "eco":
            delay = max(5, delay // 2)

        now = time.monotonic()
        stack = self.window.stack
        alive_pages: set[CefWebPage] = set()
        for i in range(stack.count()):
            pane = stack.widget(i)
            if getattr(pane, "is_internal", lambda: False)():
                continue
            for view in (getattr(pane, "primary_view", None), getattr(pane, "secondary_view", None)):
                if view is None:
                    continue
                page = view.page()
                alive_pages.add(page)
                if page.isVisible():
                    self.hidden_since.pop(page, None)
                    if page.lifecycleState() != EngineLifecycleState.Active:
                        page.setLifecycleState(EngineLifecycleState.Active)
                    continue
                since = self.hidden_since.setdefault(page, now)
                if (
                    now - since > delay
                    and page.lifecycleState() == EngineLifecycleState.Active
                    and page.recommendedState() != EngineLifecycleState.Active
                ):
                    page.setLifecycleState(EngineLifecycleState.Frozen)

        for stale in list(self.hidden_since):
            if stale not in alive_pages:
                self.hidden_since.pop(stale, None)
