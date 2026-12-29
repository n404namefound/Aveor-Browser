"""Заморозка фоновых вкладок, прокси из настроек, быстрый поиск и Chrome Web Store."""
import re
import shutil
import tempfile
import time
from pathlib import Path
from urllib.parse import quote_plus

from PySide6.QtCore import QEvent, QObject, QTimer, QUrl, QUrlQuery
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkReply, QNetworkRequest
from PySide6.QtWebEngineCore import QWebEnginePage, qWebEngineChromiumVersion
from PySide6.QtWidgets import QPushButton

from chrome_extensions import confirm_chrome_extension_install, crx_to_zip, enable_extensions

STORE = re.compile(r"^https://chromewebstore\.google\.com/detail/(?:[^/]+/)?([a-p]{32})")


class Addons(QObject):
    """Background tab memory freezer, proxy controller, search helpers, and Web Store button."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.hidden_since: dict[QWebEnginePage, float] = {}
        self._redirected_urls: dict[QWebEnginePage, tuple[str, float]] = {}
        self.ext_id: str | None = None
        self.net = QNetworkAccessManager(self)
        get = getattr(window.profile, "extensionManager", None)
        self.manager = None if get is None or window.incognito else get()

        self.button = QPushButton("Установить расширение", window)
        self.button.setObjectName("TonalButton")
        self.button.clicked.connect(self.download)
        self.button.hide()
        if self.manager:
            self.manager.installFinished.connect(self.installed)

        window.installEventFilter(self)
        self.apply_proxy()

        QShortcut(QKeySequence("Ctrl+Shift+G"), window, self.search_google)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self.tick)
        self._timer.start(1000)

    def eventFilter(self, obj, event):
        if obj is self.window and event.type() == QEvent.Type.Resize and self.button.isVisible():
            self._reposition_store_button()
        return super().eventFilter(obj, event)

    def forget_page(self, page: QWebEnginePage | None):
        if page is not None:
            self.hidden_since.pop(page, None)
            self._redirected_urls.pop(page, None)
            if hasattr(self.window, "_zenit_queries"):
                self.window._zenit_queries.pop(page, None)

    def apply_proxy(self):
        """Apply proxy settings configured in Settings without toolbar clutter."""
        cfg = self.window.config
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

    def redirect_yandex(self):
        view = self.window.current_view()
        if view is None or not self.window.config.yandex_to_google:
            return
        url = view.url()
        page = view.page()
        if (
            page in getattr(self.window, "_zenit_queries", {})
            and getattr(self.window.config, "zenit_backend", "auto") == "auto"
        ):
            return
        if url.host().endswith(("yandex.ru", "ya.ru", "yandex.com")) and url.path().startswith("/search"):
            url_str = url.toString()
            now = time.monotonic()
            prev = self._redirected_urls.get(page)
            if prev and prev[0] == url_str and now - prev[1] < 5.0:
                return
            text = QUrlQuery(url).queryItemValue("text")
            if text:
                self._redirected_urls[page] = (url_str, now)
                view.load(QUrl("https://www.google.com/search?q=" + quote_plus(text)))

    def _reposition_store_button(self):
        self.button.adjustSize()
        self.button.move(
            self.window.width() - self.button.width() - 24,
            self.window.height() - self.button.height() - 24,
        )
        self.button.raise_()

    def tick(self):
        self.redirect_yandex()
        self.freeze_background()
        view = self.window.current_view()
        match = STORE.match(view.url().toString()) if view and self.manager else None
        ext_id = match[1] if match else None
        if ext_id != self.ext_id:
            self.ext_id = ext_id
            self.reset_button()
        self.button.setVisible(ext_id is not None)
        if ext_id:
            self._reposition_store_button()

    def freeze_background(self):
        delay = int(getattr(self.window.config, "tab_sleep_seconds", 20))
        if delay <= 0:
            self.hidden_since.clear()
            return
        if getattr(self.window.config, "performance_mode", "balanced") == "eco":
            delay = max(5, delay // 2)

        now = time.monotonic()
        stack = self.window.stack
        alive_pages: set[QWebEnginePage] = set()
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
                    continue
                since = self.hidden_since.setdefault(page, now)
                if (
                    now - since > delay
                    and page.lifecycleState() == QWebEnginePage.LifecycleState.Active
                    and page.recommendedState() != QWebEnginePage.LifecycleState.Active
                ):
                    page.setLifecycleState(QWebEnginePage.LifecycleState.Frozen)

        for stale in list(self.hidden_since):
            if stale not in alive_pages:
                self.hidden_since.pop(stale, None)

    def reset_button(self, text="Установить расширение"):
        self.button.setText(text)
        self.button.setEnabled(True)

    def download(self):
        self.button.setText("Скачиваю…")
        self.button.setEnabled(False)
        version = qWebEngineChromiumVersion()
        url = (
            "https://clients2.google.com/service/update2/crx?response=redirect"
            f"&prodversion={version}&acceptformat=crx3&x=id%3D{self.ext_id}%26uc"
        )
        reply = self.net.get(QNetworkRequest(QUrl(url)))
        reply.finished.connect(lambda: self.downloaded(reply))

    def downloaded(self, reply):
        data = bytes(reply.readAll())
        reply.deleteLater()
        if reply.error() != QNetworkReply.NetworkError.NoError or data[:4] != b"Cr24":
            self.reset_button("Не скачалось, ещё раз?")
            return
        tmp_dir = Path(tempfile.mkdtemp(prefix="aveor_crx_"))
        try:
            path = tmp_dir / "store.crx"
            path.write_bytes(data)
            zip_path = crx_to_zip(path)
            if not confirm_chrome_extension_install(self.window, zip_path):
                self.reset_button("Отменено")
                return
            self.manager.installExtension(str(zip_path))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def installed(self, info):
        if info is not None and info.isInstalled():
            self.button.setText("Установлено ✓")
            QTimer.singleShot(500, lambda: enable_extensions(self.window.profile))
        else:
            self.reset_button("Не установилось, ещё раз?")
