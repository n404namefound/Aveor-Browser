import atexit
import gc
import json
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs

from PySide6.QtCore import QEventLoop, QMimeData, Qt, QTimer, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWebEngineCore import (
    QWebEngineCertificateError,
    QWebEngineLoadingInfo,
    QWebEnginePage,
    QWebEnginePermission,
)
from PySide6.QtWidgets import QApplication, QMessageBox

sys.path.insert(0, str(Path(__file__).resolve().parent))

import browser
import config
import extensions
import suggestions
import zenit_search
from browser import BrowserWindow
from engine import (
    CefProfileAdapter,
    CefWebPage,
    CefWebView,
    init_engine,
    is_engine_initialized,
    start_message_loop_pump,
)
from config import BrowserConfig, apply_pending_profile_reset
from history_dialog import HistoryDialog
from settings_dialog import OnboardingDialog, SettingsDialog
from suggestions import HistoryManager, fetch_search_suggestions, get_cached_suggestions
from theme import build_m3_palette, build_stylesheet, load_m3_icon

APP = QApplication.instance() or QApplication([])
_CEF_TEST_CACHE_DIR: Path | None = None


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global _CEF_TEST_CACHE_DIR
        if not is_engine_initialized():
            _CEF_TEST_CACHE_DIR = Path(tempfile.mkdtemp(prefix="aveor_cef_test_"))
            cache_dir = _CEF_TEST_CACHE_DIR
            atexit.register(lambda d=cache_dir: shutil.rmtree(d, ignore_errors=True))
            init_engine(cache_dir / "cef_cache")
            start_message_loop_pump()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        td = Path(self._tmp.name)
        self._patches = [
            patch.object(config, "DATA_DIR", td),
            patch.object(config, "CONFIG_PATH", td / "config.json"),
            patch.object(config, "SESSION_PATH", td / "session.json"),
            patch.object(config, "DOWNLOADS_PATH", td / "downloads.json"),
            patch.object(suggestions, "HISTORY_PATH", td / "history.json"),
            patch.object(browser, "PROFILE_DIR", td / "profile_data"),
            patch.object(browser, "ALLOWED_PROFILE_ROOT", td),
            patch.object(extensions, "EXTENSIONS_DIR", td / "extensions"),
        ]
        browser._CLOSED_WINDOWS.clear()
        for p in self._patches:
            p.start()

    def tearDown(self):
        for w in list(APP.topLevelWidgets()):
            if isinstance(w, BrowserWindow):
                w.close()
                pages = list(w.findChildren(CefWebPage))
                for view in w.findChildren(CefWebView):
                    p = view.page()
                    if p is not None and p not in pages:
                        pages.append(p)
                    view.setParent(None)
                    view.deleteLater()
                APP.processEvents()
                for page in pages:
                    page.deleteLater()
                APP.processEvents()
                w.deleteLater()
        gc.collect()
        for _ in range(5):
            APP.processEvents()
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()
    def test_config_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            cfg = BrowserConfig(theme_mode="light", shape_style="sharp", font_size=15)
            cfg.save(p)
            loaded = BrowserConfig.load(p)
            self.assertEqual(loaded.theme_mode, "light")
            self.assertEqual(loaded.shape_style, "sharp")
            self.assertEqual(loaded.font_size, 15)
            self.assertEqual(loaded.workspaces, ["Основное"])
            self.assertEqual(loaded.bookmarks, [])
            self.assertEqual(loaded.home_url, "")
            self.assertEqual(loaded.side_panel_url, "")

    def test_theme_and_icons(self):
        import theme as app_theme

        required_roles = (
            "surface",
            "surface_container_lowest",
            "surface_container_low",
            "surface_container",
            "surface_container_high",
            "surface_container_highest",
            "primary",
            "on_primary",
            "primary_container",
            "on_primary_container",
            "secondary_container",
            "on_secondary_container",
            "tertiary_container",
            "on_surface",
            "on_surface_variant",
            "outline",
            "outline_variant",
            "error",
            "on_error",
        )
        for mode in ("dark", "light"):
            for seed in ("#d8c8fa", "#ff2e63", "#1e1b4b", "#fef08a", "#38bdf8"):
                pal = build_m3_palette(mode, seed)
                for key in required_roles:
                    self.assertIn(key, pal)
                self.assertGreaterEqual(app_theme._contrast_ratio(pal["on_primary"], pal["primary"]), 4.5)
                self.assertGreaterEqual(app_theme._contrast_ratio(pal["on_primary_container"], pal["primary_container"]), 4.5)
                self.assertGreaterEqual(app_theme._contrast_ratio(pal["on_secondary_container"], pal["secondary_container"]), 4.5)
                self.assertGreaterEqual(app_theme._contrast_ratio(pal["on_surface"], pal["surface_container_highest"]), 4.5)
                self.assertGreaterEqual(app_theme._contrast_ratio(pal["on_error"], pal["error"]), 4.5)
            ss = build_stylesheet(mode, "#cfbcff", "expressive", "comfortable", 13)
            self.assertIn("SuggestList", ss)
            self.assertIn("FloatingCard", ss)
            self.assertIn("DisplayText", ss)

        shapes = app_theme.get_shape_tokens("expressive")
        for k in ("xs", "sm", "md", "lg", "xl", "full"):
            self.assertIn(k, shapes)
        typo = app_theme.get_typography_tokens(13)
        for role in ("Display", "Headline", "Title", "Body", "Label"):
            self.assertIn(role, typo)
        spacing = app_theme.get_spacing_tokens("comfortable")
        self.assertEqual(spacing["xs"] % 4, 0)
        self.assertEqual(spacing["lg"] % 8, 0)
        css_vars = app_theme.export_css_tokens("dark", "#d8c8fa")
        self.assertIn("--md-sys-color-primary", css_vars)
        icon = load_m3_icon("settings", "#ffffff")
        self.assertFalse(icon.isNull())

    def test_history_manager_and_dialog(self):
        with tempfile.TemporaryDirectory() as td:
            hm = HistoryManager(Path(td) / "history.json")
            hm.add("Example", "https://example.com")
            hm.add("YouTube", "https://www.youtube.com")
            self.assertEqual(len(hm.match("you")), 1)
            dlg = HistoryDialog(hm)
            self.assertEqual(dlg.list_widget.count(), 2)
            dlg.close()

    def test_browser_tabs_pin_mute_zoom_workspaces_suggest(self):
        w = BrowserWindow("https://example.com")
        self.assertEqual(w.stack.count(), 1)

        # Pinning protects from close
        w._toggle_pin_tab(0)
        self.assertIn(w.current_view(), w._pinned)
        w.close_tab(0)
        self.assertEqual(w.stack.count(), 1)

        # Mute & zoom
        w._toggle_mute_view(w.current_view())
        self.assertTrue(w.current_view().page().isAudioMuted())
        w._zoom_by(0.2)
        self.assertFalse(w.btn_zoom.isHidden())
        self.assertEqual(w.btn_zoom.text(), "120%")
        w._reset_zoom()
        self.assertTrue(w.btn_zoom.isHidden())

        # Workspaces (default is single 'Основное'; switching creates/uses named workspace)
        self.assertEqual(w.config.workspaces, ["Основное"])
        w.config.workspaces.append("Работа")
        w.switch_workspace("Работа")
        self.assertEqual(w.current_workspace, "Работа")
        self.assertGreaterEqual(w.stack.count(), 2)

        # Suggestions (Omnibox + cache + New Tab handler with user-added bookmark)
        w.config.bookmarks.append({"title": "YouTube", "url": "https://www.youtube.com"})
        w.url_bar.setFocus()
        w._update_local_suggestions("you", ["youtube music"])
        self.assertGreaterEqual(w.suggest_popup.count(), 2)
        w.suggest_popup.hide()

        nt_items = w._build_newtab_suggest_items("you", ["youtube music"])
        self.assertTrue(any(it["type"] == "bookmark" for it in nt_items))
        self.assertTrue(any(it["type"] == "search" and it["value"] == "youtube music" for it in nt_items))

        live = fetch_search_suggestions("python", engine="Google", limit=5)
        self.assertGreater(len(live), 0)
        self.assertIsNotNone(get_cached_suggestions("python", "Google"))

        # Settings dialog opens cleanly
        dlg = SettingsDialog(w.config, w.ext_manager, w)
        self.assertGreaterEqual(len(dlg._ext_checks), 3)
        dlg.close()

        # Reopen closed tab (Ctrl+Shift+T)
        w.add_new_tab(QUrl("https://example.org"), "Org")
        w.close_tab(w.stack.currentIndex())
        w.reopen_closed_tab()
        self.assertTrue(w.current_view().url().toString().startswith("https://example.org"))

        # Split View
        w.toggle_split_view()
        self.assertTrue(w.current_pane().is_split())
        w.toggle_split_view()
        self.assertFalse(w.current_pane().is_split())

        # Command Palette & Side Drawer
        w.open_command_palette()
        self.assertFalse(w.command_palette.isHidden())
        w.command_palette.hide()
        w.toggle_side_drawer()
        self.assertFalse(w.side_drawer.isHidden())
        w.toggle_side_drawer()
        self.assertTrue(w.side_drawer.isHidden())

        # Find bar & Incognito
        w._open_find_bar()
        self.assertFalse(w.find_bar.isHidden())
        w._close_find_bar()
        self.assertTrue(w.find_bar.isHidden())
        inc = BrowserWindow("https://example.com", incognito=True)
        self.assertTrue(inc.incognito)
        self.assertFalse(inc.lbl_incognito.isHidden())
        inc.close()
        w.close()

    def test_zenith_action_restricted_to_local_newtab(self):
        td = Path(self._tmp.name)
        self.assertTrue(browser.is_local_newtab_url(QUrl.fromLocalFile(str(browser.NEWTAB_HTML))))
        with_query = QUrl.fromLocalFile(str(browser.NEWTAB_HTML))
        with_query.setQuery("accent=%23ff2e63&mode=dark")
        self.assertTrue(browser.is_local_newtab_url(with_query))
        self.assertFalse(browser.is_local_newtab_url(QUrl("https://evil.com/newtab.html")))
        self.assertFalse(browser.is_local_newtab_url(QUrl.fromLocalFile(str(td / "newtab.html"))))

        # aveor:// dispatch accepts local newtab origin and ignores untrusted origins
        w = BrowserWindow("about:blank")
        v = w.current_view()
        with patch.object(w, "handle_aveor_action") as mock_action:
            with patch.object(v.page(), "url", return_value=QUrl("https://evil.com/newtab.html")):
                w._dispatch_aveor_url(QUrl("aveor://open_settings"), v.page())
            self.assertEqual(mock_action.call_count, 0)

            with patch.object(v.page(), "url", return_value=with_query):
                w._dispatch_aveor_url(QUrl("aveor://open_settings"), v.page())
            self.assertEqual(mock_action.call_count, 1)

        # End-to-end aveor:// query parsing on local newtab.html
        loop = QEventLoop()
        v.loadFinished.connect(lambda ok: QTimer.singleShot(50, loop.quit) if browser.is_local_newtab_url(v.url()) else None)
        v.setUrl(w._new_tab_url())
        QTimer.singleShot(6000, loop.quit)
        loop.exec()
        self.assertTrue(browser.is_local_newtab_url(v.url()))
        w._dispatch_aveor_url(QUrl("aveor://set_engine?name=DuckDuckGo"), v.page())
        self.assertEqual(w.config.search_engine, "DuckDuckGo")
        w._dispatch_aveor_url(QUrl("aveor://add_bookmark?title=Test&url=https%3A%2F%2Fexample.com"), v.page())
        self.assertTrue(any(b.get("url") == "https://example.com" for b in w.config.bookmarks))
        w._dispatch_aveor_url(QUrl("aveor://remove_bookmark?url=https%3A%2F%2Fexample.com"), v.page())
        self.assertFalse(any(b.get("url") == "https://example.com" for b in w.config.bookmarks))
        w._dispatch_aveor_url(QUrl("aveor://set_wallpaper?name=sunset"), v.page())
        self.assertEqual(w.config.newtab_wallpaper, "sunset")
        w.close()

    def test_reader_mode_sanitizes_xss(self):
        w = BrowserWindow("about:blank")
        view = w.current_view()
        page = view.page()
        html = """<!doctype html><html><head><title>Test</title></head><body>
        <article onload="window.__x0=1">
          <h1>&lt;img src=x onerror=window.__h1=1&gt; Safe Title</h1>
          <p onclick="window.__x1=1" ONMOUSEOVER="window.__x2=1">Text</p>
          <a id="bad1" href="javascript:alert(1)">bad1</a>
          <a id="bad2" href="  JaVa&#x09;ScRiPt:alert(1)">bad2</a>
          <a id="good" href="https://example.com">good</a>
        </article></body></html>"""
        loop = QEventLoop()
        result = {}

        def on_load(ok):
            if "data:" not in view.url().toString():
                return
            js = (
                browser.READER_MODE_JS.replace("__BG__", "#111")
                .replace("__FG__", "#eee")
                .replace("__ACCENT__", "#f00")
            )

            def after_reader(active):
                check_js = """JSON.stringify((() => {
                  const ov = document.getElementById('aveor-reader-overlay');
                  return {
                    active: !!ov,
                    h1Text: ov.querySelector('h1').textContent,
                    h1Children: ov.querySelector('h1').children.length,
                    hasOn: !!(ov.querySelector('[onclick]') || ov.querySelector('[onmouseover]') || ov.querySelector('[onload]')),
                    bad1Href: ov.querySelector('#bad1')?.getAttribute('href'),
                    bad2Href: ov.querySelector('#bad2')?.getAttribute('href'),
                    goodHref: ov.querySelector('#good')?.getAttribute('href'),
                    xssRan: !!(window.__x0 || window.__x1 || window.__x2 || window.__h1)
                  };
                })())"""
                page.runJavaScript(
                    check_js,
                    lambda raw: (result.update(json.loads(raw)), loop.quit()),
                )

            page.runJavaScript(js, after_reader)

        view.loadFinished.connect(on_load)
        QTimer.singleShot(150, lambda: view.setHtml(html))
        QTimer.singleShot(8000, loop.quit)
        loop.exec()
        w.close()
        self.assertTrue(result.get("active"))
        self.assertEqual(result.get("h1Children"), 0)
        self.assertIn("<img", result.get("h1Text", ""))
        self.assertFalse(result.get("hasOn"))
        self.assertIsNone(result.get("bad1Href"))
        self.assertIsNone(result.get("bad2Href"))
        self.assertEqual(result.get("goodHref"), "https://example.com")
        self.assertFalse(result.get("xssRan"))

    def test_adblock_removeprefix_and_extension_preservation(self):
        ic = extensions.AdBlockInterceptor()
        ic.set_whitelist(["www.web.dev", "wiki.org"])
        self.assertIn("web.dev", ic.whitelist)
        self.assertNotIn("eb.dev", ic.whitelist)
        self.assertTrue(ic._is_whitelisted("web.dev"))
        self.assertTrue(ic._is_whitelisted("www.web.dev"))
        self.assertFalse(ic._is_whitelisted("eb.dev"))
        self.assertTrue(ic._is_whitelisted("wiki.org"))
        self.assertFalse(ic._is_whitelisted("iki.org"))

        prof = CefProfileAdapter(Path(self._tmp.name))
        ext_dir = Path(self._tmp.name) / "ext_preserve"
        ext_dir.mkdir(parents=True, exist_ok=True)
        custom_script = ext_dir / "custom_helper.js"
        custom_code = "// user custom extension\nconsole.log('kept');\n"
        custom_script.write_text(custom_code, encoding="utf-8")
        em = extensions.ExtensionManager(prof, extensions_dir=ext_dir)
        em.apply(["adblock_lite", "custom_helper"])
        self.assertEqual(custom_script.read_text(encoding="utf-8"), custom_code)
        applied = {s.name(): s.sourceCode() for s in prof.scripts().toList()}
        self.assertIn("adblock_lite", applied)
        self.assertIn("custom_helper", applied)

    def test_paths_isolated_in_temp(self):
        td = Path(self._tmp.name)
        w = BrowserWindow("about:blank")
        self.assertEqual(w.history_mgr.path, td / "history.json")
        self.assertEqual(w.downloads_dlg.storage_path, td / "downloads.json")
        self.assertTrue(Path(w.profile.persistentStoragePath()).is_relative_to(td))
        w._save_current_session()
        w.close()

    def test_permissions_prompt_and_management(self):
        w = BrowserWindow("about:blank")
        v = w.current_view()

        perm = MagicMock()
        perm.origin.return_value = QUrl("https://perm-test.example/")
        perm.permissionType.return_value = QWebEnginePermission.PermissionType.Notifications
        w._on_permission_requested(v.page(), perm)
        self.assertFalse(w.permission_banner.isHidden())
        w.permission_banner.btn_allow.click()
        self.assertTrue(w.permission_banner.isHidden())
        perm.grant.assert_called_once()

        perm2 = MagicMock()
        perm2.origin.return_value = QUrl("https://perm-deny.example/")
        perm2.permissionType.return_value = QWebEnginePermission.PermissionType.Notifications
        w._on_permission_requested(v.page(), perm2)
        self.assertFalse(w.permission_banner.isHidden())
        w.permission_banner.btn_deny.click()
        self.assertTrue(w.permission_banner.isHidden())
        perm2.deny.assert_called_once()
        w.close()

    def test_crash_and_error_pages(self):
        w = BrowserWindow("about:blank")
        pane = w.current_pane()
        v = w.current_view()

        # Normal exit must not show crash screen
        w._on_render_process_terminated(
            QWebEnginePage.RenderProcessTerminationStatus.NormalTerminationStatus, 0, v
        )
        self.assertFalse(pane.is_crashed(v))

        # Crash exit shows crash screen and reload clears it
        w._on_render_process_terminated(
            QWebEnginePage.RenderProcessTerminationStatus.CrashedTerminationStatus, 11, v
        )
        self.assertTrue(pane.is_crashed(v))
        pane.pri_crash.btn_reload.click()
        self.assertFalse(pane.is_crashed(v))

        # Connection refused error page
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        dead_port = s.getsockname()[1]
        s.close()
        loop = QEventLoop()
        v.page().loadingChanged.connect(
            lambda info: QTimer.singleShot(20, loop.quit)
            if info.status().name == "LoadFailedStatus"
            else None
        )
        v.setUrl(QUrl(f"http://127.0.0.1:{dead_port}/"))
        QTimer.singleShot(12000, loop.quit)
        loop.exec()
        self.assertTrue(pane.is_error_shown(v))
        self.assertTrue(pane.pri_error.btn_unsafe.isHidden())

        # Certificate errors must never be silently accepted
        cert_sub = MagicMock()
        cert_sub.isMainFrame.return_value = False
        w._on_certificate_error(cert_sub, v)
        cert_sub.rejectCertificate.assert_called_once()
        cert_sub.acceptCertificate.assert_not_called()

        cert_main = MagicMock()
        cert_main.isMainFrame.return_value = True
        cert_main.isOverridable.return_value = True
        cert_main.url.return_value = QUrl("https://bad-cert.example/")
        cert_main.description.return_value = "Недоверенный сертификат"
        cert_main.type.return_value = QWebEngineCertificateError.Type.CertificateAuthorityInvalid
        w._on_certificate_error(cert_main, v)
        cert_main.defer.assert_called_once()
        cert_main.acceptCertificate.assert_not_called()
        self.assertTrue(pane.is_error_shown(v))
        self.assertFalse(pane.pri_error.btn_unsafe.isHidden())
        pane.pri_error.btn_home.click()
        cert_main.rejectCertificate.assert_called_once()
        w.close()

    def test_clear_cookies_and_cache_and_popup_blocking(self):
        w = BrowserWindow("about:blank")
        w.show()
        v = w.current_view()

        req = MagicMock()
        req.requestedUrl.return_value = QUrl("https://popup.example/ads")
        req.isUserInitiated.return_value = False
        w._on_new_window_requested(req, v.page())
        self.assertEqual(w.stack.count(), 1)
        self.assertFalse(w.popup_banner.isHidden())

        cache_done = []
        w.profile.clearHttpCacheCompleted.connect(lambda: cache_done.append(True))
        dlg = SettingsDialog(w.config, w.ext_manager, w)
        with patch("engine.cef_backend.clear_browsing_data") as mock_clear:
            dlg.btn_clear_cookies.click()
            mock_clear.assert_called_once()
        dlg.btn_clear_cache.click()
        APP.processEvents()
        self.assertTrue(cache_done)
        dlg.close()
        w.close()

    def test_factory_reset_and_onboarding_and_new_layout(self):
        td = Path(self._tmp.name)
        fake_download = td / "downloaded_file.txt"
        fake_download.write_text("keep me", encoding="utf-8")
        custom_ext = td / "extensions" / "custom_user.js"
        custom_ext.parent.mkdir(parents=True, exist_ok=True)
        custom_ext.write_text("// keep user extension", encoding="utf-8")

        w = BrowserWindow()
        # Step 3: vertical mode shows sidebar and hides title_header, hides Ctrl K badge
        self.assertTrue(w.title_header.isHidden())
        self.assertTrue(w.lbl_kbd_hint.isHidden())
        w._update_omnibox_state(QUrl("https://example.com"))
        self.assertTrue(w.lbl_kbd_hint.isHidden())

        # Horizontal mode brings title_header back
        w.config.tab_layout = "horizontal"
        w.apply_config(w.config)
        self.assertFalse(w.title_header.isHidden())

        # Populate dirty state before factory reset
        w.config.bookmarks = [{"title": "Site", "url": "https://example.com"}]
        w.config.workspaces = ["Основное", "Работа"]
        w.config.accent_color = "#ff0655"
        w.config.setup_completed = True
        w.config.save()
        config.save_session({"workspace": "Работа", "tabs": [{"url": "https://example.com", "title": "Ex"}]})
        w.history_mgr.add("Ex", "https://example.com")
        w.downloads_dlg._records = [{"path": str(fake_download), "status": "Готово"}]
        w.downloads_dlg._save_records()

        # Perform factory reset without blocking modal
        w.perform_factory_reset(run_onboarding=False)
        self.assertFalse(config.SESSION_PATH.exists())
        self.assertEqual(w.history_mgr.items, [])
        self.assertEqual(w.downloads_dlg._records, [])
        self.assertEqual(w.config.bookmarks, [])
        self.assertEqual(w.config.workspaces, ["Основное"])
        self.assertEqual(w.config.home_url, "")
        self.assertEqual(w.config.side_panel_url, "")
        self.assertEqual(w.config.accent_color, "#d8c8fa")
        self.assertFalse(w.config.setup_completed)
        self.assertTrue(fake_download.exists())
        self.assertTrue(custom_ext.exists())
        self.assertTrue((td / config.PROFILE_RESET_MARKER_NAME).exists())

        # Onboarding wizard: skip step 0 (language) & step 1 (theme), configure search + workspace
        wiz = OnboardingDialog(w.config, w)
        wiz._skip_step()  # skip language step
        wiz._skip_step()  # skip theme step
        wiz._next_or_finish()  # accept default layout
        wiz.combo_search.setCurrentText("DuckDuckGo")
        wiz._next_or_finish()  # accept search
        wiz.edit_ws.setText("Проекты")
        wiz._add_ws()
        wiz._next_or_finish()  # finish
        self.assertTrue(w.config.setup_completed)
        self.assertEqual(w.config.search_engine, "DuckDuckGo")
        self.assertIn("Проекты", w.config.workspaces)
        w.close()
        APP.processEvents()

        # Pending profile reset deletes profile directory inside td before next profile creation
        stale_profile = td / "stale_profile_data"
        prof_file = stale_profile / "storage" / "Cookies"
        prof_file.parent.mkdir(parents=True, exist_ok=True)
        prof_file.write_text("stale", encoding="utf-8")
        self.assertTrue(config.schedule_profile_reset(stale_profile, allowed_root=td))
        self.assertTrue(apply_pending_profile_reset(stale_profile, allowed_root=td))
        self.assertFalse(stale_profile.exists())
        self.assertFalse((stale_profile.parent / config.PROFILE_RESET_MARKER_NAME).exists())

        # Safety guard: refuses to delete outside allowed_root
        outside = Path(tempfile.gettempdir()) / "zenith_should_not_delete_outside"
        self.assertFalse(apply_pending_profile_reset(outside, allowed_root=td))

    def test_workspace_create_and_delete(self):
        td = Path(self._tmp.name)
        w = BrowserWindow("https://example.com")
        self.assertEqual(w.config.workspaces, ["Основное"])

        # Cannot delete the last remaining workspace (menu action disabled too)
        menu_single = w._build_workspace_menu()
        del_act_single = next(a for a in menu_single.actions() if "Удалить пространство" in a.text())
        self.assertFalse(del_act_single.isEnabled())
        self.assertFalse(w.delete_workspace("Основное"))
        self.assertEqual(w.config.workspaces, ["Основное"])

        # Create workspace, open extra tab + pinned tab inside it
        self.assertTrue(w.create_workspace("Работа"))
        menu_multi = w._build_workspace_menu()
        del_act_multi = next(a for a in menu_multi.actions() if "Удалить пространство" in a.text())
        self.assertTrue(del_act_multi.isEnabled())
        self.assertIsNotNone(del_act_multi.menu())
        sub_labels = [a.text() for a in del_act_multi.menu().actions()]
        self.assertEqual(sub_labels, ["Основное", "Работа (текущее)"])
        self.assertEqual(w.config.workspaces, ["Основное", "Работа"])
        self.assertEqual(w.current_workspace, "Работа")
        w.add_new_tab(QUrl("https://example.org"), "Work2")
        w._toggle_pin_tab(w.stack.currentIndex())
        tabs_in_work = w._workspace_tab_indices("Работа")
        self.assertEqual(len(tabs_in_work), 2)

        # Cancel confirmation -> workspace stays untouched
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            self.assertFalse(w.delete_workspace("Работа", confirm=True))
        self.assertIn("Работа", w.config.workspaces)
        self.assertEqual(len(w._workspace_tab_indices("Работа")), 2)

        # Confirm deletion -> workspace and its tabs (including pinned) are removed cleanly
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.assertTrue(w.delete_workspace("Работа", confirm=True))
        self.assertEqual(w.config.workspaces, ["Основное"])
        self.assertEqual(w.current_workspace, "Основное")
        self.assertEqual(w.lbl_ws_name.text(), "Основное")
        self.assertEqual(w._workspace_tab_indices("Работа"), [])
        self.assertEqual(w.stack.count(), 1)
        self.assertEqual(w.v_tab_list.count(), 1)
        self.assertEqual(len(w.h_tab_strip.pills), 1)
        self.assertEqual(len(w._pinned), 0)
        reloaded = BrowserConfig.load(td / "config.json")
        self.assertEqual(reloaded.workspaces, ["Основное"])

        # Deleting via SettingsDialog updates button state and apply_config cleans orphaned tabs
        w.create_workspace("Проекты")
        self.assertEqual(w.config.workspaces, ["Основное", "Проекты"])
        dlg = SettingsDialog(w.config, w.ext_manager, w)
        self.assertTrue(dlg.btn_del_ws.isEnabled())
        row_proj = next(
            i for i in range(dlg.ws_list.count()) if dlg.ws_list.item(i).text() == "Проекты"
        )
        dlg.ws_list.setCurrentRow(row_proj)
        dlg._remove_workspace()
        self.assertFalse(dlg.btn_del_ws.isEnabled())
        dlg._collect_into_config()
        dlg.close()
        w.apply_config(w.config)
        self.assertEqual(w.config.workspaces, ["Основное"])
        self.assertEqual(w.current_workspace, "Основное")
        self.assertEqual(w._workspace_tab_indices("Проекты"), [])

        # OnboardingDialog also updates delete button state cleanly
        wiz = OnboardingDialog(w.config, w)
        self.assertFalse(wiz.btn_del_ws.isEnabled())
        wiz.edit_ws.setText("Личное")
        wiz._add_ws()
        self.assertTrue(wiz.btn_del_ws.isEnabled())
        wiz._del_ws()
        self.assertFalse(wiz.btn_del_ws.isEnabled())
        wiz.close()

        # Config.load sanitizes empty/duplicate workspace names
        cfg_path = td / "sanitized_ws.json"
        cfg_path.write_text('{"workspaces": [" ", "A", "A", "B"]}', encoding="utf-8")
        cleaned = BrowserConfig.load(cfg_path)
        self.assertEqual(cleaned.workspaces, ["A", "B"])

        w.close()
        APP.processEvents()

    def test_aveor_zenit_search_internal_tabs_onboarding_and_first_run(self):
        td = Path(self._tmp.name)
        cfg_file = td / "config.json"
        self.assertTrue(BrowserConfig.is_first_run(cfg_file))

        # Zenit search safe AST calculator + color + local payload
        self.assertEqual(zenit_search.try_eval_math("2 + 3 * 4"), "14")
        self.assertIsNone(zenit_search.try_eval_math("__import__('os').system('echo 1')"))
        self.assertEqual(zenit_search.try_parse_color("#d8c8fa")["hex"], "#d8c8fa")
        self.assertEqual(BrowserConfig().search_engine, "Zenit")
        self.assertFalse((browser.BASE_DIR / "extras.js").exists())

        # First-run onboarding opens INSIDE BrowserWindow with hover live preview
        w = BrowserWindow(first_run=True)
        w.resize(1200, 780)
        w._update_window_mask()
        self.assertFalse(w.mask().isEmpty())
        self.assertIn("Aveor", w.windowTitle())
        self.assertEqual(w.side_brand_title.text(), "Aveor")
        self.assertIsNotNone(w._onboarding_host)
        self.assertIs(w.viewport_stack.currentWidget(), w._onboarding_host)
        self.assertFalse(w.btn_settings.isHidden())
        self.assertNotEqual(w.nav_row.indexOf(w.btn_win_min), -1)
        self.assertNotEqual(w.nav_row.indexOf(w.btn_win_max), -1)
        self.assertNotEqual(w.nav_row.indexOf(w.btn_win_close), -1)
        self.assertFalse(w.btn_win_min.isHidden())
        self.assertFalse(w.btn_win_max.isHidden())
        self.assertFalse(w.btn_win_close.isHidden())
        self.assertFalse(hasattr(w.addons, "proxy_button"))

        # Hover preview changes ONLY MiniBrowserPreview; window stylesheet updates ONLY on click
        preview_events = []
        w._onboarding_host.live_preview_changed.connect(lambda p: preview_events.append(p))
        w._onboarding_host._lang_btns["en"].hovered.emit()
        self.assertEqual(w._onboarding_host.preview.lbl_newtab.text(), "+ New tab")
        w._onboarding_host._lang_btns["en"].unhovered.emit()
        self.assertEqual(w._onboarding_host.preview.lbl_newtab.text(), "+ Новая вкладка")
        w._onboarding_host._next_or_finish()  # advance from language step to theme step

        light_btn = w._onboarding_host._theme_btns["light"]
        light_btn.hovered.emit()
        self.assertEqual(w._onboarding_host.preview._last_state[0], "light")
        self.assertEqual(preview_events, [])
        self.assertEqual(w.config.theme_mode, "dark")
        light_btn.unhovered.emit()
        self.assertEqual(w._onboarding_host.preview._last_state[0], "dark")
        self.assertEqual(preview_events, [])
        light_btn.click()
        self.assertEqual(len(preview_events), 1)
        self.assertEqual(preview_events[0].get("theme_mode"), "light")
        light_btn.click()
        self.assertEqual(len(preview_events), 1)
        w._onboarding_host._theme_btns["dark"].click()

        w._onboarding_host._next_or_finish()
        w._onboarding_host._next_or_finish()
        w._onboarding_host._next_or_finish()
        w._onboarding_host._next_or_finish()
        APP.processEvents()
        self.assertIsNone(w._onboarding_host)
        self.assertIs(w.viewport_stack.currentWidget(), w.stack)
        self.assertFalse(BrowserConfig.is_first_run(cfg_file))

        # Settings, History, and Downloads ALL open as overlays over the active tab without spawning tabs
        tab_count_before = w.stack.count()
        before_url = w.url_bar.text()
        w._open_settings("privacy")
        self.assertFalse(w.settings_overlay.isHidden())
        self.assertEqual(w.settings_overlay.current_kind, "settings")
        self.assertIs(w.settings_overlay.parent(), w.web_container)
        self.assertEqual(w.stack.count(), tab_count_before)
        self.assertEqual(w.url_bar.text(), before_url)
        settings_pg = w.settings_overlay.settings_widget
        self.assertLessEqual(settings_pg.wl_list.maximumHeight(), 100)
        self.assertLessEqual(settings_pg.perm_list.maximumHeight(), 100)
        w.settings_overlay.btn_close.click()
        APP.processEvents()
        self.assertTrue(w.settings_overlay.isHidden())
        self.assertIsNone(w.settings_overlay.settings_widget)

        w._open_history()
        self.assertFalse(w.settings_overlay.isHidden())
        self.assertEqual(w.settings_overlay.current_kind, "history")
        self.assertEqual(w.stack.count(), tab_count_before)
        w.settings_overlay.close_overlay()
        APP.processEvents()
        self.assertTrue(w.settings_overlay.isHidden())

        w._open_downloads()
        self.assertFalse(w.settings_overlay.isHidden())
        self.assertEqual(w.settings_overlay.current_kind, "downloads")
        self.assertEqual(w.stack.count(), tab_count_before)
        # Close Downloads overlay must detach (not destroy) persistent downloads widget back to downloads_dlg
        w.settings_overlay.close_overlay()
        APP.processEvents()
        self.assertTrue(w.settings_overlay.isHidden())
        self.assertIsNotNone(w.downloads_dlg.page_widget)
        self.assertIs(w.downloads_dlg.page_widget.parent(), w.downloads_dlg)

        # Horizontal tab pills fit cleanly inside TitleHeader / HorizontalTabStrip without vertical clipping
        self.assertGreaterEqual(w.h_tab_strip.scroll.height(), 34)
        self.assertLessEqual(w.h_tab_strip.pills[0].height(), 30)
        self.assertGreaterEqual(w.title_header.height(), 40)

        # Aveor DevTools panel + standalone AveorDevToolsWindow + internal theme CSS
        v_cur = w.current_view()
        w.open_devtools()
        self.assertFalse(w.devtools_panel.isHidden())
        self.assertIs(w.devtools_panel._target_page, v_cur.page())
        w._popout_devtools()
        self.assertTrue(w.devtools_panel.isHidden())
        self.assertEqual(len(w._devtools_windows), 1)
        dt_win = w._devtools_windows[0]
        from widgets import build_devtools_theme_js
        dt_js = build_devtools_theme_js("dark", "#d8c8fa")
        self.assertIn("--sys-color-cdt-base-container", dt_js)
        self.assertIn("#171719", dt_js)
        w._dock_devtools_window(dt_win)
        APP.processEvents()
        self.assertFalse(w.devtools_panel.isHidden())
        w.open_devtools()  # second F12 toggles closed cleanly
        self.assertTrue(w.devtools_panel.isHidden())

        # Instant calculator suggestions in Omnibox and New Tab
        w.url_bar.setFocus()
        w._update_local_suggestions("2 + 3 * 4")
        sug_texts = [w.suggest_popup.list_widget.item(i).text() for i in range(w.suggest_popup.count())]
        w.suggest_popup.hide()
        self.assertTrue(any("= 14" in t for t in sug_texts))
        nt_calc = w._build_newtab_suggest_items("2 + 3 * 4", [])
        self.assertTrue(any(it.get("title") == "= 14" for it in nt_calc))

        # Zenit search: default 'auto' backend routes to Google SERP + local fallback works
        self.assertEqual(w.config.zenit_backend, "auto")
        serp_url = w._search_url("скачать blender", w.current_view().page())
        self.assertEqual(serp_url.host(), "www.google.com")
        self.assertEqual(w._zenit_queries.get(w.current_view().page()), "скачать blender")
        w.config.zenit_backend = "local"
        w.navigate_to("python programming")
        self.assertTrue(browser.is_local_search_url(w.current_view().url()))

        # Isolated-world Zenit-over-Google UI renders extracted Google answers inside #aveor-zenit-page and skips /sorry
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class _MockSerpHandler(BaseHTTPRequestHandler):
            timeout = 1.0

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Connection", "close")
                self.end_headers()
                if self.path.startswith("/sorry"):
                    self.wfile.write(b"<html><body><form id='captcha-form'></form></body></html>")
                else:
                    self.wfile.write(
                        b"<html><body>"
                        b"<div id='searchform'>Google bar</div>"
                        b"<div id='main'><div id='rcnt'><div id='center_col'><div id='rso'>"
                        b"<div class='MjjYud'><a href='https://example.com/calc'><h3>14 - Google Result</h3></a>"
                        b"<div class='VwiC3b'>Calculation answer from Google</div></div>"
                        b"</div></div></div></div></body></html>"
                    )

            def log_message(self, *args):
                pass

        serp_srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockSerpHandler)
        serp_srv.daemon_threads = True
        serp_port = serp_srv.server_port
        threading.Thread(target=serp_srv.serve_forever, daemon=True).start()
        try:
            ov_loop = QEventLoop()
            ov_res = {}
            ov_view = w.add_new_tab(None, "SERP", switch=True)

            def on_ov_load(_ok):
                if "/search" not in ov_view.url().toString():
                    return
                payload = zenit_search.build_local_payload("2 + 3 * 4", w.config.bookmarks, w.history_mgr.items)
                js = zenit_search.build_zenit_google_page_js("2 + 3 * 4", "dark", "#d8c8fa", payload)
                ov_view.page().runJavaScript(
                    js,
                    extensions.ScriptSpec.ScriptWorldId.ApplicationWorld,
                    lambda ok_bar: ov_view.page().runJavaScript(
                        "JSON.stringify({"
                        "hasStyle: !!document.getElementById('aveor-zenit-google-style'),"
                        "hasPage: !!document.getElementById('aveor-zenit-page'),"
                        "hasHeader: !!document.getElementById('aveor-zenit-google-header'),"
                        "hasForm: !!document.getElementById('aveor-zenit-search-form'),"
                        "pageText: document.getElementById('aveor-zenit-page')?.textContent || '',"
                        "searchHidden: getComputedStyle(document.getElementById('searchform')).display === 'none',"
                        "rawHidden: getComputedStyle(document.getElementById('main')).display === 'none',"
                        "cardsAttr: document.documentElement.getAttribute('data-zenit-cards'),"
                        "title: document.title"
                        "})",
                        extensions.ScriptSpec.ScriptWorldId.ApplicationWorld,
                        lambda raw: (ov_res.update(json.loads(raw)) if raw else None, ov_loop.quit()),
                    ),
                )

            ov_view.loadFinished.connect(on_ov_load)
            ov_view.setUrl(QUrl(f"http://127.0.0.1:{serp_port}/search?q=2%2B3*4"))
            QTimer.singleShot(8000, ov_loop.quit)
            ov_loop.exec()
            self.assertTrue(ov_res.get("hasStyle"))
            self.assertTrue(ov_res.get("hasPage"))
            self.assertTrue(ov_res.get("hasHeader"))
            self.assertTrue(ov_res.get("hasForm"))
            self.assertTrue(ov_res.get("searchHidden"))
            self.assertTrue(ov_res.get("rawHidden"))
            self.assertEqual(ov_res.get("cardsAttr"), "1")
            self.assertIn("= 14", ov_res.get("pageText", ""))
            self.assertIn("14 - Google Result", ov_res.get("pageText", ""))
            self.assertEqual(ov_res.get("title"), "2 + 3 * 4 — Zenit")

            # Never inject Zenit Google skin on /sorry CAPTCHA pages
            cap_loop = QEventLoop()
            cap_res = {}
            ov_view.loadFinished.disconnect(on_ov_load)

            def on_cap_load(_ok):
                if "/sorry" not in ov_view.url().toString():
                    return
                payload = zenit_search.build_local_payload("test", [], [])
                js = zenit_search.build_zenit_google_page_js("test", "dark", "#d8c8fa", payload)
                ov_view.page().runJavaScript(
                    js,
                    extensions.ScriptSpec.ScriptWorldId.ApplicationWorld,
                    lambda injected: (cap_res.update({"injected": injected}), cap_loop.quit()),
                )

            ov_view.loadFinished.connect(on_cap_load)
            ov_view.setUrl(QUrl(f"http://127.0.0.1:{serp_port}/sorry/index"))
            QTimer.singleShot(5000, cap_loop.quit)
            cap_loop.exec()
            self.assertFalse(cap_res.get("injected"))
        finally:
            serp_srv.shutdown()
            serp_srv.server_close()

        # Lazy session restore: background tab stays queued until selected
        config.save_session(
            {
                "workspace": "Основное",
                "active_index": 0,
                "tabs": [
                    {"url": "https://example.com", "title": "First", "workspace": "Основное"},
                    {"url": "https://example.org", "title": "Second", "workspace": "Основное"},
                ],
            }
        )
        w2 = BrowserWindow()
        self.assertEqual(w2.stack.count(), 2)
        second_pane = w2.stack.widget(1)
        self.assertIn(second_pane, w2._pending_tab_urls)
        w2._select_tab(1)
        self.assertNotIn(second_pane, w2._pending_tab_urls)
        w2.close()
        w.close()
        APP.processEvents()

    def test_hover_preview_no_lag_and_zenit_search_all_paths_with_fallback(self):
        import settings_dialog
        import theme as app_theme

        def wait_until(cond, timeout_ms: int = 6000) -> bool:
            if cond():
                return True
            loop = QEventLoop()
            done = [False]
            tick = QTimer()
            tick.setInterval(25)

            def check():
                if cond():
                    done[0] = True
                    loop.quit()

            tick.timeout.connect(check)
            tick.start()
            QTimer.singleShot(timeout_ms, loop.quit)
            loop.exec()
            tick.stop()
            return done[0]

        app_theme._STYLESHEET_CACHE.clear()
        orig_builder = browser.build_stylesheet
        build_calls = []

        def tracked_builder(*args, **kwargs):
            build_calls.append(args)
            return orig_builder(*args, **kwargs)

        with (
            patch.object(browser, "build_stylesheet", side_effect=tracked_builder),
            patch.object(settings_dialog, "build_stylesheet", side_effect=tracked_builder),
        ):
            w = BrowserWindow(first_run=True)
            init_calls = len(build_calls)
            self.assertGreaterEqual(init_calls, 1)

            wiz = w._onboarding_host
            self.assertIsNotNone(wiz)
            # Hovering all option types in onboarding updates ONLY MiniBrowserPreview, never window stylesheet
            wiz._theme_btns["light"].hovered.emit()
            self.assertEqual(wiz.preview._last_state[0], "light")
            wiz._theme_btns["light"].unhovered.emit()
            self.assertEqual(wiz.preview._last_state[0], "dark")
            wiz._layout_btns["horizontal"].hovered.emit()
            self.assertEqual(wiz.preview._last_state[2], "horizontal")
            wiz._layout_btns["horizontal"].unhovered.emit()
            wiz._shape_btns["sharp"].hovered.emit()
            self.assertEqual(wiz.preview._last_state[3], "sharp")
            wiz._shape_btns["sharp"].unhovered.emit()
            wiz._wp_btns["sunset"].hovered.emit()
            self.assertEqual(wiz.preview._last_state[5], "sunset")
            wiz._wp_btns["sunset"].unhovered.emit()
            self.assertEqual(len(build_calls), init_calls)

            # Clicking a new style updates window stylesheet once; clicking same value again does not rebuild
            wiz._theme_btns["light"].click()
            self.assertEqual(len(build_calls), init_calls + 1)
            wiz._theme_btns["light"].click()
            self.assertEqual(len(build_calls), init_calls + 1)

            # Clicking non-chrome options (wallpaper / search engine) updates mini-preview without stylesheet rebuild
            wiz._wp_btns["sunset"].click()
            wiz._search_btns["Google"].click()
            self.assertEqual(len(build_calls), init_calls + 1)

            # Restore dark before finishing onboarding
            wiz._theme_btns["dark"].click()
            wiz._search_btns["Zenit"].click()
            after_toggle_calls = len(build_calls)
            wiz._next_or_finish()
            wiz._next_or_finish()
            wiz._next_or_finish()
            wiz._next_or_finish()
            wiz._next_or_finish()
            APP.processEvents()
            # Visual values didn't change on finish -> no extra stylesheet rebuild
            self.assertEqual(len(build_calls), after_toggle_calls)

            # In Settings overlay, repeated preview/preset with unchanged values does not rebuild stylesheet
            w._open_settings("appearance")
            self.assertFalse(w.settings_overlay.isHidden())
            pg = w.settings_overlay.settings_widget
            before_settings_calls = len(build_calls)
            pg._apply_preset("dark", w.config.accent_color)
            pg._live_preview()
            w._apply_visual_theme(w.config)
            self.assertEqual(len(build_calls), before_settings_calls)
            pg._apply_preset("dark", "#38bdf8")
            self.assertEqual(len(build_calls), before_settings_calls + 1)
            pg._apply_preset("dark", "#38bdf8")
            self.assertEqual(len(build_calls), before_settings_calls + 1)
            # Clicking outside card or calling close_overlay closes Settings over the active tab
            w.settings_overlay.close_overlay()
            self.assertTrue(w.settings_overlay.isHidden())

            # Zenit Search all 3 paths (Omnibox, newtab.html submit, search.html submit)
            w.show()
            w.config.search_engine = "Zenit"
            w.config.zenit_backend = "local"
            v = w.add_new_tab(None, switch=True)
            load_ok_history = []
            v.loadFinished.connect(lambda ok: load_ok_history.append(ok))
            v.setUrl(w._new_tab_url())
            self.assertTrue(
                wait_until(
                    lambda: browser.is_local_newtab_url(v.url()) and len(load_ok_history) > 0,
                    timeout_ms=10000,
                )
            )

            fake_live = {
                "card": {
                    "title": "Python",
                    "text": "Язык программирования",
                    "url": "https://ru.wikipedia.org/wiki/Python",
                    "source": "Википедия (RU)",
                },
                "results": [
                    {
                        "title": "Python Documentation",
                        "url": "https://docs.python.org/3/",
                        "snippet": "Official Python docs",
                        "source": "Zenit",
                    }
                ],
            }
            with patch.object(browser, "fetch_zenit_web_results", return_value=fake_live):
                # 1) Omnibox
                load_ok_history.clear()
                w.url_bar.setText("python docs")
                w._on_url_entered()
                self.assertTrue(
                    wait_until(
                        lambda: browser.is_local_search_url(v.url())
                        and len(load_ok_history) > 0
                        and parse_qs(v.url().query(QUrl.ComponentFormattingOption.FullyEncoded)).get("q", [""])[0] == "python docs"
                    )
                )
                self.assertTrue(all(load_ok_history))

                # 2) New tab page (#searchForm -> aveor://search?q=...)
                load_ok_history.clear()
                v.setUrl(w._new_tab_url())
                self.assertTrue(wait_until(lambda: browser.is_local_newtab_url(v.url()) and len(load_ok_history) > 0))
                load_ok_history.clear()
                v.page().runJavaScript(
                    "document.getElementById('q').value = 'blender shaders';"
                    "document.querySelector('#searchForm button[type=submit]').click();"
                )
                self.assertTrue(
                    wait_until(
                        lambda: browser.is_local_search_url(v.url())
                        and len(load_ok_history) > 0
                        and parse_qs(v.url().query(QUrl.ComponentFormattingOption.FullyEncoded)).get("q", [""])[0] == "blender shaders"
                    )
                )
                self.assertTrue(all(load_ok_history))

                # 3) Search results page (#searchForm -> aveor://search?q=...)
                load_ok_history.clear()
                v.page().runJavaScript(
                    "document.getElementById('searchInput').value = 'c++ pointers';"
                    "document.querySelector('#searchForm button[type=submit]').click();"
                )
                self.assertTrue(
                    wait_until(
                        lambda: browser.is_local_search_url(v.url())
                        and len(load_ok_history) > 0
                        and parse_qs(v.url().query(QUrl.ComponentFormattingOption.FullyEncoded)).get("q", [""])[0] == "c++ pointers"
                    )
                )
                self.assertTrue(all(load_ok_history))

            # Fallback when Wikipedia and DuckDuckGo fail / do not respond
            with (
                patch.object(zenit_search, "_fetch_bing_rss", side_effect=TimeoutError("bing down")),
                patch.object(zenit_search, "_fetch_duckduckgo_ia", side_effect=TimeoutError("ddg down")),
                patch.object(zenit_search, "_fetch_wikipedia", side_effect=TimeoutError("wiki down")),
            ):
                empty_res = zenit_search.fetch_zenit_web_results("запрос без ответа")
                self.assertEqual(empty_res, {"card": None, "results": []})

            # When online sources return empty or fail, Zenit opens normal web search results of chosen engine
            captured_external: list[QUrl] = []
            orig_set_url = v.setUrl

            def spy_set_url(u: QUrl):
                if u.scheme() in ("http", "https"):
                    captured_external.append(QUrl(u))
                    return
                orig_set_url(u)

            with (
                patch.object(browser, "fetch_zenit_web_results", side_effect=TimeoutError("wiki & ddg down")),
                patch.object(v, "setUrl", side_effect=spy_set_url),
            ):
                # Default fallback when online Zenit sources fail opens Google SERP
                w.config.zenit_backend = "local"
                load_ok_history.clear()
                w.url_bar.setText("новости науки")
                w._on_url_entered()
                self.assertTrue(wait_until(lambda: len(captured_external) >= 1))
                self.assertEqual(captured_external[-1].host(), "www.google.com")
                self.assertEqual(
                    parse_qs(captured_external[-1].query(QUrl.ComponentFormattingOption.FullyEncoded)).get("q", [""])[0],
                    "новости науки",
                )

                # Explicit DuckDuckGo search_engine fallback opens duckduckgo.com cleanly
                captured_external.clear()
                w.config.search_engine = "DuckDuckGo"
                w.navigate_to("aveor://search?q=%D0%BF%D0%BE%D0%B3%D0%BE%D0%B4%D0%B0")
                self.assertTrue(wait_until(lambda: len(captured_external) >= 1))
                self.assertEqual(captured_external[-1].host(), "duckduckgo.com")
                w.config.search_engine = "Zenit"

                # Pure math expression stays on search.html even if Wiki/DDG fail
                captured_external.clear()
                load_ok_history.clear()
                w.url_bar.setText("2 + 3 * 4")
                w._on_url_entered()
                self.assertTrue(wait_until(lambda: len(load_ok_history) > 0))
                QTest.qWait(120)
                self.assertEqual(captured_external, [])

            w.close()
            APP.processEvents()

    def test_google_sorry_429_fallback_and_safe_startup_flags(self):
        sorry_url = QUrl(
            "https://www.google.com/sorry/index?continue=https://www.google.com/search%3Fq%3Daveor%2Btest"
        )
        self.assertTrue(BrowserWindow._is_google_sorry_url(sorry_url))
        self.assertEqual(BrowserWindow._extract_sorry_query(sorry_url), "aveor test")

        fake_429 = MagicMock()
        fake_429.errorDomain.return_value = QWebEngineLoadingInfo.ErrorDomain.HttpStatusCodeDomain
        fake_429.errorCode.return_value = 429
        t_429, _, is_cert_429 = BrowserWindow._describe_loading_error(fake_429)
        self.assertIn("429", t_429)
        self.assertFalse(is_cert_429)

        cfg = BrowserConfig()
        normal_flags = browser._build_chromium_flags(cfg, safe_mode=False)
        self.assertNotIn("--disable-gpu-sandbox", normal_flags)
        self.assertNotIn("--no-sandbox", normal_flags)
        safe_flags = browser._build_chromium_flags(cfg, safe_mode=True)
        for flag in ("--disable-gpu", "--disable-gpu-compositing", "--disable-d3d11"):
            self.assertIn(flag, safe_flags)
        self.assertNotIn("--no-sandbox", safe_flags)
        ns_flags = browser._build_chromium_flags(cfg, safe_mode=False, no_sandbox=True)
        self.assertIn("--no-sandbox", ns_flags)

        w_ns = BrowserWindow("about:blank", no_sandbox=True)
        self.assertFalse(w_ns.sandbox_warning_banner.isHidden())
        w_ns.close()

        w = BrowserWindow("about:blank")
        v = w.current_view()
        w._zenit_queries[v.page()] = "aveor test"

        captured: list[QUrl] = []
        with patch.object(v, "setUrl", side_effect=lambda u: captured.append(QUrl(u))):
            info1 = MagicMock()
            info1.status.return_value = QWebEngineLoadingInfo.LoadStatus.LoadFailedStatus
            info1.url.return_value = sorry_url
            info1.isDownload.return_value = False
            info1.errorDomain.return_value = QWebEngineLoadingInfo.ErrorDomain.HttpStatusCodeDomain
            info1.errorCode.return_value = 429
            info1.errorString.return_value = "HTTP 429"
            w._on_loading_changed(info1, v)

            self.assertEqual(len(captured), 1)
            self.assertEqual(captured[0].host(), "duckduckgo.com")

            info2 = MagicMock()
            info2.status.return_value = QWebEngineLoadingInfo.LoadStatus.LoadFailedStatus
            info2.url.return_value = captured[0]
            info2.isDownload.return_value = False
            info2.errorDomain.return_value = QWebEngineLoadingInfo.ErrorDomain.ConnectionErrorDomain
            info2.errorCode.return_value = -106
            info2.errorString.return_value = "ERR_INTERNET_DISCONNECTED"
            w._on_loading_changed(info2, v)

            self.assertEqual(len(captured), 2)
            self.assertTrue(browser.is_local_search_url(captured[1]))

        w.close()

    def test_block1_clone_closed_windows_crash_recovery_floating_dnd(self):
        # 1) Clone tab places duplicate right after source and preserves zoom
        w = BrowserWindow("https://example.com")
        w.add_new_tab(QUrl("https://example.org"), label="Org", switch=False)
        w._select_tab(0)
        w.current_view().setZoomFactor(1.25)
        cloned = w.clone_tab(0)
        self.assertIsNotNone(cloned)
        self.assertEqual(w.stack.count(), 3)
        self.assertEqual(w.stack.currentIndex(), 1)
        self.assertAlmostEqual(cloned.zoomFactor(), 1.25)

        # 2) Drag-and-drop vertical tabs & dropped URLs
        w.v_tab_list.tab_move_requested.emit(1, 2)
        self.assertEqual(w.stack.currentIndex(), 2)
        mime = QMimeData()
        mime.setUrls([QUrl("https://dropped.example/")])
        extracted = w._extract_dropped_urls(mime)
        self.assertEqual(len(extracted), 1)
        self.assertEqual(extracted[0].host(), "dropped.example")

        # 3) Floating mode toggles WindowStaysOnTopHint & compact size, then restores
        orig_size = w.size()
        w._toggle_floating_mode()
        self.assertTrue(w._floating_mode)
        self.assertTrue(bool(w.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        self.assertTrue(w.sidebar.isHidden())
        self.assertLess(w.size().width(), orig_size.width())
        self.assertLess(w.size().height(), orig_size.height())
        w._toggle_floating_mode()
        self.assertFalse(w._floating_mode)
        self.assertFalse(bool(w.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        self.assertEqual(w.size(), orig_size)

        # 4) Closing window records entry in _CLOSED_WINDOWS and reopen_closed_window restores it
        w.close()
        APP.processEvents()
        self.assertGreaterEqual(len(browser._CLOSED_WINDOWS), 1)
        reopened = w.reopen_closed_window()
        self.assertIsNotNone(reopened)
        self.assertGreaterEqual(reopened.stack.count(), 3)
        reopened.close()
        APP.processEvents()

        # 5) Crash recovery banner appears when .session_dirty exists and restore_session=False
        cfg = BrowserConfig(restore_session=False)
        cfg.save()
        config.save_session({
            "workspace": "Основное",
            "active_index": 0,
            "tabs": [
                {"url": "https://crash-one.example/", "title": "One", "workspace": "Основное", "pinned": False},
                {"url": "https://crash-two.example/", "title": "Two", "workspace": "Основное", "pinned": False},
            ],
        })
        browser._session_dirty_path().write_text("crashed", encoding="utf-8")
        w_rec = BrowserWindow()
        self.assertFalse(w_rec.crash_banner.isHidden())
        w_rec.crash_banner.btn_restore.click()
        self.assertTrue(w_rec.crash_banner.isHidden())
        self.assertEqual(w_rec.stack.count(), 2)
        w_rec.close()

    def test_block2_passwords_domain_rules_sync_backup_and_permissions(self):
        import security_data

        td = Path(self._tmp.name)
        # 1) Encrypted PasswordManager roundtrip & exact origin matching (no subdomain/HTTP)
        pm = security_data.PasswordManager()
        entry = pm.add_or_update("www.github.com", "kruassan", "s3cr3t-pass!")
        self.assertEqual(entry["domain"], "github.com")
        pm2 = security_data.PasswordManager()
        self.assertEqual(len(pm2.match_domain("gist.github.com")), 0)
        self.assertEqual(len(pm2.match_origin("http://github.com/login")), 0)
        self.assertEqual(len(pm2.match_origin("https://www.github.com/login")), 1)
        self.assertEqual(pm2.match_origin("https://www.github.com/login")[0]["password"], "s3cr3t-pass!")

        # 2) DomainRulesManager wildcard + BrowserWindow application
        rm = security_data.DomainRulesManager()
        rm.set_rule("*.example.org", {"adblock": "allow", "dark_mode": "force", "popups": "allow", "zoom": 1.4, "js_enabled": False})
        matched = rm.match("docs.example.org")
        self.assertIsNotNone(matched)
        self.assertEqual(matched["zoom"], 1.4)
        self.assertFalse(matched["js_enabled"])

        w = BrowserWindow("about:blank")
        v = w.current_view()
        with patch.object(v, "url", return_value=QUrl("https://docs.example.org/page")):
            w._apply_domain_rule_to_view(v)
        self.assertAlmostEqual(v.zoomFactor(), 1.4)
        self.assertFalse(v.page().settings().testAttribute(v.page().settings().WebAttribute.JavascriptEnabled))

        # 3) Permission default policy 'deny' rejects without banner
        w.config.permission_defaults["notifications"] = "deny"
        perm = MagicMock()
        perm.isValid.return_value = True
        perm.permissionType.return_value = QWebEnginePermission.PermissionType.Notifications
        w._on_permission_requested(v.page(), perm)
        perm.deny.assert_called_once()
        self.assertTrue(w.permission_banner.isHidden())

        # 4) PasswordSaveBanner prompt: must ignore spoofed domain & non-HTTPS, use page.url()
        w.on_password_submitted(json.dumps({"domain": "gitlab.com", "username": "u1", "password": "pw1"}), v.page())
        self.assertTrue(w.password_banner.isHidden())
        with patch.object(v.page(), "url", return_value=QUrl("https://gitlab.com/users/sign_in")):
            w.on_password_submitted(json.dumps({"domain": "evil.com", "username": "u1", "password": "pw1"}), v.page())
        self.assertFalse(w.password_banner.isHidden())
        w.password_banner.btn_save.click()
        self.assertTrue(w.password_banner.isHidden())
        self.assertEqual(len(w.password_mgr.match_origin("https://gitlab.com")), 1)
        self.assertEqual(len(w.password_mgr.match_origin("https://evil.com")), 0)

        # 5) Encrypted sync bundle export/import & wrong-password rejection
        w.config.bookmarks.append({"title": "GitLab", "url": "https://gitlab.com"})
        w.config.save()
        sync_file = td / "sync_pkg.aveor"
        security_data.export_sync_bundle(sync_file, "master-key-123")
        with self.assertRaises(ValueError):
            security_data.import_sync_bundle(sync_file, "wrong-key")

        w.password_mgr.clear()
        w.domain_rules.delete_rule("*.example.org")
        res = security_data.import_sync_bundle(sync_file, "master-key-123", merge=True)
        self.assertGreaterEqual(res["passwords"], 2)
        self.assertGreaterEqual(res["domain_rules"], 1)

        # 6) ZIP profile backup & restore
        bak_zip = td / "profile_bak.zip"
        security_data.create_profile_backup_zip(bak_zip)
        self.assertTrue(bak_zip.exists())
        (td / "domain_rules.json").unlink(missing_ok=True)
        restored = security_data.restore_profile_backup_zip(bak_zip)
        self.assertIn("domain_rules.json", restored)
        self.assertTrue((td / "domain_rules.json").exists())
        w.close()

    def test_stage1_security_hardening(self):
        import zipfile
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        import chrome_extensions
        import extensions
        import power_tools
        import security_data

        td = Path(self._tmp.name)

        # 1.1: Console __AVEOR_PW__ must not trigger password banner
        w = BrowserWindow("about:blank")
        v = w.current_view()
        with patch.object(v.page(), "url", return_value=QUrl("https://bank.example/login")):
            w._on_console_action_message(
                '__AVEOR_PW__:{"domain":"google.com","username":"u","password":"p"}',
                v.page(),
            )
        self.assertTrue(w.password_banner.isHidden())
        w.close()

        # 1.2: ZIP & sync bundle reject builtin script overwrite, non-.js, and dangerous defaults
        mal_zip = td / "malicious.zip"
        with zipfile.ZipFile(mal_zip, "w") as zf:
            zf.writestr("extensions/adblock_lite.js", "alert(1);")
            zf.writestr("extensions/evil.exe", "MZ")
            zf.writestr("extensions/custom.js", "console.log('ok');")
            zf.writestr(
                "config.json",
                json.dumps({"proxy_enabled": True, "permission_defaults": {"camera": "allow"}}),
            )
        summary = security_data.inspect_profile_backup_zip(mal_zip)
        self.assertEqual(summary["extensions"], ["custom.js"])
        self.assertTrue(summary["proxy_enabled"])
        self.assertEqual(summary["allow_permissions"], ["camera"])
        restored = security_data.restore_profile_backup_zip(mal_zip)
        self.assertNotIn("extensions/adblock_lite.js", restored)
        self.assertNotIn("extensions/evil.exe", restored)
        self.assertNotIn("extensions/custom.js", restored)
        cfg_loaded = config.BrowserConfig.load()
        self.assertFalse(cfg_loaded.proxy_enabled)
        self.assertNotEqual(cfg_loaded.permission_defaults.get("camera"), "allow")

        # 1.2: Chrome extension manifest permissions reader
        ext_dir = td / "sample_ext"
        ext_dir.mkdir(exist_ok=True)
        (ext_dir / "manifest.json").write_text(
            json.dumps({"name": "DemoExt", "permissions": ["storage"], "host_permissions": ["https://*/*"]}),
            encoding="utf-8",
        )
        name, perms, hosts = chrome_extensions.read_extension_manifest_permissions(ext_dir)
        self.assertEqual(name, "DemoExt")
        self.assertEqual(perms, ["storage"])
        self.assertEqual(hosts, ["https://*/*"])

        # 1.3: youtube_enhancer has no #confirm-button click and restores video state; builtins come from code
        yt_code = extensions.BUILTIN_EXTENSIONS["youtube_enhancer.js"][3]
        self.assertNotIn("#confirm-button", yt_code)
        self.assertIn("savedState", yt_code)
        fake_builtin = config.DATA_DIR / "extensions" / "adblock_lite.js"
        fake_builtin.parent.mkdir(parents=True, exist_ok=True)
        fake_builtin.write_text("// tampered", encoding="utf-8")
        prof = CefProfileAdapter(td)
        em = extensions.ExtensionManager(prof, extensions_dir=fake_builtin.parent)
        em.apply(["adblock_lite"])
        applied_scripts = [s.sourceCode() for s in prof.scripts().toList()]
        self.assertTrue(any("aveor-adblock-cosmetic" in sc for sc in applied_scripts))
        self.assertFalse(any("// tampered" in sc for sc in applied_scripts))

        # 1.4: Ed25519 update manifest verification
        priv = Ed25519PrivateKey.generate()
        pub_hex = priv.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        ).hex()
        manifest_bytes = json.dumps(
            {
                "version": "9.9.9",
                "filename": "Aveor-Setup-9.9.9.exe",
                "sha256": "a" * 64,
                "size": 1234,
            }
        ).encode("utf-8")
        sig = priv.sign(manifest_bytes)
        verified = power_tools.verify_update_manifest(manifest_bytes, sig, public_key_hex=pub_hex)
        self.assertEqual(verified["version"], "9.9.9")
        with self.assertRaises(ValueError):
            power_tools.verify_update_manifest(manifest_bytes, b"\x00" * 64, public_key_hex=pub_hex)

        # 1.5: --untrusted-args isolation
        cli, sm, nsb = browser._parse_startup_args(
            ["Aveor.exe", "--untrusted-args", "https://example.com", "--no-sandbox", "--safe-mode"]
        )
        self.assertEqual(cli, [])
        self.assertFalse(sm)
        self.assertFalse(nsb)
        cli2, sm2, nsb2 = browser._parse_startup_args(
            ["Aveor.exe", "--untrusted-args", "https://example.com/page"]
        )
        self.assertEqual(cli2, ["https://example.com/page"])
        self.assertFalse(sm2)
        self.assertFalse(nsb2)
        cli3, _, _ = browser._parse_startup_args(
            ["Aveor.exe", "--untrusted-args", "javascript:alert(1)"]
        )
        self.assertEqual(cli3, [])

    def test_stage2_data_loss_prevention(self):
        import security_data

        td = Path(self._tmp.name)

        # 1) Corrupt config.json is backed up as .bak and warning is recorded
        cfg_path = td / "config.json"
        corrupt_cfg = "{bad json!!!"
        cfg_path.write_text(corrupt_cfg, encoding="utf-8")
        cfg_loaded = config.BrowserConfig.load(cfg_path)
        self.assertIsInstance(cfg_loaded, config.BrowserConfig)
        self.assertTrue((td / "config.json.bak").exists())
        self.assertEqual((td / "config.json.bak").read_text(encoding="utf-8"), corrupt_cfg)
        self.assertTrue(bool(config.LAST_CONFIG_LOAD_ERROR))

        # 2) Corrupt passwords.aveor is backed up, write-locked (read_only=True), and BrowserWindow still starts
        pw_path = td / "passwords.aveor"
        pw_path.write_bytes(b"AVEOR_CORRUPT_BYTES")
        pm = security_data.PasswordManager(pw_path)
        self.assertTrue(pm.read_only)
        self.assertTrue(bool(pm.load_error))
        self.assertTrue((td / "passwords.aveor.bak").exists())
        with self.assertRaises(RuntimeError):
            pm.add_or_update("example.com", "u", "p")
        self.assertEqual(pw_path.read_bytes(), b"AVEOR_CORRUPT_BYTES")

        # 3) Corrupt domain_rules.json is backed up and write-locked
        dr_path = td / "domain_rules.json"
        dr_path.write_text("[not-a-dict]", encoding="utf-8")
        dm = security_data.DomainRulesManager(dr_path)
        self.assertTrue(dm.read_only)
        self.assertTrue(bool(dm.load_error))
        self.assertTrue((td / "domain_rules.json.bak").exists())
        with self.assertRaises(RuntimeError):
            dm.set_rule("example.com", {"zoom": 1.2})

        # 4) BrowserWindow starts cleanly with corrupt files and records startup warnings
        w = BrowserWindow("about:blank")
        self.assertTrue(len(w._startup_data_warnings) >= 2)
        w.close()

        # 5) ZIP backup re-encrypts passwords with user password and restores cleanly
        pw_path.unlink(missing_ok=True)
        dr_path.unlink(missing_ok=True)
        pm_ok = security_data.PasswordManager(pw_path)
        pm_ok.add_or_update("portable.example", "alice", "pw-123")
        zip_bak = td / "portable_bak.zip"
        security_data.create_profile_backup_zip(zip_bak, password="zip-secret-99")
        pw_path.unlink(missing_ok=True)
        with self.assertRaises(ValueError):
            security_data.restore_profile_backup_zip(zip_bak, password="")
        restored = security_data.restore_profile_backup_zip(zip_bak, password="zip-secret-99")
        self.assertIn("passwords.aveor", restored)
        pm_restored = security_data.PasswordManager(pw_path)
        self.assertEqual(len(pm_restored.match_origin("https://portable.example")), 1)

    def test_stage3_encryption_and_migration(self):
        import hashlib
        import hmac
        import struct
        import zlib
        import security_data

        td = Path(self._tmp.name)

        # 1) V2 AES-256-GCM + 600k PBKDF2 + AAD tamper check
        blob = security_data.encrypt_bytes_with_password(b"secret-payload", "pw-strong")
        self.assertTrue(blob.startswith(b"AVEOR_ENC_V2"))
        _magic, iters, _salt, _nonce = struct.unpack(">12sI16s12s", blob[:44])
        self.assertEqual(iters, 600_000)
        self.assertEqual(security_data.decrypt_bytes_with_password(blob, "pw-strong"), b"secret-payload")
        with self.assertRaises(ValueError):
            security_data.decrypt_bytes_with_password(blob, "wrong-pw")
        for idx in (0, 14, 25, len(blob) - 1):
            tampered = bytearray(blob)
            tampered[idx] ^= 0x01
            with self.assertRaises(ValueError):
                security_data.decrypt_bytes_with_password(bytes(tampered), "pw-strong")

        # 2) Legacy AVEOR_ENC_V1 & AVEOR_SYNC_V1 migration
        salt = b"\x11" * 16
        enc_key, mac_key = security_data._derive_keys("legacy-pw", salt)
        plain_sync = json.dumps({"version": 1, "config": {}, "passwords": [], "domain_rules": {}}).encode("utf-8")
        comp = zlib.compress(plain_sync)
        stream = security_data._keystream(enc_key, len(comp))
        ct = bytes(a ^ b for a, b in zip(comp, stream, strict=True))
        body = b"AVEOR_ENC_V1" + salt + ct
        tag = hmac.new(mac_key, body, hashlib.sha256).digest()
        v1_sync_file = td / "legacy.aveor"
        v1_sync_file.write_bytes(b"AVEOR_SYNC_V1\n" + body + tag)
        res = security_data.import_sync_bundle(v1_sync_file, "legacy-pw", merge=True)
        self.assertEqual(res["domain_rules"], 0)
        self.assertTrue((td / "legacy.aveor.v1.bak").exists())
        self.assertTrue(v1_sync_file.read_bytes().startswith(b"AVEOR_SYNC_V2\n"))

        # 3) Legacy AVEOR_LOCL1 migration to DPAPI & no fallback write when DPAPI unavailable
        locl_salt = b"\x22" * 16
        lk_enc, lk_mac = security_data._derive_keys(security_data._local_machine_secret(), locl_salt)
        locl_plain = json.dumps([{"domain": "old.example", "username": "u", "password": "p"}]).encode("utf-8")
        locl_ct = bytes(a ^ b for a, b in zip(locl_plain, security_data._keystream(lk_enc, len(locl_plain)), strict=True))
        locl_body = b"AVEOR_ENC_V1" + locl_salt + locl_ct
        locl_tag = hmac.new(lk_mac, locl_body, hashlib.sha256).digest()
        locl_path = td / "locl_pw.aveor"
        locl_path.write_bytes(b"AVEOR_LOCL1" + locl_body + locl_tag)
        pm_mig = security_data.PasswordManager(locl_path)
        self.assertEqual(len(pm_mig.match_origin("https://old.example")), 1)
        self.assertTrue((td / "locl_pw.aveor.v1.bak").exists())
        self.assertTrue(locl_path.read_bytes().startswith(b"AVEOR_DPAPI1"))

        with patch.object(security_data, "_dpapi_protect", return_value=None):
            with self.assertRaises(RuntimeError):
                security_data.protect_local_vault(b"test")

    def test_stage5_performance_and_deferred_writes(self):
        import power_tools

        td = Path(self._tmp.name)

        # Balanced mode no longer caps renderer-process-limit or raster-threads
        cfg = BrowserConfig(performance_mode="balanced")
        flags = browser._build_chromium_flags(cfg, safe_mode=False)
        self.assertNotIn("--renderer-process-limit=4", flags)
        self.assertNotIn("--num-raster-threads=2", flags)

        # HistoryManager & StatsManager defer disk writes until flush()
        hm_path = td / "deferred_history.json"
        hm = HistoryManager(hm_path)
        hm.add("Example", "https://example.com")
        self.assertFalse(hm_path.exists())
        hm.flush()
        self.assertTrue(hm_path.exists())

        sm_path = td / "deferred_stats.json"
        sm = power_tools.StatsManager(sm_path)
        sm.record_page("example.com")
        self.assertFalse(sm_path.exists())
        sm.flush()
        self.assertTrue(sm_path.exists())

    def test_stage6_yandex_removed_and_privacy(self):
        import extensions
        import suggestions

        td = Path(self._tmp.name)

        # 1) Legacy Yandex config resets to Zenit on load
        legacy_cfg = td / "legacy_yandex_cfg.json"
        legacy_cfg.write_text(json.dumps({"search_engine": "Yandex", "zenit_backend": "yandex"}), encoding="utf-8")
        loaded = BrowserConfig.load(legacy_cfg)
        self.assertEqual(loaded.search_engine, "Zenit")
        self.assertEqual(loaded.zenit_backend, "auto")
        self.assertNotIn("Yandex", config.SEARCH_ENGINES)
        self.assertNotIn("yandex", config.ZENIT_BACKENDS)

        # 2) AdBlock still blocks Yandex trackers
        self.assertIn("an.yandex.ru", extensions.AD_HOSTS_SET)
        self.assertIn("mc.yandex.ru", extensions.AD_HOSTS_SET)
        self.assertIn("adfox.ru", extensions.AD_HOSTS_SET)

        # 3) suggestions.py never calls Yandex even when Google fails
        called_urls: list[str] = []
        with patch.object(suggestions, "_fetch_opensearch_list", side_effect=lambda u: called_urls.append(u) or []):
            suggestions.fetch_search_suggestions("aveor test", engine="Google")
        self.assertTrue(all("yandex" not in u for u in called_urls))

        # 4) Incognito never spawns web suggest workers
        w_inc = BrowserWindow("about:blank", incognito=True)
        with patch.object(w_inc, "_spawn_suggest_worker") as spy_spawn:
            w_inc._on_url_edited("secret query")
            w_inc._fetch_suggestions()
            spy_spawn.assert_not_called()
        w_inc.close()

        # 5) newtab.html has no google.com/s2/favicons or Yandex
        nt_html = (Path(__file__).resolve().parent / "newtab.html").read_text(encoding="utf-8")
        self.assertNotIn("google.com/s2/favicons", nt_html)
        self.assertNotIn("Yandex", nt_html)

    def test_adblock_interceptor_thread_safety(self):
        import threading
        import time
        from PySide6.QtCore import QThread

        w = BrowserWindow("about:blank")
        observed_threads: list[QThread] = []
        orig_handler = w._on_request_blocked

        def spy_handler(site_key: str, req_host: str):
            observed_threads.append(QThread.currentThread())
            orig_handler(site_key, req_host)

        w.ext_manager.interceptor.request_blocked.disconnect()
        w.ext_manager.interceptor.request_blocked.connect(spy_handler, Qt.ConnectionType.QueuedConnection)

        fake_info = MagicMock()
        fake_info.requestUrl.return_value = QUrl("https://doubleclick.net/ad.js")
        fake_info.firstPartyUrl.return_value = QUrl("https://www.youtube.com/watch?v=1")

        t = threading.Thread(target=lambda: w.ext_manager.interceptor.interceptRequest(fake_info))
        t.start()
        t.join(timeout=5)
        for _ in range(50):
            APP.processEvents()
            if observed_threads:
                break
            time.sleep(0.02)
        self.assertEqual(len(observed_threads), 1)
        self.assertEqual(observed_threads[0], APP.thread())
        fake_info.block.assert_called_once_with(True)
        self.assertEqual(w._blocked_by_host.get("www.youtube.com"), 1)
        self.assertEqual(w.stats_mgr.data.get("ads_blocked"), 1)
        self.assertNotIn("Aveor/", w.profile.httpUserAgent())
        w.close()

    def test_block3_block4_power_tools_ui_builder_and_i18n(self):
        from datetime import datetime
        import i18n
        import power_tools

        # 1) AutomationManager
        am = power_tools.AutomationManager()
        macro = am.add_macro(
            "Fill & Click",
            "https://example.com",
            [{"type": "fill", "selector": "#q", "value": "aveor"}, {"type": "click", "selector": "#go"}],
        )
        self.assertEqual(len(am.list_macros()), 1)
        js = power_tools.AutomationManager.build_steps_js(macro["steps"])
        self.assertIn("#q", js)
        self.assertTrue(am.delete_macro(macro["id"]))

        # 2) SiteScheduler due once per day
        sched = power_tools.SiteScheduler()
        t = sched.add_task("https://news.ycombinator.com", "09:30", "HN")
        dt = datetime(2026, 12, 28, 9, 30)
        due1 = sched.due_tasks(now=dt)
        self.assertEqual(len(due1), 1)
        self.assertEqual(due1[0]["id"], t["id"])
        due2 = sched.due_tasks(now=dt)
        self.assertEqual(len(due2), 0)

        # 3) StatsManager & Diagnostics
        sm = power_tools.StatsManager()
        sm.record_launch()
        sm.record_page("www.python.org")
        sm.record_page("python.org")
        sm.record_blocked(3)
        self.assertEqual(sm.data["launches"], 1)
        self.assertEqual(sm.data["pages_loaded"], 2)
        self.assertEqual(sm.top_domains(1)[0], ("python.org", 2))
        diag = power_tools.run_diagnostics(check_network=False)
        self.assertEqual(diag["app_version"], "1.1.1")
        self.assertIn("МБ", diag["profile_size_mb"])

        # 4) i18n + UI Builder (sidebar right + toolbar buttons + English)
        self.assertEqual(i18n.tr("settings", "en"), "Settings")
        w = BrowserWindow("about:blank")
        w.config.language = "en"
        w.config.sidebar_position = "right"
        w.config.toolbar_buttons = ["back", "settings", "menu"]
        w.apply_config(w.config)
        self.assertEqual(w.url_bar.placeholderText(), "Search with Zenit or enter URL")
        self.assertEqual(w.body_layout.indexOf(w.sidebar), 1)
        self.assertFalse(w.btn_back.isHidden())
        self.assertTrue(w.btn_forward.isHidden())
        self.assertTrue(w.btn_downloads.isHidden())
        self.assertFalse(w.btn_settings.isHidden())
        self.assertNotEqual(w.nav_row.indexOf(w.btn_win_min), -1)
        self.assertNotEqual(w.nav_row.indexOf(w.btn_win_max), -1)
        self.assertNotEqual(w.nav_row.indexOf(w.btn_win_close), -1)
        self.assertFalse(w.btn_win_min.isHidden())
        self.assertFalse(w.btn_win_max.isHidden())
        self.assertFalse(w.btn_win_close.isHidden())

        # Settings UI Builder live preview, retranslation & toolbar reordering
        pg = SettingsDialog(w.config, w.ext_manager, w).page_widget
        self.assertTrue(hasattr(pg, "ui_builder_preview"))
        en_idx = pg.combo_language.findData("en")
        pg.combo_language.setCurrentIndex(en_idx)
        self.assertEqual(pg.btn_save.text(), "Save & Apply")
        self.assertEqual(pg.nav.item(0).text(), "General")
        self.assertEqual(pg.nav.item(1).text(), "Appearance")
        pg.close()
        w.close()

    def test_block5_search_commands_and_new_logo(self):
        icons_dir = browser.BASE_DIR / "icons"
        self.assertTrue((icons_dir / "aveor_logo.png").exists())
        self.assertTrue((icons_dir / "author_404.png").exists())
        self.assertTrue((icons_dir / "aveor.ico").exists())

        w = BrowserWindow("about:blank")
        self.assertFalse(w._handle_search_command("обычный запрос"))

        # 404 shows Author404Overlay
        self.assertTrue(w._handle_search_command("404"))
        self.assertFalse(w.author_404_overlay.isHidden())
        w.author_404_overlay.hide()

        # Poli starts PawOverlayWidget
        self.assertTrue(w._handle_search_command("Poli"))
        self.assertFalse(w.paw_overlay.isHidden())
        w.paw_overlay._timer.stop()
        w.paw_overlay.hide()

        # Disco changes accent via timer
        self.assertTrue(w._handle_search_command("Disco"))
        self.assertTrue(w._disco_timer.isActive())
        w._disco_timer.stop()

        # Matrix, Flip, Antigravity execute JS on active page
        with patch.object(w.current_view().page(), "runJavaScript") as js_mock:
            self.assertTrue(w._handle_search_command("Matrix"))
            self.assertTrue(w._handle_search_command("Flip"))
            self.assertTrue(w._handle_search_command("Antigravity"))
            self.assertEqual(js_mock.call_count, 3)

        # Shut fuck up closes windows & triggers quit
        with patch.object(APP, "quit"):
            self.assertTrue(w._handle_search_command("Shut fuck up"))

    def test_cef_devtools_and_lifecycle(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class _PageHandler(BaseHTTPRequestHandler):
            timeout = 1.0

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b"<html><body><h1 id='h'>DevTools Test</h1></body></html>")

            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _PageHandler)
        srv.daemon_threads = True
        port = srv.server_port
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def wait_until(cond, timeout_ms: int = 4000) -> bool:
            if cond():
                return True
            loop = QEventLoop()
            ok = [False]
            t = QTimer()
            t.setInterval(25)

            def check():
                if cond():
                    ok[0] = True
                    loop.quit()

            t.timeout.connect(check)
            t.start()
            QTimer.singleShot(timeout_ms, loop.quit)
            loop.exec()
            t.stop()
            return ok[0]

        try:
            w = BrowserWindow("about:blank")
            w.show()
            v = w.current_view()
            v.setUrl(QUrl(f"http://127.0.0.1:{port}/"))
            self.assertTrue(wait_until(lambda: v._cef_browser is not None and f":{port}/" in v.url().toString()))
            b = v._cef_browser

            # Lifecycle compatibility for Addons.freeze_background()
            w.add_new_tab(QUrl("about:blank"), switch=False)
            w.addons.freeze_background()

            # 1) Open DevTools panel via open_devtools()
            w.open_devtools()
            self.assertFalse(w.devtools_panel.isHidden())
            self.assertTrue(
                wait_until(lambda: b.HasDevTools() and w.devtools_panel.dev_view._embedded_hwnd != 0)
            )

            # 2) Close DevTools
            w.open_devtools()
            self.assertTrue(w.devtools_panel.isHidden())
            self.assertTrue(wait_until(lambda: not b.HasDevTools()))
            self.assertEqual(w.devtools_panel.dev_view._embedded_hwnd, 0)

            # 3) Reopen DevTools
            w.open_devtools()
            self.assertFalse(w.devtools_panel.isHidden())
            self.assertTrue(
                wait_until(lambda: b.HasDevTools() and w.devtools_panel.dev_view._embedded_hwnd != 0)
            )

            # 4) Popout into AveorDevToolsWindow & dock back
            w._popout_devtools()
            self.assertEqual(len(w._devtools_windows), 1)
            dt_win = w._devtools_windows[0]
            self.assertTrue(wait_until(lambda: b.HasDevTools() and dt_win.dev_view._embedded_hwnd != 0))
            w._dock_devtools_window(dt_win)
            self.assertFalse(w.devtools_panel.isHidden())
            self.assertTrue(
                wait_until(lambda: b.HasDevTools() and w.devtools_panel.dev_view._embedded_hwnd != 0)
            )

            # 5) Close tab while DevTools is open -> no RuntimeError/CEF shutdown, remaining tab still works
            v2 = w.add_new_tab(QUrl(f"http://127.0.0.1:{port}/"), switch=False)
            self.assertTrue(wait_until(lambda: v2._cef_browser is not None))
            idx_cur = w.stack.currentIndex()
            w.close_tab(idx_cur)
            self.assertTrue(wait_until(lambda: w.devtools_panel.isHidden()))
            w._select_tab(w._find_pane_index_for_view(v2))
            self.assertIs(w.current_view(), v2)
            w.open_devtools()
            self.assertTrue(
                wait_until(
                    lambda: v2._cef_browser.HasDevTools() and w.devtools_panel.dev_view._embedded_hwnd != 0
                )
            )
            w.open_devtools()
            w.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cef_run_javascript_trusted_types_csp(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class _CspHandler(BaseHTTPRequestHandler):
            timeout = 1.0

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Connection", "close")
                self.send_header("Content-Security-Policy", "require-trusted-types-for 'script'")
                self.end_headers()
                self.wfile.write(b"<html><head><title>CSP Test</title></head><body>OK</body></html>")

            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _CspHandler)
        srv.daemon_threads = True
        port = srv.server_port
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            w = BrowserWindow("about:blank")
            w.show()
            v = w.current_view()
            loop = QEventLoop()
            v.loadFinished.connect(lambda _ok: loop.quit() if f":{port}/" in v.url().toString() else None)
            v.setUrl(QUrl(f"http://127.0.0.1:{port}/"))
            QTimer.singleShot(5000, loop.quit)
            loop.exec()

            res = []
            lp2 = QEventLoop()
            v.page().runJavaScript(
                'document.readyState + "|" + document.title',
                lambda val: (res.append(val), lp2.quit()),
            )
            QTimer.singleShot(4000, lp2.quit)
            lp2.exec()
            self.assertEqual(res, ["complete|CSP Test"])
            w.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_stage2_m3e_widgets_and_animations(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QComboBox, QMenu, QScrollArea
        import widgets

        widgets.install_m3_popup_decorator(APP)

        sw = widgets.ToggleSwitch(False, "dark", "#d8c8fa")
        sw.setChecked(True)
        self.assertTrue(sw.isChecked())

        row = widgets.M3SwitchRow("Test Switch", False, "dark", "#d8c8fa")
        row.setChecked(True)
        self.assertTrue(row.isChecked())
        self.assertEqual(row.text(), "Test Switch")

        btn = widgets.M3ExpressiveButton("Action", variant="filled", mode="dark", accent="#ff2e63")
        btn.setCheckable(True)
        btn.setChecked(True)
        btn.repaint()

        split = widgets.M3SplitButton("Save", variant="tonal", size="md")
        split_menu = widgets.M3Menu(split)
        split_menu.addAction("Save As")
        split.set_menu(split_menu)
        self.assertTrue(split_menu.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))

        seg = widgets.M3SegmentedButtonGroup("dark", "#d8c8fa")
        seg.add_segment("a", "Alpha")
        seg.add_segment("b", "Beta")
        seg.set_current("b")
        self.assertEqual(seg.current_key(), "b")

        loader = widgets.M3LoadingIndicator(contained=True)
        loader._step()
        loader.repaint()
        loader.stop()

        sf = widgets.M3ScrollField(13, 10, 24, size="sm")
        sf.setValue(16)
        self.assertEqual(sf.value(), 16)

        tb = widgets.M3FloatingToolbar(Qt.Orientation.Horizontal, vibrant=True)
        tb.add_widget(btn)

        fab = widgets.M3FabMenu()
        fab.add_item("one", "First", "plus")
        fab.add_item("two", "Second", "star")
        fab.open_menu()
        self.assertFalse(fab.items_host.isHidden())
        fab.close_menu()
        self.assertTrue(fab.items_host.isHidden())

        sa = QScrollArea()
        widgets.apply_m3_scrollbars(sa, "dark", "#d8c8fa")
        self.assertIsInstance(sa.verticalScrollBar(), widgets.M3ScrollBar)

        qm = QMenu()
        qm.addAction("Item 1")
        qm.show()
        APP.processEvents()
        self.assertTrue(qm.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
        self.assertTrue(bool(qm.windowFlags() & Qt.WindowType.NoDropShadowWindowHint))
        qm.close()

        cb = QComboBox()
        cb.addItems(["A", "B"])
        cb.showPopup()
        APP.processEvents()
        popup_win = cb.view().window()
        self.assertTrue(popup_win.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
        popup_img = popup_win.grab().toImage()
        self.assertEqual(popup_img.pixelColor(popup_win.width() // 2, popup_win.height() // 2).alpha(), 255)
        self.assertEqual(popup_img.pixelColor(0, 0).alpha(), 0)
        cb.hidePopup()

        ib = widgets.M3IconButton("star", "star_filled", variant="tonal", size_key="md")
        ib.setCheckable(True)
        ib.setChecked(True)
        ib.repaint()

        tf = widgets.M3TextField("Domain", "example.com", leading_icon="globe", supporting_text="Required")
        tf.setText("aveor.dev")
        self.assertEqual(tf.text(), "aveor.dev")
        tf.set_error("Invalid")
        self.assertEqual(tf.lbl_support.text(), "Invalid")

        vmenu = widgets.M3Menu(vibrant=True)
        self.assertEqual(vmenu.property("vibrant"), "true")

        toast = widgets.ToastNotification()
        toast.show_toast("Saved", "sparkles", "dark", "#d8c8fa", duration_ms=100, action_text="Undo")
        self.assertTrue(toast.btn_action.isVisible())
        toast.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
