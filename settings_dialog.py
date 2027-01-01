import copy
import json
import os
import shutil
import threading
from dataclasses import asdict, fields as dc_fields
from pathlib import Path
import shiboken6

from PySide6.QtCore import QBuffer, QEvent, QIODevice, QObject, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

import config as app_config
from config import (
    ACCENT_PRESETS,
    NEWTAB_WALLPAPERS,
    PERFORMANCE_MODES,
    SEARCH_ENGINES,
    ZENIT_BACKENDS,
    BrowserConfig,
    save_custom_wallpaper,
)
from chrome_extensions import ChromeExtensionsCard
from engine import EnginePermission
from extensions import ExtensionManager
from i18n import tr, translate_dynamic_status, translate_ui_text
from power_tools import (
    APP_VERSION,
    check_github_updates,
    download_update_asset,
    format_changelog,
    get_shared_automation_manager,
    get_shared_site_scheduler,
    get_shared_stats_manager,
    run_diagnostics,
)
import register_windows
from security_data import (
    BUILTIN_EXTENSION_FILES,
    create_profile_backup_zip,
    export_sync_bundle,
    get_shared_domain_rules_manager,
    get_shared_password_manager,
    import_sync_bundle,
    inspect_profile_backup_zip,
    inspect_sync_bundle,
    restore_profile_backup_zip,
)
from theme import THEME_PRESETS, build_m3_palette, build_stylesheet, load_m3_icon, load_m3_pixmap
from widgets import (
    DraggableTabListWidget,
    M3ScrollBar,
    M3SwitchRow,
    ToggleSwitch,
    apply_m3_scrollbars,
    fade_in_widget,
    permission_type_label,
)


def _confirm_import_dialog(parent, title: str, summary: dict) -> dict[str, bool] | None:
    """Show what will change on import; dangerous options are unchecked by default."""
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    lay = QVBoxLayout(dlg)
    lay.setSpacing(10)

    lines = ["Будут применены следующие изменения:"]
    if "passwords_new" in summary or "passwords_replace" in summary:
        lines.append(
            f"• Пароли: новых — {summary.get('passwords_new', 0)}, "
            f"совпадающих (замена) — {summary.get('passwords_replace', 0)}"
        )
    elif summary.get("passwords_present"):
        lines.append("• Файл паролей: passwords.aveor")
    if summary.get("domain_rules_count"):
        lines.append(f"• Правила доменов: {summary['domain_rules_count']}")
    if summary.get("extensions"):
        lines.append(f"• Расширения (.js): {', '.join(summary['extensions'])}")
    if summary.get("proxy_enabled"):
        lines.append("• Настройки прокси (включён)")
    if summary.get("allow_permissions"):
        lines.append(f"• Разрешения «allow»: {', '.join(summary['allow_permissions'])}")
    if len(lines) == 1:
        lines.append("• Обычные настройки интерфейса и профиля")

    info_lbl = QLabel("\n".join(lines))
    info_lbl.setWordWrap(True)
    lay.addWidget(info_lbl)

    chk_ext = M3SwitchRow("Импортировать пользовательские скрипты (extensions)", False, parent=dlg)
    chk_ext.setVisible(bool(summary.get("extensions")))
    lay.addWidget(chk_ext)

    chk_proxy = M3SwitchRow("Включить настройки прокси", False, parent=dlg)
    chk_proxy.setVisible(bool(summary.get("proxy_enabled")))
    lay.addWidget(chk_proxy)

    chk_perms = M3SwitchRow("Применить разрешения «allow» для всех сайтов", False, parent=dlg)
    chk_perms.setVisible(bool(summary.get("allow_permissions")))
    lay.addWidget(chk_perms)

    chk_rules = M3SwitchRow("Импортировать правила доменов", False, parent=dlg)
    chk_rules.setVisible(bool(summary.get("domain_rules_count")))
    lay.addWidget(chk_rules)

    chk_pw_rep = M3SwitchRow("Заменять существующие пароли с тем же логином", False, parent=dlg)
    chk_pw_rep.setVisible(bool(summary.get("passwords_replace")))
    lay.addWidget(chk_pw_rep)

    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
        parent=dlg,
    )
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    lay.addWidget(buttons)

    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    return {
        "include_extensions": chk_ext.isChecked(),
        "include_proxy": chk_proxy.isChecked(),
        "include_allow_permissions": chk_perms.isChecked(),
        "include_domain_rules": chk_rules.isChecked(),
        "replace_passwords": chk_pw_rep.isChecked(),
    }


def _sync_ws_delete_button(ws_list: QListWidget, btn_del: QPushButton) -> None:
    """Keep workspace delete button state and tooltip synced with list selection."""
    count = ws_list.count()
    row = ws_list.currentRow()
    btn_del.setEnabled(count > 1 and row >= 0)
    if count <= 1:
        btn_del.setToolTip("Должно остаться хотя бы одно пространство")
    elif row < 0:
        btn_del.setToolTip("Выберите пространство в списке")
    else:
        btn_del.setToolTip("Удалить выбранное пространство")


def _add_ws_item(ws_list: QListWidget, edit: QLineEdit, btn_del: QPushButton) -> None:
    name = edit.text().strip()
    if name:
        existing = [ws_list.item(i).text() for i in range(ws_list.count())]
        if name not in existing:
            ws_list.addItem(name)
            ws_list.setCurrentRow(ws_list.count() - 1)
    edit.clear()
    _sync_ws_delete_button(ws_list, btn_del)


def _remove_ws_item(ws_list: QListWidget, btn_del: QPushButton) -> None:
    if ws_list.count() <= 1:
        _sync_ws_delete_button(ws_list, btn_del)
        return
    row = ws_list.currentRow()
    if row >= 0:
        ws_list.takeItem(row)
        if ws_list.count() > 0:
            ws_list.setCurrentRow(min(row, ws_list.count() - 1))
    _sync_ws_delete_button(ws_list, btn_del)


class HoverOptionButton(QPushButton):
    """Option card button that notifies parent while mouse hovers to drive live preview."""

    hovered = Signal()
    unhovered = Signal()

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setObjectName("HoverCardBtn")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def enterEvent(self, event):
        super().enterEvent(event)
        self.hovered.emit()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.unhovered.emit()


class MiniBrowserPreview(QFrame):
    """Live miniature browser mockup showing theme, accent, layout, roundings, search, and wallpaper."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("MiniPreviewShell")
        self.setMinimumSize(320, 260)
        self._last_state: tuple | None = None
        self._last_style_sig: tuple | None = None

        self._shell_lay = QHBoxLayout(self)
        self._shell_lay.setContentsMargins(10, 10, 10, 10)
        self._shell_lay.setSpacing(8)

        # Left sidebar mockup (visible in vertical mode)
        self.side_col = QFrame(self)
        side_lay = QVBoxLayout(self.side_col)
        side_lay.setContentsMargins(8, 8, 8, 8)
        side_lay.setSpacing(6)
        self.lbl_brand = QLabel("✦ Aveor", self.side_col)
        self.lbl_newtab = QLabel("+ Новая вкладка", self.side_col)
        self.lbl_tab_v = QLabel("•  Стартовая", self.side_col)
        self.lbl_ws = QLabel("Основное", self.side_col)
        side_lay.addWidget(self.lbl_brand)
        side_lay.addWidget(self.lbl_newtab)
        side_lay.addWidget(self.lbl_tab_v)
        side_lay.addStretch(1)
        side_lay.addWidget(self.lbl_ws)
        self.side_col.setFixedWidth(122)
        self._shell_lay.addWidget(self.side_col)

        # Right main area
        right = QWidget(self)
        r_lay = QVBoxLayout(right)
        r_lay.setContentsMargins(0, 0, 0, 0)
        r_lay.setSpacing(6)

        # Top tab strip mockup (visible in horizontal mode)
        self.top_tabs = QFrame(right)
        t_lay = QHBoxLayout(self.top_tabs)
        t_lay.setContentsMargins(6, 4, 6, 4)
        t_lay.setSpacing(6)
        self.lbl_top_brand = QLabel("✦ Aveor", self.top_tabs)
        self.lbl_top_tab = QLabel("Новая вкладка  ×", self.top_tabs)
        t_lay.addWidget(self.lbl_top_brand)
        t_lay.addWidget(self.lbl_top_tab)
        t_lay.addStretch(1)
        r_lay.addWidget(self.top_tabs)

        # Omnibox mockup
        self.omni = QFrame(right)
        o_lay = QHBoxLayout(self.omni)
        o_lay.setContentsMargins(10, 5, 10, 5)
        self.lbl_omni = QLabel("Поиск в Zenit или введите адрес", self.omni)
        o_lay.addWidget(self.lbl_omni)
        r_lay.addWidget(self.omni)

        # Viewport mockup
        self.viewport = QFrame(right)
        vp_lay = QVBoxLayout(self.viewport)
        vp_lay.setContentsMargins(16, 16, 16, 14)
        vp_lay.setSpacing(8)
        vp_lay.addStretch(1)
        self.lbl_clock = QLabel("19:30", self.viewport)
        self.lbl_clock.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_search_pill = QFrame(self.viewport)
        sp_lay = QHBoxLayout(self.lbl_search_pill)
        sp_lay.setContentsMargins(10, 5, 6, 5)
        self.lbl_search_txt = QLabel("Поиск в Zenit…", self.lbl_search_pill)
        self.lbl_search_go = QLabel("→", self.lbl_search_pill)
        self.lbl_search_go.setFixedSize(22, 22)
        self.lbl_search_go.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sp_lay.addWidget(self.lbl_search_txt, 1)
        sp_lay.addWidget(self.lbl_search_go)
        vp_lay.addWidget(self.lbl_clock)
        vp_lay.addWidget(self.lbl_search_pill)
        vp_lay.addStretch(1)
        self.lbl_meta = QLabel("", self.viewport)
        self.lbl_meta.setAlignment(Qt.AlignmentFlag.AlignCenter)
        vp_lay.addWidget(self.lbl_meta)
        r_lay.addWidget(self.viewport, 1)

        self._shell_lay.addWidget(right, 1)

    def apply_state(
        self,
        *,
        mode: str,
        accent: str,
        tab_layout: str,
        shape_style: str,
        search_engine: str,
        wallpaper: str,
        perf_mode: str,
        lang: str = "ru",
        custom_bg: str = "",
    ):
        state = (
            mode,
            accent.lower(),
            tab_layout,
            shape_style,
            search_engine,
            wallpaper,
            perf_mode,
            lang,
            custom_bg,
        )
        if state == self._last_state:
            return
        self._last_state = state

        is_en = (lang or "ru").lower().startswith("en")
        self.lbl_newtab.setText("+ New tab" if is_en else "+ Новая вкладка")
        self.lbl_tab_v.setText("New tab" if is_en else "Новая вкладка")
        self.lbl_ws.setText("Workspace" if is_en else "Пространство")
        self.lbl_top_tab.setText("New tab  ×" if is_en else "Новая вкладка  ×")
        self.lbl_omni.setText(
            f"Search with {search_engine} or URL" if is_en else f"Поиск в {search_engine} или адрес"
        )
        self.lbl_search_txt.setText(
            f"Search with {search_engine}…" if is_en else f"Поиск в {search_engine}…"
        )
        perf_label = translate_ui_text(PERFORMANCE_MODES.get(perf_mode, "Сбалансированный"), lang)
        wp_label = "Custom image" if (custom_bg and is_en) else ("Свои обои" if custom_bg else translate_ui_text(NEWTAB_WALLPAPERS.get(wallpaper, wallpaper), lang))
        self.lbl_meta.setText(f"{wp_label}  •  {perf_label}")

        style_sig = (mode, accent.lower(), tab_layout, shape_style, wallpaper, custom_bg)
        if style_sig == self._last_style_sig:
            return
        self._last_style_sig = style_sig

        p = build_m3_palette(mode, accent)
        rad = {"sharp": (8, 10), "balanced": (12, 16), "expressive": (16, 20)}.get(
            shape_style, (14, 18)
        )
        r_card, r_vp = rad
        is_vert = tab_layout == "vertical"
        self.side_col.setVisible(is_vert)
        self.top_tabs.setVisible(not is_vert)

        self.setStyleSheet(
            f"QFrame#MiniPreviewShell {{ background:{p['shell']}; border:1.5px solid {p['outline_strong']}; border-radius:{r_vp}px; }}"
        )
        self.side_col.setStyleSheet(
            f"background:{p['surface_container_lowest']}; border:1px solid {p['outline_variant']}; border-radius:{r_card}px;"
        )
        self.lbl_brand.setStyleSheet(f"color:{p['on_surface']}; font-weight:700; font-size:12px; border:none;")
        self.lbl_newtab.setStyleSheet(
            f"background:{p['primary']}; color:{p['on_primary']}; border-radius:10px; padding:4px 8px; font-weight:600; font-size:10px; border:none;"
        )
        self.lbl_tab_v.setStyleSheet(
            f"background:{p['primary_container']}; color:{p['on_primary_container']}; border-radius:9px; padding:4px 8px; font-size:10px; border:none;"
        )
        self.lbl_ws.setStyleSheet(
            f"background:{p['surface_container_high']}; color:{p['on_surface_variant']}; border-radius:8px; padding:4px 8px; font-size:10px; border:none;"
        )
        self.top_tabs.setStyleSheet(
            f"background:{p['titlebar']}; border-radius:10px; border:1px solid {p['outline_variant']};"
        )
        self.lbl_top_brand.setStyleSheet(f"color:{p['on_surface']}; font-weight:700; font-size:11px; border:none;")
        self.lbl_top_tab.setStyleSheet(
            f"background:{p['primary_container']}; color:{p['on_primary_container']}; border-radius:9px; padding:3px 9px; font-size:10px; border:none;"
        )
        self.omni.setStyleSheet(
            f"background:{p['surface_container']}; border:1px solid {p['outline_variant']}; border-radius:12px;"
        )
        self.lbl_omni.setStyleSheet(f"color:{p['on_surface_variant']}; font-size:10px; border:none;")

        wp_bg = p["surface"]
        if wallpaper == "aurora":
            wp_bg = f"qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 {p['primary_container']},stop:0.55 {p['surface']},stop:1 {p['surface']})"
        elif wallpaper == "mesh":
            wp_bg = f"qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 {p['primary_container']},stop:0.5 {p['surface']},stop:1 {p['primary_container']})"
        elif wallpaper == "sunset":
            wp_bg = f"qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 rgba(251,146,60,0.22),stop:0.55 {p['surface']},stop:1 {p['primary_container']})"
        elif wallpaper == "obsidian":
            wp_bg = f"qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 {p['surface_container']},stop:1 {p['surface']})"

        if custom_bg:
            clean_bg = custom_bg.replace("file:///", "").replace("\\", "/")
            self.viewport.setStyleSheet(
                f"border-image: url('{clean_bg}') 0 0 0 0 stretch stretch; border:1px solid {p['outline_variant']}; border-radius:{r_vp}px;"
            )
        else:
            self.viewport.setStyleSheet(
                f"background:{wp_bg}; border:1px solid {p['outline_variant']}; border-radius:{r_vp}px;"
            )
        self.lbl_clock.setStyleSheet(f"color:{p['on_surface']}; font-size:32px; font-weight:600; border:none; background:transparent;")
        self.lbl_search_pill.setStyleSheet(
            f"background:{p['surface_container']}; border:1px solid {p['outline_strong']}; border-radius:15px;"
        )
        self.lbl_search_txt.setStyleSheet(f"color:{p['on_surface_variant']}; font-size:11px; border:none; background:transparent;")
        self.lbl_search_go.setStyleSheet(
            f"background:{p['primary']}; color:{p['on_primary']}; border-radius:11px; font-weight:700; border:none;"
        )
        self.lbl_meta.setStyleSheet(f"color:{p['on_surface_variant']}; font-size:10px; border:none; background:transparent;")


class UIBuilderPreview(QFrame):
    """Interactive live preview for the UI Builder showing sidebar side, toolbar button order, and language."""

    _ICON_FOR_KEY = {
        "back": "back",
        "forward": "forward",
        "reload": "refresh",
        "home": "home",
        "new_tab": "plus",
        "split": "split",
        "palette": "command",
        "screenshot": "camera",
        "notes": "notes",
        "downloads": "download",
        "extensions": "puzzle",
        "settings": "settings",
        "menu": "more",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PreviewShell")
        self.setFixedHeight(225)
        self._bg_pixmap_cache: tuple[str, QPixmap] | None = None

        self._shell_lay = QHBoxLayout(self)
        self._shell_lay.setContentsMargins(10, 10, 10, 10)
        self._shell_lay.setSpacing(8)

        self.side_col = QFrame(self)
        self.side_col.setFixedWidth(128)
        s_lay = QVBoxLayout(self.side_col)
        s_lay.setContentsMargins(8, 8, 8, 8)
        s_lay.setSpacing(5)
        self.lbl_brand = QLabel("✦ Aveor", self.side_col)
        self.lbl_newtab = QLabel("", self.side_col)
        self.lbl_tab1 = QLabel("", self.side_col)
        self.lbl_ws = QLabel("", self.side_col)
        s_lay.addWidget(self.lbl_brand)
        s_lay.addWidget(self.lbl_newtab)
        s_lay.addWidget(self.lbl_tab1)
        s_lay.addStretch(1)
        s_lay.addWidget(self.lbl_ws)

        self.main_col = QWidget(self)
        m_lay = QVBoxLayout(self.main_col)
        m_lay.setContentsMargins(0, 0, 0, 0)
        m_lay.setSpacing(6)

        self.top_tabs = QFrame(self.main_col)
        tt_lay = QHBoxLayout(self.top_tabs)
        tt_lay.setContentsMargins(6, 3, 6, 3)
        tt_lay.setSpacing(4)
        self.lbl_top_tab = QLabel("✦ Aveor", self.top_tabs)
        self.lbl_top_new = QLabel("+", self.top_tabs)
        tt_lay.addWidget(self.lbl_top_tab)
        tt_lay.addWidget(self.lbl_top_new)
        tt_lay.addStretch(1)

        self.toolbar = QFrame(self.main_col)
        self.tb_lay = QHBoxLayout(self.toolbar)
        self.tb_lay.setContentsMargins(6, 4, 6, 4)
        self.tb_lay.setSpacing(4)
        self._tb_widgets: list[QWidget] = []

        self.content = QFrame(self.main_col)
        self.content.setMinimumHeight(110)
        self.bg_img_lbl = QLabel(self.content)
        self.bg_img_lbl.setScaledContents(False)
        self.bg_img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bg_dim_lbl = QLabel(self.content)
        c_lay = QVBoxLayout(self.content)
        c_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        c_lay.setSpacing(4)
        self.lbl_clock = QLabel("12:00", self.content)
        self.lbl_clock.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_content = QLabel("Aveor Viewport", self.content)
        self.lbl_content.setAlignment(Qt.AlignmentFlag.AlignCenter)
        c_lay.addWidget(self.lbl_clock)
        c_lay.addWidget(self.lbl_content)

        m_lay.addWidget(self.top_tabs)
        m_lay.addWidget(self.toolbar)
        m_lay.addWidget(self.content, 1)

        self._shell_lay.addWidget(self.side_col)
        self._shell_lay.addWidget(self.main_col, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_bg_overlay_geometry()

    def _sync_bg_overlay_geometry(self):
        r = self.content.rect()
        self.bg_img_lbl.setGeometry(r)
        self.bg_dim_lbl.setGeometry(r)
        self.bg_img_lbl.lower()
        self.bg_dim_lbl.raise_()
        self.lbl_clock.raise_()
        self.lbl_content.raise_()

    def apply_state(
        self,
        mode: str,
        accent: str,
        sidebar_pos: str,
        buttons: list[str],
        lang: str,
        tab_layout: str = "vertical",
        shape_style: str = "expressive",
        wallpaper: str = "aurora",
        bg_color: str = "",
        bg_image: str = "",
        bg_dim: int = 28,
    ):
        p = build_m3_palette(mode, accent)
        rad = {"expressive": 14, "balanced": 8, "sharp": 2}.get(shape_style, 12)
        is_vert = tab_layout == "vertical"
        self.side_col.setVisible(is_vert)
        self.top_tabs.setVisible(not is_vert)

        want_idx = 0 if sidebar_pos == "left" else 1
        if self._shell_lay.indexOf(self.side_col) != want_idx:
            self._shell_lay.removeWidget(self.side_col)
            self._shell_lay.insertWidget(want_idx, self.side_col)

        self.setStyleSheet(f"background:{p['shell']}; border:1px solid {p['outline']}; border-radius:{rad + 2}px;")
        self.side_col.setStyleSheet(f"background:{p['surface_container_lowest']}; border:1px solid {p['outline_variant']}; border-radius:{rad}px;")
        self.lbl_brand.setStyleSheet(f"color:{p['on_surface']}; font-weight:700; font-size:12px; border:none;")
        self.lbl_newtab.setText(f"+ {tr('new_tab', lang)}")
        self.lbl_newtab.setStyleSheet(f"background:{p['primary']}; color:{p['on_primary']}; border-radius:{max(4, rad - 3)}px; padding:4px 8px; font-weight:600; font-size:10px; border:none;")
        self.lbl_tab1.setText(tr("tabs_title", lang))
        self.lbl_tab1.setStyleSheet(f"background:{p['primary_container']}; color:{p['on_primary_container']}; border-radius:{max(3, rad - 4)}px; padding:4px 8px; font-size:10px; border:none;")
        self.lbl_ws.setText(tr("workspace_title", lang))
        self.lbl_ws.setStyleSheet(f"background:{p['surface_container_high']}; color:{p['on_surface_variant']}; border-radius:{max(3, rad - 4)}px; padding:4px 8px; font-size:10px; border:none;")
        self.top_tabs.setStyleSheet(f"background:{p['surface_container_lowest']}; border:1px solid {p['outline_variant']}; border-radius:{max(4, rad - 3)}px;")
        self.lbl_top_tab.setStyleSheet(f"background:{p['primary_container']}; color:{p['on_primary_container']}; border-radius:{max(3, rad - 5)}px; padding:2px 8px; font-size:10px; font-weight:600; border:none;")
        self.lbl_top_new.setStyleSheet(f"background:{p['primary']}; color:{p['on_primary']}; border-radius:{max(3, rad - 5)}px; padding:2px 7px; font-size:10px; font-weight:700; border:none;")
        self.toolbar.setStyleSheet(f"background:{p['surface_container']}; border:1px solid {p['outline_variant']}; border-radius:{max(4, rad - 2)}px;")

        wp_bg = p["surface"]
        if bg_color and not bg_image:
            wp_bg = bg_color
        elif not bg_image:
            if wallpaper == "aurora":
                wp_bg = f"qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 {p['surface']}, stop:0.5 {p['primary_container']}, stop:1 {p['surface_container_high']})"
            elif wallpaper == "mesh":
                wp_bg = f"qlineargradient(x1:0,y1:1,x2:1,y2:0, stop:0 {p['surface_container']}, stop:0.5 {p['tertiary_container']}, stop:1 {p['primary_container']})"
            elif wallpaper == "sunset":
                wp_bg = "qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #2b192e, stop:0.5 #5a2a42, stop:1 #1b1724)"
            elif wallpaper == "obsidian":
                wp_bg = "qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #0d0e12, stop:1 #181a24)"

        self.content.setStyleSheet(f"background:{wp_bg}; border:1px solid {p['outline_variant']}; border-radius:{rad}px;")
        self.bg_img_lbl.clear()
        self.bg_img_lbl.setVisible(False)
        self.bg_dim_lbl.setVisible(False)

        has_photo = False
        if bg_image:
            local_path = QUrl(bg_image).toLocalFile() if bg_image.startswith("file:") else ""
            if local_path and Path(local_path).is_file():
                if self._bg_pixmap_cache and self._bg_pixmap_cache[0] == local_path:
                    pix = self._bg_pixmap_cache[1]
                else:
                    pix = QPixmap(local_path)
                    if not pix.isNull():
                        self._bg_pixmap_cache = (local_path, pix)
                if not pix.isNull():
                    has_photo = True
                    target_sz = self.content.size() if self.content.width() > 20 else QSize(360, 120)
                    scaled = pix.scaled(target_sz, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
                    self.bg_img_lbl.setPixmap(scaled)
                    self.bg_img_lbl.setVisible(True)
                    alpha = max(0, min(210, int(bg_dim * 2.55)))
                    self.bg_dim_lbl.setStyleSheet(f"background: rgba(0, 0, 0, {alpha}); border:none; border-radius:{rad}px;")
                    self.bg_dim_lbl.setVisible(True)

        text_col = "#f5f4f8" if (has_photo or wallpaper in ("sunset", "obsidian")) else p["on_surface"]
        self.lbl_clock.setStyleSheet(f"color:{text_col}; font-size:20px; font-weight:700; border:none; background:transparent;")
        self.lbl_content.setText(tr("search_placeholder", lang))
        self.lbl_content.setStyleSheet(
            f"color:{text_col}; background:{'rgba(20,20,26,0.55)' if has_photo else p['surface_container']}; "
            f"border:1px solid {p['outline_variant']}; border-radius:{max(4, rad - 2)}px; padding:4px 12px; font-size:10px;"
        )
        self._sync_bg_overlay_geometry()

        while self.tb_lay.count():
            it = self.tb_lay.takeAt(0)
            if it.widget() is not None:
                it.widget().deleteLater()

        left_keys = {"back", "forward", "reload", "home"}
        for k in buttons:
            if k in left_keys:
                lbl = QLabel(self.toolbar)
                lbl.setPixmap(load_m3_icon(self._ICON_FOR_KEY.get(k, "spark"), p["on_surface"], 13).pixmap(13, 13))
                lbl.setStyleSheet("border:none; background:transparent;")
                self.tb_lay.addWidget(lbl)

        omni = QLabel(tr("search_placeholder", lang), self.toolbar)
        omni.setStyleSheet(f"background:{p['surface']}; color:{p['on_surface_variant']}; border:1px solid {p['outline']}; border-radius:{max(4, rad - 4)}px; padding:2px 8px; font-size:10px;")
        self.tb_lay.addWidget(omni, 1)

        for k in buttons:
            if k not in left_keys:
                lbl = QLabel(self.toolbar)
                lbl.setPixmap(load_m3_icon(self._ICON_FOR_KEY.get(k, "spark"), p["on_surface"], 13).pixmap(13, 13))
                lbl.setStyleSheet("border:none; background:transparent;")
                self.tb_lay.addWidget(lbl)


class _NoWheelFilter(QObject):
    """Prevent accidental value changes on wheel scroll inside settings pages."""

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel:
            event.ignore()
            return True
        return super().eventFilter(obj, event)


class SettingsPageWidget(QWidget):
    """In-browser organized Settings Studio embedded directly inside a browser tab."""

    config_applied = Signal(BrowserConfig)
    factory_reset_requested = Signal()
    proxy_changed = Signal()
    close_requested = Signal()
    macro_run_requested = Signal(dict)
    _update_check_done = Signal(dict)
    _update_download_done = Signal(str, str)

    SECTION_KEYS = (
        "general",
        "appearance",
        "newtab",
        "tabs",
        "ui_builder",
        "search",
        "performance",
        "extensions",
        "privacy",
        "passwords",
        "domain_rules",
        "sync_backup",
        "power_tools",
        "updates",
        "system",
    )
    NAV_ICONS = (
        "settings",
        "sparkles",
        "home",
        "layers",
        "sliders",
        "search",
        "refresh",
        "puzzle",
        "shield",
        "key",
        "globe",
        "download",
        "command",
        "spark",
        "bookmark_bar",
    )

    def __init__(self, config: BrowserConfig, ext_manager: ExtensionManager, parent=None, dialog_mode: bool = False):
        super().__init__(parent)
        self.setObjectName("InternalPageHost")
        self.config = config
        self.ext_manager = ext_manager
        self._dialog_mode = dialog_mode
        self._initial_config_snapshot = copy.deepcopy(asdict(config))
        self._saved = False
        self._previewed = False
        self._disposed = False
        self._ext_checks: dict[str, M3SwitchRow] = {}
        self._perm_default_combos: dict[str, QComboBox] = {}
        self._toolbar_checks: dict[str, M3SwitchRow] = {}
        self._pw_revealed = False
        self.password_mgr = get_shared_password_manager()
        self.domain_rules = get_shared_domain_rules_manager()
        self.automation_mgr = get_shared_automation_manager()
        self.scheduler = get_shared_site_scheduler()
        self.stats_mgr = get_shared_stats_manager()
        self._cache_clearing_with_cookies = False
        self._custom_bg_color = config.newtab_bg_color
        self._custom_bg_image = config.newtab_bg_image
        self._build_ui()
        self._last_preview_key: tuple | None = self._visual_state_key()
        self._update_check_done.connect(self._on_update_check_done)
        self._update_download_done.connect(self._on_update_download_done)
        if self.ext_manager is not None:
            self.ext_manager.profile.clearHttpCacheCompleted.connect(self._on_http_cache_cleared)

    def cleanup(self):
        self._disposed = True
        if self._previewed and not self._saved:
            known = {f.name for f in dc_fields(BrowserConfig)}
            for k, v in self._initial_config_snapshot.items():
                if k in known:
                    setattr(self.config, k, copy.deepcopy(v))
            self._previewed = False
            if shiboken6.isValid(self):
                self.config_applied.emit(self.config)
        if self.ext_manager is None:
            return
        try:
            self.ext_manager.profile.clearHttpCacheCompleted.disconnect(self._on_http_cache_cleared)
        except (RuntimeError, TypeError):
            pass

    def select_section(self, section: str | int):
        if isinstance(section, int) and 0 <= section < self.nav.count():
            self.nav.setCurrentRow(section)
        elif isinstance(section, str) and section in self.SECTION_KEYS:
            self.nav.setCurrentRow(self.SECTION_KEYS.index(section))

    def _on_nav_changed(self, row: int):
        self.pages.setCurrentIndex(row)
        self._sync_nav_icons()
        fade_in_widget(self.pages.currentWidget(), 150)

    def _sync_nav_icons(self, mode: str | None = None, accent: str | None = None):
        if not hasattr(self, "nav"):
            return
        m = mode or self.config.theme_mode
        a = accent or self.config.accent_color
        p = build_m3_palette(m, a)
        cur = self.nav.currentRow()
        for i, icon_name in enumerate(self.NAV_ICONS):
            item = self.nav.item(i)
            if item is not None:
                col = p["on_secondary_container"] if i == cur else p["on_surface_variant"]
                item.setIcon(load_m3_icon(icon_name, col, 18))

    def _sync_m3_controls_theme(self, mode: str, accent: str):
        self._sync_nav_icons(mode, accent)
        for sw in self.findChildren(M3SwitchRow):
            sw.set_theme(mode, accent)
        for ts in self.findChildren(ToggleSwitch):
            ts.set_theme(mode, accent)
        for sb in self.findChildren(M3ScrollBar):
            sb.set_theme(mode, accent)

    def _make_card(self, parent, title: str, subtitle: str = "") -> tuple[QFrame, QVBoxLayout]:
        card = QFrame(parent)
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        lbl = QLabel(title, card)
        lbl.setObjectName("AccentTitle")
        layout.addWidget(lbl)
        if subtitle:
            sub = QLabel(subtitle, card)
            sub.setObjectName("MutedText")
            sub.setWordWrap(True)
            layout.addWidget(sub)
        return card, layout

    def _make_switch(self, text: str, checked: bool = False, description: str = "", parent=None) -> M3SwitchRow:
        return M3SwitchRow(
            text=text,
            checked=checked,
            mode=self.config.theme_mode,
            accent=self.config.accent_color,
            parent=parent,
            description=description,
        )

    def _wrap_scroll(self, widget: QWidget) -> QScrollArea:
        if not hasattr(self, "_no_wheel_filter"):
            self._no_wheel_filter = _NoWheelFilter(self)
        for cb in widget.findChildren(QComboBox):
            cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumWidth(90)
            cb.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            cb.installEventFilter(self._no_wheel_filter)
        for sp in widget.findChildren(QSpinBox):
            sp.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            sp.installEventFilter(self._no_wheel_filter)
        for sl in widget.findChildren(QSlider):
            sl.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            sl.installEventFilter(self._no_wheel_filter)
        for le in widget.findChildren(QLineEdit):
            le.setMinimumWidth(60)
        sa = QScrollArea(self)
        sa.setWidgetResizable(True)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sa.setFrameShape(QFrame.Shape.NoFrame)
        apply_m3_scrollbars(sa, self.config.theme_mode, self.config.accent_color)
        sa.setWidget(widget)
        return sa

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 14)
        root.setSpacing(14)

        body = QHBoxLayout()
        body.setSpacing(16)

        self.nav = QListWidget(self)
        self.nav.setObjectName("SettingsNav")
        self.nav.setFixedWidth(226)
        self.nav.setIconSize(QSize(18, 18))
        self.nav.setSpacing(2)
        apply_m3_scrollbars(self.nav, self.config.theme_mode, self.config.accent_color)
        for label in (
            "Главное",
            "Внешний вид",
            "Новая вкладка",
            "Вкладки и пространства",
            "Конструктор интерфейса",
            "Поиск",
            "Производительность и сеть",
            "Расширения",
            "Приватность и сброс",
            "Пароли",
            "Правила доменов",
            "Бэкап и синхронизация",
            "Автоматизация и статистика",
            "Обновления и диагностика",
            "Система и клавиши",
        ):
            self.nav.addItem(label)

        self.pages = QStackedWidget(self)
        self.pages.addWidget(self._wrap_scroll(self._build_general_tab()))
        self.pages.addWidget(self._wrap_scroll(self._build_appearance_tab()))
        self.pages.addWidget(self._wrap_scroll(self._build_newtab_tab()))
        self.pages.addWidget(self._wrap_scroll(self._build_layout_tab()))
        self.pages.addWidget(self._wrap_scroll(self._build_ui_builder_tab()))
        self.pages.addWidget(self._wrap_scroll(self._build_search_tab()))
        self.pages.addWidget(self._wrap_scroll(self._build_performance_tab()))
        self.pages.addWidget(self._wrap_scroll(self._build_extensions_tab()))
        self.pages.addWidget(self._wrap_scroll(self._build_privacy_tab()))
        self.pages.addWidget(self._wrap_scroll(self._build_passwords_tab()))
        self.pages.addWidget(self._wrap_scroll(self._build_domain_rules_tab()))
        self.pages.addWidget(self._wrap_scroll(self._build_sync_backup_tab()))
        self.pages.addWidget(self._wrap_scroll(self._build_power_tools_tab()))
        self.pages.addWidget(self._wrap_scroll(self._build_updates_tab()))
        self.pages.addWidget(self._wrap_scroll(self._build_system_tab()))

        self.nav.currentRowChanged.connect(self._on_nav_changed)
        self.nav.setCurrentRow(0)

        body.addWidget(self.nav)
        body.addWidget(self.pages, 1)
        root.addLayout(body, 1)

        footer = QHBoxLayout()
        self.btn_open_cfg = QPushButton("Открыть config.json")
        self.btn_open_cfg.setObjectName("EssentialTile")
        self.btn_open_cfg.clicked.connect(lambda: (self.config.save() if not app_config.CONFIG_PATH.exists() else None, os.startfile(str(app_config.CONFIG_PATH))))

        self.btn_export_cfg = QPushButton("Экспорт настроек")
        self.btn_export_cfg.setObjectName("EssentialTile")
        self.btn_export_cfg.clicked.connect(self._export_settings_json)

        self.btn_import_cfg = QPushButton("Импорт настроек")
        self.btn_import_cfg.setObjectName("EssentialTile")
        self.btn_import_cfg.clicked.connect(self._import_settings_json)

        self.btn_preview = QPushButton("Предпросмотр")
        self.btn_preview.setObjectName("TonalButton")
        self.btn_preview.clicked.connect(self._live_preview)

        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.clicked.connect(self.close_requested.emit)
        self.btn_cancel.setVisible(self._dialog_mode)

        self.btn_save = QPushButton("Применить и сохранить")
        self.btn_save.setObjectName("FilledButton")
        self.btn_save.clicked.connect(self._apply_and_save)

        footer.addWidget(self.btn_open_cfg)
        footer.addWidget(self.btn_export_cfg)
        footer.addWidget(self.btn_import_cfg)
        footer.addWidget(self.btn_preview)
        footer.addStretch(1)
        footer.addWidget(self.btn_cancel)
        footer.addWidget(self.btn_save)
        root.addLayout(footer)
        self.retranslate_ui(getattr(self.config, "language", "ru"))

    def _build_general_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        lang_card, l_lay = self._make_card(page, "Язык и основные настройки")
        r_lang = QHBoxLayout()
        r_lang.addWidget(QLabel("Язык интерфейса:", lang_card))
        self.combo_language = QComboBox(lang_card)
        self.combo_language.addItem("Русский (RU)", "ru")
        self.combo_language.addItem("English (EN)", "en")
        lang_idx = self.combo_language.findData(getattr(self.config, "language", "ru"))
        if lang_idx >= 0:
            self.combo_language.setCurrentIndex(lang_idx)
        self.combo_language.currentIndexChanged.connect(self._on_ui_builder_changed)
        r_lang.addWidget(self.combo_language, 1)
        l_lay.addLayout(r_lang)

        r_search = QHBoxLayout()
        r_search.addWidget(QLabel("Поисковик по умолчанию:", lang_card))
        self.combo_search = QComboBox(lang_card)
        for name in SEARCH_ENGINES:
            self.combo_search.addItem(name)
        s_idx = self.combo_search.findText(self.config.search_engine)
        if s_idx >= 0:
            self.combo_search.setCurrentIndex(s_idx)
        r_search.addWidget(self.combo_search, 1)
        l_lay.addLayout(r_search)
        lay.addWidget(lang_card)

        start_card, s_lay = self._make_card(page, "Запуск и домашняя страница")
        self.chk_restore = self._make_switch(
            "Восстанавливать открытые вкладки после перезапуска",
            self.config.restore_session,
            "Фоновые вкладки загружаются лениво при переключении",
            start_card,
        )
        s_lay.addWidget(self.chk_restore)

        r_home = QHBoxLayout()
        r_home.addWidget(QLabel("Кнопка «Домой»:", start_card))
        self.edit_home = QLineEdit(self.config.home_url, start_card)
        self.edit_home.setPlaceholderText("Пусто — открывать новую вкладку")
        r_home.addWidget(self.edit_home, 1)
        s_lay.addLayout(r_home)
        lay.addWidget(start_card)

        lay.addStretch(1)
        return page

    def _build_appearance_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        preset_card, p_lay = self._make_card(page, "Готовые темы оформления")
        grid = QGridLayout()
        grid.setSpacing(8)
        for idx, preset in enumerate(THEME_PRESETS):
            btn = QPushButton(self)
            btn.setObjectName("EssentialTile")
            btn.setMinimumHeight(32)
            b_lay = QHBoxLayout(btn)
            b_lay.setContentsMargins(12, 6, 12, 6)
            b_lay.setSpacing(10)
            dot = QLabel(btn)
            dot.setFixedSize(14, 14)
            dot.setStyleSheet(
                f"background-color: {preset['accent']}; border-radius: 7px; border: 1px solid rgba(255,255,255,0.25);"
            )
            lbl = QLabel(preset["name"], btn)
            lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            b_lay.addWidget(dot)
            b_lay.addWidget(lbl, 1)
            btn.clicked.connect(
                lambda _=False, pr=preset: self._apply_preset(pr["mode"], pr["accent"])
            )
            grid.addWidget(btn, idx // 2, idx % 2)
        p_lay.addLayout(grid)
        lay.addWidget(preset_card)

        card, c_lay = self._make_card(page, "Цвета и контраст")
        r1 = QHBoxLayout()
        r1.addWidget(QLabel("Базовая тема:"))
        self.combo_theme = QComboBox()
        self.combo_theme.addItem("Тёмная (Dark)", "dark")
        self.combo_theme.addItem("Светлая (Light)", "light")
        self.combo_theme.setCurrentIndex(0 if self.config.theme_mode == "dark" else 1)
        self.combo_theme.currentIndexChanged.connect(lambda _idx: self._live_preview())
        r1.addWidget(self.combo_theme, 1)
        c_lay.addLayout(r1)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel("Акцентный цвет:"))
        self.combo_accent = QComboBox()
        for name, hex_val in ACCENT_PRESETS.items():
            self.combo_accent.addItem(f"{name} ({hex_val})", hex_val)
        idx = self.combo_accent.findData(self.config.accent_color)
        if idx >= 0:
            self.combo_accent.setCurrentIndex(idx)
        else:
            self.combo_accent.addItem(f"Свой ({self.config.accent_color})", self.config.accent_color)
            self.combo_accent.setCurrentIndex(self.combo_accent.count() - 1)
        btn_color = QPushButton("Палитра…")
        btn_color.setObjectName("TonalButton")
        btn_color.clicked.connect(self._pick_custom_color)
        self.combo_accent.currentIndexChanged.connect(lambda _idx: self._live_preview())
        r2.addWidget(self.combo_accent, 1)
        r2.addWidget(btn_color)
        c_lay.addLayout(r2)
        lay.addWidget(card)

        card2, c2_lay = self._make_card(page, "Скругления, плотность и шрифт")
        r3 = QHBoxLayout()
        r3.addWidget(QLabel("Стиль скруглений окна и панелей:"))
        self.combo_shape = QComboBox()
        self.combo_shape.addItem("Expressive (максимально плавные)", "expressive")
        self.combo_shape.addItem("Balanced (сбалансированные)", "balanced")
        self.combo_shape.addItem("Sharp (строгие углы)", "sharp")
        self.combo_shape.setCurrentIndex(max(0, self.combo_shape.findData(self.config.shape_style)))
        self.combo_shape.currentIndexChanged.connect(lambda _idx: self._live_preview())
        r3.addWidget(self.combo_shape, 1)
        c2_lay.addLayout(r3)

        r4 = QHBoxLayout()
        r4.addWidget(QLabel("Плотность:"))
        self.combo_density = QComboBox()
        self.combo_density.addItem("Комфортная", "comfortable")
        self.combo_density.addItem("Компактная", "compact")
        self.combo_density.setCurrentIndex(0 if self.config.density == "comfortable" else 1)
        self.combo_density.currentIndexChanged.connect(lambda _idx: self._live_preview())
        r4.addWidget(self.combo_density, 1)
        c2_lay.addLayout(r4)

        r5 = QHBoxLayout()
        r5.addWidget(QLabel("Размер шрифта (px):"))
        self.spin_font = QSpinBox()
        self.spin_font.setRange(11, 18)
        self.spin_font.setValue(self.config.font_size)
        self.spin_font.valueChanged.connect(lambda _val: self._live_preview())
        r5.addWidget(self.spin_font, 1)
        c2_lay.addLayout(r5)

        self.chk_animations = self._make_switch(
            "Плавные анимации интерфейса и переходов",
            self.config.animations_enabled,
            "Пружинные M3E-переходы панелей, кнопок и стартовой страницы",
            card2,
        )
        c2_lay.addWidget(self.chk_animations)
        lay.addWidget(card2)
        lay.addStretch(1)
        return page

    def _build_newtab_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        card, c_lay = self._make_card(page, "Оформление новой вкладки")
        self.chk_newtab = self._make_switch(
            "Открывать фирменную стартовую страницу Aveor",
            self.config.use_custom_newtab,
            "Включает встроенную страницу с часами, поиском и закладками",
            card,
        )
        c_lay.addWidget(self.chk_newtab)

        r_wp = QHBoxLayout()
        r_wp.addWidget(QLabel("Атмосфера фона:"))
        self.combo_wallpaper = QComboBox()
        for key, label in NEWTAB_WALLPAPERS.items():
            self.combo_wallpaper.addItem(label, key)
        self.combo_wallpaper.setCurrentIndex(
            max(0, self.combo_wallpaper.findData(self.config.newtab_wallpaper))
        )
        self.combo_wallpaper.currentIndexChanged.connect(lambda: (self._sync_ui_builder_preview(), self._live_preview()))
        r_wp.addWidget(self.combo_wallpaper, 1)
        c_lay.addLayout(r_wp)

        wp_btns = QHBoxLayout()
        wp_btns.setSpacing(6)
        btn_bg_img = QPushButton("Загрузить с диска…", card)
        btn_bg_img.setObjectName("TonalButton")
        btn_bg_img.clicked.connect(self._pick_newtab_bg_image)
        btn_bg_clip = QPushButton("Из буфера обмена", card)
        btn_bg_clip.setObjectName("TonalButton")
        btn_bg_clip.clicked.connect(self._paste_wallpaper_from_clipboard)
        btn_bg_col = QPushButton("Свой цвет…", card)
        btn_bg_col.setObjectName("EssentialTile")
        btn_bg_col.clicked.connect(self._pick_newtab_bg_color)
        btn_bg_reset = QPushButton("Сбросить фон", card)
        btn_bg_reset.setObjectName("EssentialTile")
        btn_bg_reset.clicked.connect(self._reset_newtab_bg)
        wp_btns.addWidget(btn_bg_img)
        wp_btns.addWidget(btn_bg_clip)
        wp_btns.addWidget(btn_bg_col)
        wp_btns.addWidget(btn_bg_reset)
        c_lay.addLayout(wp_btns)

        wp_url_row = QHBoxLayout()
        self.edit_wp_url = QLineEdit(card)
        self.edit_wp_url.setPlaceholderText("Вставьте прямую ссылку на картинку (https://...)")
        if self._custom_bg_image.startswith("http"):
            self.edit_wp_url.setText(self._custom_bg_image)
        btn_wp_url = QPushButton("Применить URL", card)
        btn_wp_url.setObjectName("EssentialTile")
        btn_wp_url.clicked.connect(self._apply_wallpaper_url)
        wp_url_row.addWidget(self.edit_wp_url, 1)
        wp_url_row.addWidget(btn_wp_url)
        c_lay.addLayout(wp_url_row)

        wp_fx = QGridLayout()
        wp_fx.setSpacing(8)
        self.slider_bg_dim = QSlider(Qt.Orientation.Horizontal, card)
        self.slider_bg_dim.setRange(0, 80)
        self.slider_bg_dim.setValue(int(getattr(self.config, "newtab_bg_dim", 28)))
        self.lbl_bg_dim_val = QLabel(f"{self.slider_bg_dim.value()}%", card)
        self.lbl_bg_dim_val.setMinimumWidth(42)
        self.lbl_bg_dim_val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.slider_bg_dim.valueChanged.connect(self._on_bg_fx_changed)

        self.slider_bg_blur = QSlider(Qt.Orientation.Horizontal, card)
        self.slider_bg_blur.setRange(0, 24)
        self.slider_bg_blur.setValue(int(getattr(self.config, "newtab_bg_blur", 0)))
        self.lbl_bg_blur_val = QLabel(f"{self.slider_bg_blur.value()} px", card)
        self.lbl_bg_blur_val.setMinimumWidth(42)
        self.lbl_bg_blur_val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.slider_bg_blur.valueChanged.connect(self._on_bg_fx_changed)

        self.combo_bg_fit = QComboBox(card)
        self.combo_bg_fit.addItem("Заполнить экран (cover)", "cover")
        self.combo_bg_fit.addItem("Вместить целиком (contain)", "contain")
        self.combo_bg_fit.addItem("По центру (оригинал)", "center")
        fit_idx = self.combo_bg_fit.findData(getattr(self.config, "newtab_bg_fit", "cover"))
        if fit_idx >= 0:
            self.combo_bg_fit.setCurrentIndex(fit_idx)
        self.combo_bg_fit.currentIndexChanged.connect(self._on_bg_fx_changed)

        wp_fx.addWidget(QLabel("Затемнение обоев:", card), 0, 0)
        wp_fx.addWidget(self.slider_bg_dim, 0, 1)
        wp_fx.addWidget(self.lbl_bg_dim_val, 0, 2)
        wp_fx.addWidget(QLabel("Размытие (Blur):", card), 1, 0)
        wp_fx.addWidget(self.slider_bg_blur, 1, 1)
        wp_fx.addWidget(self.lbl_bg_blur_val, 1, 2)
        wp_fx.addWidget(QLabel("Масштаб картинки:", card), 2, 0)
        wp_fx.addWidget(self.combo_bg_fit, 2, 1, 1, 2)
        c_lay.addLayout(wp_fx)

        self.lbl_bg_status = QLabel(self._describe_custom_bg(), card)
        self.lbl_bg_status.setObjectName("MutedText")
        c_lay.addWidget(self.lbl_bg_status)

        self.chk_show_clock = self._make_switch(
            "Показывать часы и дату по центру",
            self.config.newtab_show_clock,
            parent=card,
        )
        c_lay.addWidget(self.chk_show_clock)

        self.chk_show_links = self._make_switch(
            "Показывать панель «Быстрые ссылки»",
            self.config.newtab_show_bookmarks,
            parent=card,
        )
        c_lay.addWidget(self.chk_show_links)
        lay.addWidget(card)

        bm_card, b_lay = self._make_card(page, "Быстрые ссылки и закладки")
        self.bm_list = QListWidget(bm_card)
        self.bm_list.setObjectName("ZenTabList")
        self.bm_list.setMaximumHeight(170)
        for bm in self.config.bookmarks:
            item = QListWidgetItem(f"{bm.get('title', 'Link')}  —  {bm.get('url', '')}")
            item.setData(Qt.ItemDataRole.UserRole, dict(bm))
            self.bm_list.addItem(item)
        b_lay.addWidget(self.bm_list)

        bm_row = QHBoxLayout()
        self.edit_bm_title = QLineEdit(bm_card)
        self.edit_bm_title.setPlaceholderText("Название")
        self.edit_bm_url = QLineEdit(bm_card)
        self.edit_bm_url.setPlaceholderText("https://...")
        btn_add_bm = QPushButton("Добавить")
        btn_add_bm.setObjectName("TonalButton")
        btn_add_bm.clicked.connect(self._add_bookmark)
        btn_del_bm = QPushButton("Удалить")
        btn_del_bm.setObjectName("DangerButton")
        btn_del_bm.clicked.connect(self._remove_bookmark)
        bm_row.addWidget(self.edit_bm_title, 1)
        bm_row.addWidget(self.edit_bm_url, 2)
        bm_row.addWidget(btn_add_bm)
        bm_row.addWidget(btn_del_bm)
        b_lay.addLayout(bm_row)
        lay.addWidget(bm_card)
        lay.addStretch(1)
        return page

    def _describe_custom_bg(self) -> str:
        if self._custom_bg_image:
            if self._custom_bg_image.startswith("http"):
                return f"URL: {self._custom_bg_image[:42]}"
            return f"Фон: {Path(QUrl(self._custom_bg_image).toLocalFile() or self._custom_bg_image).name}"
        if self._custom_bg_color:
            return f"Свой цвет: {self._custom_bg_color}"
        return "Используется встроенная атмосфера"

    def _current_lang(self) -> str:
        if hasattr(self, "combo_language"):
            return (self.combo_language.currentData() or getattr(self.config, "language", "ru") or "ru")
        return getattr(self.config, "language", "ru") or "ru"

    def _set_dynamic_text(self, widget, ru_text: str) -> None:
        if widget is None:
            return
        widget.setProperty("_ru_text", ru_text)
        widget.setText(translate_dynamic_status(ru_text, self._current_lang()))

    def _sync_bg_status_labels(self):
        txt = self._describe_custom_bg()
        if hasattr(self, "lbl_bg_status"):
            self._set_dynamic_text(self.lbl_bg_status, txt)
        if hasattr(self, "lbl_builder_bg_status"):
            self._set_dynamic_text(self.lbl_builder_bg_status, txt)

    def _pick_newtab_bg_color(self):
        c = QColorDialog.getColor(parent=self, title="Цвет фона новой вкладки")
        if c.isValid():
            self._custom_bg_color = c.name()
            self._custom_bg_image = ""
            self._sync_bg_status_labels()
            self._sync_ui_builder_preview()
            self._live_preview()

    def _pick_newtab_bg_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите изображение обоев", "", "Изображения (*.png *.jpg *.jpeg *.webp *.bmp *.gif)"
        )
        if path:
            self._custom_bg_image = save_custom_wallpaper(path)
            self._custom_bg_color = ""
            self._sync_bg_status_labels()
            self._sync_ui_builder_preview()
            self._live_preview()

    def _paste_wallpaper_from_clipboard(self):
        cb = QApplication.clipboard()
        mime = cb.mimeData()
        if mime and mime.hasImage():
            img = cb.image()
            if not img.isNull():
                buf = QBuffer()
                buf.open(QIODevice.OpenModeFlag.WriteOnly)
                img.save(buf, "PNG")
                self._custom_bg_image = save_custom_wallpaper(bytes(buf.data()), ".png")
                self._custom_bg_color = ""
                self._sync_bg_status_labels()
                self._sync_ui_builder_preview()
                self._live_preview()
                return
        text = (cb.text() or "").strip()
        sanitized = app_config._sanitize_wallpaper_ref(text)
        if sanitized:
            self._custom_bg_image = sanitized
            self._custom_bg_color = ""
            if hasattr(self, "edit_wp_url"):
                self.edit_wp_url.setText(sanitized)
            self._sync_bg_status_labels()
            self._sync_ui_builder_preview()
            self._live_preview()
            return
        QMessageBox.information(self, "Обои из буфера", "В буфере обмена нет изображения или корректной ссылки на картинку.")

    def _apply_wallpaper_url(self):
        if not hasattr(self, "edit_wp_url"):
            return
        url = self.edit_wp_url.text().strip()
        if not url:
            return
        sanitized = app_config._sanitize_wallpaper_ref(url)
        if not sanitized:
            QMessageBox.warning(self, "Неверная ссылка", "Укажите безопасную ссылку вида https://... или data:image/...")
            return
        self._custom_bg_image = sanitized
        self._custom_bg_color = ""
        self._sync_bg_status_labels()
        self._sync_ui_builder_preview()
        self._live_preview()

    def _reset_newtab_bg(self):
        self._custom_bg_color = ""
        self._custom_bg_image = ""
        if hasattr(self, "edit_wp_url"):
            self.edit_wp_url.clear()
        self._sync_bg_status_labels()
        self._sync_ui_builder_preview()
        self._live_preview()

    def _build_layout_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        card, c_lay = self._make_card(page, "Макет вкладок и боковой панели")
        r1 = QHBoxLayout()
        r1.addWidget(QLabel("Расположение вкладок:"))
        self.combo_layout = QComboBox()
        self.combo_layout.addItem("Горизонтальная панель в шапке (Chrome)", "horizontal")
        self.combo_layout.addItem("Вертикальная боковая панель (Aveor)", "vertical")
        self.combo_layout.setCurrentIndex(1 if self.config.tab_layout == "vertical" else 0)
        r1.addWidget(self.combo_layout, 1)
        c_lay.addLayout(r1)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel("Ширина боковой панели (px):"))
        self.spin_sidebar = QSpinBox()
        self.spin_sidebar.setRange(180, 360)
        self.spin_sidebar.setValue(self.config.sidebar_width)
        r2.addWidget(self.spin_sidebar, 1)
        c_lay.addLayout(r2)

        self.chk_compact = self._make_switch(
            "Компактная боковая панель",
            self.config.sidebar_compact,
            "Отображать только иконки вкладок и пространств",
            card,
        )
        c_lay.addWidget(self.chk_compact)

        self.chk_bookmarks_bar = self._make_switch(
            "Показывать панель закладок под адресной строкой",
            self.config.show_bookmarks_bar,
            "Быстрое переключение горячей клавишей Ctrl+Shift+B",
            card,
        )
        c_lay.addWidget(self.chk_bookmarks_bar)
        lay.addWidget(card)

        ws_card, ws_lay = self._make_card(page, "Рабочие пространства (Workspaces)")
        self.ws_list = QListWidget(ws_card)
        self.ws_list.setObjectName("ZenTabList")
        self.ws_list.setMaximumHeight(135)
        for ws in self.config.workspaces:
            self.ws_list.addItem(ws)
        ws_lay.addWidget(self.ws_list)

        ws_add_row = QHBoxLayout()
        self.edit_ws = QLineEdit(ws_card)
        self.edit_ws.setPlaceholderText("Новое пространство (например, Работа)…")
        btn_add_ws = QPushButton("Добавить")
        btn_add_ws.setObjectName("TonalButton")
        btn_add_ws.clicked.connect(self._add_workspace)
        self.btn_del_ws = QPushButton("Удалить")
        self.btn_del_ws.setObjectName("DangerButton")
        self.btn_del_ws.clicked.connect(self._remove_workspace)
        self.ws_list.currentRowChanged.connect(
            lambda _r: _sync_ws_delete_button(self.ws_list, self.btn_del_ws)
        )
        if self.ws_list.count() > 0:
            self.ws_list.setCurrentRow(0)
        _sync_ws_delete_button(self.ws_list, self.btn_del_ws)
        ws_add_row.addWidget(self.edit_ws, 1)
        ws_add_row.addWidget(btn_add_ws)
        ws_add_row.addWidget(self.btn_del_ws)
        ws_lay.addLayout(ws_add_row)
        lay.addWidget(ws_card)
        lay.addStretch(1)
        return page

    def _build_search_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        card, c_lay = self._make_card(page, "Поисковая система")
        desc = QLabel(
            "По умолчанию используется встроенный поисковик Zenit: мгновенные вычисления, "
            "поиск по закладкам и истории, быстрые справки и переход к веб-выдаче в 1 клик.",
            card,
        )
        desc.setObjectName("MutedText")
        desc.setWordWrap(True)
        c_lay.addWidget(desc)

        r_zb = QHBoxLayout()
        r_zb.addWidget(QLabel("Источник выдачи Zenit:"))
        self.combo_zenit_backend = QComboBox()
        for key, label in ZENIT_BACKENDS.items():
            self.combo_zenit_backend.addItem(label, key)
        idx_zb = self.combo_zenit_backend.findData(self.config.zenit_backend)
        self.combo_zenit_backend.setCurrentIndex(max(0, idx_zb))
        r_zb.addWidget(self.combo_zenit_backend, 1)
        c_lay.addLayout(r_zb)
        lay.addWidget(card)
        lay.addStretch(1)
        return page

    def _build_performance_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        perf_card, p_lay = self._make_card(page, "Экономия оперативной памяти, видеокарты и ускорение")
        r_mode = QHBoxLayout()
        r_mode.addWidget(QLabel("Режим ресурсов:"))
        self.combo_perf = QComboBox()
        for key, label in PERFORMANCE_MODES.items():
            self.combo_perf.addItem(label, key)
        self.combo_perf.setCurrentIndex(
            max(0, self.combo_perf.findData(self.config.performance_mode))
        )
        r_mode.addWidget(self.combo_perf, 1)
        p_lay.addLayout(r_mode)

        r_sleep = QHBoxLayout()
        r_sleep.addWidget(QLabel("Заморозка неактивных вкладок (экономит ОЗУ и CPU):"))
        self.combo_sleep = QComboBox()
        for sec, lbl in ((10, "Через 10 сек (макс. экономия)"), (20, "Через 20 сек"), (60, "Через 60 сек"), (0, "Отключить")):
            self.combo_sleep.addItem(lbl, sec)
        idx_s = self.combo_sleep.findData(self.config.tab_sleep_seconds)
        self.combo_sleep.setCurrentIndex(idx_s if idx_s >= 0 else 1)
        r_sleep.addWidget(self.combo_sleep, 1)
        p_lay.addLayout(r_sleep)

        self.chk_hw_accel = self._make_switch(
            "Аппаратное ускорение GPU",
            self.config.hardware_acceleration,
            "Для применения изменения требуется перезапуск браузера",
            perf_card,
        )
        self.chk_hw_accel.setToolTip("Отключите для снижения нагрузки на видеокарту; нужен перезапуск")
        p_lay.addWidget(self.chk_hw_accel)

        self.chk_smooth = self._make_switch(
            "Плавная прокрутка страниц",
            self.config.smooth_scrolling,
            parent=perf_card,
        )
        p_lay.addWidget(self.chk_smooth)

        self.chk_autoplay = self._make_switch(
            "Автовоспроизведение видео",
            self.config.autoplay,
            "Разрешать автозапуск медиа на YouTube и сайтах",
            perf_card,
        )
        p_lay.addWidget(self.chk_autoplay)
        lay.addWidget(perf_card)

        proxy_card, pr_lay = self._make_card(page, "Прокси-сервер")
        self.chk_proxy_enabled = self._make_switch(
            "Включить прокси-сервер",
            self.config.proxy_enabled,
            parent=proxy_card,
        )
        pr_lay.addWidget(self.chk_proxy_enabled)

        r3 = QHBoxLayout()
        r3.addWidget(QLabel("Адрес:"))
        self.edit_proxy = QLineEdit(self.config.proxy)
        self.edit_proxy.setPlaceholderText("http://127.0.0.1:10809 или socks5://127.0.0.1:1080")
        btn_apply_proxy = QPushButton("Применить")
        btn_apply_proxy.setObjectName("TonalButton")
        btn_apply_proxy.clicked.connect(self._apply_proxy_now)
        r3.addWidget(self.edit_proxy, 1)
        r3.addWidget(btn_apply_proxy)
        pr_lay.addLayout(r3)

        self.lbl_proxy_status = QLabel("", proxy_card)
        self.lbl_proxy_status.setObjectName("MutedText")
        pr_lay.addWidget(self.lbl_proxy_status)
        lay.addWidget(proxy_card)
        lay.addStretch(1)
        return page

    def _apply_proxy_now(self):
        self.config.proxy_enabled = self.chk_proxy_enabled.isChecked()
        self.config.proxy = self.edit_proxy.text().strip()
        self.config.save()
        self.proxy_changed.emit()
        if self.config.proxy_enabled and self.config.proxy:
            self._set_dynamic_text(
                self.lbl_proxy_status,
                "Настройка прокси сохранена (для применения в CEF требуется перезапуск браузера).",
            )
        elif self.config.proxy_enabled and not self.config.proxy:
            self._set_dynamic_text(
                self.lbl_proxy_status,
                "Укажите корректный адрес прокси вида http://host:port.",
            )
        else:
            self._set_dynamic_text(self.lbl_proxy_status, "Прокси отключён.")

    def _build_extensions_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        card, c_lay = self._make_card(page, "Встроенные расширения и юзерскрипты")
        self._ext_list_lay = QVBoxLayout()
        self._ext_list_lay.setSpacing(8)
        self._refresh_extensions_list()
        c_lay.addLayout(self._ext_list_lay)

        row_btns = QHBoxLayout()
        btn_install = QPushButton("Установить .js / .user.js…")
        btn_install.setObjectName("TonalButton")
        btn_install.clicked.connect(self._install_extension)
        btn_folder = QPushButton("Открыть папку extensions")
        btn_folder.setObjectName("EssentialTile")
        btn_folder.clicked.connect(self._open_extensions_folder)
        row_btns.addWidget(btn_install)
        row_btns.addWidget(btn_folder)
        row_btns.addStretch(1)
        c_lay.addLayout(row_btns)

        lay.addWidget(card)
        if self.ext_manager is not None:
            lay.addWidget(ChromeExtensionsCard(self.ext_manager.profile, page))
        lay.addStretch(1)
        return page

    def _build_privacy_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(10)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)

        wl_card, wl_lay = self._make_card(page, "Исключения AdBlock")
        wl_lay.setContentsMargins(12, 10, 12, 10)
        wl_lay.setSpacing(6)
        self.wl_list = QListWidget(wl_card)
        self.wl_list.setObjectName("ZenTabList")
        self.wl_list.setMaximumHeight(92)
        for d in self.config.adblock_whitelist:
            self.wl_list.addItem(d)
        wl_lay.addWidget(self.wl_list)
        wl_btn_row = QHBoxLayout()
        btn_rm_wl = QPushButton("Удалить домен")
        btn_rm_wl.setObjectName("EssentialTile")
        btn_rm_wl.clicked.connect(self._remove_whitelist_domain)
        wl_btn_row.addWidget(btn_rm_wl)
        wl_btn_row.addStretch(1)
        wl_lay.addLayout(wl_btn_row)
        top_row.addWidget(wl_card, 1)

        perm_card, perm_lay = self._make_card(page, "Разрешения сайтов")
        perm_lay.setContentsMargins(12, 10, 12, 10)
        perm_lay.setSpacing(6)
        self.perm_list = QListWidget(perm_card)
        self.perm_list.setObjectName("ZenTabList")
        self.perm_list.setMaximumHeight(92)
        perm_lay.addWidget(self.perm_list)

        perm_btns = QHBoxLayout()
        perm_btns.setSpacing(6)
        supports_perms = (
            self.ext_manager is None
            or getattr(self.ext_manager.profile, "supports_site_permissions", lambda: True)()
        )
        btn_perm_toggle = QPushButton("Переключить")
        btn_perm_toggle.setObjectName("TonalButton")
        btn_perm_toggle.setEnabled(supports_perms)
        btn_perm_toggle.clicked.connect(self._toggle_selected_permission)
        btn_perm_reset = QPushButton("Сбросить")
        btn_perm_reset.setObjectName("EssentialTile")
        btn_perm_reset.setEnabled(supports_perms)
        btn_perm_reset.clicked.connect(self._reset_selected_permission)
        btn_perm_clear = QPushButton("Очистить все")
        btn_perm_clear.setObjectName("DangerButton")
        btn_perm_clear.setEnabled(supports_perms)
        btn_perm_clear.clicked.connect(self._clear_all_permissions)
        perm_btns.addWidget(btn_perm_toggle)
        perm_btns.addWidget(btn_perm_reset)
        perm_btns.addWidget(btn_perm_clear)
        perm_lay.addLayout(perm_btns)
        self._refresh_permissions_list()
        top_row.addWidget(perm_card, 1)
        lay.addLayout(top_row)

        data_card, d_lay = self._make_card(page, "Очистка данных и сброс")
        d_lay.setContentsMargins(12, 10, 12, 10)
        d_lay.setSpacing(8)

        clear_row = QHBoxLayout()
        clear_row.setSpacing(6)
        self.btn_clear_cookies = QPushButton("Очистить куки", data_card)
        self.btn_clear_cookies.setObjectName("EssentialTile")
        self.btn_clear_cookies.clicked.connect(self._clear_cookies)

        self.btn_clear_cache = QPushButton("Очистить кэш", data_card)
        self.btn_clear_cache.setObjectName("EssentialTile")
        self.btn_clear_cache.clicked.connect(self._clear_cache)

        self.btn_clear_all_data = QPushButton("Куки и кэш", data_card)
        self.btn_clear_all_data.setObjectName("DangerButton")
        self.btn_clear_all_data.clicked.connect(self._clear_cookies_and_cache)

        self.lbl_clear_status = QLabel("Куки и HTTP-кэш текущего профиля", data_card)
        self.lbl_clear_status.setObjectName("MutedText")
        clear_row.addWidget(self.btn_clear_cookies)
        clear_row.addWidget(self.btn_clear_cache)
        clear_row.addWidget(self.btn_clear_all_data)
        clear_row.addSpacing(8)
        clear_row.addWidget(self.lbl_clear_status, 1)
        d_lay.addLayout(clear_row)

        sep = QFrame(data_card)
        sep.setObjectName("Hairline")
        d_lay.addWidget(sep)

        reset_row = QHBoxLayout()
        reset_row.setSpacing(10)
        lbl_reset_desc = QLabel(
            "Полный сброс настроек, сессии, закладок, истории, разрешений, куков и кэша "
            "(скачанные файлы и расширения не удаляются).",
            data_card,
        )
        lbl_reset_desc.setObjectName("MutedText")
        lbl_reset_desc.setWordWrap(True)
        self.btn_factory_reset = QPushButton("Сбросить до заводских", data_card)
        self.btn_factory_reset.setObjectName("DangerButton")
        self.btn_factory_reset.clicked.connect(self._confirm_factory_reset)
        reset_row.addWidget(lbl_reset_desc, 1)
        reset_row.addWidget(self.btn_factory_reset)
        d_lay.addLayout(reset_row)

        lay.addWidget(data_card)

        pol_card, pol_lay = self._make_card(page, "Политики разрешений по умолчанию")
        pol_lay.setContentsMargins(12, 10, 12, 10)
        pol_lay.setSpacing(6)
        pol_grid = QGridLayout()
        pol_grid.setSpacing(8)
        perm_names = [
            ("notifications", "Уведомления"),
            ("geolocation", "Геолокация"),
            ("camera", "Камера"),
            ("microphone", "Микрофон"),
            ("clipboard", "Буфер обмена"),
        ]
        cur_defaults = getattr(self.config, "permission_defaults", {}) or {}
        supports_perms = (
            self.ext_manager is None
            or getattr(self.ext_manager.profile, "supports_site_permissions", lambda: True)()
        )
        for row_i, (pkey, plabel) in enumerate(perm_names):
            lbl = QLabel(plabel, pol_card)
            combo = QComboBox(pol_card)
            combo.addItem("Спрашивать", "ask")
            combo.addItem("Разрешать", "allow")
            combo.addItem("Запрещать", "deny")
            cur_val = cur_defaults.get(pkey, "ask")
            idx = combo.findData(cur_val)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            combo.setEnabled(supports_perms)
            self._perm_default_combos[pkey] = combo
            pol_grid.addWidget(lbl, row_i // 2, (row_i % 2) * 2)
            pol_grid.addWidget(combo, row_i // 2, (row_i % 2) * 2 + 1)
        pol_lay.addLayout(pol_grid)
        if not supports_perms:
            pol_note = QLabel(
                "Политики разрешений сайтов не поддерживаются API cefpython3 147 и управляются Chromium.",
                pol_card,
            )
            pol_note.setObjectName("MutedText")
            pol_note.setWordWrap(True)
            pol_lay.addWidget(pol_note)
        lay.addWidget(pol_card)

        lay.addStretch(1)
        return page

    def _build_passwords_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        card, c_lay = self._make_card(page, "Менеджер паролей Aveor")
        self.chk_pw_autofill = self._make_switch(
            "Автозаполнение и сохранение паролей",
            bool(getattr(self.config, "password_autofill", True)),
            "Предлагать сохранение и подстановку учётных данных на HTTPS-сайтах",
            card,
        )
        c_lay.addWidget(self.chk_pw_autofill)

        self.pw_list = QListWidget(card)
        self.pw_list.setObjectName("ZenTabList")
        self.pw_list.setMinimumHeight(180)
        c_lay.addWidget(self.pw_list)

        add_grid = QGridLayout()
        add_grid.setSpacing(8)
        self.edit_pw_domain = QLineEdit(card)
        self.edit_pw_domain.setPlaceholderText("Домен (например, github.com)")
        self.edit_pw_user = QLineEdit(card)
        self.edit_pw_user.setPlaceholderText("Логин / Email")
        self.edit_pw_pass = QLineEdit(card)
        self.edit_pw_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit_pw_pass.setPlaceholderText("Пароль")
        btn_pw_add = QPushButton("Добавить", card)
        btn_pw_add.setObjectName("TonalButton")
        btn_pw_add.clicked.connect(self._add_password_entry)
        add_grid.addWidget(self.edit_pw_domain, 0, 0)
        add_grid.addWidget(self.edit_pw_user, 0, 1)
        add_grid.addWidget(self.edit_pw_pass, 1, 0)
        add_grid.addWidget(btn_pw_add, 1, 1)
        c_lay.addLayout(add_grid)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_pw_toggle = QPushButton("Показать пароли", card)
        self.btn_pw_toggle.setObjectName("EssentialTile")
        self.btn_pw_toggle.clicked.connect(self._toggle_reveal_passwords)
        self.btn_pw_copy = QPushButton("Копировать пароль", card)
        self.btn_pw_copy.setObjectName("EssentialTile")
        self.btn_pw_copy.clicked.connect(self._copy_selected_password)
        self.btn_pw_del = QPushButton("Удалить", card)
        self.btn_pw_del.setObjectName("DangerButton")
        self.btn_pw_del.clicked.connect(self._delete_selected_password)
        btn_row.addWidget(self.btn_pw_toggle)
        btn_row.addWidget(self.btn_pw_copy)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_pw_del)
        c_lay.addLayout(btn_row)

        self._refresh_passwords_list()
        lay.addWidget(card)
        lay.addStretch(1)
        return page

    def _build_domain_rules_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        card, c_lay = self._make_card(page, "Правила для доменов")
        info = QLabel("Настройте AdBlock, тему, масштаб, JS и всплывающие окна для отдельных сайтов (поддерживается *.domain).", card)
        info.setObjectName("MutedText")
        info.setWordWrap(True)
        c_lay.addWidget(info)

        self.rules_list = QListWidget(card)
        self.rules_list.setObjectName("ZenTabList")
        self.rules_list.setMinimumHeight(140)
        c_lay.addWidget(self.rules_list)

        form = QGridLayout()
        form.setSpacing(8)
        self.edit_rule_domain = QLineEdit(card)
        self.edit_rule_domain.setPlaceholderText("Домен (например, youtube.com или *.example.com)")
        self.combo_rule_adblock = QComboBox(card)
        self.combo_rule_adblock.addItem("AdBlock: по умолчанию", "default")
        self.combo_rule_adblock.addItem("AdBlock: отключить (белый список)", "allow")
        self.combo_rule_adblock.addItem("AdBlock: строгий", "strict")

        self.combo_rule_dark = QComboBox(card)
        self.combo_rule_dark.addItem("Тема: по умолчанию", "default")
        self.combo_rule_dark.addItem("Тема: принудительно тёмная", "force")
        self.combo_rule_dark.addItem("Тема: выключить", "off")

        self.combo_rule_popups = QComboBox(card)
        self.combo_rule_popups.addItem("Всплывающие: по умолчанию", "default")
        self.combo_rule_popups.addItem("Всплывающие: разрешить", "allow")
        self.combo_rule_popups.addItem("Всплывающие: блокировать", "block")

        self.spin_rule_zoom = QSpinBox(card)
        self.spin_rule_zoom.setRange(50, 250)
        self.spin_rule_zoom.setSingleStep(10)
        self.spin_rule_zoom.setValue(100)
        self.spin_rule_zoom.setSuffix("%")

        self.chk_rule_js = self._make_switch("JavaScript включён", True, parent=card)

        form.addWidget(self.edit_rule_domain, 0, 0, 1, 2)
        form.addWidget(self.combo_rule_adblock, 1, 0)
        form.addWidget(self.combo_rule_dark, 1, 1)
        form.addWidget(self.combo_rule_popups, 2, 0)
        form.addWidget(self.spin_rule_zoom, 2, 1)
        form.addWidget(self.chk_rule_js, 3, 0, 1, 2)
        c_lay.addLayout(form)

        row_btns = QHBoxLayout()
        self.btn_rule_save = QPushButton("Сохранить правило", card)
        self.btn_rule_save.setObjectName("AccentButton")
        self.btn_rule_save.clicked.connect(self._save_domain_rule)
        self.btn_rule_del = QPushButton("Удалить выбранное", card)
        self.btn_rule_del.setObjectName("DangerButton")
        self.btn_rule_del.clicked.connect(self._delete_domain_rule)
        row_btns.addWidget(self.btn_rule_save)
        row_btns.addStretch(1)
        row_btns.addWidget(self.btn_rule_del)
        c_lay.addLayout(row_btns)

        self._refresh_domain_rules_list()
        lay.addWidget(card)
        lay.addStretch(1)
        return page

    def _build_sync_backup_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        bak_card, b_lay = self._make_card(page, "Резервная копия профиля (.zip)")
        lbl_bak = QLabel(
            "Сохраняет настройки, закладки, историю, загрузки, пароли, правила доменов и расширения в ZIP-архив.",
            bak_card,
        )
        lbl_bak.setObjectName("MutedText")
        lbl_bak.setWordWrap(True)
        b_lay.addWidget(lbl_bak)
        b_row = QHBoxLayout()
        self.btn_backup_zip = QPushButton("Создать резервную копию (.zip)", bak_card)
        self.btn_backup_zip.setObjectName("TonalButton")
        self.btn_backup_zip.clicked.connect(self._export_backup_zip)
        self.btn_restore_zip = QPushButton("Восстановить из копии (.zip)", bak_card)
        self.btn_restore_zip.setObjectName("EssentialTile")
        self.btn_restore_zip.clicked.connect(self._import_backup_zip)
        b_row.addWidget(self.btn_backup_zip)
        b_row.addWidget(self.btn_restore_zip)
        b_row.addStretch(1)
        b_lay.addLayout(b_row)
        lay.addWidget(bak_card)

        sync_card, s_lay = self._make_card(page, "Зашифрованная синхронизация (.aveor)")
        lbl_sync = QLabel(
            "Создайте зашифрованный пакет переноса (PBKDF2 + HMAC-SHA256) для синхронизации закладок, паролей и правил между ПК.",
            sync_card,
        )
        lbl_sync.setObjectName("MutedText")
        lbl_sync.setWordWrap(True)
        s_lay.addWidget(lbl_sync)
        self.edit_sync_pass = QLineEdit(sync_card)
        self.edit_sync_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit_sync_pass.setPlaceholderText("Парольная фраза для шифрования/расшифровки пакета")
        s_lay.addWidget(self.edit_sync_pass)

        s_row = QHBoxLayout()
        self.btn_sync_export = QPushButton("Экспорт пакета (.aveor)", sync_card)
        self.btn_sync_export.setObjectName("AccentButton")
        self.btn_sync_export.clicked.connect(self._export_sync_pkg)
        self.btn_sync_import = QPushButton("Импорт пакета (.aveor)", sync_card)
        self.btn_sync_import.setObjectName("TonalButton")
        self.btn_sync_import.clicked.connect(self._import_sync_pkg)
        s_row.addWidget(self.btn_sync_export)
        s_row.addWidget(self.btn_sync_import)
        s_row.addStretch(1)
        s_lay.addLayout(s_row)
        self.lbl_sync_status = QLabel("", sync_card)
        self.lbl_sync_status.setObjectName("MutedText")
        s_lay.addWidget(self.lbl_sync_status)
        lay.addWidget(sync_card)

        lay.addStretch(1)
        return page

    def _build_power_tools_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        # 1) Automation macros
        auto_card, a_lay = self._make_card(page, "Автоматизация действий (сценарии)")
        self.macro_list = QListWidget(auto_card)
        self.macro_list.setObjectName("ZenTabList")
        self.macro_list.setMaximumHeight(110)
        a_lay.addWidget(self.macro_list)

        m_form = QGridLayout()
        m_form.setSpacing(6)
        self.edit_macro_name = QLineEdit(auto_card)
        self.edit_macro_name.setPlaceholderText("Название сценария (например, Прокрутить и нажать)")
        self.edit_macro_url = QLineEdit(auto_card)
        self.edit_macro_url.setPlaceholderText("URL (необязательно — иначе текущая вкладка)")
        self.combo_macro_step = QComboBox(auto_card)
        self.combo_macro_step.addItem("Клик по CSS-селектору", "click")
        self.combo_macro_step.addItem("Заполнить поле (селектор)", "fill")
        self.combo_macro_step.addItem("Прокрутить вниз (Y px)", "scroll")
        self.combo_macro_step.addItem("Пауза (мс)", "wait")
        self.edit_macro_sel = QLineEdit(auto_card)
        self.edit_macro_sel.setPlaceholderText("Селектор / значение (напр. button.submit или 500)")
        self.edit_macro_val = QLineEdit(auto_card)
        self.edit_macro_val.setPlaceholderText("Текст для заполнения (для fill)")
        m_form.addWidget(self.edit_macro_name, 0, 0)
        m_form.addWidget(self.edit_macro_url, 0, 1)
        m_form.addWidget(self.combo_macro_step, 1, 0)
        m_form.addWidget(self.edit_macro_sel, 1, 1)
        m_form.addWidget(self.edit_macro_val, 2, 0, 1, 2)
        a_lay.addLayout(m_form)

        m_btns = QHBoxLayout()
        btn_m_add = QPushButton("Добавить сценарий", auto_card)
        btn_m_add.setObjectName("TonalButton")
        btn_m_add.clicked.connect(self._add_macro)
        btn_m_run = QPushButton("Запустить сейчас", auto_card)
        btn_m_run.setObjectName("AccentButton")
        btn_m_run.clicked.connect(self._run_selected_macro)
        btn_m_del = QPushButton("Удалить", auto_card)
        btn_m_del.setObjectName("DangerButton")
        btn_m_del.clicked.connect(self._delete_selected_macro)
        m_btns.addWidget(btn_m_add)
        m_btns.addWidget(btn_m_run)
        m_btns.addStretch(1)
        m_btns.addWidget(btn_m_del)
        a_lay.addLayout(m_btns)
        self._refresh_macros_list()
        lay.addWidget(auto_card)

        # 2) Site scheduler
        sched_card, sc_lay = self._make_card(page, "Планировщик сайтов")
        self.sched_list = QListWidget(sched_card)
        self.sched_list.setObjectName("ZenTabList")
        self.sched_list.setMaximumHeight(96)
        sc_lay.addWidget(self.sched_list)

        sc_row = QHBoxLayout()
        sc_row.setSpacing(6)
        self.edit_sched_url = QLineEdit(sched_card)
        self.edit_sched_url.setPlaceholderText("https://example.com")
        self.edit_sched_time = QLineEdit(sched_card)
        self.edit_sched_time.setPlaceholderText("ЧЧ:ММ (напр. 09:00)")
        self.edit_sched_time.setMaximumWidth(140)
        btn_sc_add = QPushButton("Запланировать", sched_card)
        btn_sc_add.setObjectName("TonalButton")
        btn_sc_add.clicked.connect(self._add_sched_task)
        btn_sc_del = QPushButton("Удалить", sched_card)
        btn_sc_del.setObjectName("DangerButton")
        btn_sc_del.clicked.connect(self._delete_sched_task)
        sc_row.addWidget(self.edit_sched_url, 1)
        sc_row.addWidget(self.edit_sched_time)
        sc_row.addWidget(btn_sc_add)
        sc_row.addWidget(btn_sc_del)
        sc_lay.addLayout(sc_row)
        self._refresh_sched_list()
        lay.addWidget(sched_card)

        # 3) Statistics & Diagnostics
        stat_diag_row = QHBoxLayout()
        stat_diag_row.setSpacing(10)

        stat_card, st_lay = self._make_card(page, "Статистика")
        self.lbl_stats = QLabel("", stat_card)
        self.lbl_stats.setWordWrap(True)
        self.lbl_stats.setObjectName("MutedText")
        st_lay.addWidget(self.lbl_stats)
        st_btns = QHBoxLayout()
        btn_st_refresh = QPushButton("Обновить", stat_card)
        btn_st_refresh.setObjectName("EssentialTile")
        btn_st_refresh.clicked.connect(self._refresh_stats_label)
        btn_st_reset = QPushButton("Сбросить", stat_card)
        btn_st_reset.setObjectName("DangerButton")
        btn_st_reset.clicked.connect(self._reset_stats)
        st_btns.addWidget(btn_st_refresh)
        st_btns.addWidget(btn_st_reset)
        st_btns.addStretch(1)
        st_lay.addLayout(st_btns)
        self._refresh_stats_label()
        stat_diag_row.addWidget(stat_card, 1)
        lay.addLayout(stat_diag_row)

        lay.addStretch(1)
        return page

    def _build_updates_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        # 1) Updates & Changelog
        self.upd_card, u_lay = self._make_card(page, f"Обновления и Changelog (Aveor v{APP_VERSION})")
        self.lbl_upd_title = self.upd_card.findChild(QLabel, "AccentTitle")
        self.lbl_update_status = QLabel(f"Установлена актуальная сборка v{APP_VERSION}.", self.upd_card)
        self.lbl_update_status.setObjectName("MutedText")
        u_lay.addWidget(self.lbl_update_status)

        upd_btns = QHBoxLayout()
        upd_btns.setSpacing(8)
        self.btn_check_upd = QPushButton("Проверить обновления", self.upd_card)
        self.btn_check_upd.setObjectName("TonalButton")
        self.btn_check_upd.clicked.connect(self._start_update_check)
        self.btn_download_upd = QPushButton("Скачать обновление", self.upd_card)
        self.btn_download_upd.setObjectName("FilledButton")
        self.btn_download_upd.setVisible(False)
        self.btn_download_upd.clicked.connect(self._start_update_download)
        self._pending_update_url = ""
        self._pending_update_manifest: dict | None = None
        btn_releases = QPushButton("GitHub Releases", self.upd_card)
        btn_releases.setObjectName("EssentialTile")
        btn_releases.clicked.connect(lambda: os.startfile("https://github.com/n404namefound/Aveor-Browser/releases"))
        upd_btns.addWidget(self.btn_check_upd)
        upd_btns.addWidget(self.btn_download_upd)
        upd_btns.addWidget(btn_releases)
        upd_btns.addStretch(1)
        u_lay.addLayout(upd_btns)

        self.lbl_changelog = QLabel(format_changelog(getattr(self.config, "language", "ru")), self.upd_card)
        self.lbl_changelog.setWordWrap(True)
        self.lbl_changelog.setObjectName("MutedText")
        u_lay.addWidget(self.lbl_changelog)
        lay.addWidget(self.upd_card)

        # 2) Diagnostics
        diag_card, dg_lay = self._make_card(page, "Диагностика")
        self.lbl_diag = QLabel("", diag_card)
        self.lbl_diag.setWordWrap(True)
        self.lbl_diag.setObjectName("MutedText")
        dg_lay.addWidget(self.lbl_diag)
        dg_btns = QHBoxLayout()
        btn_diag = QPushButton("Запустить проверку", diag_card)
        btn_diag.setObjectName("TonalButton")
        btn_diag.clicked.connect(self._refresh_diagnostics_label)
        btn_open_dir = QPushButton("Папка профиля", diag_card)
        btn_open_dir.setObjectName("EssentialTile")
        btn_open_dir.clicked.connect(lambda: os.startfile(str(app_config.DATA_DIR)))
        dg_btns.addWidget(btn_diag)
        dg_btns.addWidget(btn_open_dir)
        dg_btns.addStretch(1)
        dg_lay.addLayout(dg_btns)
        self._refresh_diagnostics_label(check_net=False)
        lay.addWidget(diag_card)

        lay.addStretch(1)
        return page

    def _emit_if_alive(self, signal, *args) -> None:
        if self._disposed or not shiboken6.isValid(self):
            return
        try:
            signal.emit(*args)
        except RuntimeError:
            pass

    def _start_update_check(self):
        is_en = (self.combo_language.currentData() if hasattr(self, "combo_language") else "ru") == "en"
        self.btn_check_upd.setEnabled(False)
        self.btn_download_upd.setVisible(False)
        self.lbl_update_status.setText("Checking GitHub Releases…" if is_en else "Проверка обновлений на GitHub…")
        threading.Thread(
            target=lambda: self._emit_if_alive(self._update_check_done, check_github_updates()),
            daemon=True,
        ).start()

    def _on_update_check_done(self, info: dict):
        self.btn_check_upd.setEnabled(True)
        is_en = (self.combo_language.currentData() if hasattr(self, "combo_language") else "ru") == "en"
        if not info.get("ok"):
            err = info.get("error", "unknown")
            self.lbl_update_status.setText(f"Update check failed: {err}" if is_en else f"Ошибка проверки: {err}")
            return
        if info.get("has_update"):
            ver = info.get("latest_version", "")
            dl = str(info.get("download_url") or "")
            self._pending_update_url = dl
            self._pending_update_manifest = info.get("manifest") if isinstance(info.get("manifest"), dict) else None
            self.lbl_update_status.setText(
                f"New version available: v{ver}!" if is_en else f"Доступна новая версия: v{ver}!"
            )
            if dl and self._pending_update_manifest:
                self.btn_download_upd.setText(f"Download v{ver}" if is_en else f"Скачать v{ver}")
                self.btn_download_upd.setVisible(True)
        else:
            self._pending_update_url = ""
            self._pending_update_manifest = None
            self.lbl_update_status.setText(
                f"Aveor v{APP_VERSION} — up to date." if is_en else f"Aveor v{APP_VERSION} — новейшая версия (актуально)."
            )

    def _start_update_download(self):
        url = getattr(self, "_pending_update_url", "")
        manifest = getattr(self, "_pending_update_manifest", None)
        if not url or not isinstance(manifest, dict):
            return
        is_en = (self.combo_language.currentData() if hasattr(self, "combo_language") else "ru") == "en"
        self.btn_download_upd.setEnabled(False)
        self.lbl_update_status.setText("Downloading update…" if is_en else "Загрузка обновления…")

        def _worker():
            try:
                path = download_update_asset(
                    url,
                    expected_sha256=str(manifest.get("sha256") or ""),
                    expected_size=int(manifest.get("size") or 0),
                    expected_filename=str(manifest.get("filename") or ""),
                )
                self._emit_if_alive(self._update_download_done, str(path), "")
            except Exception as exc:
                self._emit_if_alive(self._update_download_done, "", str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_download_done(self, path_str: str, err: str):
        self.btn_download_upd.setEnabled(True)
        is_en = (self.combo_language.currentData() if hasattr(self, "combo_language") else "ru") == "en"
        if err:
            self.lbl_update_status.setText(f"Download failed: {err}" if is_en else f"Ошибка загрузки: {err}")
            return
        fname = Path(path_str).name
        self.lbl_update_status.setText(
            f"Verified and downloaded: {fname}" if is_en else f"Проверено и загружено: {fname}"
        )
        ans = QMessageBox.question(
            self,
            "Запуск установщика" if not is_en else "Run Installer",
            (
                f"Запустить проверенный установщик {fname}?"
                if not is_en
                else f"Run verified installer {fname}?"
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            os.startfile(path_str)

    def _build_ui_builder_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        prev_card, p_lay = self._make_card(page, "Живое превью конструктора")
        self.ui_builder_preview = UIBuilderPreview(prev_card)
        p_lay.addWidget(self.ui_builder_preview)
        lay.addWidget(prev_card)

        presets_card, pr_lay = self._make_card(page, "Быстрые пресеты интерфейса")
        pr_row = QHBoxLayout()
        pr_row.setSpacing(8)
        for p_title, p_id in (
            ("Студия (Pro)", "studio"),
            ("Минимализм", "minimal"),
            ("Компактный", "compact"),
            ("Классический верх", "classic_top"),
        ):
            b = QPushButton(p_title, presets_card)
            b.setObjectName("TonalButton" if p_id == "studio" else "EssentialTile")
            b.clicked.connect(lambda _=False, pid=p_id: self._apply_ui_preset(pid))
            pr_row.addWidget(b)
        pr_lay.addLayout(pr_row)
        lay.addWidget(presets_card)

        lang_card, l_lay = self._make_card(page, "Расположение боковой панели")
        grid = QGridLayout()
        grid.setSpacing(10)
        self.combo_sidebar_pos = QComboBox(lang_card)
        self.combo_sidebar_pos.addItem("Боковая панель слева", "left")
        self.combo_sidebar_pos.addItem("Боковая панель справа", "right")
        sp_idx = self.combo_sidebar_pos.findData(getattr(self.config, "sidebar_position", "left"))
        if sp_idx >= 0:
            self.combo_sidebar_pos.setCurrentIndex(sp_idx)
        self.combo_sidebar_pos.currentIndexChanged.connect(self._on_ui_builder_changed)

        grid.addWidget(QLabel("Сторона панели вкладок:", lang_card), 0, 0)
        grid.addWidget(self.combo_sidebar_pos, 0, 1)
        l_lay.addLayout(grid)
        lay.addWidget(lang_card)

        tb_card, t_lay = self._make_card(page, "Кнопки и порядок верхней панели")
        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        btn_min = QPushButton("Минимализм", tb_card)
        btn_min.setObjectName("EssentialTile")
        btn_min.clicked.connect(lambda: self._apply_toolbar_preset(["back", "forward", "reload", "settings", "menu"]))
        btn_std = QPushButton("Стандартный", tb_card)
        btn_std.setObjectName("TonalButton")
        btn_std.clicked.connect(lambda: self._apply_toolbar_preset(["back", "forward", "reload", "home", "downloads", "extensions", "settings", "menu"]))
        btn_full = QPushButton("Все кнопки", tb_card)
        btn_full.setObjectName("EssentialTile")
        btn_full.clicked.connect(lambda: self._apply_toolbar_preset(list(self._toolbar_btn_labels.keys())))
        btn_reset_ui = QPushButton("Сбросить макет", tb_card)
        btn_reset_ui.setObjectName("EssentialTile")
        btn_reset_ui.clicked.connect(self._reset_ui_builder)
        preset_row.addWidget(btn_min)
        preset_row.addWidget(btn_std)
        preset_row.addWidget(btn_full)
        preset_row.addStretch(1)
        preset_row.addWidget(btn_reset_ui)
        t_lay.addLayout(preset_row)

        self._toolbar_btn_labels = {
            "back": "Назад",
            "forward": "Вперёд",
            "reload": "Обновить",
            "home": "Домой",
            "new_tab": "Новая вкладка (+)",
            "split": "Split View",
            "palette": "Командная палитра",
            "screenshot": "Скриншот",
            "notes": "Заметки и панель",
            "downloads": "Загрузки",
            "extensions": "Расширения",
            "settings": "Настройки",
            "menu": "Главное меню",
        }

        self.tb_order_list = DraggableTabListWidget(tb_card)
        self.tb_order_list.setObjectName("ZenTabList")
        self.tb_order_list.setSpacing(2)
        self.tb_order_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tb_order_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._populate_toolbar_order_list(getattr(self.config, "toolbar_buttons", list(self._toolbar_btn_labels.keys())))
        self.tb_order_list.setFixedHeight(max(220, self.tb_order_list.count() * 42 + 8))
        self.tb_order_list.tab_move_requested.connect(self._move_toolbar_row_to)
        t_lay.addWidget(self.tb_order_list)
        lay.addWidget(tb_card)

        self._sync_ui_builder_preview()
        lay.addStretch(1)
        return page

    def _build_system_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        def_card, d_lay = self._make_card(page, "Aveor в системе Windows")
        self.lbl_reg_status = QLabel("Можно зарегистрировать Aveor для ссылок http/https и HTML-файлов (HKCU).", def_card)
        self.lbl_reg_status.setObjectName("MutedText")
        self.lbl_reg_status.setWordWrap(True)
        d_lay.addWidget(self.lbl_reg_status)
        r_reg = QHBoxLayout()
        btn_reg = QPushButton("Назначить браузером по умолчанию")
        btn_reg.setObjectName("TonalButton")
        btn_reg.clicked.connect(self._register_default_browser)
        btn_unreg = QPushButton("Удалить из реестра")
        btn_unreg.setObjectName("EssentialTile")
        btn_unreg.clicked.connect(self._unregister_default_browser)
        r_reg.addWidget(btn_reg)
        r_reg.addWidget(btn_unreg)
        r_reg.addStretch(1)
        d_lay.addLayout(r_reg)
        lay.addWidget(def_card)

        card, c_lay = self._make_card(page, "Горячие клавиши Aveor Browser")
        shortcuts = [
            ("Ctrl + K", "Командная палитра (вкладки, действия, поиск)"),
            ("Ctrl + T / Ctrl + W", "Новая вкладка / Закрыть вкладку"),
            ("Ctrl + Shift + T", "Восстановить закрытую вкладку"),
            ("Ctrl + Alt + S", "Включить / выключить Split View (два окна рядом)"),
            ("Ctrl + Shift + B", "Показать / скрыть панель закладок"),
            ("Ctrl + B", "Боковая панель вкладок"),
            ("Ctrl + Shift + G", "Открыть текущий поисковый запрос в Google"),
            ("Ctrl + Shift + S", "Сделать скриншот страницы"),
            ("Alt + R / Alt + P", "Режим чтения / Картинка в картинке (PiP)"),
            ("Ctrl + H / Ctrl + J", "История / Загрузки (вкладки браузера)"),
            ("Ctrl + ,", "Открыть Настройки во вкладке"),
            ("F12 / F11", "DevTools / Полный экран"),
        ]
        for keys, desc in shortcuts:
            row = QHBoxLayout()
            k = QLabel(keys, card)
            k.setObjectName("PinBadge")
            k.setFixedWidth(155)
            d = QLabel(desc, card)
            row.addWidget(k)
            row.addWidget(d, 1)
            c_lay.addLayout(row)
        lay.addWidget(card)
        lay.addStretch(1)
        return page

    def _register_default_browser(self):
        try:
            register_windows.register()
            self._set_dynamic_text(
                self.lbl_reg_status,
                "Зарегистрировано в HKCU. Выберите Aveor в Параметрах Windows.",
            )
            os.startfile("ms-settings:defaultapps")
        except Exception as exc:
            self._set_dynamic_text(self.lbl_reg_status, f"Ошибка регистрации: {exc}")

    def _unregister_default_browser(self):
        try:
            register_windows.remove()
            self._set_dynamic_text(
                self.lbl_reg_status,
                "Запись Aveor удалена из реестра пользователя.",
            )
        except Exception as exc:
            self._set_dynamic_text(self.lbl_reg_status, f"Ошибка: {exc}")

    def _apply_preset(self, mode: str, accent: str):
        cur_mode = self.combo_theme.currentData()
        cur_accent = (self.combo_accent.currentData() or "").lower()
        if (
            cur_mode == mode
            and cur_accent == accent.lower()
            and self.config.theme_mode == mode
            and self.config.accent_color.lower() == accent.lower()
        ):
            return
        self.combo_theme.blockSignals(True)
        self.combo_accent.blockSignals(True)
        try:
            self.combo_theme.setCurrentIndex(0 if mode == "dark" else 1)
            idx = self.combo_accent.findData(accent)
            if idx < 0:
                self.combo_accent.addItem(f"Пресет ({accent})", accent)
                idx = self.combo_accent.count() - 1
            self.combo_accent.setCurrentIndex(idx)
        finally:
            self.combo_theme.blockSignals(False)
            self.combo_accent.blockSignals(False)
        self._live_preview()

    def _add_workspace(self):
        _add_ws_item(self.ws_list, self.edit_ws, self.btn_del_ws)

    def _remove_workspace(self):
        _remove_ws_item(self.ws_list, self.btn_del_ws)

    def _add_bookmark(self):
        t = self.edit_bm_title.text().strip()
        u = self.edit_bm_url.text().strip()
        if not t or not u:
            return
        if not u.startswith(("http://", "https://")):
            u = "https://" + u
        item = QListWidgetItem(f"{t}  —  {u}")
        item.setData(Qt.ItemDataRole.UserRole, {"title": t, "url": u})
        self.bm_list.addItem(item)
        self.edit_bm_title.clear()
        self.edit_bm_url.clear()

    def _remove_bookmark(self):
        row = self.bm_list.currentRow()
        if row >= 0:
            self.bm_list.takeItem(row)

    def _refresh_extensions_list(self):
        while self._ext_list_lay.count():
            item = self._ext_list_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._ext_checks.clear()
        if self.ext_manager is None:
            return
        for ext in self.ext_manager.list_extensions():
            chk = self._make_switch(
                ext.name,
                ext.ext_id in self.config.enabled_extensions,
                ext.description,
                self,
            )
            self._ext_checks[ext.ext_id] = chk
            self._ext_list_lay.addWidget(chk)

    def _open_extensions_folder(self):
        if self.ext_manager is None:
            return
        self.ext_manager.extensions_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(self.ext_manager.extensions_dir))

    def _install_extension(self):
        if self.ext_manager is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите скрипт расширения", "", "JavaScript (*.js *.user.js)"
        )
        if not path:
            return
        self._install_extension_from_path(Path(path))

    def _install_extension_from_path(self, src: Path) -> bool:
        if self.ext_manager is None:
            return False
        if not src.name.endswith(".js") or src.name in BUILTIN_EXTENSION_FILES:
            QMessageBox.warning(
                self,
                "Установка расширения",
                f"Нельзя перезаписать встроенный или неподдерживаемый файл: {src.name}",
            )
            return False
        self.ext_manager.extensions_dir.mkdir(parents=True, exist_ok=True)
        dst = self.ext_manager.extensions_dir / src.name
        if src.resolve() != dst.resolve():
            shutil.copy2(src, dst)
        ext_id = dst.stem.replace(".user", "")
        if ext_id not in self.config.enabled_extensions:
            self.config.enabled_extensions.append(ext_id)
        self._refresh_extensions_list()
        return True

    def _refresh_permissions_list(self):
        self.perm_list.clear()
        perms = (
            [
                p for p in self.ext_manager.profile.listAllPermissions()
                if getattr(p.state(), "name", "") in ("Granted", "Denied")
            ]
            if self.ext_manager is not None
            else []
        )
        if not perms:
            lang = self.combo_language.currentData() if hasattr(self, "combo_language") else getattr(self.config, "language", "ru")
            supports_perms = (
                self.ext_manager is None
                or getattr(self.ext_manager.profile, "supports_site_permissions", lambda: True)()
            )
            msg = (
                "Сохранённых разрешений сайтов пока нет."
                if supports_perms
                else "Не поддерживается текущей версией движка cefpython3 147 (нет PermissionHandler)."
            )
            empty = QListWidgetItem(translate_ui_text(msg, lang))
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            self.perm_list.addItem(empty)
            return
        for perm in perms:
            origin = perm.origin().host() or perm.origin().toString()
            ptype = permission_type_label(perm.permissionType())
            is_granted = (
                perm.state() == EnginePermission.State.Granted
                or getattr(perm.state(), "name", "") == "Granted"
            )
            status = "Разрешено" if is_granted else "Запрещено"
            item = QListWidgetItem(f"{origin}  •  {ptype}  —  {status}")
            item.setData(Qt.ItemDataRole.UserRole, perm)
            self.perm_list.addItem(item)

    def _toggle_selected_permission(self):
        row = self.perm_list.currentRow()
        item = self.perm_list.currentItem()
        if item is None:
            return
        perm = item.data(Qt.ItemDataRole.UserRole)
        if perm is None or not hasattr(perm, "isValid") or not perm.isValid():
            return
        is_granted = (
            perm.state() == EnginePermission.State.Granted
            or getattr(perm.state(), "name", "") == "Granted"
        )
        if is_granted:
            perm.deny()
        else:
            perm.grant()
        self._refresh_permissions_list()
        if 0 <= row < self.perm_list.count():
            self.perm_list.setCurrentRow(row)

    def _reset_selected_permission(self):
        item = self.perm_list.currentItem()
        if item is None:
            return
        perm = item.data(Qt.ItemDataRole.UserRole)
        if perm is not None and hasattr(perm, "isValid") and perm.isValid():
            perm.reset()
            self._refresh_permissions_list()

    def _clear_all_permissions(self):
        if self.ext_manager is None:
            return
        for perm in self.ext_manager.profile.listAllPermissions():
            if perm.isValid():
                perm.reset()
        self._refresh_permissions_list()

    def _clear_cookies(self):
        if self.ext_manager is None:
            return
        self.ext_manager.profile.cookieStore().deleteAllCookies()
        self._set_dynamic_text(self.lbl_clear_status, "Все cookie-файлы очищены.")

    def _clear_cache(self):
        if self.ext_manager is None:
            return
        self._cache_clearing_with_cookies = False
        self._set_dynamic_text(self.lbl_clear_status, "Очистка HTTP-кэша…")
        self.ext_manager.profile.clearHttpCache()

    def _clear_cookies_and_cache(self):
        if self.ext_manager is None:
            return
        self._cache_clearing_with_cookies = True
        self.ext_manager.profile.cookieStore().deleteAllCookies()
        self._set_dynamic_text(self.lbl_clear_status, "Очистка cookie и HTTP-кэша…")
        self.ext_manager.profile.clearHttpCache()

    def _on_http_cache_cleared(self):
        partial = bool(
            self.ext_manager is not None and getattr(self.ext_manager.profile, "last_cache_clear_partial", False)
        )
        if self._cache_clearing_with_cookies:
            self._set_dynamic_text(
                self.lbl_clear_status,
                "Cookie-файлы очищены; открытый HTTP-кэш Chromium будет сброшен после перезапуска."
                if partial
                else "Cookie-файлы и HTTP-кэш очищены.",
            )
        else:
            self._set_dynamic_text(
                self.lbl_clear_status,
                "Открытый HTTP-кэш Chromium нельзя полностью очистить на лету в cefpython3 — перезапустите браузер."
                if partial
                else "HTTP-кэш очищен.",
            )

    def _confirm_factory_reset(self):
        reply = QMessageBox.question(
            self,
            "Сбросить до заводских",
            "Сбросить настройки, сессию, закладки, историю, список загрузок, разрешения, куки и кэш?\n\n"
            "Скачанные файлы и пользовательские расширения не будут затронуты.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._saved = True
            self._previewed = False
            self.factory_reset_requested.emit()
            if self._dialog_mode:
                self.close_requested.emit()

    def _refresh_passwords_list(self):
        if not hasattr(self, "pw_list"):
            return
        self.pw_list.clear()
        self.password_mgr.load()
        for e in self.password_mgr.list_all():
            pw_text = e["password"] if self._pw_revealed else "•" * min(10, len(e["password"]))
            item = QListWidgetItem(f"{e['domain']}  —  {e['username']}  ({pw_text})")
            item.setData(Qt.ItemDataRole.UserRole, e["id"])
            self.pw_list.addItem(item)

    def _toggle_reveal_passwords(self):
        self._pw_revealed = not self._pw_revealed
        self._set_dynamic_text(
            self.btn_pw_toggle,
            "Скрыть пароли" if self._pw_revealed else "Показать пароли",
        )
        self._refresh_passwords_list()

    def _add_password_entry(self):
        dom = self.edit_pw_domain.text().strip()
        user = self.edit_pw_user.text().strip()
        pw = self.edit_pw_pass.text()
        if not dom or not user or not pw:
            return
        try:
            self.password_mgr.add_or_update(dom, user, pw)
        except (ValueError, RuntimeError, OSError) as exc:
            QMessageBox.warning(self, "Менеджер паролей", str(exc))
            return
        self.edit_pw_domain.clear()
        self.edit_pw_user.clear()
        self.edit_pw_pass.clear()
        self._refresh_passwords_list()

    def _copy_selected_password(self):
        item = self.pw_list.currentItem()
        if item is None:
            return
        eid = item.data(Qt.ItemDataRole.UserRole)
        for e in self.password_mgr.list_all():
            if e.get("id") == eid:
                QApplication.clipboard().setText(e.get("password", ""))
                break

    def _delete_selected_password(self):
        item = self.pw_list.currentItem()
        if item is None:
            return
        eid = item.data(Qt.ItemDataRole.UserRole)
        try:
            if self.password_mgr.delete(eid):
                self._refresh_passwords_list()
        except (RuntimeError, OSError) as exc:
            QMessageBox.warning(self, "Менеджер паролей", str(exc))

    def _refresh_domain_rules_list(self):
        if not hasattr(self, "rules_list"):
            return
        self.rules_list.clear()
        self.domain_rules.load()
        for dom, r in self.domain_rules.list_rules().items():
            txt = (
                f"{dom}  |  AdBlock: {r['adblock']}  |  Тема: {r['dark_mode']}"
                f"  |  Popups: {r['popups']}  |  Zoom: {int(r['zoom'] * 100)}%  |  JS: {'on' if r['js_enabled'] else 'off'}"
            )
            item = QListWidgetItem(txt)
            item.setData(Qt.ItemDataRole.UserRole, dom)
            self.rules_list.addItem(item)

    def _save_domain_rule(self):
        dom = self.edit_rule_domain.text().strip()
        if not dom:
            return
        try:
            self.domain_rules.set_rule(
                dom,
                {
                    "adblock": self.combo_rule_adblock.currentData(),
                    "dark_mode": self.combo_rule_dark.currentData(),
                    "popups": self.combo_rule_popups.currentData(),
                    "zoom": self.spin_rule_zoom.value() / 100.0,
                    "js_enabled": self.chk_rule_js.isChecked(),
                },
            )
        except (ValueError, RuntimeError, OSError) as exc:
            QMessageBox.warning(self, "Правила доменов", str(exc))
            return
        self.edit_rule_domain.clear()
        self._refresh_domain_rules_list()

    def _delete_domain_rule(self):
        item = self.rules_list.currentItem()
        if item is None:
            return
        dom = item.data(Qt.ItemDataRole.UserRole)
        try:
            if self.domain_rules.delete_rule(dom):
                self._refresh_domain_rules_list()
        except (RuntimeError, OSError) as exc:
            QMessageBox.warning(self, "Правила доменов", str(exc))

    def _export_backup_zip(self):
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить резервную копию", "aveor_backup.zip", "ZIP (*.zip)")
        if not path:
            return
        pw = ""
        if self.password_mgr.list_all():
            pw, ok = QInputDialog.getText(
                self,
                "Пароль для резервной копии",
                "Введите пароль для перешифрования паролей в ZIP (для переноса на другой ПК):",
                QLineEdit.EchoMode.Password,
            )
            if not ok or not pw:
                if hasattr(self, "lbl_sync_status"):
                    self._set_dynamic_text(
                        self.lbl_sync_status,
                        "Экспорт отменён: нужен пароль для защиты паролей.",
                    )
                return
        try:
            create_profile_backup_zip(Path(path), password=pw)
            if hasattr(self, "lbl_sync_status"):
                self._set_dynamic_text(self.lbl_sync_status, f"Резервная копия сохранена: {Path(path).name}")
        except Exception as exc:
            if hasattr(self, "lbl_sync_status"):
                self._set_dynamic_text(self.lbl_sync_status, f"Ошибка экспорта: {exc}")

    def _import_backup_zip(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выбрать резервную копию", "", "ZIP (*.zip)")
        if not path:
            return
        try:
            summary = inspect_profile_backup_zip(Path(path))
        except Exception as exc:
            if hasattr(self, "lbl_sync_status"):
                self._set_dynamic_text(self.lbl_sync_status, f"Ошибка чтения архива: {exc}")
            return
        opts = _confirm_import_dialog(self, "Подтверждение восстановления из ZIP", summary)
        if opts is None:
            return
        pw = ""
        if summary.get("passwords_present"):
            pw, ok = QInputDialog.getText(
                self,
                "Пароль резервной копии",
                "Если пароли в ZIP защищены паролем, введите его (иначе оставьте пустым):",
                QLineEdit.EchoMode.Password,
            )
            if not ok:
                return
        try:
            restored = restore_profile_backup_zip(
                Path(path),
                include_extensions=opts["include_extensions"],
                include_proxy=opts["include_proxy"],
                include_allow_permissions=opts["include_allow_permissions"],
                include_domain_rules=opts["include_domain_rules"],
                password=pw,
            )
        except Exception as exc:
            if hasattr(self, "lbl_sync_status"):
                self._set_dynamic_text(self.lbl_sync_status, f"Ошибка восстановления: {exc}")
            return
        self._reload_config_into_ui()
        self._refresh_passwords_list()
        self._refresh_domain_rules_list()
        if hasattr(self, "lbl_sync_status"):
            self._set_dynamic_text(self.lbl_sync_status, f"Восстановлено файлов: {len(restored)}")

    def _export_sync_pkg(self):
        pw = self.edit_sync_pass.text()
        if not pw:
            self._set_dynamic_text(self.lbl_sync_status, "Введите парольную фразу для шифрования.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт пакета синхронизации", "aveor_sync.aveor", "Aveor Sync (*.aveor)")
        if not path:
            return
        try:
            export_sync_bundle(Path(path), pw)
            self._set_dynamic_text(self.lbl_sync_status, f"Пакет синхронизации экспортирован: {Path(path).name}")
        except Exception as exc:
            self._set_dynamic_text(self.lbl_sync_status, f"Ошибка экспорта: {exc}")

    def _import_sync_pkg(self):
        pw = self.edit_sync_pass.text()
        if not pw:
            self._set_dynamic_text(self.lbl_sync_status, "Введите парольную фразу для расшифровки.")
            return
        path, _ = QFileDialog.getOpenFileName(self, "Импорт пакета синхронизации", "", "Aveor Sync (*.aveor)")
        if not path:
            return
        try:
            summary = inspect_sync_bundle(Path(path), pw)
            opts = _confirm_import_dialog(self, "Подтверждение импорта синхронизации", summary)
            if opts is None:
                return
            res = import_sync_bundle(
                Path(path),
                pw,
                merge=True,
                include_extensions=opts["include_extensions"],
                include_proxy=opts["include_proxy"],
                include_allow_permissions=opts["include_allow_permissions"],
                include_domain_rules=opts["include_domain_rules"],
                replace_passwords=opts["replace_passwords"],
            )
            self._reload_config_into_ui()
            self._refresh_passwords_list()
            self._refresh_domain_rules_list()
            is_en = self._current_lang().lower().startswith("en")
            self.lbl_sync_status.setProperty("_ru_text", f"Импортировано: паролей — {res['passwords']}, правил доменов — {res['domain_rules']}.")
            self.lbl_sync_status.setText(
                f"Imported: passwords — {res['passwords']}, domain rules — {res['domain_rules']}."
                if is_en
                else f"Импортировано: паролей — {res['passwords']}, правил доменов — {res['domain_rules']}."
            )
        except Exception as exc:
            self._set_dynamic_text(self.lbl_sync_status, f"Ошибка импорта: {exc}")

    def _refresh_macros_list(self):
        if not hasattr(self, "macro_list"):
            return
        self.macro_list.clear()
        self.automation_mgr.load()
        for m in self.automation_mgr.list_macros():
            item = QListWidgetItem(f"{m['name']}  ({len(m.get('steps', []))} шаг.)")
            item.setData(Qt.ItemDataRole.UserRole, m)
            self.macro_list.addItem(item)

    def _add_macro(self):
        name = self.edit_macro_name.text().strip()
        if not name:
            return
        stype = self.combo_macro_step.currentData()
        sel = self.edit_macro_sel.text().strip()
        val = self.edit_macro_val.text()
        if stype == "wait":
            step = {"type": "wait", "ms": int(sel) if sel.isdigit() else 500}
        elif stype == "scroll":
            step = {"type": "scroll", "y": int(sel) if sel.lstrip("-").isdigit() else 400}
        elif stype == "fill":
            step = {"type": "fill", "selector": sel, "value": val}
        else:
            step = {"type": "click", "selector": sel}
        self.automation_mgr.add_macro(name, self.edit_macro_url.text().strip(), [step])
        self.edit_macro_name.clear()
        self.edit_macro_url.clear()
        self.edit_macro_sel.clear()
        self.edit_macro_val.clear()
        self._refresh_macros_list()

    def _run_selected_macro(self):
        item = self.macro_list.currentItem()
        if item is not None:
            self.macro_run_requested.emit(item.data(Qt.ItemDataRole.UserRole))

    def _delete_selected_macro(self):
        item = self.macro_list.currentItem()
        if item is not None:
            m = item.data(Qt.ItemDataRole.UserRole)
            if self.automation_mgr.delete_macro(m.get("id", "")):
                self._refresh_macros_list()

    def _refresh_sched_list(self):
        if not hasattr(self, "sched_list"):
            return
        self.sched_list.clear()
        self.scheduler.load()
        for t in self.scheduler.tasks:
            item = QListWidgetItem(f"{t['time']}  —  {t['url']}")
            item.setData(Qt.ItemDataRole.UserRole, t["id"])
            self.sched_list.addItem(item)

    def _add_sched_task(self):
        try:
            self.scheduler.add_task(self.edit_sched_url.text(), self.edit_sched_time.text())
            self.edit_sched_url.clear()
            self.edit_sched_time.clear()
            self._refresh_sched_list()
        except ValueError as e:
            QMessageBox.warning(self, "Планировщик", str(e) or "Укажите корректный URL и время ЧЧ:ММ.")

    def _delete_sched_task(self):
        item = self.sched_list.currentItem()
        if item is not None and self.scheduler.delete_task(item.data(Qt.ItemDataRole.UserRole)):
            self._refresh_sched_list()

    def _refresh_stats_label(self):
        if not hasattr(self, "lbl_stats"):
            return
        self.stats_mgr.load()
        d = self.stats_mgr.data
        lang = self.combo_language.currentData() if hasattr(self, "combo_language") else getattr(self.config, "language", "ru")
        is_en = (lang or "ru").lower().startswith("en")
        top = ", ".join(f"{k} ({v})" for k, v in self.stats_mgr.top_domains(5)) or ("none yet" if is_en else "пока нет")
        if is_en:
            self.lbl_stats.setText(
                f"Launches: {d.get('launches', 0)}\n"
                f"Pages opened: {d.get('pages_loaded', 0)}\n"
                f"Ads blocked: {d.get('ads_blocked', 0)}\n"
                f"Top sites: {top}"
            )
        else:
            self.lbl_stats.setText(
                f"Запусков: {d.get('launches', 0)}\n"
                f"Открыто страниц: {d.get('pages_loaded', 0)}\n"
                f"Заблокировано рекламы: {d.get('ads_blocked', 0)}\n"
                f"Топ сайтов: {top}"
            )

    def _reset_stats(self):
        self.stats_mgr.reset()
        self._refresh_stats_label()

    def _refresh_diagnostics_label(self, check_net: bool = True):
        if not hasattr(self, "lbl_diag"):
            return
        lang = self.combo_language.currentData() if hasattr(self, "combo_language") else getattr(self.config, "language", "ru")
        info = run_diagnostics(check_network=check_net, lang=lang)
        is_en = (lang or "ru").lower().startswith("en")
        if is_en:
            self.lbl_diag.setText(
                f"Aveor v{info['app_version']} | PySide6 {info['pyside6']} | Chromium {info['chromium']}\n"
                f"OS: {info['os']} | Profile: {info['profile_size_mb']}\n"
                f"Network: {info['network_dns']}\n"
                f"Startup log: {info['startup_log']}"
            )
        else:
            self.lbl_diag.setText(
                f"Aveor v{info['app_version']} | PySide6 {info['pyside6']} | Chromium {info['chromium']}\n"
                f"ОС: {info['os']} | Профиль: {info['profile_size_mb']}\n"
                f"Сеть: {info['network_dns']}\n"
                f"Лог старта: {info['startup_log']}"
            )

    def _make_tb_row_widget(self, key: str, checked: bool) -> QWidget:
        row_w = QWidget()
        row_w.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(row_w)
        lay.setContentsMargins(10, 4, 18, 4)
        lay.setSpacing(8)
        lang = self.combo_language.currentData() if hasattr(self, "combo_language") else getattr(self.config, "language", "ru")
        ru_lbl = self._toolbar_btn_labels.get(key, key)
        lbl = QLabel(translate_ui_text(ru_lbl, lang), row_w)
        lbl.setProperty("_ru_text", ru_lbl)
        lbl.setStyleSheet("background: transparent; border: none;")
        sw = ToggleSwitch(
            checked=checked,
            mode=self.combo_theme.currentData() if hasattr(self, "combo_theme") else self.config.theme_mode,
            accent=self.combo_accent.currentData() if hasattr(self, "combo_accent") else self.config.accent_color,
            parent=row_w,
        )
        sw.toggled.connect(self._on_ui_builder_changed)
        self._tb_switches[key] = sw
        lay.addWidget(lbl, 1)
        lay.addWidget(sw)
        return row_w

    def _populate_toolbar_order_list(self, enabled_order: list[str]):
        self._tb_switches = {}
        self.tb_order_list.clear()
        enabled_set = set(enabled_order)
        ordered = [k for k in enabled_order if k in self._toolbar_btn_labels]
        for k in self._toolbar_btn_labels:
            if k not in ordered:
                ordered.append(k)
        for k in ordered:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, k)
            item.setSizeHint(QSize(0, 38))
            self.tb_order_list.addItem(item)
            self.tb_order_list.setItemWidget(item, self._make_tb_row_widget(k, k in enabled_set))

    def _current_toolbar_buttons(self) -> list[str]:
        if not hasattr(self, "tb_order_list"):
            return list(getattr(self.config, "toolbar_buttons", []))
        res = []
        switches = getattr(self, "_tb_switches", {})
        for i in range(self.tb_order_list.count()):
            k = self.tb_order_list.item(i).data(Qt.ItemDataRole.UserRole)
            sw = switches.get(k)
            if sw is not None and sw.isChecked():
                res.append(k)
        return res

    def _move_toolbar_row_to(self, from_idx: int, to_idx: int):
        count = self.tb_order_list.count()
        if from_idx == to_idx or not (0 <= from_idx < count) or not (0 <= to_idx < count):
            return
        cur_order = [self.tb_order_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(count)]
        switches = getattr(self, "_tb_switches", {})
        checked_set = {k for k, sw in switches.items() if sw.isChecked()}
        moved_key = cur_order.pop(from_idx)
        cur_order.insert(to_idx, moved_key)
        self._tb_switches = {}
        self.tb_order_list.clear()
        for k in cur_order:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, k)
            item.setSizeHint(QSize(0, 38))
            self.tb_order_list.addItem(item)
            self.tb_order_list.setItemWidget(item, self._make_tb_row_widget(k, k in checked_set))
        self.tb_order_list.setCurrentRow(to_idx)
        self._on_ui_builder_changed()

    def _move_toolbar_row(self, delta: int):
        row = self.tb_order_list.currentRow()
        self._move_toolbar_row_to(row, row + delta)

    def _apply_ui_preset(self, preset_id: str):
        if preset_id == "minimal":
            self._set_combo_data(self.combo_layout, "vertical")
            self._set_combo_data(self.combo_sidebar_pos, "left")
            self._set_combo_data(self.combo_shape, "expressive")
            self._populate_toolbar_order_list(["back", "forward", "reload", "settings", "menu"])
        elif preset_id == "compact":
            self._set_combo_data(self.combo_layout, "vertical")
            self._set_combo_data(self.combo_sidebar_pos, "left")
            self._set_combo_data(self.combo_shape, "balanced")
            self._populate_toolbar_order_list(["back", "forward", "reload", "home", "downloads", "settings", "menu"])
        elif preset_id == "classic_top":
            self._set_combo_data(self.combo_layout, "horizontal")
            self._set_combo_data(self.combo_shape, "balanced")
            self._populate_toolbar_order_list(["back", "forward", "reload", "home", "new_tab", "downloads", "extensions", "settings", "menu"])
        else:  # studio
            self._set_combo_data(self.combo_layout, "vertical")
            self._set_combo_data(self.combo_sidebar_pos, "left")
            self._set_combo_data(self.combo_shape, "expressive")
            self._populate_toolbar_order_list(list(self._toolbar_btn_labels.keys()))
        self._on_ui_builder_changed()

    @staticmethod
    def _set_combo_data(combo: QComboBox, value: str):
        idx = combo.findData(value)
        if idx >= 0 and combo.currentIndex() != idx:
            combo.blockSignals(True)
            combo.setCurrentIndex(idx)
            combo.blockSignals(False)

    def _on_bg_fx_changed(self, *_args):
        if hasattr(self, "lbl_bg_dim_val") and hasattr(self, "slider_bg_dim"):
            self.lbl_bg_dim_val.setText(f"{self.slider_bg_dim.value()}%")
        if hasattr(self, "lbl_bg_blur_val") and hasattr(self, "slider_bg_blur"):
            self.lbl_bg_blur_val.setText(f"{self.slider_bg_blur.value()} px")
        self._sync_ui_builder_preview()
        self._live_preview()

    def _reset_ui_builder(self):
        self.combo_language.setCurrentIndex(0)
        self.combo_sidebar_pos.setCurrentIndex(0)
        self._set_combo_data(self.combo_layout, "vertical")
        self._set_combo_data(self.combo_shape, "expressive")
        self._populate_toolbar_order_list(BrowserConfig().toolbar_buttons)
        self._on_ui_builder_changed()

    def _sync_ui_builder_preview(self):
        if not hasattr(self, "ui_builder_preview"):
            return
        mode = self.combo_theme.currentData() if hasattr(self, "combo_theme") else self.config.theme_mode
        accent = self.combo_accent.currentData() if hasattr(self, "combo_accent") else self.config.accent_color
        pos = self.combo_sidebar_pos.currentData() or "left"
        lang = self.combo_language.currentData() or "ru"
        tab_layout = self.combo_layout.currentData() if hasattr(self, "combo_layout") else self.config.tab_layout
        shape_style = self.combo_shape.currentData() if hasattr(self, "combo_shape") else self.config.shape_style
        wp = self.combo_wallpaper.currentData() if hasattr(self, "combo_wallpaper") else self.config.newtab_wallpaper
        dim = self.slider_bg_dim.value() if hasattr(self, "slider_bg_dim") else getattr(self.config, "newtab_bg_dim", 28)
        self.ui_builder_preview.apply_state(
            mode,
            accent,
            pos,
            self._current_toolbar_buttons(),
            lang,
            tab_layout=tab_layout,
            shape_style=shape_style,
            wallpaper=wp,
            bg_color=self._custom_bg_color,
            bg_image=self._custom_bg_image,
            bg_dim=dim,
        )

    def _on_ui_builder_changed(self, *_args):
        lang = self.combo_language.currentData() or "ru"
        self.retranslate_ui(lang)
        self._sync_ui_builder_preview()
        self._live_preview()

    def _apply_toolbar_preset(self, keys: list[str]):
        self._populate_toolbar_order_list(keys)
        self._on_ui_builder_changed()

    def retranslate_ui(self, lang: str):
        sec_nav_keys = [
            "sec_general",
            "sec_appearance",
            "sec_newtab",
            "sec_tabs",
            "sec_ui_builder",
            "sec_search",
            "sec_performance",
            "sec_extensions",
            "sec_privacy",
            "sec_passwords",
            "sec_domain_rules",
            "sec_sync_backup",
            "sec_power_tools",
            "sec_updates",
            "sec_system",
        ]
        if hasattr(self, "nav"):
            for i, k in enumerate(sec_nav_keys):
                if i < self.nav.count():
                    self.nav.item(i).setText(tr(k, lang))
        if hasattr(self, "btn_open_cfg"):
            self.btn_open_cfg.setText(tr("open_config", lang))
        if hasattr(self, "btn_export_cfg"):
            self.btn_export_cfg.setText(tr("export_settings", lang))
        if hasattr(self, "btn_import_cfg"):
            self.btn_import_cfg.setText(tr("import_settings", lang))
        if hasattr(self, "btn_preview"):
            self.btn_preview.setText(tr("preview", lang))
        if hasattr(self, "btn_save"):
            self.btn_save.setText(tr("save_apply", lang))
        if hasattr(self, "btn_cancel"):
            self.btn_cancel.setText(tr("close", lang))
        if hasattr(self, "pages"):
            for w in self.pages.findChildren(QWidget):
                if isinstance(w, (QLabel, QPushButton, QCheckBox)) and not isinstance(w, ToggleSwitch):
                    orig = w.property("_ru_text")
                    if orig is None:
                        orig = w.text()
                        if orig:
                            w.setProperty("_ru_text", orig)
                    if orig:
                        translated = translate_dynamic_status(orig, lang) if w.objectName() == "MutedText" or w is getattr(self, "btn_pw_toggle", None) else translate_ui_text(orig, lang)
                        if translated != w.text():
                            w.setText(translated)
                elif isinstance(w, QComboBox):
                    orig_items = w.property("_ru_items")
                    if orig_items is None:
                        orig_items = [w.itemText(i) for i in range(w.count())]
                        w.setProperty("_ru_items", orig_items)
                    for i, orig_t in enumerate(orig_items):
                        if i < w.count():
                            tr_t = translate_ui_text(orig_t, lang)
                            if tr_t != w.itemText(i):
                                w.setItemText(i, tr_t)
                elif isinstance(w, QLineEdit):
                    orig_ph = w.property("_ru_ph")
                    if orig_ph is None:
                        orig_ph = w.placeholderText()
                        if orig_ph:
                            w.setProperty("_ru_ph", orig_ph)
                    if orig_ph:
                        tr_ph = translate_ui_text(orig_ph, lang)
                        if tr_ph != w.placeholderText():
                            w.setPlaceholderText(tr_ph)
        if hasattr(self, "ui_builder_preview"):
            self._sync_ui_builder_preview()
        self._refresh_stats_label()
        self._refresh_diagnostics_label(check_net=False)
        if hasattr(self, "lbl_update_status"):
            is_en = (lang or "ru").lower().startswith("en")
            self.lbl_update_status.setText(
                f"Installed latest build v{APP_VERSION}." if is_en else f"Установлена актуальная сборка v{APP_VERSION}."
            )
        if hasattr(self, "lbl_upd_title") and self.lbl_upd_title is not None:
            is_en = (lang or "ru").lower().startswith("en")
            self.lbl_upd_title.setText(
                f"Updates & Changelog (Aveor v{APP_VERSION})" if is_en else f"Обновления и Changelog (Aveor v{APP_VERSION})"
            )
        if hasattr(self, "lbl_changelog"):
            self.lbl_changelog.setText(format_changelog(lang))
        if hasattr(self, "pages"):
            for card in self.pages.findChildren(ChromeExtensionsCard):
                card.set_lang(lang)
        if hasattr(self, "perm_list"):
            self._refresh_permissions_list()

    def _sync_controls_from_config(self):
        """Synchronize all UI widgets from self.config without triggering intermediate previews."""
        cfg = self.config

        def _set_checked(widget, val: bool):
            if widget is None:
                return
            widget.blockSignals(True)
            try:
                widget.setChecked(bool(val))
            finally:
                widget.blockSignals(False)

        def _set_spin(widget, val: int):
            if widget is None:
                return
            widget.blockSignals(True)
            try:
                widget.setValue(int(val))
            finally:
                widget.blockSignals(False)

        if hasattr(self, "combo_theme"):
            self._set_combo_data(self.combo_theme, cfg.theme_mode)
        if hasattr(self, "combo_accent"):
            idx = self.combo_accent.findData(cfg.accent_color)
            if idx < 0:
                self.combo_accent.blockSignals(True)
                try:
                    self.combo_accent.addItem(f"Свой ({cfg.accent_color})", cfg.accent_color)
                    self.combo_accent.setCurrentIndex(self.combo_accent.count() - 1)
                finally:
                    self.combo_accent.blockSignals(False)
            else:
                self._set_combo_data(self.combo_accent, cfg.accent_color)
        if hasattr(self, "combo_shape"):
            self._set_combo_data(self.combo_shape, cfg.shape_style)
        if hasattr(self, "combo_density"):
            self._set_combo_data(self.combo_density, cfg.density)
        if hasattr(self, "spin_font"):
            _set_spin(self.spin_font, cfg.font_size)
        if hasattr(self, "combo_layout"):
            self._set_combo_data(self.combo_layout, cfg.tab_layout)
        if hasattr(self, "spin_sidebar"):
            _set_spin(self.spin_sidebar, cfg.sidebar_width)
        for attr, val in (
            ("chk_compact", cfg.sidebar_compact),
            ("chk_bookmarks_bar", cfg.show_bookmarks_bar),
            ("chk_restore", cfg.restore_session),
            ("chk_newtab", cfg.use_custom_newtab),
            ("chk_show_clock", cfg.newtab_show_clock),
            ("chk_show_links", cfg.newtab_show_bookmarks),
            ("chk_hw_accel", cfg.hardware_acceleration),
            ("chk_animations", cfg.animations_enabled),
            ("chk_autoplay", cfg.autoplay),
            ("chk_smooth", cfg.smooth_scrolling),
            ("chk_proxy_enabled", cfg.proxy_enabled),
            ("chk_pw_autofill", getattr(cfg, "password_autofill", True)),
        ):
            _set_checked(getattr(self, attr, None), val)

        if hasattr(self, "combo_wallpaper"):
            self._set_combo_data(self.combo_wallpaper, cfg.newtab_wallpaper)
        self._custom_bg_color = cfg.newtab_bg_color
        self._custom_bg_image = cfg.newtab_bg_image
        if hasattr(self, "edit_wp_url"):
            self.edit_wp_url.setText(self._custom_bg_image if self._custom_bg_image.startswith("http") else "")
        if hasattr(self, "slider_bg_dim"):
            _set_spin(self.slider_bg_dim, getattr(cfg, "newtab_bg_dim", 28))
            if hasattr(self, "lbl_bg_dim_val"):
                self.lbl_bg_dim_val.setText(f"{self.slider_bg_dim.value()}%")
        if hasattr(self, "slider_bg_blur"):
            _set_spin(self.slider_bg_blur, getattr(cfg, "newtab_bg_blur", 0))
            if hasattr(self, "lbl_bg_blur_val"):
                self.lbl_bg_blur_val.setText(f"{self.slider_bg_blur.value()} px")
        if hasattr(self, "combo_bg_fit"):
            self._set_combo_data(self.combo_bg_fit, getattr(cfg, "newtab_bg_fit", "cover"))
        self._sync_bg_status_labels()

        if hasattr(self, "edit_home"):
            self.edit_home.setText(cfg.home_url)
        if hasattr(self, "combo_search"):
            s_idx = self.combo_search.findText(cfg.search_engine)
            if s_idx >= 0:
                self.combo_search.blockSignals(True)
                try:
                    self.combo_search.setCurrentIndex(s_idx)
                finally:
                    self.combo_search.blockSignals(False)
        if hasattr(self, "combo_zenit_backend"):
            self._set_combo_data(self.combo_zenit_backend, cfg.zenit_backend)
        if hasattr(self, "combo_perf"):
            self._set_combo_data(self.combo_perf, cfg.performance_mode)
        if hasattr(self, "combo_sleep"):
            idx_s = self.combo_sleep.findData(cfg.tab_sleep_seconds)
            if idx_s >= 0:
                self.combo_sleep.blockSignals(True)
                try:
                    self.combo_sleep.setCurrentIndex(idx_s)
                finally:
                    self.combo_sleep.blockSignals(False)
        if hasattr(self, "edit_proxy"):
            self.edit_proxy.setText(cfg.proxy)
        for eid, chk in self._ext_checks.items():
            _set_checked(chk, eid in cfg.enabled_extensions)
        if hasattr(self, "ws_list"):
            self.ws_list.clear()
            for ws_name in cfg.workspaces:
                self.ws_list.addItem(ws_name)
            if self.ws_list.count() > 0:
                self.ws_list.setCurrentRow(0)
            _sync_ws_delete_button(self.ws_list, self.btn_del_ws)
        if hasattr(self, "bm_list"):
            self.bm_list.clear()
            for bm in cfg.bookmarks:
                item = QListWidgetItem(f"{bm.get('title', 'Link')}  —  {bm.get('url', '')}")
                item.setData(Qt.ItemDataRole.UserRole, dict(bm))
                self.bm_list.addItem(item)
        if hasattr(self, "wl_list"):
            self.wl_list.clear()
            for d in cfg.adblock_whitelist:
                self.wl_list.addItem(d)
        perm_defaults = getattr(cfg, "permission_defaults", {}) or {}
        for pkey, combo in self._perm_default_combos.items():
            self._set_combo_data(combo, perm_defaults.get(pkey, "ask"))
        if hasattr(self, "combo_language"):
            self._set_combo_data(self.combo_language, cfg.language)
        if hasattr(self, "combo_sidebar_pos"):
            self._set_combo_data(self.combo_sidebar_pos, cfg.sidebar_position)
        if hasattr(self, "tb_order_list"):
            self._populate_toolbar_order_list(cfg.toolbar_buttons)
        self._last_preview_key = self._visual_state_key()

    def _export_settings_json(self):
        self._collect_into_config()
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт настроек", "aveor_settings.json", "JSON (*.json)")
        if not path:
            return
        app_config.atomic_write_text(
            Path(path),
            json.dumps(asdict(self.config), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _reload_config_into_ui(self, loaded: BrowserConfig | None = None):
        fresh = loaded if loaded is not None else BrowserConfig.load()
        known = {f.name for f in dc_fields(BrowserConfig)}
        for k in known:
            setattr(self.config, k, copy.deepcopy(getattr(fresh, k)))
        self._initial_config_snapshot = copy.deepcopy(asdict(self.config))
        self._saved = True
        self._previewed = False
        self._sync_controls_from_config()
        self._refresh_extensions_list()
        self.retranslate_ui(self.config.language)
        self._sync_m3_controls_theme(self.config.theme_mode, self.config.accent_color)
        self._sync_ui_builder_preview()
        self.config_applied.emit(self.config)

    def _import_settings_json(self):
        path, _ = QFileDialog.getOpenFileName(self, "Импорт настроек", "", "JSON (*.json)")
        if not path:
            return
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception:
            QMessageBox.warning(self, "Импорт настроек", "Не удалось прочитать JSON-файл настроек.")
            return
        if not isinstance(raw, dict):
            QMessageBox.warning(self, "Импорт настроек", "Неверный формат файла настроек.")
            return
        sanitized = BrowserConfig.sanitize_raw(raw, base=self.config)
        perms = sanitized.get("permission_defaults") or {}
        allow_perms = [k for k, v in perms.items() if v == "allow"]
        opts = _confirm_import_dialog(
            self,
            "Подтверждение импорта настроек",
            {
                "proxy_enabled": bool(sanitized.get("proxy_enabled", False)),
                "allow_permissions": allow_perms,
            },
        )
        if opts is None:
            return
        if not opts["include_proxy"]:
            for k in ("proxy_enabled", "proxy"):
                sanitized[k] = getattr(self.config, k)
        if not opts["include_allow_permissions"]:
            sanitized["permission_defaults"] = {
                k: (getattr(self.config, "permission_defaults", {}).get(k, "ask") if v == "allow" else v)
                for k, v in perms.items()
            }
        known = {f.name for f in dc_fields(BrowserConfig)}
        app_config.backup_profile_files((app_config.CONFIG_PATH.name,))
        for k, v in sanitized.items():
            if k in known:
                setattr(self.config, k, v)
        self.config.save()
        self._reload_config_into_ui(self.config)

    def _remove_whitelist_domain(self):
        row = self.wl_list.currentRow()
        if row >= 0:
            self.wl_list.takeItem(row)

    def _pick_custom_color(self):
        color = QColorDialog.getColor(parent=self, title="Выберите акцентный цвет")
        if color.isValid():
            hex_val = color.name()
            self.combo_accent.blockSignals(True)
            try:
                self.combo_accent.addItem(f"Свой ({hex_val})", hex_val)
                self.combo_accent.setCurrentIndex(self.combo_accent.count() - 1)
            finally:
                self.combo_accent.blockSignals(False)
            self._live_preview()

    def _collect_into_config(self):
        self.config.theme_mode = self.combo_theme.currentData()
        self.config.accent_color = self.combo_accent.currentData()
        self.config.shape_style = self.combo_shape.currentData()
        self.config.density = self.combo_density.currentData()
        self.config.font_size = self.spin_font.value()
        self.config.tab_layout = self.combo_layout.currentData()
        self.config.sidebar_width = self.spin_sidebar.value()
        self.config.sidebar_compact = self.chk_compact.isChecked()
        self.config.show_bookmarks_bar = self.chk_bookmarks_bar.isChecked()
        self.config.restore_session = self.chk_restore.isChecked()
        self.config.use_custom_newtab = self.chk_newtab.isChecked()
        self.config.newtab_wallpaper = self.combo_wallpaper.currentData()
        self.config.newtab_bg_color = self._custom_bg_color
        self.config.newtab_bg_image = self._custom_bg_image
        if hasattr(self, "slider_bg_dim"):
            self.config.newtab_bg_dim = int(self.slider_bg_dim.value())
        if hasattr(self, "slider_bg_blur"):
            self.config.newtab_bg_blur = int(self.slider_bg_blur.value())
        if hasattr(self, "combo_bg_fit"):
            self.config.newtab_bg_fit = self.combo_bg_fit.currentData() or "cover"
        self.config.newtab_show_clock = self.chk_show_clock.isChecked()
        self.config.newtab_show_bookmarks = self.chk_show_links.isChecked()
        self.config.home_url = self.edit_home.text().strip()
        self.config.search_engine = self.combo_search.currentText()
        self.config.zenit_backend = self.combo_zenit_backend.currentData() or "auto"
        self.config.performance_mode = self.combo_perf.currentData()
        self.config.tab_sleep_seconds = int(self.combo_sleep.currentData() or 0)
        self.config.hardware_acceleration = self.chk_hw_accel.isChecked()
        self.config.animations_enabled = self.chk_animations.isChecked()
        self.config.autoplay = self.chk_autoplay.isChecked()
        self.config.smooth_scrolling = self.chk_smooth.isChecked()
        self.config.proxy_enabled = self.chk_proxy_enabled.isChecked()
        self.config.proxy = self.edit_proxy.text().strip()
        self.config.enabled_extensions = [
            eid for eid, chk in self._ext_checks.items() if chk.isChecked()
        ]
        ws: list[str] = []
        for i in range(self.ws_list.count()):
            name = self.ws_list.item(i).text().strip()
            if name and name not in ws:
                ws.append(name)
        if ws:
            self.config.workspaces = ws
        self.config.bookmarks = [
            self.bm_list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self.bm_list.count())
        ]
        self.config.adblock_whitelist = [
            self.wl_list.item(i).text() for i in range(self.wl_list.count())
        ]
        if hasattr(self, "chk_pw_autofill"):
            self.config.password_autofill = self.chk_pw_autofill.isChecked()
        if self._perm_default_combos:
            self.config.permission_defaults = {
                k: combo.currentData() or "ask"
                for k, combo in self._perm_default_combos.items()
            }
        if hasattr(self, "combo_language"):
            self.config.language = self.combo_language.currentData() or "ru"
        if hasattr(self, "combo_sidebar_pos"):
            self.config.sidebar_position = self.combo_sidebar_pos.currentData() or "left"
        if hasattr(self, "tb_order_list"):
            self.config.toolbar_buttons = self._current_toolbar_buttons()

    def _visual_state_key(self) -> tuple:
        return (
            self.combo_theme.currentData(),
            (self.combo_accent.currentData() or "").lower(),
            self.combo_shape.currentData(),
            self.combo_density.currentData(),
            int(self.spin_font.value()),
            self.combo_layout.currentData(),
            int(self.spin_sidebar.value()),
            self.chk_compact.isChecked(),
            self.chk_bookmarks_bar.isChecked(),
            self.combo_wallpaper.currentData(),
            self._custom_bg_color,
            self._custom_bg_image,
            self.slider_bg_dim.value() if hasattr(self, "slider_bg_dim") else 28,
            self.slider_bg_blur.value() if hasattr(self, "slider_bg_blur") else 0,
            self.combo_bg_fit.currentData() if hasattr(self, "combo_bg_fit") else "cover",
            self.chk_newtab.isChecked(),
            self.chk_show_clock.isChecked(),
            self.chk_show_links.isChecked(),
            self.chk_animations.isChecked(),
            self.combo_language.currentData() if hasattr(self, "combo_language") else "ru",
            self.combo_sidebar_pos.currentData() if hasattr(self, "combo_sidebar_pos") else "left",
            tuple(self._current_toolbar_buttons()),
        )

    def _live_preview(self):
        v_key = self._visual_state_key()
        if v_key == getattr(self, "_last_preview_key", None):
            return
        self._last_preview_key = v_key
        self._previewed = True
        self._collect_into_config()
        self._sync_m3_controls_theme(self.config.theme_mode, self.config.accent_color)
        self.config_applied.emit(self.config)

    def _apply_and_save(self):
        self._collect_into_config()
        self._last_preview_key = self._visual_state_key()
        self._saved = True
        self._previewed = False
        self._initial_config_snapshot = copy.deepcopy(asdict(self.config))
        self._sync_m3_controls_theme(self.config.theme_mode, self.config.accent_color)
        self.config.save()
        self.config_applied.emit(self.config)
        self.proxy_changed.emit()
        if self._dialog_mode:
            self.close_requested.emit()


class SettingsDialog(QDialog):
    """Dialog wrapper kept for API/test compatibility; browser opens SettingsPageWidget inside a tab."""

    config_applied = Signal(BrowserConfig)
    factory_reset_requested = Signal()

    def __init__(self, config: BrowserConfig, ext_manager: ExtensionManager, parent=None):
        super().__init__(parent)
        self.config = config
        self.ext_manager = ext_manager
        self._last_style_key: tuple | None = None
        self.setWindowTitle("Настройки — Aveor Browser")
        self.setMinimumSize(680, 480)
        self.resize(820, 560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.page_widget = SettingsPageWidget(config, ext_manager, self, dialog_mode=True)
        self.page_widget.config_applied.connect(self._on_applied)
        self.page_widget.factory_reset_requested.connect(self.factory_reset_requested.emit)
        self.page_widget.close_requested.connect(self.reject)
        lay.addWidget(self.page_widget)

        # Forward public controls accessed by tests cleanly
        for attr in (
            "_ext_checks",
            "perm_list",
            "btn_clear_cookies",
            "btn_clear_cache",
            "btn_clear_all_data",
            "btn_factory_reset",
            "ws_list",
            "btn_del_ws",
            "edit_ws",
            "chk_proxy_enabled",
            "edit_proxy",
            "combo_search",
        ):
            setattr(self, attr, getattr(self.page_widget, attr))

    def _on_applied(self, cfg: BrowserConfig):
        style_key = (
            cfg.theme_mode,
            cfg.accent_color.lower(),
            cfg.shape_style,
            cfg.density,
            int(cfg.font_size),
        )
        if style_key != self._last_style_key:
            self._last_style_key = style_key
            app_inst = QApplication.instance()
            if app_inst is None or not app_inst.styleSheet():
                self.setStyleSheet(build_stylesheet(*style_key))
        self.config_applied.emit(cfg)

    def _confirm_factory_reset(self):
        self.page_widget._confirm_factory_reset()

    def _toggle_selected_permission(self):
        self.page_widget._toggle_selected_permission()

    def _reset_selected_permission(self):
        self.page_widget._reset_selected_permission()

    def _remove_workspace(self):
        self.page_widget._remove_workspace()

    def _collect_into_config(self):
        self.page_widget._collect_into_config()

    def done(self, result: int):
        self.page_widget.cleanup()
        super().done(result)


class OnboardingPageWidget(QWidget):
    """In-window interactive first-run setup with live hover preview (replaces popup dialog)."""

    completed = Signal()
    skipped_all = Signal()
    live_preview_changed = Signal(dict)

    def __init__(self, config: BrowserConfig, parent=None, embedded_dialog: bool = False):
        super().__init__(parent)
        self.setObjectName("InternalPageHost")
        self.config = config
        self._embedded_dialog = embedded_dialog
        self._skipped_steps: set[int] = set()

        self._sel_lang = getattr(config, "language", "ru")
        self._sel_mode = config.theme_mode
        self._sel_accent = config.accent_color
        self._sel_layout = config.tab_layout
        self._sel_shape = config.shape_style
        self._sel_search = config.search_engine
        self._sel_wallpaper = config.newtab_wallpaper
        self._sel_bg_image = getattr(config, "newtab_bg_image", "")
        self._sel_perf = config.performance_mode
        self._last_emitted_window_style = (
            config.theme_mode,
            config.accent_color.lower(),
            config.tab_layout,
            config.shape_style,
        )

        self._build_ui()
        self.retranslate_ui(self._sel_lang)
        self._sync_mini_preview()
        self._sync_step_ui()

    def _make_hover_btn(
        self,
        parent: QWidget,
        title: str,
        hover_patch: dict,
        on_select,
        dot_color: str = "",
        icon_name: str = "",
    ) -> HoverOptionButton:
        btn = HoverOptionButton("", parent)
        lay = QHBoxLayout(btn)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(10)
        if dot_color:
            dot = QLabel(btn)
            dot.setFixedSize(16, 16)
            dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            dot.setStyleSheet(
                f"background-color: {dot_color}; border-radius: 8px; border: 1.5px solid rgba(255,255,255,0.35);"
            )
            lay.addWidget(dot)
        elif icon_name:
            ic = QLabel(btn)
            ic.setFixedSize(18, 18)
            ic.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            p = build_m3_palette(self._sel_mode, self._sel_accent)
            ic.setPixmap(load_m3_pixmap(icon_name, p["primary"], 17))
            lay.addWidget(ic)
        lbl = QLabel(title, btn)
        lbl.setWordWrap(True)
        lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(lbl, 1)
        btn.hovered.connect(lambda p=hover_patch: self._sync_mini_preview(**p))
        btn.unhovered.connect(self._sync_mini_preview)
        btn.clicked.connect(on_select)
        return btn

    def _build_ui(self):
        p = build_m3_palette(self._sel_mode, self._sel_accent)
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 20)
        root.setSpacing(16)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(14)

        brand_badge = QLabel(self)
        brand_badge.setFixedSize(44, 44)
        brand_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand_badge.setObjectName("BrandIconTile")
        brand_badge.setPixmap(load_m3_icon("sparkles", p["primary"], 22).pixmap(22, 22))
        top_bar.addWidget(brand_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel("Добро пожаловать в Aveor", self)
        title.setObjectName("HeadlineText")
        self.lbl_step = QLabel("Шаг 1 из 5 — наведите на вариант, чтобы увидеть превью", self)
        self.lbl_step.setObjectName("MutedText")
        title_box.addWidget(title)
        title_box.addWidget(self.lbl_step)
        top_bar.addLayout(title_box, 1)

        self._step_pills: list[QFrame] = []
        pills_row = QHBoxLayout()
        pills_row.setSpacing(6)
        for _ in range(5):
            pill = QFrame(self)
            pill.setObjectName("StepPill")
            pill.setFixedSize(12, 8)
            self._step_pills.append(pill)
            pills_row.addWidget(pill)
        top_bar.addLayout(pills_row)
        root.addLayout(top_bar)

        mid = QHBoxLayout()
        mid.setSpacing(18)

        self.stack = QStackedWidget(self)
        self.stack.addWidget(self._build_language_step())
        self.stack.addWidget(self._build_theme_step())
        self.stack.addWidget(self._build_layout_perf_step())
        self.stack.addWidget(self._build_search_wp_step())
        self.stack.addWidget(self._build_workspaces_step())
        mid.addWidget(self.stack, 1)

        preview_card = QFrame(self)
        preview_card.setObjectName("OnboardingCard")
        pv_lay = QVBoxLayout(preview_card)
        pv_lay.setContentsMargins(18, 16, 18, 18)
        pv_lay.setSpacing(10)
        pv_hdr = QLabel("Живой предпросмотр (наведите на вариант слева)", preview_card)
        pv_hdr.setObjectName("MutedText")
        pv_lay.addWidget(pv_hdr)
        self.preview = MiniBrowserPreview(preview_card)
        pv_lay.addWidget(self.preview, 1)
        mid.addWidget(preview_card, 1)

        root.addLayout(mid, 1)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.btn_skip_all = QPushButton("Пропустить всё", self)
        self.btn_skip_all.clicked.connect(self._skip_all)

        self.btn_prev = QPushButton("Назад", self)
        self.btn_prev.setObjectName("EssentialTile")
        self.btn_prev.clicked.connect(self._prev_step)

        self.btn_skip_step = QPushButton("Пропустить шаг", self)
        self.btn_skip_step.setObjectName("TonalButton")
        self.btn_skip_step.clicked.connect(self._skip_step)

        self.btn_next = QPushButton("Далее", self)
        self.btn_next.setObjectName("FilledButton")
        self.btn_next.clicked.connect(self._next_or_finish)

        footer.addWidget(self.btn_skip_all)
        footer.addStretch(1)
        footer.addWidget(self.btn_prev)
        footer.addWidget(self.btn_skip_step)
        footer.addWidget(self.btn_next)
        root.addLayout(footer)

    def _build_language_step(self) -> QWidget:
        card = QFrame(self)
        card.setObjectName("OnboardingCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(14)

        hdr = QLabel("1. Язык интерфейса / Language", card)
        hdr.setObjectName("AccentTitle")
        lay.addWidget(hdr)

        sub = QLabel("Наведите курсор на язык, чтобы увидеть превью интерфейса, или нажмите для выбора.", card)
        sub.setObjectName("MutedText")
        sub.setWordWrap(True)
        lay.addWidget(sub)

        self._lang_btns: dict[str, HoverOptionButton] = {}
        row = QHBoxLayout()
        row.setSpacing(10)
        for code, title in (("ru", "Русский (RU)"), ("en", "English (EN)")):
            b = self._make_hover_btn(
                card, title, {"lang": code}, lambda _=False, c=code: self._select_language(c), icon_name="globe"
            )
            self._lang_btns[code] = b
            row.addWidget(b)
        lay.addLayout(row)
        lay.addStretch(1)
        self._sync_lang_checks()
        return card

    def _sync_lang_checks(self):
        for k, b in self._lang_btns.items():
            b.setChecked(k == self._sel_lang)

    def _select_language(self, code: str):
        self._sel_lang = code
        self.config.language = code
        self._sync_lang_checks()
        self.retranslate_ui(code)
        self._sync_mini_preview()
        self._sync_step_ui()
        self.live_preview_changed.emit({"language": code})

    def retranslate_ui(self, lang: str):
        for w in self.findChildren(QWidget):
            if w is self.lbl_step or w.parentWidget() is self.preview or isinstance(w, MiniBrowserPreview):
                continue
            if isinstance(w, (QLabel, QPushButton, QCheckBox)):
                orig = w.property("_ru_text")
                if orig is None:
                    orig = w.text()
                    if orig:
                        w.setProperty("_ru_text", orig)
                if orig:
                    tr_t = translate_ui_text(orig, lang)
                    if tr_t != w.text():
                        w.setText(tr_t)
            elif isinstance(w, QLineEdit):
                orig_ph = w.property("_ru_ph")
                if orig_ph is None:
                    orig_ph = w.placeholderText()
                    if orig_ph:
                        w.setProperty("_ru_ph", orig_ph)
                if orig_ph:
                    tr_ph = translate_ui_text(orig_ph, lang)
                    if tr_ph != w.placeholderText():
                        w.setPlaceholderText(tr_ph)

    def _build_theme_step(self) -> QWidget:
        card = QFrame(self)
        card.setObjectName("OnboardingCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        hdr = QLabel("2. Тема и акцентный цвет", card)
        hdr.setObjectName("AccentTitle")
        lay.addWidget(hdr)

        self._theme_btns: dict[str, HoverOptionButton] = {}
        t_row = QHBoxLayout()
        t_row.setSpacing(10)
        for mode_val, label, ic_name in (("dark", "Тёмная тема", "moon"), ("light", "Светлая тема", "sun")):
            btn = self._make_hover_btn(
                card, label, {"mode": mode_val}, lambda _=False, m=mode_val: self._select_mode(m), icon_name=ic_name
            )
            self._theme_btns[mode_val] = btn
            t_row.addWidget(btn)
        lay.addLayout(t_row)

        self.combo_theme = QComboBox(card)
        self.combo_theme.addItem("Тёмная", "dark")
        self.combo_theme.addItem("Светлая", "light")
        self.combo_theme.setCurrentIndex(0 if self._sel_mode == "dark" else 1)
        self.combo_theme.setVisible(False)

        lay.addWidget(QLabel("Акцентный цвет (наведите для предпросмотра):", card))
        acc_grid = QGridLayout()
        acc_grid.setSpacing(8)
        self._accent_btns: dict[str, HoverOptionButton] = {}
        items = list(ACCENT_PRESETS.items())[:6]
        for idx, (name, hx) in enumerate(items):
            btn = self._make_hover_btn(
                card, name, {"accent": hx}, lambda _=False, h=hx: self._select_accent(h), dot_color=hx
            )
            self._accent_btns[hx] = btn
            acc_grid.addWidget(btn, idx // 2, idx % 2)
        lay.addLayout(acc_grid)

        self.combo_accent = QComboBox(card)
        for name, hx in ACCENT_PRESETS.items():
            self.combo_accent.addItem(f"{name} ({hx})", hx)
        idx = self.combo_accent.findData(self._sel_accent)
        if idx >= 0:
            self.combo_accent.setCurrentIndex(idx)
        else:
            self.combo_accent.addItem(f"Свой ({self._sel_accent})", self._sel_accent)
            self.combo_accent.setCurrentIndex(self.combo_accent.count() - 1)
        btn_pick = QPushButton("Выбрать свой цвет…", card)
        btn_pick.setObjectName("TonalButton")
        btn_pick.clicked.connect(self._pick_accent)
        pick_row = QHBoxLayout()
        pick_row.addWidget(self.combo_accent, 1)
        pick_row.addWidget(btn_pick)
        lay.addLayout(pick_row)
        self.combo_accent.currentIndexChanged.connect(self._on_accent_combo_changed)
        lay.addStretch(1)
        self._sync_step1_checks()
        return card

    def _build_layout_perf_step(self) -> QWidget:
        card = QFrame(self)
        card.setObjectName("OnboardingCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        hdr = QLabel("3. Макет, скругления и скорость", card)
        hdr.setObjectName("AccentTitle")
        lay.addWidget(hdr)

        self._layout_btns: dict[str, HoverOptionButton] = {}
        l_row = QHBoxLayout()
        l_row.setSpacing(10)
        for key, label, ic_name in (
            ("vertical", "Боковая панель (Aveor)", "sidebar"),
            ("horizontal", "Вкладки сверху (Chrome)", "maximize"),
        ):
            b = self._make_hover_btn(
                card, label, {"tab_layout": key}, lambda _=False, k=key: self._select_layout(k), icon_name=ic_name
            )
            self._layout_btns[key] = b
            l_row.addWidget(b)
        lay.addLayout(l_row)

        self.rad_vertical = HoverOptionButton("", card)
        self.rad_horizontal = HoverOptionButton("", card)
        self.rad_vertical.setVisible(False)
        self.rad_horizontal.setVisible(False)
        self.rad_vertical.setChecked(self._sel_layout == "vertical")
        self.rad_horizontal.setChecked(self._sel_layout == "horizontal")

        lay.addWidget(QLabel("Скругления рамок и карточек:", card))
        self._shape_btns: dict[str, HoverOptionButton] = {}
        s_row = QHBoxLayout()
        for key, label in (("expressive", "Плавные"), ("balanced", "Средние"), ("sharp", "Строгие")):
            b = self._make_hover_btn(
                card, label, {"shape_style": key}, lambda _=False, k=key: self._select_shape(k)
            )
            self._shape_btns[key] = b
            s_row.addWidget(b)
        lay.addLayout(s_row)

        lay.addWidget(QLabel("Режим потребления ОЗУ и видеокарты:", card))
        self._perf_btns: dict[str, HoverOptionButton] = {}
        p_row = QHBoxLayout()
        for key, label in (("eco", "Экономия ОЗУ/GPU"), ("balanced", "Баланс"), ("performance", "Максимум")):
            b = self._make_hover_btn(
                card, label, {"perf_mode": key}, lambda _=False, k=key: self._select_perf(k)
            )
            self._perf_btns[key] = b
            p_row.addWidget(b)
        lay.addLayout(p_row)
        lay.addStretch(1)
        self._sync_step2_checks()
        return card

    def _build_search_wp_step(self) -> QWidget:
        card = QFrame(self)
        card.setObjectName("OnboardingCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        hdr = QLabel("4. Поисковик Zenit и фон новой вкладки", card)
        hdr.setObjectName("AccentTitle")
        lay.addWidget(hdr)

        self._search_btns: dict[str, HoverOptionButton] = {}
        sg = QGridLayout()
        sg.setSpacing(8)
        engines = ("Zenit", "Google", "DuckDuckGo", "Bing")
        for idx, eng in enumerate(engines):
            title = "Zenit (встроенный)" if eng == "Zenit" else eng
            b = self._make_hover_btn(
                card,
                title,
                {"search_engine": eng},
                lambda _=False, e=eng: self._select_search(e),
                icon_name="sparkles" if eng == "Zenit" else "search",
            )
            self._search_btns[eng] = b
            sg.addWidget(b, idx // 2, idx % 2)
        lay.addLayout(sg)

        self.combo_search = QComboBox(card)
        for name in SEARCH_ENGINES:
            self.combo_search.addItem(name)
        self.combo_search.setCurrentText(self._sel_search)
        self.combo_search.currentTextChanged.connect(self._on_search_combo_changed)
        lay.addWidget(self.combo_search)

        lay.addWidget(QLabel("Атмосфера стартовой страницы:", card))
        self._wp_btns: dict[str, HoverOptionButton] = {}
        wg = QGridLayout()
        wg.setSpacing(8)
        for idx, (k, label) in enumerate(NEWTAB_WALLPAPERS.items()):
            short = label.split(" (")[0]
            b = self._make_hover_btn(
                card, short, {"wallpaper": k}, lambda _=False, wp=k: self._select_wallpaper(wp)
            )
            self._wp_btns[k] = b
            wg.addWidget(b, idx // 3, idx % 3)
        lay.addLayout(wg)

        custom_wp_row = QHBoxLayout()
        custom_wp_row.setSpacing(8)
        btn_pick_wp = QPushButton("Выбрать свои обои…", card)
        btn_pick_wp.setObjectName("TonalButton")
        btn_pick_wp.clicked.connect(self._pick_custom_wallpaper)
        btn_clear_wp = QPushButton("Сбросить обои", card)
        btn_clear_wp.setObjectName("EssentialTile")
        btn_clear_wp.clicked.connect(self._clear_custom_wallpaper)
        custom_wp_row.addWidget(btn_pick_wp)
        custom_wp_row.addWidget(btn_clear_wp)
        custom_wp_row.addStretch(1)
        lay.addLayout(custom_wp_row)
        lay.addStretch(1)
        self._sync_step3_checks()
        return card

    def _build_workspaces_step(self) -> QWidget:
        card = QFrame(self)
        card.setObjectName("OnboardingCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        hdr = QLabel("5. Названия рабочих пространств", card)
        hdr.setObjectName("AccentTitle")
        lay.addWidget(hdr)

        self.ws_list = QListWidget(card)
        self.ws_list.setObjectName("ZenTabList")
        self.ws_list.setMaximumHeight(160)
        apply_m3_scrollbars(self.ws_list, self._sel_mode, self._sel_accent)
        for ws in self.config.workspaces:
            self.ws_list.addItem(ws)
        lay.addWidget(self.ws_list)

        row = QHBoxLayout()
        self.edit_ws = QLineEdit(card)
        self.edit_ws.setPlaceholderText("Название пространства…")
        btn_add = QPushButton("Добавить", card)
        btn_add.setObjectName("TonalButton")
        btn_add.clicked.connect(self._add_ws)
        btn_ren = QPushButton("Переименовать", card)
        btn_ren.setObjectName("EssentialTile")
        btn_ren.clicked.connect(self._rename_ws)
        self.btn_del_ws = QPushButton("Удалить", card)
        self.btn_del_ws.setObjectName("DangerButton")
        self.btn_del_ws.clicked.connect(self._del_ws)
        self.ws_list.currentRowChanged.connect(
            lambda _r: _sync_ws_delete_button(self.ws_list, self.btn_del_ws)
        )
        if self.ws_list.count() > 0:
            self.ws_list.setCurrentRow(0)
        _sync_ws_delete_button(self.ws_list, self.btn_del_ws)
        row.addWidget(self.edit_ws, 1)
        row.addWidget(btn_add)
        row.addWidget(btn_ren)
        row.addWidget(self.btn_del_ws)
        lay.addLayout(row)
        lay.addStretch(1)
        return card

    def _select_mode(self, mode: str):
        self._sel_mode = mode
        self.combo_theme.setCurrentIndex(0 if mode == "dark" else 1)
        self._sync_step1_checks()
        self._sync_mini_preview()
        self._emit_window_style()

    def _select_accent(self, hx: str):
        self._sel_accent = hx
        idx = self.combo_accent.findData(hx)
        if idx >= 0:
            self.combo_accent.setCurrentIndex(idx)
        self._sync_step1_checks()
        self._sync_mini_preview()
        self._emit_window_style()

    def _on_accent_combo_changed(self):
        hx = self.combo_accent.currentData()
        if hx:
            self._sel_accent = hx
            self._sync_step1_checks()
            self._sync_mini_preview()
            self._emit_window_style()

    def _pick_accent(self):
        c = QColorDialog.getColor(parent=self, title="Выберите акцентный цвет")
        if c.isValid():
            hx = c.name()
            self.combo_accent.addItem(f"Свой ({hx})", hx)
            self.combo_accent.setCurrentIndex(self.combo_accent.count() - 1)
            self._sel_accent = hx
            self._sync_step1_checks()
            self._sync_mini_preview()
            self._emit_window_style()

    def _select_layout(self, key: str):
        self._sel_layout = key
        self.rad_vertical.setChecked(key == "vertical")
        self.rad_horizontal.setChecked(key == "horizontal")
        self._sync_step2_checks()
        self._sync_mini_preview()
        self._emit_window_style()

    def _select_shape(self, key: str):
        self._sel_shape = key
        self._sync_step2_checks()
        self._sync_mini_preview()
        self._emit_window_style()

    def _select_perf(self, key: str):
        self._sel_perf = key
        self._sync_step2_checks()
        self._sync_mini_preview()

    def _select_search(self, eng: str):
        self._sel_search = eng
        self.combo_search.setCurrentText(eng)
        self._sync_step3_checks()
        self._sync_mini_preview()

    def _on_search_combo_changed(self, text: str):
        if text in SEARCH_ENGINES:
            self._sel_search = text
            self._sync_step3_checks()
            self._sync_mini_preview()

    def _select_wallpaper(self, wp: str):
        self._sel_wallpaper = wp
        self._sel_bg_image = ""
        self._sync_step3_checks()
        self._sync_mini_preview()

    def _pick_custom_wallpaper(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите изображение обоев", "", "Изображения (*.png *.jpg *.jpeg *.webp *.bmp)"
        )
        if path:
            self._sel_bg_image = f"file:///{path.replace(chr(92), '/')}"
            self._sync_mini_preview()

    def _clear_custom_wallpaper(self):
        self._sel_bg_image = ""
        self._sync_mini_preview()

    def _sync_step1_checks(self):
        for k, b in self._theme_btns.items():
            b.setChecked(k == self._sel_mode)
        for k, b in self._accent_btns.items():
            b.setChecked(k.lower() == self._sel_accent.lower())

    def _sync_step2_checks(self):
        for k, b in self._layout_btns.items():
            b.setChecked(k == self._sel_layout)
        for k, b in self._shape_btns.items():
            b.setChecked(k == self._sel_shape)
        for k, b in self._perf_btns.items():
            b.setChecked(k == self._sel_perf)

    def _sync_step3_checks(self):
        for k, b in self._search_btns.items():
            b.setChecked(k == self._sel_search)
        for k, b in self._wp_btns.items():
            b.setChecked(k == self._sel_wallpaper)

    def _sync_mini_preview(self, **overrides):
        mode = overrides.get("mode", self._sel_mode)
        accent = overrides.get("accent", self._sel_accent)
        layout = overrides.get("tab_layout", self._sel_layout)
        shape = overrides.get("shape_style", self._sel_shape)
        search = overrides.get("search_engine", self._sel_search)
        wallpaper = overrides.get("wallpaper", self._sel_wallpaper)
        perf = overrides.get("perf_mode", self._sel_perf)
        lang = overrides.get("lang", self._sel_lang)
        custom_bg = overrides.get("custom_bg", self._sel_bg_image)

        self.preview.apply_state(
            mode=mode,
            accent=accent,
            tab_layout=layout,
            shape_style=shape,
            search_engine=search,
            wallpaper=wallpaper,
            perf_mode=perf,
            lang=lang,
            custom_bg=custom_bg,
        )

    def _sync_preview(self, **overrides):
        self._sync_mini_preview(**overrides)

    def _emit_window_style(self):
        key = (
            self._sel_mode,
            self._sel_accent.lower(),
            self._sel_layout,
            self._sel_shape,
        )
        if key == self._last_emitted_window_style:
            return
        self._last_emitted_window_style = key
        self.live_preview_changed.emit(
            {
                "theme_mode": self._sel_mode,
                "accent_color": self._sel_accent,
                "tab_layout": self._sel_layout,
                "shape_style": self._sel_shape,
            }
        )

    def _add_ws(self):
        _add_ws_item(self.ws_list, self.edit_ws, self.btn_del_ws)

    def _rename_ws(self):
        item = self.ws_list.currentItem()
        name = self.edit_ws.text().strip()
        if item is None or not name:
            return
        existing = [self.ws_list.item(i).text() for i in range(self.ws_list.count())]
        if name not in existing:
            item.setText(name)
        self.edit_ws.clear()

    def _del_ws(self):
        _remove_ws_item(self.ws_list, self.btn_del_ws)

    def _sync_step_ui(self):
        idx = self.stack.currentIndex()
        total = self.stack.count()
        for i, pill in enumerate(getattr(self, "_step_pills", [])):
            if i == idx:
                pill.setFixedSize(30, 8)
                pill.setProperty("state", "active")
            elif i < idx:
                pill.setFixedSize(14, 8)
                pill.setProperty("state", "done")
            else:
                pill.setFixedSize(10, 8)
                pill.setProperty("state", "todo")
            pill.style().unpolish(pill)
            pill.style().polish(pill)
        is_en = (self._sel_lang or "ru").lower().startswith("en")
        if is_en:
            self.lbl_step.setText(f"Step {idx + 1} of {total} — hover any option to preview (skippable)")
            self.btn_next.setText("Finish" if idx == total - 1 else "Next")
        else:
            self.lbl_step.setText(f"Шаг {idx + 1} из {total} — наведите на вариант для предпросмотра (можно пропустить)")
            self.btn_next.setText("Готово" if idx == total - 1 else "Далее")
        self.btn_prev.setVisible(idx > 0)
        fade_in_widget(self.stack.currentWidget(), 160)

    def _prev_step(self):
        idx = self.stack.currentIndex()
        if idx > 0:
            self.stack.setCurrentIndex(idx - 1)
            self._sync_step_ui()

    def _skip_step(self):
        idx = self.stack.currentIndex()
        self._skipped_steps.add(idx)
        if idx < self.stack.count() - 1:
            self.stack.setCurrentIndex(idx + 1)
            self._sync_step_ui()
        else:
            self._finish(apply_steps=True)

    def _skip_all(self):
        self.config.setup_completed = True
        self.config.save()
        self.skipped_all.emit()

    def _next_or_finish(self):
        idx = self.stack.currentIndex()
        self._skipped_steps.discard(idx)
        if idx < self.stack.count() - 1:
            self.stack.setCurrentIndex(idx + 1)
            self._sync_step_ui()
        else:
            self._finish(apply_steps=True)

    def _finish(self, apply_steps: bool = True):
        if apply_steps:
            if 0 not in self._skipped_steps:
                self.config.language = self._sel_lang
            if 1 not in self._skipped_steps:
                self.config.theme_mode = self._sel_mode
                self.config.accent_color = self._sel_accent
            if 2 not in self._skipped_steps:
                self.config.tab_layout = "vertical" if self.rad_vertical.isChecked() else "horizontal"
                self.config.shape_style = self._sel_shape
                self.config.performance_mode = self._sel_perf
                self.config.tab_sleep_seconds = 10 if self._sel_perf == "eco" else (20 if self._sel_perf == "balanced" else 60)
            if 3 not in self._skipped_steps:
                self.config.search_engine = self.combo_search.currentText()
                self.config.newtab_wallpaper = self._sel_wallpaper
                self.config.newtab_bg_image = self._sel_bg_image
            if 4 not in self._skipped_steps:
                ws = [
                    self.ws_list.item(i).text().strip()
                    for i in range(self.ws_list.count())
                    if self.ws_list.item(i).text().strip()
                ]
                if ws:
                    self.config.workspaces = ws
        self.config.setup_completed = True
        self.config.save()
        self.completed.emit()


class OnboardingDialog(QDialog):
    """Compatibility dialog wrapper around OnboardingPageWidget."""

    def __init__(self, config: BrowserConfig, parent=None):
        super().__init__(parent)
        self.config = config
        self._last_style_key: tuple | None = None
        self.setWindowTitle("Начальная настройка — Aveor")
        self.setMinimumSize(860, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.page_widget = OnboardingPageWidget(config, self, embedded_dialog=True)
        self.page_widget.live_preview_changed.connect(self._on_live_preview)
        self.page_widget.completed.connect(self.accept)
        self.page_widget.skipped_all.connect(self.accept)
        lay.addWidget(self.page_widget)

        for attr in (
            "combo_theme",
            "combo_accent",
            "rad_vertical",
            "rad_horizontal",
            "combo_search",
            "ws_list",
            "edit_ws",
            "btn_del_ws",
        ):
            setattr(self, attr, getattr(self.page_widget, attr))

    def _on_live_preview(self, patch_vals: dict):
        style_key = (
            patch_vals.get("theme_mode", self.config.theme_mode),
            patch_vals.get("accent_color", self.config.accent_color).lower(),
            patch_vals.get("shape_style", self.config.shape_style),
            self.config.density,
            int(self.config.font_size),
        )
        if style_key == self._last_style_key:
            return
        self._last_style_key = style_key
        app_inst = QApplication.instance()
        if app_inst is None or not app_inst.styleSheet():
            self.setStyleSheet(build_stylesheet(*style_key))

    def _skip_step(self):
        self.page_widget._skip_step()

    def _skip_all(self):
        self.page_widget._skip_all()

    def _next_or_finish(self):
        self.page_widget._next_or_finish()

    def _add_ws(self):
        self.page_widget._add_ws()

    def _del_ws(self):
        self.page_widget._del_ws()
