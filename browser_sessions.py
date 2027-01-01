"""Session snapshot, restore, crash recovery, and closed-window management for BrowserWindow."""
from __future__ import annotations

from PySide6.QtCore import QUrl

from browser_navigation import is_local_newtab_url
from config import load_session, save_session
from widgets import TabPaneContainer


class BrowserSessionsMixin:
    """Mixin providing session persistence, restore, and closed-window recovery."""

    def _schedule_session_save(self):
        if self._manage_session and not self._reset_in_progress:
            self._session_debounce_timer.start()

    def _collect_session_snapshot(self) -> dict | None:
        tabs_data = []
        cur_stack_idx = self.stack.currentIndex()
        active_snap_idx = 0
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
            if i == cur_stack_idx:
                active_snap_idx = len(tabs_data)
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
            "active_index": active_snap_idx,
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


    def reopen_closed_window(self, index: int = -1):
        from browser import BrowserWindow, _CLOSED_WINDOWS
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

