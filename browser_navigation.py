"""URL navigation, Zenit search integration, page loading, and error/certificate handling."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, quote_plus

from PySide6.QtCore import QUrl
from PySide6.QtGui import QIcon

import config as app_config
from config import NEWTAB_WALLPAPERS, SEARCH_ENGINES
from engine import (
    CefWebPage,
    CefWebView,
    EngineErrorDomain,
    EngineLoadStatus,
    EngineRenderProcessTerminationStatus,
)
from extensions import ScriptSpec
from theme import build_m3_palette, load_m3_icon
from widgets import TabPaneContainer, ZenTabRow
from zenit_search import (
    build_local_payload,
    build_zenit_google_page_js,
    build_zenit_overlay_js,
    zenit_backend_url,
)

NEWTAB_HTML = app_config.BASE_DIR / "newtab.html"
SEARCH_HTML = app_config.BASE_DIR / "search.html"
_NEWTAB_RESOLVED = NEWTAB_HTML.resolve()
_SEARCH_RESOLVED = SEARCH_HTML.resolve()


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



class BrowserNavigationMixin:
    """Mixin providing URL navigation, Zenit SERP integration, and load/error handlers."""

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
        if backend == "duckduckgo":
            return QUrl(zenit_backend_url(query, "duckduckgo"))
        return QUrl(zenit_backend_url(query, "google"))

    def _search_url(self, query: str, page: CefWebPage | None = None) -> QUrl:
        backend = getattr(self.config, "zenit_backend", "auto")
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
            for d in ("google.com", "google.ru", "duckduckgo.com")
        )

    def _is_zenit_google_active(self, page: CefWebPage, url: QUrl) -> bool:
        if not self._is_google_serp_url(url):
            return False
        if page in self._zenit_queries:
            return True
        return (
            self.config.search_engine == "Zenit"
            and getattr(self.config, "zenit_backend", "auto") in ("auto", "google")
        )

    def _inject_zenit_bar(self, view: CefWebView, query: str):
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
        view.page().runJavaScript(js, ScriptSpec.ScriptWorldId.ApplicationWorld)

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


    def handle_aveor_action(self, url: QUrl, source_page: CefWebPage | None = None):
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

    def _push_newtab_data(self, view: CefWebView):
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

    def _push_zenit_search_data(self, view: CefWebView):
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
        from browser import ZenitSearchWorker

        # Leave worker unparented so closing the window cannot destroy a running QThread.
        worker = ZenitSearchWorker(q, None)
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
        if view is None:
            return
        if self._is_loading:
            view.stop()
        else:
            view.reload()

    def _on_url_changed(self, url: QUrl, view: CefWebView):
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

    def _on_title_changed(self, title: str, view: CefWebView):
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

    def _on_icon_changed(self, icon: QIcon, view: CefWebView):
        idx = self._find_pane_index_for_view(view)
        if idx == -1:
            return
        self.h_tab_strip.set_tab_icon(idx, icon)
        item = self.v_tab_list.item(idx)
        if item is not None:
            w = self.v_tab_list.itemWidget(item)
            if isinstance(w, ZenTabRow):
                w.set_favicon(icon)

    def _find_pane_for_view(self, view: CefWebView) -> TabPaneContainer | None:
        for i in range(self.stack.count()):
            pane = self.stack.widget(i)
            if isinstance(pane, TabPaneContainer) and (
                pane.primary_view is view or pane.secondary_view is view
            ):
                return pane
        return None

    def _on_render_process_terminated(
        self,
        status,
        exit_code: int,
        view: CefWebView,
    ):
        status_name = getattr(status, "name", "")
        if status_name == EngineRenderProcessTerminationStatus.NormalTerminationStatus.name:
            return
        reason_map = {
            EngineRenderProcessTerminationStatus.AbnormalTerminationStatus.name: "Процесс вкладки завершился некорректно",
            EngineRenderProcessTerminationStatus.CrashedTerminationStatus.name: "Процесс вкладки аварийно завершился",
            EngineRenderProcessTerminationStatus.KilledTerminationStatus.name: "Процесс вкладки был принудительно остановлен",
        }
        reason = reason_map.get(status_name, "Вкладка потеряла связь с процессом отрисовки")
        pane = self._find_pane_for_view(view)
        if pane is not None:
            pane.show_crash(view, reason, exit_code, self.config.theme_mode, self.config.accent_color)
        if view == self.current_view():
            self._is_loading = False
            self.progress_bar.setValue(0)
            self.progress_bar.setVisible(False)
            p = build_m3_palette(self.config.theme_mode, self.config.accent_color)
            self.btn_reload.setIcon(load_m3_icon("refresh", p["on_surface"]))

    def _reload_crashed_view(self, view: CefWebView):
        if view is None:
            return
        pane = self._find_pane_for_view(view)
        if pane is not None:
            pane.hide_crash(view)
        view.reload()

    def _home_crashed_view(self, view: CefWebView):
        if view is None:
            return
        pane = self._find_pane_for_view(view)
        if pane is not None:
            pane.hide_crash(view)
        view.setUrl(self._new_tab_url())

    def _reject_pending_cert(self, view: CefWebView, suppress: bool = False):
        cert_err = self._pending_cert_errors.pop(view, None)
        if cert_err is not None:
            if suppress:
                self._suppress_fail_urls.setdefault(view, set()).add(cert_err.url().toString())
            cert_err.rejectCertificate()

    def _on_certificate_error(self, cert_err, view: CefWebView):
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
    def _describe_loading_error(info) -> tuple[str, str, bool]:
        domain = info.errorDomain()
        dom_name = getattr(domain, "name", "")
        code = info.errorCode()
        if dom_name == EngineErrorDomain.CertificateErrorDomain.name:
            return (
                "Подключение не защищено",
                "Сертификат сервера не прошёл проверку безопасности.",
                True,
            )
        if dom_name == EngineErrorDomain.DnsErrorDomain.name or code == -105:
            return (
                "Не удаётся найти сайт",
                "Сервер не найден. Проверьте адрес, DNS или подключение к сети.",
                False,
            )
        if dom_name == EngineErrorDomain.ConnectionErrorDomain.name:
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
        if dom_name in (
            EngineErrorDomain.HttpErrorDomain.name,
            EngineErrorDomain.HttpStatusCodeDomain.name,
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

    def _on_loading_changed(self, info, view: CefWebView):
        status = info.status()
        status_name = getattr(status, "name", "")
        url_str = info.url().toString()
        pane = self._find_pane_for_view(view)
        if status_name == EngineLoadStatus.LoadStartedStatus.name:
            if pane is not None and pane.is_error_shown(view):
                pane.hide_error(view)
            return
        if status_name == EngineLoadStatus.LoadSucceededStatus.name:
            self._pending_cert_errors.pop(view, None)
            if pane is not None and pane.is_error_shown(view):
                pane.hide_error(view)
            return
        if status_name != EngineLoadStatus.LoadFailedStatus.name:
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
            if self._try_zenit_serp_fallback(view, info.url()):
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

    def _retry_error_view(self, view: CefWebView, failed_url: str):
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

    def _back_error_view(self, view: CefWebView):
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

    def _home_error_view(self, view: CefWebView):
        if view is None:
            return
        self._reject_pending_cert(view, suppress=True)
        pane = self._find_pane_for_view(view)
        if pane is not None:
            pane.hide_error(view)
        view.setUrl(self._new_tab_url())

    def _proceed_unsafe_error_view(self, view: CefWebView):
        if view is None:
            return
        cert_err = self._pending_cert_errors.pop(view, None)
        pane = self._find_pane_for_view(view)
        if pane is not None:
            pane.hide_error(view)
        if cert_err is not None and cert_err.isOverridable():
            cert_err.acceptCertificate()
            self._show_toast("Предупреждение: небезопасное подключение", "alert")

    def _try_zenit_serp_fallback(self, view: CefWebView, url: QUrl) -> bool:
        """Switch Zenit search to DuckDuckGo or local search when Google errors or shows /sorry."""
        page = view.page()
        url_str = url.toString()
        fb_q = (
            self._extract_serp_query(url)
            or self._extract_sorry_query(url)
            or self._zenit_queries.get(page, "")
        )
        if not fb_q:
            return False
        if (page, fb_q) not in self._zenit_fallback_attempted:
            self._zenit_fallback_attempted.add((page, fb_q))
            self._suppress_fail_urls.setdefault(view, set()).add(url_str)
            view.setUrl(QUrl(zenit_backend_url(fb_q, "duckduckgo")))
            return True
        if (page, fb_q, "local") not in self._zenit_fallback_attempted:
            self._zenit_fallback_attempted.add((page, fb_q, "local"))
            self._suppress_fail_urls.setdefault(view, set()).add(url_str)
            view.setUrl(self._local_search_url(fb_q))
            return True
        return False

    def _on_load_started(self, view: CefWebView):
        self._zenit_injected_stage.pop(view.page(), None)
        if self._blocked_popups.pop(view.page(), None) is not None:
            self._refresh_popup_banner()
        pane = self._find_pane_for_view(view)
        if pane is not None:
            if pane.is_crashed(view):
                pane.hide_crash(view)
            if pane.is_error_shown(view):
                pane.hide_error(view)
        if view == self.current_view():
            self._is_loading = True
            p = build_m3_palette(self.config.theme_mode, self.config.accent_color)
            self.btn_reload.setIcon(load_m3_icon("close", p["on_surface"]))
            self.progress_bar.setVisible(True)
            self.progress_bar.setValue(12)

    def _on_load_progress(self, progress: int, view: CefWebView):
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

    def _on_load_finished(self, ok: bool, view: CefWebView):
        if ok:
            self._pending_cert_errors.pop(view, None)
            pane_ok = self._find_pane_for_view(view)
            if pane_ok is not None and pane_ok.is_error_shown(view):
                pane_ok.hide_error(view)
            page = view.page()
            cur_url = view.url()
            if self._is_google_sorry_url(cur_url) and (
                page in self._zenit_queries or self.config.search_engine == "Zenit"
            ):
                if self._try_zenit_serp_fallback(view, cur_url):
                    return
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

