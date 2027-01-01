"""Tab lifecycle, split view, pinning, muting, zooming, and tab strip management."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QSize, QUrl
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QListWidgetItem

from engine import CefWebPage, CefWebView, EngineDestinationType, EnginePermission
from i18n import tr
from theme import build_m3_palette, load_m3_icon
from widgets import M3Menu, TabPaneContainer, ZenTabRow, permission_request_phrase


class BrowserTabsMixin:
    """Mixin providing tab creation, closing, cloning, split view, and tab strip sync."""

    def reopen_closed_tab(self):
        if not self._closed_tabs:
            return
        url = self._closed_tabs.pop()
        self.add_new_tab(QUrl(url), label="Восстановлено")

    def clone_tab(self, index: int | None = None) -> CefWebView | None:
        if index is None:
            index = self.stack.currentIndex()
        pane = self.stack.widget(index)
        if not isinstance(pane, TabPaneContainer) or pane.is_internal():
            return None
        src_view = pane.primary_view
        pending_url = self._pending_tab_urls.get(pane)
        src_url = pending_url if (pending_url is not None and pending_url.isValid()) else src_view.url()
        if not src_url.isValid() or src_url.toString() == "about:blank":
            src_url = self._new_tab_url()
        src_title = (
            self.h_tab_strip.pills[index].title_lbl.text().strip()
            if pane in self._pending_tab_urls and index < len(self.h_tab_strip.pills)
            else src_view.title()
        ) or "Копия"
        src_ws = self._pane_workspace.get(pane, self.current_workspace)
        prev_ws = self.current_workspace
        self.current_workspace = src_ws
        new_view = self.add_new_tab(src_url, label=src_title, switch=True)
        new_view.setZoomFactor(src_view.zoomFactor())
        new_idx = self._find_pane_index_for_view(new_view)
        if new_idx != -1 and index + 1 < new_idx:
            self._move_tab(new_idx, index + 1)
        if prev_ws != src_ws:
            self.current_workspace = src_ws
            self._rebuild_workspaces()
            self._apply_workspace_visibility()
        return new_view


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


    def current_pane(self) -> TabPaneContainer | None:
        w = self.stack.currentWidget()
        return w if isinstance(w, TabPaneContainer) else None

    def current_view(self) -> CefWebView:
        pane = self.current_pane()
        if pane is not None:
            return pane.active_view()
        return None  # type: ignore

    def _create_web_view(self):
        view = CefWebView(self)
        page = view.page()
        if getattr(self, "profile", None) is not None:
            page.setProfile(self.profile)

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
        if hasattr(page, "internalNavigationRequested") and hasattr(self, "_dispatch_aveor_url"):
            page.internalNavigationRequested.connect(lambda url, p=page: self._dispatch_aveor_url(url, p))
        if hasattr(page, "consoleActionMessage") and hasattr(self, "_on_console_action_message"):
            page.consoleActionMessage.connect(lambda msg, p=page: self._on_console_action_message(msg, p))
        if hasattr(page, "passwordSubmitted") and hasattr(self, "on_password_submitted_from_page"):
            page.passwordSubmitted.connect(
                lambda u, pw, p=page: self.on_password_submitted_from_page(p, u, pw)
            )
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
    ) -> CefWebView:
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
        pane.panes_swapped.connect(lambda p=pane: self._on_panes_swapped(p))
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

    def _on_pane_active_view_changed(self, view: CefWebView):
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
        self, request, source_page: CefWebPage
    ):
        rule = self.domain_rules.match(source_page.url().host()) if hasattr(self, "domain_rules") else None
        popup_policy = rule.get("popups", "default") if rule else "default"
        if popup_policy == "allow" or (popup_policy != "block" and request.isUserInitiated()):
            dest = request.destination() if hasattr(request, "destination") else EngineDestinationType.InNewTab
            dest_val = getattr(dest, "value", dest)
            switch = dest_val != EngineDestinationType.InNewBackgroundTab.value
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

    def _on_permission_requested(self, page: CefWebPage, permission: EnginePermission):
        if not permission.isValid():
            return
        ptype = permission.permissionType()
        ptype_name = getattr(ptype, "name", "")
        if ptype_name == "Unsupported":
            permission.deny()
            return
        perm_key_map = {
            "Notifications": "notifications",
            "Geolocation": "geolocation",
            "MediaVideoCapture": "camera",
            "MediaAudioCapture": "microphone",
            "ClipboardReadWrite": "clipboard",
        }
        p_key = perm_key_map.get(ptype_name)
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

    def _purge_page_permissions(self, page: CefWebPage):
        kept = []
        for pg, pm in self._pending_permissions:
            if pg is page:
                if pm.isValid():
                    pm.reset()
            else:
                kept.append((pg, pm))
        self._pending_permissions = kept
        self._refresh_permission_banner()

    def _on_panes_swapped(self, pane: TabPaneContainer):
        idx = self.stack.indexOf(pane)
        if idx == -1:
            return
        if pane.secondary_view in self._pinned and pane.primary_view not in self._pinned:
            self._pinned.discard(pane.secondary_view)
            self._pinned.add(pane.primary_view)
            self.h_tab_strip.set_tab_pinned(idx, True)
        self._on_title_changed(pane.primary_view.title(), pane.primary_view)
        self._on_icon_changed(pane.primary_view.icon(), pane.primary_view)
        self._on_audible_changed(pane.primary_view.page().recentlyAudible(), pane.primary_view)
        self._schedule_session_save()

    def _move_tab(self, from_idx: int, to_idx: int):
        if from_idx == to_idx or self._syncing_tabs:
            return
        if not (0 <= from_idx < self.stack.count()) or not (0 <= to_idx < self.stack.count()):
            return
        cur_pane = self.stack.currentWidget()
        was_active = self.stack.currentIndex() == from_idx
        self._syncing_tabs = True
        pane = self.stack.widget(from_idx)
        self.stack.removeWidget(pane)
        self.stack.insertWidget(to_idx, pane)
        self.h_tab_strip.move_tab(from_idx, to_idx)

        cur_item = self.v_tab_list.item(from_idx)
        old_w = self.v_tab_list.itemWidget(cur_item) if cur_item is not None else None
        preserved_title = old_w.label.text() if isinstance(old_w, ZenTabRow) else ""
        if cur_item is not None and old_w is not None:
            self.v_tab_list.removeItemWidget(cur_item)
            old_w.deleteLater()
        v_item = self.v_tab_list.takeItem(from_idx)
        self.v_tab_list.insertItem(to_idx, v_item)
        if isinstance(pane, TabPaneContainer):
            tab_title = (
                preserved_title
                if pane in self._pending_tab_urls and preserved_title
                else (pane.primary_view.title() or preserved_title or "Вкладка")
            )
            row_w = ZenTabRow(
                tab_title,
                self.config.theme_mode,
                self.config.accent_color,
                lambda _=False, p_ref=pane: self.close_tab(self.stack.indexOf(p_ref)),
                lambda _=False, p_ref=pane: self._toggle_mute_view(p_ref.primary_view),
            )
            row_w.set_pinned(pane.primary_view in self._pinned)
            row_w.set_muted(pane.primary_view.page().isAudioMuted())
            row_w.set_audible(pane.primary_view.page().recentlyAudible())
            row_w.set_favicon(pane.primary_view.icon())
            row_w.set_compact(self.config.sidebar_compact)
            self.v_tab_list.setItemWidget(v_item, row_w)
        self._syncing_tabs = False
        if was_active:
            self._select_tab(to_idx)
        else:
            keep_idx = self.stack.indexOf(cur_pane) if cur_pane is not None else -1
            if keep_idx >= 0:
                self._select_tab(keep_idx)

    def _find_pane_index_for_view(self, view: CefWebView) -> int:
        for i in range(self.stack.count()):
            pane = self.stack.widget(i)
            if isinstance(pane, TabPaneContainer) and pane.primary_view is view:
                return i
        return -1

    def _on_audible_changed(self, audible: bool, view: CefWebView):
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

    def _toggle_mute_view(self, view: CefWebView):
        if view is None:
            return
        muted = not view.page().isAudioMuted()
        view.page().setAudioMuted(muted)
        if muted and hasattr(view.page(), "supportsNativeMute") and not view.page().supportsNativeMute():
            if hasattr(self, "_show_toast"):
                self._show_toast("Звук отключён для HTML5 media (ограничение cefpython3)", "volume_off")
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
        menu = M3Menu(self)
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
        pending_url = self._pending_tab_urls.get(pane)
        url_str = (
            pending_url.toString()
            if (pending_url is not None and pending_url.isValid())
            else pane.primary_view.url().toString()
        )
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
        else:
            self.add_new_tab(self._new_tab_url())

