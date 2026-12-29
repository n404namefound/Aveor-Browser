from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QPropertyAnimation, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QIcon,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPixmap,
    QRegion,
    QShortcut,
)
from PySide6.QtWebEngineCore import QWebEnginePermission
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from engine import CefWebView
from theme import (
    apply_windows_dwm_style,
    build_m3_palette,
    get_shape_tokens,
    load_app_font,
    load_m3_icon,
    load_m3_pixmap,
)


def fade_in_widget(widget: QWidget, duration_ms: int = 180):
    """Smoothly fade in a widget using OutCubic opacity animation if animations are enabled."""
    if widget is None:
        return
    win = widget.window()
    cfg = getattr(win, "config", None)
    if cfg is not None and not getattr(cfg, "animations_enabled", True):
        return
    existing = widget.graphicsEffect()
    if existing is not None and not widget.property("_aveor_fade_eff"):
        return
    eff = existing if isinstance(existing, QGraphicsOpacityEffect) else QGraphicsOpacityEffect(widget)
    widget.setProperty("_aveor_fade_eff", True)
    eff.setOpacity(0.0)
    widget.setGraphicsEffect(eff)
    anim = QPropertyAnimation(eff, b"opacity", widget)
    anim.setDuration(duration_ms)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _cleanup():
        if widget.graphicsEffect() is eff:
            widget.setGraphicsEffect(None)

    anim.finished.connect(_cleanup)
    widget._fade_anim = anim
    anim.start()

PERMISSION_TYPE_LABELS = {
    QWebEnginePermission.PermissionType.MediaAudioCapture: "Микрофон",
    QWebEnginePermission.PermissionType.MediaVideoCapture: "Камера",
    QWebEnginePermission.PermissionType.MediaAudioVideoCapture: "Камера и микрофон",
    QWebEnginePermission.PermissionType.Notifications: "Уведомления",
    QWebEnginePermission.PermissionType.Geolocation: "Геолокация",
    QWebEnginePermission.PermissionType.DesktopVideoCapture: "Демонстрация экрана",
    QWebEnginePermission.PermissionType.DesktopAudioVideoCapture: "Демонстрация экрана и звука",
    QWebEnginePermission.PermissionType.ClipboardReadWrite: "Буфер обмена",
    QWebEnginePermission.PermissionType.MouseLock: "Захват курсора",
    QWebEnginePermission.PermissionType.LocalFontsAccess: "Локальные шрифты",
}

PERMISSION_REQUEST_PHRASES = {
    QWebEnginePermission.PermissionType.MediaAudioCapture: "доступ к микрофону",
    QWebEnginePermission.PermissionType.MediaVideoCapture: "доступ к камере",
    QWebEnginePermission.PermissionType.MediaAudioVideoCapture: "доступ к камере и микрофону",
    QWebEnginePermission.PermissionType.Notifications: "отправку уведомлений",
    QWebEnginePermission.PermissionType.Geolocation: "данные о геолокации",
    QWebEnginePermission.PermissionType.DesktopVideoCapture: "трансляцию экрана",
    QWebEnginePermission.PermissionType.DesktopAudioVideoCapture: "трансляцию экрана и звука",
    QWebEnginePermission.PermissionType.ClipboardReadWrite: "доступ к буферу обмена",
    QWebEnginePermission.PermissionType.MouseLock: "захват курсора",
    QWebEnginePermission.PermissionType.LocalFontsAccess: "доступ к локальным шрифтам",
}


def permission_type_label(ptype: QWebEnginePermission.PermissionType) -> str:
    return PERMISSION_TYPE_LABELS.get(ptype, ptype.name)


def permission_request_phrase(ptype: QWebEnginePermission.PermissionType) -> str:
    return PERMISSION_REQUEST_PHRASES.get(ptype, permission_type_label(ptype).lower())


class CornerOverlay(QWidget):
    """Paints smooth antialiased rounded corners and hairline border over Chromium."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.radius = 12
        self.shell_color = QColor("#0b0d13")
        self.border_color = QColor(255, 255, 255, 22)

    def set_appearance(self, radius: int, shell_hex: str, border_rgba: str) -> None:
        self.radius = max(0, radius)
        self.shell_color = QColor(shell_hex)
        if border_rgba.startswith("rgba("):
            parts = border_rgba[5:-1].split(",")
            if len(parts) == 4:
                self.border_color = QColor(
                    int(parts[0]),
                    int(parts[1]),
                    int(parts[2]),
                    int(float(parts[3]) * 255),
                )
        else:
            self.border_color = QColor(border_rgba)
        self._update_region_mask()
        self.update()

    def _update_region_mask(self) -> None:
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        if self.radius <= 0:
            self.setMask(QRegion())
            return
        outer = QPainterPath()
        outer.addRect(QRectF(0, 0, float(w), float(h)))
        inner = QPainterPath()
        inner.addRoundedRect(QRectF(1.0, 1.0, float(w) - 2.0, float(h) - 2.0), float(self.radius), float(self.radius))
        spandrels = outer.subtracted(inner)
        self.setMask(QRegion(spandrels.toFillPolygon().toPolygon()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_region_mask()

    def paintEvent(self, event):
        if self.radius <= 0 or self.width() <= 0 or self.height() <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        r = float(self.radius)

        outer = QPainterPath()
        outer.addRect(QRectF(0, 0, w, h))
        inner = QPainterPath()
        inner.addRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), r, r)
        spandrels = outer.subtracted(inner)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.shell_color)
        painter.drawPath(spandrels)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(self.border_color)
        painter.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), r, r)
        painter.end()


class RoundedWebContainer(QFrame):
    """Floating viewport container with crisp antialiased rounded corner overlay."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("WebContainer")
        self.radius = 12
        self._clip_target: QWidget | None = None
        self.corner_overlay = CornerOverlay(self)

    def set_clip_target(self, widget: QWidget):
        self._clip_target = widget
        self._sync_overlay()

    def set_radius(self, radius: int):
        self.radius = radius
        self.corner_overlay.radius = radius
        self.corner_overlay._update_region_mask()
        self.corner_overlay.update()

    def set_theme_colors(self, radius: int, shell_hex: str, border_rgba: str):
        self.radius = radius
        self.corner_overlay.set_appearance(radius, shell_hex, border_rgba)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_overlay()

    def _sync_overlay(self):
        self.corner_overlay.setGeometry(0, 0, self.width(), self.height())
        self.corner_overlay.raise_()


class FloatingPopup(QWidget):
    """Translucent-backed rounded popup with native-style soft shadow."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 14)

        self.card = QFrame(self)
        self.card.setObjectName("FloatingCard")
        outer.addWidget(self.card)

        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(22)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, 115))
        self.card.setGraphicsEffect(shadow)

        self.card_layout = QVBoxLayout(self.card)
        self.card_layout.setContentsMargins(10, 10, 10, 10)
        self.card_layout.setSpacing(6)


class SuggestPopup(FloatingPopup):
    """Non-focus-stealing omnibox suggestion dropdown with clean rounded card."""

    itemClicked = Signal(QListWidgetItem)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.card_layout.setContentsMargins(6, 6, 6, 6)

        self.list_widget = QListWidget(self.card)
        self.list_widget.setObjectName("SuggestList")
        self.list_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list_widget.setIconSize(QSize(15, 15))
        self.list_widget.itemClicked.connect(self.itemClicked.emit)
        self.card_layout.addWidget(self.list_widget)

    def clear(self):
        self.list_widget.clear()

    def count(self) -> int:
        return self.list_widget.count()

    def addItem(self, item: QListWidgetItem):
        self.list_widget.addItem(item)

    def currentRow(self) -> int:
        return self.list_widget.currentRow()

    def setCurrentRow(self, row: int):
        self.list_widget.setCurrentRow(row)

    def currentItem(self) -> QListWidgetItem | None:
        return self.list_widget.currentItem()

    def set_popup_geometry(self, global_pos: QPoint, width: int, list_height: int):
        # Account for outer shadow margins (10, 8, 10, 14)
        self.setGeometry(
            global_pos.x() - 10,
            global_pos.y() - 4,
            width + 20,
            list_height + 34,
        )


class HorizontalTabPill(QFrame):
    """Sleek Arc/Chrome-style horizontal tab pill with favicon, audio toggle, and close button."""

    clicked = Signal(int)
    close_requested = Signal(int)
    mute_requested = Signal(int)
    context_requested = Signal(int, QPoint)
    move_requested = Signal(int, int)

    def __init__(self, index: int, title: str, theme_mode: str, accent: str, parent=None):
        super().__init__(parent)
        self.setObjectName("HTabPill")
        self.index = index
        self._pinned = False
        self._active = False
        self._audible = False
        self._muted = False
        self._hovered = False
        self._drag_start_x: int | None = None
        self._theme_mode = theme_mode
        self._accent = accent

        self.setMinimumWidth(120)
        self.setMaximumWidth(220)
        self.setFixedHeight(30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 0, 6, 0)
        lay.setSpacing(6)

        self.icon_lbl = QLabel(self)
        self.icon_lbl.setFixedSize(16, 16)
        self.icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.title_lbl = QLabel(title, self)
        self.title_lbl.setObjectName("HTabTitle")
        self.title_lbl.setMinimumWidth(10)

        self.btn_audio = QPushButton("", self)
        self.btn_audio.setObjectName("TabCloseBtn")
        self.btn_audio.setIconSize(QSize(13, 13))
        self.btn_audio.setToolTip("Включить / выключить звук")
        self.btn_audio.setVisible(False)
        self.btn_audio.clicked.connect(lambda: self.mute_requested.emit(self.index))

        self.btn_close = QPushButton("", self)
        self.btn_close.setObjectName("TabCloseBtn")
        self.btn_close.setIconSize(QSize(12, 12))
        self.btn_close.setToolTip("Закрыть вкладку")
        self.btn_close.clicked.connect(lambda: self.close_requested.emit(self.index))

        lay.addWidget(self.icon_lbl)
        lay.addWidget(self.title_lbl, 1)
        lay.addWidget(self.btn_audio)
        lay.addWidget(self.btn_close)

        self._apply_theme_icons()
        self.set_favicon(QIcon())

    def update_theme(self, mode: str, accent: str):
        self._theme_mode = mode
        self._accent = accent
        self._apply_theme_icons()

    def _apply_theme_icons(self):
        p = build_m3_palette(self._theme_mode, self._accent)
        self.btn_close.setIcon(load_m3_icon("close", p["on_surface_variant"], 12))
        icon_name = "mute" if self._muted else "volume"
        icon_color = p["danger"] if self._muted else p["primary"]
        self.btn_audio.setIcon(load_m3_icon(icon_name, icon_color, 13))
        if not hasattr(self, "_has_custom_icon") or not self._has_custom_icon:
            self.icon_lbl.setPixmap(load_m3_pixmap("globe", p["on_surface_variant"], 15))

    def set_title(self, title: str):
        clean = title or "Новая вкладка"
        self.setToolTip(clean)
        metrics = self.title_lbl.fontMetrics()
        elided = metrics.elidedText(clean, Qt.TextElideMode.ElideRight, 135)
        self.title_lbl.setText(elided)

    def set_favicon(self, icon: QIcon):
        if icon.isNull():
            self._has_custom_icon = False
            p = build_m3_palette(self._theme_mode, self._accent)
            self.icon_lbl.setPixmap(load_m3_pixmap("globe", p["on_surface_variant"], 15))
        else:
            self._has_custom_icon = True
            self.icon_lbl.setPixmap(icon.pixmap(16, 16))

    def set_active(self, active: bool):
        self._active = active
        self.setProperty("active", "true" if active else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        self._sync_visibility()

    def set_pinned(self, pinned: bool):
        self._pinned = pinned
        if pinned:
            self.setFixedWidth(40)
            self.title_lbl.setVisible(False)
            self.btn_close.setVisible(False)
        else:
            self.setMinimumWidth(120)
            self.setMaximumWidth(220)
            self.title_lbl.setVisible(True)
        self._sync_visibility()

    def set_audio_state(self, audible: bool, muted: bool):
        self._audible = audible
        self._muted = muted
        self._apply_theme_icons()
        self._sync_visibility()

    def _sync_visibility(self):
        show_audio = (self._audible or self._muted) and not self._pinned
        self.btn_audio.setVisible(show_audio)
        self.btn_close.setVisible(not self._pinned)

    def enterEvent(self, event):
        self._hovered = True
        self._sync_visibility()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._sync_visibility()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self.close_requested.emit(self.index)
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self.context_requested.emit(self.index, self.mapToGlobal(event.pos()))
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_x = int(event.globalPosition().x())
            self.clicked.emit(self.index)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_start_x is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            dx = int(event.globalPosition().x()) - self._drag_start_x
            if abs(dx) > 48:
                step = 1 if dx > 0 else -1
                self._drag_start_x = int(event.globalPosition().x())
                self.move_requested.emit(self.index, self.index + step)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_start_x = None
        super().mouseReleaseEvent(event)


class HorizontalTabStrip(QWidget):
    """Scrollable horizontal tab strip with inline '+' button and double-click new tab."""

    tab_selected = Signal(int)
    tab_close_requested = Signal(int)
    tab_mute_requested = Signal(int)
    tab_context_requested = Signal(int, QPoint)
    tab_move_requested = Signal(int, int)
    new_tab_requested = Signal()

    def __init__(self, theme_mode: str, accent: str, parent=None):
        super().__init__(parent)
        self._theme_mode = theme_mode
        self._accent = accent
        self.pills: list[HorizontalTabPill] = []
        self._current_index = -1

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setFixedHeight(34)

        self.container = QWidget(self.scroll)
        self.container.setStyleSheet("background: transparent;")
        self.pills_lay = QHBoxLayout(self.container)
        self.pills_lay.setContentsMargins(0, 2, 0, 2)
        self.pills_lay.setSpacing(4)

        self.btn_add = QPushButton("", self.container)
        self.btn_add.setObjectName("TabCloseBtn")
        self.btn_add.setFixedSize(28, 28)
        self.btn_add.setIconSize(QSize(15, 15))
        self.btn_add.setToolTip("Новая вкладка (Ctrl+T)")
        self.btn_add.clicked.connect(self.new_tab_requested.emit)

        self.pills_lay.addWidget(self.btn_add)
        self.pills_lay.addStretch(1)

        self.scroll.setWidget(self.container)
        root.addWidget(self.scroll, 1)
        self.update_theme(theme_mode, accent)

    def update_theme(self, mode: str, accent: str):
        self._theme_mode = mode
        self._accent = accent
        p = build_m3_palette(mode, accent)
        self.btn_add.setIcon(load_m3_icon("plus", p["on_surface_variant"], 15))
        for pill in self.pills:
            pill.update_theme(mode, accent)

    def _reindex(self):
        for i, pill in enumerate(self.pills):
            pill.index = i

    def add_tab(self, title: str) -> int:
        idx = len(self.pills)
        pill = HorizontalTabPill(idx, title, self._theme_mode, self._accent, self.container)
        pill.clicked.connect(self.tab_selected.emit)
        pill.close_requested.connect(self.tab_close_requested.emit)
        pill.mute_requested.connect(self.tab_mute_requested.emit)
        pill.context_requested.connect(self.tab_context_requested.emit)
        pill.move_requested.connect(self._handle_move)
        self.pills.append(pill)
        # Insert before btn_add and stretch
        self.pills_lay.insertWidget(idx, pill)
        return idx

    def _handle_move(self, from_idx: int, to_idx: int):
        if 0 <= from_idx < len(self.pills) and 0 <= to_idx < len(self.pills):
            self.tab_move_requested.emit(from_idx, to_idx)

    def move_tab(self, from_idx: int, to_idx: int):
        if from_idx == to_idx or not (0 <= from_idx < len(self.pills)) or not (0 <= to_idx < len(self.pills)):
            return
        pill = self.pills.pop(from_idx)
        self.pills_lay.removeWidget(pill)
        self.pills.insert(to_idx, pill)
        self.pills_lay.insertWidget(to_idx, pill)
        self._reindex()

    def remove_tab(self, index: int):
        if not (0 <= index < len(self.pills)):
            return
        pill = self.pills.pop(index)
        self.pills_lay.removeWidget(pill)
        pill.deleteLater()
        self._reindex()

    def set_current_index(self, index: int):
        self._current_index = index
        for i, pill in enumerate(self.pills):
            pill.set_active(i == index)
        if 0 <= index < len(self.pills):
            self.scroll.ensureWidgetVisible(self.pills[index], 30, 0)

    def set_tab_visible(self, index: int, visible: bool):
        if 0 <= index < len(self.pills):
            self.pills[index].setVisible(visible)

    def set_tab_title(self, index: int, title: str):
        if 0 <= index < len(self.pills):
            self.pills[index].set_title(title)

    def set_tab_icon(self, index: int, icon: QIcon):
        if 0 <= index < len(self.pills):
            self.pills[index].set_favicon(icon)

    def set_tab_pinned(self, index: int, pinned: bool):
        if 0 <= index < len(self.pills):
            self.pills[index].set_pinned(pinned)

    def set_tab_audio(self, index: int, audible: bool, muted: bool):
        if 0 <= index < len(self.pills):
            self.pills[index].set_audio_state(audible, muted)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.new_tab_requested.emit()
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event):
        sb = self.scroll.horizontalScrollBar()
        sb.setValue(sb.value() - event.angleDelta().y() // 2)
        event.accept()


class ZenTabRow(QWidget):
    """Vertical sidebar tab row with vector favicon, pin icon, audio toggle, and close button."""

    def __init__(
        self,
        title: str,
        theme_mode: str,
        accent: str,
        on_close: Callable,
        on_toggle_mute: Callable,
    ):
        super().__init__()
        self.is_pinned = False
        self.is_muted = False
        self.is_audible = False
        self._active = False
        self._compact = False
        self._hovered = False
        self._has_custom_icon = False
        self._theme_mode = theme_mode
        self._accent = accent

        layout = QHBoxLayout(self)
        self._layout = layout
        layout.setContentsMargins(12, 6, 8, 6)
        layout.setSpacing(10)

        self.icon_lbl = QLabel(self)
        self.icon_lbl.setFixedSize(18, 18)
        self.icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.pin_icon = QLabel(self)
        self.pin_icon.setFixedSize(13, 13)
        self.pin_icon.setVisible(False)

        self.label = QLabel(title, self)
        self.label.setObjectName("TabTitle")
        self.label.setProperty("active", "false")
        self.label.setMinimumWidth(10)

        self.btn_mute = QPushButton("", self)
        self.btn_mute.setObjectName("TabCloseBtn")
        self.btn_mute.setIconSize(QSize(13, 13))
        self.btn_mute.setToolTip("Включить / выключить звук")
        self.btn_mute.setVisible(False)
        self.btn_mute.clicked.connect(on_toggle_mute)

        self.btn_close = QPushButton("", self)
        self.btn_close.setObjectName("TabCloseBtn")
        self.btn_close.setIconSize(QSize(12, 12))
        self.btn_close.setToolTip("Закрыть вкладку")
        self.btn_close.clicked.connect(on_close)

        layout.addWidget(self.icon_lbl)
        layout.addWidget(self.pin_icon)
        layout.addWidget(self.label, 1)
        layout.addWidget(self.btn_mute)
        layout.addWidget(self.btn_close)

        self.update_theme(theme_mode, accent)

    def update_theme(self, mode: str, accent: str):
        self._theme_mode = mode
        self._accent = accent
        p = build_m3_palette(mode, accent)
        self.btn_close.setIcon(load_m3_icon("close", p["on_surface_variant"], 12))
        self.pin_icon.setPixmap(load_m3_pixmap("pin", p["primary"], 13))
        if not self._has_custom_icon:
            icon_col = p["primary"] if self._active else p["on_surface_variant"]
            self.icon_lbl.setPixmap(load_m3_pixmap("spark", icon_col, 16))
        self._refresh_audio_icon()

    def set_active(self, active: bool):
        self._active = active
        self.label.setProperty("active", "true" if active else "false")
        self.label.style().unpolish(self.label)
        self.label.style().polish(self.label)
        self.update_theme(self._theme_mode, self._accent)

    def _refresh_audio_icon(self):
        p = build_m3_palette(self._theme_mode, self._accent)
        name = "mute" if self.is_muted else "volume"
        col = p["danger"] if self.is_muted else p["primary"]
        self.btn_mute.setIcon(load_m3_icon(name, col, 13))

    def set_favicon(self, icon: QIcon):
        if icon.isNull():
            self._has_custom_icon = False
            p = build_m3_palette(self._theme_mode, self._accent)
            icon_col = p["primary"] if self._active else p["on_surface_variant"]
            self.icon_lbl.setPixmap(load_m3_pixmap("spark", icon_col, 16))
        else:
            self._has_custom_icon = True
            self.icon_lbl.setPixmap(icon.pixmap(16, 16))

    def set_pinned(self, pinned: bool):
        self.is_pinned = pinned
        self._sync_visibility()

    def set_muted(self, muted: bool):
        self.is_muted = muted
        self._refresh_audio_icon()
        self._sync_visibility()

    def set_audible(self, audible: bool):
        self.is_audible = audible
        self._sync_visibility()

    def set_compact(self, compact: bool):
        self._compact = compact
        if compact:
            self._layout.setContentsMargins(0, 6, 0, 6)
            self._layout.setSpacing(0)
            self._layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        else:
            self._layout.setContentsMargins(12, 6, 8, 6)
            self._layout.setSpacing(10)
            self._layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self._sync_visibility()

    def _sync_visibility(self):
        if self._compact:
            show_close = self._hovered and not self.is_pinned
            self.icon_lbl.setVisible(not show_close)
            self.btn_close.setVisible(show_close)
            self.label.setVisible(False)
            self.pin_icon.setVisible(False)
            self.btn_mute.setVisible(False)
        else:
            self.icon_lbl.setVisible(True)
            self.label.setVisible(True)
            self.pin_icon.setVisible(self.is_pinned)
            self.btn_mute.setVisible(self.is_muted or self.is_audible)
            self.btn_close.setVisible(not self.is_pinned)

    def enterEvent(self, event):
        self._hovered = True
        if self._compact:
            self._sync_visibility()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        if self._compact:
            self._sync_visibility()
        super().leaveEvent(event)


class CrashOverlayWidget(QFrame):
    """Friendly crash recovery page displayed when a tab's renderer process terminates."""

    reload_requested = Signal()
    home_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("WebContainer")
        outer = QVBoxLayout(self)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        card = QFrame(self)
        card.setObjectName("Card")
        card.setMaximumWidth(460)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(28, 26, 28, 26)
        lay.setSpacing(12)

        self.icon_lbl = QLabel(card)
        self.icon_lbl.setFixedSize(36, 36)
        self.icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lbl_title = QLabel("Вкладка неожиданно завершила работу", card)
        self.lbl_title.setObjectName("SectionTitle")
        self.lbl_title.setWordWrap(True)

        self.lbl_desc = QLabel("", card)
        self.lbl_desc.setObjectName("MutedText")
        self.lbl_desc.setWordWrap(True)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_reload = QPushButton("Перезагрузить", card)
        self.btn_reload.setObjectName("FilledButton")
        self.btn_reload.clicked.connect(self.reload_requested.emit)

        self.btn_home = QPushButton("Новая вкладка", card)
        self.btn_home.setObjectName("TonalButton")
        self.btn_home.clicked.connect(self.home_requested.emit)

        btns.addWidget(self.btn_reload)
        btns.addWidget(self.btn_home)
        btns.addStretch(1)

        lay.addWidget(self.icon_lbl)
        lay.addWidget(self.lbl_title)
        lay.addWidget(self.lbl_desc)
        lay.addSpacing(4)
        lay.addLayout(btns)
        outer.addWidget(card)

    def set_crash_info(self, reason: str, exit_code: int, url_str: str, mode: str, accent: str):
        p = build_m3_palette(mode, accent)
        self.icon_lbl.setPixmap(load_m3_pixmap("alert", p["danger"], 32))
        details = f"{reason} (код завершения: {exit_code})."
        if url_str and not url_str.startswith("file://"):
            details += f"\nАдрес: {url_str}"
        self.lbl_desc.setText(details)


class ErrorOverlayWidget(QFrame):
    """Localized network / connection / certificate error page inside a pane."""

    retry_requested = Signal(str)
    back_requested = Signal()
    home_requested = Signal()
    proceed_unsafe_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("WebContainer")
        self._failed_url = ""
        outer = QVBoxLayout(self)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        card = QFrame(self)
        card.setObjectName("Card")
        card.setMaximumWidth(500)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(28, 26, 28, 26)
        lay.setSpacing(12)

        self.icon_lbl = QLabel(card)
        self.icon_lbl.setFixedSize(36, 36)
        self.icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lbl_title = QLabel("Не удалось открыть страницу", card)
        self.lbl_title.setObjectName("SectionTitle")
        self.lbl_title.setWordWrap(True)

        self.lbl_desc = QLabel("", card)
        self.lbl_desc.setWordWrap(True)

        self.lbl_tech = QLabel("", card)
        self.lbl_tech.setObjectName("MutedText")
        self.lbl_tech.setWordWrap(True)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_retry = QPushButton("Повторить", card)
        self.btn_retry.setObjectName("FilledButton")
        self.btn_retry.clicked.connect(lambda: self.retry_requested.emit(self._failed_url))

        self.btn_back = QPushButton("Назад", card)
        self.btn_back.setObjectName("TonalButton")
        self.btn_back.clicked.connect(self.back_requested.emit)

        self.btn_home = QPushButton("Новая вкладка", card)
        self.btn_home.setObjectName("EssentialTile")
        self.btn_home.clicked.connect(self.home_requested.emit)

        self.btn_unsafe = QPushButton("Перейти (небезопасно)", card)
        self.btn_unsafe.setObjectName("DangerButton")
        self.btn_unsafe.setVisible(False)
        self.btn_unsafe.clicked.connect(self.proceed_unsafe_requested.emit)

        btns.addWidget(self.btn_back)
        btns.addWidget(self.btn_retry)
        btns.addWidget(self.btn_home)
        btns.addWidget(self.btn_unsafe)
        btns.addStretch(1)

        lay.addWidget(self.icon_lbl)
        lay.addWidget(self.lbl_title)
        lay.addWidget(self.lbl_desc)
        lay.addWidget(self.lbl_tech)
        lay.addSpacing(4)
        lay.addLayout(btns)
        outer.addWidget(card)

    def set_error(
        self,
        title: str,
        description: str,
        tech_details: str,
        failed_url: str,
        is_cert: bool,
        overridable: bool,
        can_go_back: bool,
        mode: str,
        accent: str,
    ):
        self._failed_url = failed_url
        p = build_m3_palette(mode, accent)
        self.icon_lbl.setPixmap(load_m3_pixmap("alert", p["danger"] if is_cert else p["warning"], 32))
        self.lbl_title.setText(title)
        self.lbl_desc.setText(description)
        self.lbl_tech.setText(tech_details)
        self.btn_back.setVisible(can_go_back)
        self.btn_unsafe.setVisible(is_cert and overridable)
        if is_cert:
            self.btn_back.setText("Назад в безопасность")
            self.btn_back.setObjectName("FilledButton")
            self.btn_retry.setObjectName("TonalButton")
        else:
            self.btn_back.setText("Назад")
            self.btn_back.setObjectName("TonalButton")
            self.btn_retry.setObjectName("FilledButton")
        for b in (self.btn_back, self.btn_retry):
            b.style().unpolish(b)
            b.style().polish(b)


class TabPaneContainer(QWidget):
    """Tab body supporting single pane or side-by-side Split View."""

    active_view_changed = Signal(object)
    crash_reload_requested = Signal(object)
    crash_home_requested = Signal(object)
    error_retry_requested = Signal(object, str)
    error_back_requested = Signal(object)
    error_home_requested = Signal(object)
    error_proceed_unsafe_requested = Signal(object)
    split_closing = Signal(object)

    def __init__(self, primary_view: QWidget, parent=None):
        super().__init__(parent)
        self.primary_view = primary_view
        self.secondary_view: QWidget | None = None
        self.internal_widget: QWidget | None = None
        self.internal_kind: str = ""
        self.internal_url: str = ""
        self._active_is_secondary = False
        self._theme_mode = "dark"
        self._accent = "#d8c8fa"

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setHandleWidth(4)

        self.primary_host = QWidget(self.splitter)
        pri_lay = QVBoxLayout(self.primary_host)
        pri_lay.setContentsMargins(0, 0, 0, 0)
        pri_lay.setSpacing(0)

        self.pri_split_bar = QFrame(self.primary_host)
        self.pri_split_bar.setObjectName("SplitPaneBar")
        self.pri_split_bar.setFixedHeight(28)
        self.pri_split_bar.setVisible(False)
        psb_lay = QHBoxLayout(self.pri_split_bar)
        psb_lay.setContentsMargins(10, 0, 10, 0)
        self.lbl_pri_url = QLabel("Основная панель", self.pri_split_bar)
        self.lbl_pri_url.setObjectName("MutedText")
        psb_lay.addWidget(self.lbl_pri_url, 1)
        pri_lay.addWidget(self.pri_split_bar)

        self.pri_stack = QStackedWidget(self.primary_host)
        self.pri_crash = CrashOverlayWidget(self.pri_stack)
        self.pri_crash.reload_requested.connect(lambda: self.crash_reload_requested.emit(self.primary_view))
        self.pri_crash.home_requested.connect(lambda: self.crash_home_requested.emit(self.primary_view))
        self.pri_error = ErrorOverlayWidget(self.pri_stack)
        self.pri_error.retry_requested.connect(lambda u: self.error_retry_requested.emit(self.primary_view, u))
        self.pri_error.back_requested.connect(lambda: self.error_back_requested.emit(self.primary_view))
        self.pri_error.home_requested.connect(lambda: self.error_home_requested.emit(self.primary_view))
        self.pri_error.proceed_unsafe_requested.connect(lambda: self.error_proceed_unsafe_requested.emit(self.primary_view))
        self.pri_stack.addWidget(self.primary_view)
        self.pri_stack.addWidget(self.pri_crash)
        self.pri_stack.addWidget(self.pri_error)
        pri_lay.addWidget(self.pri_stack, 1)
        self.splitter.addWidget(self.primary_host)

        self.primary_view.urlChanged.connect(
            lambda u: self.lbl_pri_url.setText(u.host() or "Новая вкладка")
        )

        self.secondary_host = QWidget(self.splitter)
        self.secondary_host.setVisible(False)
        sec_lay = QVBoxLayout(self.secondary_host)
        sec_lay.setContentsMargins(0, 0, 0, 0)
        sec_lay.setSpacing(0)

        self.split_bar = QFrame(self.secondary_host)
        self.split_bar.setObjectName("SplitPaneBar")
        self.split_bar.setFixedHeight(28)
        sb_lay = QHBoxLayout(self.split_bar)
        sb_lay.setContentsMargins(10, 0, 6, 0)
        sb_lay.setSpacing(6)

        self.lbl_split_url = QLabel("Вторая панель", self.split_bar)
        self.lbl_split_url.setObjectName("MutedText")
        self.btn_swap = QPushButton("", self.split_bar)
        self.btn_swap.setObjectName("TabCloseBtn")
        self.btn_swap.setToolTip("Поменять панели местами")
        self.btn_swap.clicked.connect(self.swap_panes)
        self.btn_close_split = QPushButton("", self.split_bar)
        self.btn_close_split.setObjectName("TabCloseBtn")
        self.btn_close_split.setToolTip("Закрыть Split View")
        self.btn_close_split.clicked.connect(self.close_split)

        sb_lay.addWidget(self.lbl_split_url, 1)
        sb_lay.addWidget(self.btn_swap)
        sb_lay.addWidget(self.btn_close_split)

        self.sec_stack = QStackedWidget(self.secondary_host)
        self.sec_crash = CrashOverlayWidget(self.sec_stack)
        self.sec_crash.reload_requested.connect(
            lambda: self.crash_reload_requested.emit(self.secondary_view) if self.secondary_view else None
        )
        self.sec_crash.home_requested.connect(
            lambda: self.crash_home_requested.emit(self.secondary_view) if self.secondary_view else None
        )
        self.sec_error = ErrorOverlayWidget(self.sec_stack)
        self.sec_error.retry_requested.connect(
            lambda u: self.error_retry_requested.emit(self.secondary_view, u) if self.secondary_view else None
        )
        self.sec_error.back_requested.connect(
            lambda: self.error_back_requested.emit(self.secondary_view) if self.secondary_view else None
        )
        self.sec_error.home_requested.connect(
            lambda: self.error_home_requested.emit(self.secondary_view) if self.secondary_view else None
        )
        self.sec_error.proceed_unsafe_requested.connect(
            lambda: self.error_proceed_unsafe_requested.emit(self.secondary_view) if self.secondary_view else None
        )
        self.sec_stack.addWidget(self.sec_crash)
        self.sec_stack.addWidget(self.sec_error)
        sec_lay.addWidget(self.split_bar)
        sec_lay.addWidget(self.sec_stack, 1)

        self.splitter.addWidget(self.secondary_host)
        lay.addWidget(self.splitter)

        self.primary_view.installEventFilter(self)

    def update_theme(self, mode: str, accent: str):
        self._theme_mode = mode
        self._accent = accent
        p = build_m3_palette(mode, accent)
        self.btn_swap.setIcon(load_m3_icon("swap", p["on_surface_variant"], 13))
        self.btn_close_split.setIcon(load_m3_icon("close", p["on_surface_variant"], 13))
        self.pri_crash.icon_lbl.setPixmap(load_m3_pixmap("alert", p["danger"], 32))
        self.sec_crash.icon_lbl.setPixmap(load_m3_pixmap("alert", p["danger"], 32))

    def is_internal(self) -> bool:
        return self.internal_widget is not None

    def set_internal_page(self, widget: QWidget, kind: str, url_label: str):
        if self.is_split():
            self.close_split()
        if self.internal_widget is not None:
            self.pri_stack.removeWidget(self.internal_widget)
            self.internal_widget.deleteLater()
        self.internal_widget = widget
        self.internal_kind = kind
        self.internal_url = url_label
        self.pri_stack.addWidget(widget)
        self.pri_stack.setCurrentWidget(widget)

    def is_split(self) -> bool:
        return self.secondary_view is not None and not self.secondary_host.isHidden()

    def active_view(self) -> QWidget:
        if self._active_is_secondary and self.secondary_view is not None:
            return self.secondary_view
        return self.primary_view

    def enable_split(self, sec_view: QWidget):
        if self.secondary_view is not None:
            self.sec_stack.removeWidget(self.secondary_view)
            self.secondary_view.deleteLater()
        self.secondary_view = sec_view
        self.sec_stack.insertWidget(0, sec_view)
        self.sec_stack.setCurrentWidget(sec_view)
        sec_view.installEventFilter(self)
        sec_view.urlChanged.connect(
            lambda u: self.lbl_split_url.setText(u.host() or "Новая вкладка")
        )
        self.pri_split_bar.setVisible(True)
        self.secondary_host.setVisible(True)
        w = max(200, self.width() // 2)
        self.splitter.setSizes([w, w])
        self._active_is_secondary = True
        self.active_view_changed.emit(sec_view)

    def swap_panes(self):
        if not self.is_split() or self.secondary_view is None:
            return
        u1 = self.primary_view.url()
        u2 = self.secondary_view.url()
        self.primary_view.setUrl(u2)
        self.secondary_view.setUrl(u1)

    def close_split(self):
        self._active_is_secondary = False
        self.pri_split_bar.setVisible(False)
        self.secondary_host.setVisible(False)
        if self.secondary_view is not None:
            sec = self.secondary_view
            self.split_closing.emit(sec)
            self.sec_stack.removeWidget(sec)
            sec.deleteLater()
            self.secondary_view = None
        self.active_view_changed.emit(self.primary_view)

    def show_crash(self, view: QWidget, reason: str, exit_code: int, mode: str, accent: str):
        url_str = view.url().toString()
        if view is self.primary_view:
            self.pri_crash.set_crash_info(reason, exit_code, url_str, mode, accent)
            self.pri_stack.setCurrentWidget(self.pri_crash)
        elif view is self.secondary_view:
            self.sec_crash.set_crash_info(reason, exit_code, url_str, mode, accent)
            self.sec_stack.setCurrentWidget(self.sec_crash)

    def hide_crash(self, view: QWidget):
        if view is self.primary_view and self.pri_stack.currentWidget() is self.pri_crash:
            self.pri_stack.setCurrentWidget(self.primary_view)
        elif view is self.secondary_view and self.sec_stack.currentWidget() is self.sec_crash:
            self.sec_stack.setCurrentWidget(self.secondary_view)

    def show_error(
        self,
        view: QWidget,
        title: str,
        description: str,
        tech_details: str,
        failed_url: str,
        is_cert: bool,
        overridable: bool,
        can_go_back: bool,
        mode: str,
        accent: str,
    ):
        if view is self.primary_view:
            self.pri_error.set_error(
                title, description, tech_details, failed_url, is_cert, overridable, can_go_back, mode, accent
            )
            self.pri_stack.setCurrentWidget(self.pri_error)
        elif view is self.secondary_view:
            self.sec_error.set_error(
                title, description, tech_details, failed_url, is_cert, overridable, can_go_back, mode, accent
            )
            self.sec_stack.setCurrentWidget(self.sec_error)

    def hide_error(self, view: QWidget):
        if view is self.primary_view and self.pri_stack.currentWidget() is self.pri_error:
            self.pri_stack.setCurrentWidget(self.primary_view)
        elif view is self.secondary_view and self.sec_stack.currentWidget() is self.sec_error:
            self.sec_stack.setCurrentWidget(self.secondary_view)

    def is_error_shown(self, view: QWidget) -> bool:
        if view is self.primary_view:
            return self.pri_stack.currentWidget() is self.pri_error
        if view is self.secondary_view:
            return self.sec_stack.currentWidget() is self.sec_error
        return False

    def error_url_for(self, view: QWidget) -> str:
        if view is self.primary_view and self.pri_stack.currentWidget() is self.pri_error:
            return self.pri_error._failed_url
        if view is self.secondary_view and self.sec_stack.currentWidget() is self.sec_error:
            return self.sec_error._failed_url
        return ""

    def is_crashed(self, view: QWidget) -> bool:
        if view is self.primary_view:
            return self.pri_stack.currentWidget() is self.pri_crash
        if view is self.secondary_view:
            return self.sec_stack.currentWidget() is self.sec_crash
        return False

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.MouseButtonPress:
            if obj is self.primary_view and self._active_is_secondary:
                self._active_is_secondary = False
                self.active_view_changed.emit(self.primary_view)
            elif obj is self.secondary_view and not self._active_is_secondary:
                self._active_is_secondary = True
                self.active_view_changed.emit(self.secondary_view)
        return super().eventFilter(obj, event)


class PermissionBanner(QFrame):
    """Non-blocking top banner inside the viewport for site permission prompts."""

    allow_clicked = Signal()
    deny_clicked = Signal()
    dismiss_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FindBar")
        self.setVisible(False)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 7, 12, 7)
        lay.setSpacing(8)

        self.icon_lbl = QLabel(self)
        self.icon_lbl.setFixedSize(16, 16)
        self.lbl_text = QLabel("", self)
        self.lbl_text.setWordWrap(True)

        self.btn_allow = QPushButton("Разрешить", self)
        self.btn_allow.setObjectName("TonalButton")
        self.btn_allow.clicked.connect(self.allow_clicked.emit)

        self.btn_deny = QPushButton("Запретить", self)
        self.btn_deny.setObjectName("EssentialTile")
        self.btn_deny.clicked.connect(self.deny_clicked.emit)

        self.btn_close = QPushButton("", self)
        self.btn_close.setObjectName("TabCloseBtn")
        self.btn_close.setToolTip("Закрыть")
        self.btn_close.clicked.connect(self.dismiss_clicked.emit)

        lay.addWidget(self.icon_lbl)
        lay.addWidget(self.lbl_text, 1)
        lay.addWidget(self.btn_allow)
        lay.addWidget(self.btn_deny)
        lay.addWidget(self.btn_close)

    def show_request(self, origin_label: str, phrase: str, mode: str, accent: str):
        p = build_m3_palette(mode, accent)
        self.icon_lbl.setPixmap(load_m3_pixmap("shield", p["primary"], 16))
        self.btn_close.setIcon(load_m3_icon("close", p["on_surface_variant"], 12))
        self.lbl_text.setText(f"Сайт {origin_label} запрашивает {phrase}.")
        self.setVisible(True)


class PopupBlockedBanner(QFrame):
    """Non-blocking notification bar when an unsolicited popup window is blocked."""

    open_clicked = Signal(QUrl)
    dismiss_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FindBar")
        self.setVisible(False)
        self._last_url = QUrl()

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 7, 12, 7)
        lay.setSpacing(8)

        self.icon_lbl = QLabel(self)
        self.icon_lbl.setFixedSize(16, 16)
        self.lbl_text = QLabel("", self)
        self.lbl_text.setWordWrap(True)

        self.btn_open = QPushButton("Всё равно открыть", self)
        self.btn_open.setObjectName("TonalButton")
        self.btn_open.clicked.connect(lambda: self.open_clicked.emit(self._last_url))

        self.btn_close = QPushButton("", self)
        self.btn_close.setObjectName("TabCloseBtn")
        self.btn_close.setToolTip("Скрыть")
        self.btn_close.clicked.connect(self.dismiss_clicked.emit)

        lay.addWidget(self.icon_lbl)
        lay.addWidget(self.lbl_text, 1)
        lay.addWidget(self.btn_open)
        lay.addWidget(self.btn_close)

    def show_blocked(self, url: QUrl, count: int, mode: str, accent: str):
        self._last_url = QUrl(url)
        p = build_m3_palette(mode, accent)
        self.icon_lbl.setPixmap(load_m3_pixmap("shield", p["warning"], 16))
        self.btn_close.setIcon(load_m3_icon("close", p["on_surface_variant"], 12))
        target = url.host() or url.toString()
        prefix = "Заблокировано всплывающее окно" if count <= 1 else f"Заблокировано всплывающих окон: {count}"
        self.lbl_text.setText(f"{prefix} ({target})." if target else f"{prefix}.")
        self.btn_open.setVisible(url.isValid() and url.scheme() in ("http", "https"))
        self.setVisible(True)


class CrashRecoveryBanner(QFrame):
    """Non-blocking banner offering to restore tabs after an unexpected crash."""

    restore_clicked = Signal()
    dismiss_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FindBar")
        self.setVisible(False)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 7, 12, 7)
        lay.setSpacing(8)

        self.icon_lbl = QLabel(self)
        self.icon_lbl.setFixedSize(16, 16)
        self.lbl_text = QLabel("", self)
        self.lbl_text.setWordWrap(True)

        self.btn_restore = QPushButton("Восстановить сессию", self)
        self.btn_restore.setObjectName("AccentButton")
        self.btn_restore.clicked.connect(self.restore_clicked.emit)

        self.btn_close = QPushButton("", self)
        self.btn_close.setObjectName("TabCloseBtn")
        self.btn_close.setToolTip("Закрыть")
        self.btn_close.clicked.connect(self.dismiss_clicked.emit)

        lay.addWidget(self.icon_lbl)
        lay.addWidget(self.lbl_text, 1)
        lay.addWidget(self.btn_restore)
        lay.addWidget(self.btn_close)

    def show_recovery(self, tab_count: int, mode: str, accent: str):
        p = build_m3_palette(mode, accent)
        self.icon_lbl.setPixmap(load_m3_pixmap("restore", p["primary"], 16))
        self.btn_close.setIcon(load_m3_icon("close", p["on_surface_variant"], 12))
        self.lbl_text.setText(
            f"Предыдущий сеанс Aveor завершился неожиданно. Восстановить вкладки ({tab_count})?"
        )
        self.setVisible(True)


class PasswordSaveBanner(QFrame):
    """Non-blocking bar offering to save credentials submitted on a web page."""

    save_clicked = Signal(str, str, str)
    dismiss_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FindBar")
        self.setVisible(False)
        self._domain = ""
        self._username = ""
        self._password = ""

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 7, 12, 7)
        lay.setSpacing(8)

        self.icon_lbl = QLabel(self)
        self.icon_lbl.setFixedSize(16, 16)
        self.lbl_text = QLabel("", self)
        self.lbl_text.setWordWrap(True)

        self.btn_save = QPushButton("Сохранить пароль", self)
        self.btn_save.setObjectName("AccentButton")
        self.btn_save.clicked.connect(self._on_save)

        self.btn_close = QPushButton("", self)
        self.btn_close.setObjectName("TabCloseBtn")
        self.btn_close.setToolTip("Не сохранять")
        self.btn_close.clicked.connect(self._on_dismiss)

        lay.addWidget(self.icon_lbl)
        lay.addWidget(self.lbl_text, 1)
        lay.addWidget(self.btn_save)
        lay.addWidget(self.btn_close)

    def _on_save(self):
        self.setVisible(False)
        self.save_clicked.emit(self._domain, self._username, self._password)

    def _on_dismiss(self):
        self.setVisible(False)
        self.dismiss_clicked.emit()

    def show_prompt(self, domain: str, username: str, password: str, mode: str, accent: str):
        self._domain = domain
        self._username = username
        self._password = password
        p = build_m3_palette(mode, accent)
        self.icon_lbl.setPixmap(load_m3_pixmap("lock", p["primary"], 16))
        self.btn_close.setIcon(load_m3_icon("close", p["on_surface_variant"], 12))
        self.lbl_text.setText(f"Сохранить пароль для «{username}» на {domain}?")
        self.setVisible(True)


class DraggableTabListWidget(QListWidget):
    """Vertical tab list supporting drag-and-drop reordering without breaking item widgets."""

    tab_move_requested = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._drag_from_row = -1
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)

    def startDrag(self, supportedActions):
        self._drag_from_row = self.currentRow()
        super().startDrag(supportedActions)

    def dropEvent(self, event):
        from_idx = self._drag_from_row
        self._drag_from_row = -1
        if event.source() is not self or from_idx < 0:
            event.ignore()
            return
        pos = event.position().toPoint()
        target_item = self.itemAt(pos)
        if target_item is not None:
            to_idx = self.row(target_item)
        else:
            to_idx = self.count() - 1
        event.ignore()
        if 0 <= from_idx < self.count() and 0 <= to_idx < self.count() and from_idx != to_idx:
            self.tab_move_requested.emit(from_idx, to_idx)


class SiteShieldPopup(FloatingPopup):
    """Omnibox security, AdBlock telemetry, and quick page actions popup."""

    toggle_whitelist = Signal(str)
    permission_reset = Signal(object)
    toggle_mute = Signal()
    zoom_delta = Signal(float)
    zoom_reset = Signal()
    toggle_reader = Signal()
    take_screenshot = Signal()
    open_devtools = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(310)
        self._host = ""
        self.card_layout.setContentsMargins(16, 14, 16, 14)
        self.card_layout.setSpacing(10)

        head = QHBoxLayout()
        self.lbl_icon = QLabel(self.card)
        self.lbl_icon.setFixedSize(22, 22)
        self.lbl_title = QLabel("Соединение защищено", self.card)
        self.lbl_title.setObjectName("SectionTitle")
        head.addWidget(self.lbl_icon)
        head.addWidget(self.lbl_title, 1)
        self.card_layout.addLayout(head)

        self.lbl_domain = QLabel("", self.card)
        self.lbl_domain.setObjectName("MutedText")
        self.card_layout.addWidget(self.lbl_domain)

        sep1 = QFrame(self.card)
        sep1.setObjectName("Hairline")
        self.card_layout.addWidget(sep1)

        shield_row = QHBoxLayout()
        self.lbl_blocked = QLabel("Заблокировано трекеров: 0", self.card)
        self.btn_whitelist = QPushButton("Вкл. на сайте", self.card)
        self.btn_whitelist.setObjectName("TonalButton")
        self.btn_whitelist.clicked.connect(lambda: self.toggle_whitelist.emit(self._host))
        shield_row.addWidget(self.lbl_blocked, 1)
        shield_row.addWidget(self.btn_whitelist)
        self.card_layout.addLayout(shield_row)

        sep2 = QFrame(self.card)
        sep2.setObjectName("Hairline")
        self.card_layout.addWidget(sep2)

        zoom_row = QHBoxLayout()
        zoom_row.addWidget(QLabel("Масштаб:", self.card))
        zoom_row.addStretch(1)
        self.btn_z_out = QPushButton("−", self.card)
        self.btn_z_out.setObjectName("EssentialTile")
        self.btn_z_out.setFixedWidth(34)
        self.btn_z_out.clicked.connect(lambda: self.zoom_delta.emit(-0.1))
        self.btn_z_reset = QPushButton("100%", self.card)
        self.btn_z_reset.setObjectName("TonalButton")
        self.btn_z_reset.clicked.connect(self.zoom_reset.emit)
        self.btn_z_in = QPushButton("+", self.card)
        self.btn_z_in.setObjectName("EssentialTile")
        self.btn_z_in.setFixedWidth(34)
        self.btn_z_in.clicked.connect(lambda: self.zoom_delta.emit(0.1))
        zoom_row.addWidget(self.btn_z_out)
        zoom_row.addWidget(self.btn_z_reset)
        zoom_row.addWidget(self.btn_z_in)
        self.card_layout.addLayout(zoom_row)

        actions = QHBoxLayout()
        self.btn_mute = QPushButton("Звук", self.card)
        self.btn_mute.setObjectName("EssentialTile")
        self.btn_mute.clicked.connect(self.toggle_mute.emit)

        self.btn_reader = QPushButton("Чтение", self.card)
        self.btn_reader.setObjectName("EssentialTile")
        self.btn_reader.clicked.connect(self.toggle_reader.emit)

        self.btn_shot = QPushButton("Снимок", self.card)
        self.btn_shot.setObjectName("EssentialTile")
        self.btn_shot.clicked.connect(self.take_screenshot.emit)

        self.btn_dev = QPushButton("DevTools", self.card)
        self.btn_dev.setObjectName("EssentialTile")
        self.btn_dev.clicked.connect(self.open_devtools.emit)

        for b in (self.btn_mute, self.btn_reader, self.btn_shot, self.btn_dev):
            actions.addWidget(b)
        self.card_layout.addLayout(actions)

        self.perm_sep = QFrame(self.card)
        self.perm_sep.setObjectName("Hairline")
        self.card_layout.addWidget(self.perm_sep)

        self.perm_header = QLabel("Разрешения сайта", self.card)
        self.perm_header.setObjectName("MutedText")
        self.card_layout.addWidget(self.perm_header)

        self.perm_rows_lay = QVBoxLayout()
        self.perm_rows_lay.setSpacing(6)
        self.card_layout.addLayout(self.perm_rows_lay)
        self.perm_sep.setVisible(False)
        self.perm_header.setVisible(False)

    def populate(
        self,
        scheme: str,
        host: str,
        blocked_site: int,
        blocked_total: int,
        whitelisted: bool,
        muted: bool,
        zoom_pct: int,
        mode: str,
        accent: str,
        permissions: list | None = None,
    ):
        self._host = host
        p = build_m3_palette(mode, accent)
        if scheme == "https":
            self.lbl_icon.setPixmap(load_m3_pixmap("lock", p["success"], 20))
            self.lbl_title.setText("Защищённое HTTPS-соединение")
        elif scheme == "http":
            self.lbl_icon.setPixmap(load_m3_pixmap("alert", p["warning"], 20))
            self.lbl_title.setText("Незащищённый HTTP")
        else:
            self.lbl_icon.setPixmap(load_m3_pixmap("shield", p["primary"], 20))
            self.lbl_title.setText("Внутренняя страница")

        self.lbl_domain.setText(host or "Локальный ресурс")
        self.lbl_blocked.setText(f"Блокировок: {blocked_site} (всего {blocked_total})")
        self.btn_whitelist.setVisible(bool(host))
        self.btn_whitelist.setText("Отключено" if whitelisted else "Щит активен")
        self.btn_mute.setText("Вкл. звук" if muted else "Без звука")
        self.btn_z_reset.setText(f"{zoom_pct}%")

        while self.perm_rows_lay.count():
            item = self.perm_rows_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
            elif item.layout() is not None:
                sub = item.layout()
                while sub.count():
                    ci = sub.takeAt(0)
                    if ci.widget():
                        ci.widget().deleteLater()

        active_perms = [
            perm for perm in (permissions or [])
            if perm.state() in (QWebEnginePermission.State.Granted, QWebEnginePermission.State.Denied)
        ]
        has_perms = bool(active_perms)
        self.perm_sep.setVisible(has_perms)
        self.perm_header.setVisible(has_perms)
        for perm in active_perms:
            row = QHBoxLayout()
            state_txt = "Разрешено" if perm.state() == QWebEnginePermission.State.Granted else "Запрещено"
            lbl = QLabel(f"{permission_type_label(perm.permissionType())}: {state_txt}", self.card)
            btn_reset = QPushButton("Сбросить", self.card)
            btn_reset.setObjectName("EssentialTile")
            btn_reset.clicked.connect(lambda _=False, pr=perm: self.permission_reset.emit(pr))
            row.addWidget(lbl, 1)
            row.addWidget(btn_reset)
            self.perm_rows_lay.addLayout(row)


class ExtensionsPopover(FloatingPopup):
    """Toolbar popover to quickly toggle JS extensions."""

    extension_toggled = Signal(str, bool)
    open_settings_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(300)
        self.card_layout.setContentsMargins(16, 14, 16, 14)
        self.card_layout.setSpacing(8)

        self.title_lbl = QLabel("Расширения и скрипты", self.card)
        self.title_lbl.setObjectName("SectionTitle")
        self.card_layout.addWidget(self.title_lbl)

        self.list_host = QVBoxLayout()
        self.list_host.setSpacing(6)
        self.card_layout.addLayout(self.list_host)

        sep = QFrame(self.card)
        sep.setObjectName("Hairline")
        self.card_layout.addWidget(sep)

        self.btn_manage = QPushButton("Управление расширениями…", self.card)
        self.btn_manage.setObjectName("TonalButton")
        self.btn_manage.clicked.connect(lambda: (self.hide(), self.open_settings_requested.emit()))
        self.card_layout.addWidget(self.btn_manage)

    def set_lang(self, lang: str):
        is_en = (lang or "ru").lower().startswith("en")
        self.title_lbl.setText("Extensions & Scripts" if is_en else "Расширения и скрипты")
        self.btn_manage.setText("Manage extensions…" if is_en else "Управление расширениями…")

    def populate(self, extensions, enabled_ids: list[str]):
        while self.list_host.count():
            item = self.list_host.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for ext in extensions:
            chk = QCheckBox(ext.name, self.card)
            chk.setChecked(ext.ext_id in enabled_ids)
            chk.setToolTip(ext.description)
            chk.toggled.connect(lambda state, eid=ext.ext_id: self.extension_toggled.emit(eid, state))
            self.list_host.addWidget(chk)


class CommandPalette(QWidget):
    """Centered Raycast/Arc-style floating Command Palette (Ctrl+K)."""

    action_triggered = Signal(str, str)  # kind, payload

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setVisible(False)
        self._items_source: list[tuple[str, str, str, str]] = []  # icon, label, kind, payload

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 72, 0, 0)
        root.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)

        self.card = QFrame(self)
        self.card.setObjectName("FloatingCard")
        self.card.setFixedWidth(580)
        self.card.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Maximum)
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(34)
        shadow.setOffset(0, 12)
        shadow.setColor(QColor(0, 0, 0, 155))
        self.card.setGraphicsEffect(shadow)

        lay = QVBoxLayout(self.card)
        lay.setContentsMargins(14, 14, 14, 12)
        lay.setSpacing(8)

        self.input = QLineEdit(self.card)
        self.input.setPlaceholderText("Поиск по вкладкам, действиям, закладкам, истории или в сети…")
        self.input.textChanged.connect(self._filter)
        self.input.installEventFilter(self)
        lay.addWidget(self.input)

        self.list_widget = QListWidget(self.card)
        self.list_widget.setObjectName("SuggestList")
        self.list_widget.setMinimumHeight(200)
        self.list_widget.setMaximumHeight(340)
        self.list_widget.setIconSize(QSize(16, 16))
        self.list_widget.itemClicked.connect(self._activate_item)
        lay.addWidget(self.list_widget)

        root.addWidget(self.card)
        root.addStretch(1)

    def paintEvent(self, event: QPaintEvent):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 115))
        painter.end()

    def open_palette(self, entries: list[tuple[str, str, str, str]], mode: str, accent: str):
        self._mode = mode
        self._accent = accent
        self._items_source = entries
        self.setGeometry(0, 0, self.parent().width(), self.parent().height())
        self.setVisible(True)
        self.raise_()
        fade_in_widget(self.card if hasattr(self, "card") else self, 160)
        self.input.clear()
        self._filter("")
        self.input.setFocus()

    def _filter(self, query: str):
        self.list_widget.clear()
        q = query.strip().lower()
        p = build_m3_palette(getattr(self, "_mode", "dark"), getattr(self, "_accent", "#d8c8fa"))
        for icon_name, label, kind, payload in self._items_source:
            if q and q not in label.lower() and q not in payload.lower():
                continue
            item = QListWidgetItem(load_m3_icon(icon_name, p["primary"], 16), label)
            item.setData(Qt.ItemDataRole.UserRole, (kind, payload))
            self.list_widget.addItem(item)
            if self.list_widget.count() >= 14:
                break

        if q:
            item = QListWidgetItem(load_m3_icon("search", p["on_surface_variant"], 16), f"Найти или перейти: «{query.strip()}»")
            item.setData(Qt.ItemDataRole.UserRole, ("navigate", query.strip()))
            self.list_widget.addItem(item)

        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)

    def _activate_item(self, item: QListWidgetItem):
        data = item.data(Qt.ItemDataRole.UserRole)
        self.hide()
        if data:
            self.action_triggered.emit(data[0], data[1])

    def eventFilter(self, obj, event):
        if obj is self.input and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self.hide()
                return True
            if key == Qt.Key.Key_Down and self.list_widget.count() > 0:
                self.list_widget.setCurrentRow((self.list_widget.currentRow() + 1) % self.list_widget.count())
                return True
            if key == Qt.Key.Key_Up and self.list_widget.count() > 0:
                self.list_widget.setCurrentRow((self.list_widget.currentRow() - 1) % self.list_widget.count())
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                cur = self.list_widget.currentItem()
                if cur is not None:
                    self._activate_item(cur)
                return True
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event):
        if not self.card.geometry().contains(event.pos()):
            self.hide()
        super().mousePressEvent(event)


class ToolOverlay(QWidget):
    """Floating card centered over the active tab viewport for Settings, History, and Downloads."""

    closed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setVisible(False)
        self.current_kind: str = ""
        self.content_widget: QWidget | None = None
        self._keep_on_close: bool = False
        self._on_close_cb: Callable[[QWidget], None] | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.card = QFrame(self)
        self.card.setObjectName("FloatingCard")
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(36)
        shadow.setOffset(0, 14)
        shadow.setColor(QColor(0, 0, 0, 165))
        self.card.setGraphicsEffect(shadow)

        card_lay = QVBoxLayout(self.card)
        card_lay.setContentsMargins(0, 0, 0, 0)
        card_lay.setSpacing(0)

        header = QWidget(self.card)
        h_lay = QHBoxLayout(header)
        h_lay.setContentsMargins(20, 12, 14, 10)
        h_lay.setSpacing(8)
        self.lbl_title = QLabel("Настройки Aveor", header)
        self.lbl_title.setObjectName("SectionTitle")
        self.btn_close = QPushButton("", header)
        self.btn_close.setObjectName("TabCloseBtn")
        self.btn_close.setToolTip("Закрыть (Esc)")
        self.btn_close.clicked.connect(self.close_overlay)
        h_lay.addWidget(self.lbl_title)
        h_lay.addStretch(1)
        h_lay.addWidget(self.btn_close)
        card_lay.addWidget(header)

        sep = QFrame(self.card)
        sep.setObjectName("Hairline")
        card_lay.addWidget(sep)

        self.body_lay = QVBoxLayout()
        self.body_lay.setContentsMargins(0, 0, 0, 0)
        card_lay.addLayout(self.body_lay, 1)

        root.addWidget(self.card)

        self._esc_shortcut = QShortcut(QKeySequence("Escape"), self)
        self._esc_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._esc_shortcut.activated.connect(self.close_overlay)

        if parent is not None:
            parent.installEventFilter(self)

    @property
    def settings_widget(self) -> QWidget | None:
        return self.content_widget

    def paintEvent(self, event: QPaintEvent):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 125))
        painter.end()

    def sync_geometry(self):
        p = self.parent()
        if p is None:
            return
        pw, ph = p.width(), p.height()
        self.setGeometry(0, 0, pw, ph)
        cw = min(980, max(480, pw - 48))
        ch = min(680, max(380, ph - 40))
        self.card.setFixedSize(cw, ch)

    def update_theme(self, mode: str, accent: str):
        p = build_m3_palette(mode, accent)
        self.btn_close.setIcon(load_m3_icon("close", p["on_surface_variant"], 14))

    def open_panel(
        self,
        kind: str,
        title: str,
        widget: QWidget,
        mode: str,
        accent: str,
        keep_on_close: bool = False,
        on_close: Callable[[QWidget], None] | None = None,
    ):
        self._clear_content_widget()
        self.current_kind = kind
        self.lbl_title.setText(title)
        self.content_widget = widget
        self._keep_on_close = keep_on_close
        self._on_close_cb = on_close
        self.body_lay.addWidget(widget)
        widget.show()
        self.update_theme(mode, accent)
        self.sync_geometry()
        self.setVisible(True)
        self.raise_()
        fade_in_widget(self.card, 180)
        if hasattr(self.parent(), "corner_overlay"):
            self.parent().corner_overlay.raise_()
        widget.setFocus()

    def open_settings(self, widget: QWidget, mode: str, accent: str):
        self.open_panel("settings", "Настройки Aveor", widget, mode, accent)

    def _clear_content_widget(self):
        if self.content_widget is not None:
            w = self.content_widget
            keep = self._keep_on_close
            cb = self._on_close_cb
            self.content_widget = None
            self.current_kind = ""
            self._keep_on_close = False
            self._on_close_cb = None
            self.body_lay.removeWidget(w)
            w.hide()
            if cb is not None:
                try:
                    cb(w)
                except Exception:
                    pass
            if not keep:
                if hasattr(w, "cleanup"):
                    try:
                        w.cleanup()
                    except Exception:
                        pass
                w.deleteLater()

    def close_overlay(self):
        if self.isHidden() and self.content_widget is None:
            return
        self.hide()
        self._clear_content_widget()
        self.closed.emit()

    def eventFilter(self, obj, event):
        if obj is self.parent() and event.type() == QEvent.Type.Resize and not self.isHidden():
            self.sync_geometry()
            self.raise_()
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close_overlay()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if not self.card.geometry().contains(event.pos()):
            self.close_overlay()
            event.accept()
            return
        super().mousePressEvent(event)


SettingsOverlay = ToolOverlay


class SideDrawer(QFrame):
    """Right-hand utility drawer with Scratchpad Notes & embedded Mini Web Panel."""

    notes_changed = Signal(str)
    panel_url_changed = Signal(str)
    open_in_main_tab = Signal(str)

    def __init__(self, profile, parent=None):
        super().__init__(parent)
        self.setObjectName("SideDrawer")
        self.setFixedWidth(330)
        self.setVisible(False)
        self.profile = profile

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        head = QHBoxLayout()
        self.btn_tab_notes = QPushButton("Заметки", self)
        self.btn_tab_notes.setObjectName("TonalButton")
        self.btn_tab_web = QPushButton("Мини-панель", self)
        self.btn_tab_web.setObjectName("EssentialTile")
        self.btn_close = QPushButton("", self)
        self.btn_close.setObjectName("TabCloseBtn")
        self.btn_close.clicked.connect(self.hide)
        head.addWidget(self.btn_tab_notes)
        head.addWidget(self.btn_tab_web)
        head.addStretch(1)
        head.addWidget(self.btn_close)
        lay.addLayout(head)

        self.stack = QStackedWidget(self)
        lay.addWidget(self.stack, 1)

        # Page 0: Notes
        notes_page = QWidget(self)
        n_lay = QVBoxLayout(notes_page)
        n_lay.setContentsMargins(0, 0, 0, 0)
        n_lay.setSpacing(8)
        self.notes_edit = QPlainTextEdit(notes_page)
        self.notes_edit.setPlaceholderText("Быстрые заметки, ссылки, идеи — сохраняются автоматически…")
        self.notes_edit.textChanged.connect(lambda: self.notes_changed.emit(self.notes_edit.toPlainText()))
        n_lay.addWidget(self.notes_edit, 1)
        self.stack.addWidget(notes_page)

        # Page 1: Mini Web Panel
        web_page = QWidget(self)
        w_lay = QVBoxLayout(web_page)
        w_lay.setContentsMargins(0, 0, 0, 0)
        w_lay.setSpacing(8)

        bar = QHBoxLayout()
        self.panel_url = QLineEdit(web_page)
        self.panel_url.setPlaceholderText("URL для боковой панели…")
        self.panel_url.returnPressed.connect(lambda: self.load_panel_url(self.panel_url.text()))
        self.btn_popout = QPushButton("", web_page)
        self.btn_popout.setObjectName("TabCloseBtn")
        self.btn_popout.setToolTip("Открыть в основной вкладке")
        self.btn_popout.clicked.connect(lambda: self.open_in_main_tab.emit(self.panel_web.url().toString()))
        bar.addWidget(self.panel_url, 1)
        bar.addWidget(self.btn_popout)
        w_lay.addLayout(bar)

        self.panel_web = CefWebView(web_page)
        self.panel_web.urlChanged.connect(lambda u: self.panel_url.setText(u.toString()))
        w_lay.addWidget(self.panel_web, 1)
        self.stack.addWidget(web_page)

        self.btn_tab_notes.clicked.connect(lambda: self.switch_mode(0))
        self.btn_tab_web.clicked.connect(lambda: self.switch_mode(1))

    def switch_mode(self, idx: int):
        self.stack.setCurrentIndex(idx)
        self.btn_tab_notes.setObjectName("TonalButton" if idx == 0 else "EssentialTile")
        self.btn_tab_web.setObjectName("TonalButton" if idx == 1 else "EssentialTile")
        for b in (self.btn_tab_notes, self.btn_tab_web):
            b.style().unpolish(b)
            b.style().polish(b)
        if idx == 1 and self.panel_web.url().isEmpty() and self.panel_url.text().strip():
            self.load_panel_url(self.panel_url.text())

    def load_panel_url(self, url_text: str):
        u = url_text.strip()
        if not u:
            return
        if not u.startswith(("http://", "https://")):
            u = "https://" + u
        from PySide6.QtCore import QUrl

        self.panel_web.setUrl(QUrl(u))
        self.panel_url_changed.emit(u)

    def update_theme(self, mode: str, accent: str):
        p = build_m3_palette(mode, accent)
        self.btn_close.setIcon(load_m3_icon("close", p["on_surface_variant"], 13))
        self.btn_popout.setIcon(load_m3_icon("external", p["on_surface_variant"], 13))


class ToastNotification(QFrame):
    """Non-intrusive floating pill toast inside the viewport."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ToastCard")
        self.setVisible(False)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 16, 8)
        lay.setSpacing(8)

        self.icon_lbl = QLabel(self)
        self.icon_lbl.setFixedSize(16, 16)
        self.text_lbl = QLabel("", self)
        lay.addWidget(self.icon_lbl)
        lay.addWidget(self.text_lbl)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_toast(self, message: str, icon_name: str, mode: str, accent: str, duration_ms: int = 2400):
        p = build_m3_palette(mode, accent)
        self.icon_lbl.setPixmap(load_m3_pixmap(icon_name, p["primary"], 16))
        self.text_lbl.setText(message)
        self.adjustSize()
        if self.parent() is not None:
            pw = self.parent().width()
            ph = self.parent().height()
            self.move(max(12, (pw - self.width()) // 2), max(12, ph - self.height() - 18))
        self.show()
        self.raise_()
        fade_in_widget(self, 150)
        self._timer.start(duration_ms)


def build_devtools_theme_js(mode: str, accent: str) -> str:
    """Apply Aveor Material 3 Expressive colors directly inside Chromium DevTools."""
    import json

    is_dark = mode != "light"
    p = (
        {
            "shell": "#111113",
            "surface": "#171719",
            "card": "#202023",
            "elevated": "#2c2c31",
            "border": "#343439",
            "text": "#f1f0f3",
            "muted": "#bab9c2",
            "accent": accent,
            "onAccent": "#29203a",
            "tonal": "#343043" if accent.lower() == "#d8c8fa" else "rgba(216,200,250,0.18)",
            "scheme": "dark",
        }
        if is_dark
        else {
            "shell": "#eef1f7",
            "surface": "#f8f9fc",
            "card": "#ffffff",
            "elevated": "#eef1f7",
            "border": "#dde2ee",
            "text": "#141720",
            "muted": "#52586a",
            "accent": accent,
            "onAccent": "#ffffff",
            "tonal": "rgba(99,102,241,0.14)",
            "scheme": "light",
        }
    )
    font = load_app_font()
    cfg = json.dumps({"p": p, "dark": is_dark, "font": font}, ensure_ascii=False)
    return f"""
(() => {{
  const cfg = {cfg};
  const p = cfg.p;
  try {{
    localStorage.setItem('uiTheme', JSON.stringify(cfg.dark ? 'dark' : 'default'));
    localStorage.setItem('ui-theme', JSON.stringify(cfg.dark ? 'dark' : 'default'));
  }} catch (e) {{}}
  document.documentElement.classList.toggle('theme-with-dark-background', !!cfg.dark);
  let st = document.getElementById('aveor-devtools-style');
  if (!st) {{
    st = document.createElement('style');
    st.id = 'aveor-devtools-style';
    (document.head || document.documentElement).appendChild(st);
  }}
  st.textContent = `
    :root, :root.theme-with-dark-background, body {{
      --sys-color-cdt-base-container: ${{p.surface}} !important;
      --sys-color-cdt-base: ${{p.shell}} !important;
      --sys-color-base-container: ${{p.surface}} !important;
      --sys-color-base-container-elevated: ${{p.card}} !important;
      --sys-color-header: ${{p.shell}} !important;
      --sys-color-surface: ${{p.surface}} !important;
      --sys-color-surface1: ${{p.card}} !important;
      --sys-color-surface2: ${{p.elevated}} !important;
      --sys-color-surface3: ${{p.border}} !important;
      --sys-color-primary: ${{p.accent}} !important;
      --sys-color-primary-bright: ${{p.accent}} !important;
      --sys-color-on-primary: ${{p.onAccent}} !important;
      --sys-color-tonal-container: ${{p.tonal}} !important;
      --sys-color-on-tonal-container: ${{p.text}} !important;
      --sys-color-on-surface: ${{p.text}} !important;
      --sys-color-on-surface-subtle: ${{p.muted}} !important;
      --sys-color-divider: ${{p.border}} !important;
      --sys-color-outline: ${{p.border}} !important;
      --sys-color-state-focus-ring: ${{p.accent}} !important;
      --sys-color-state-hover-on-subtle: rgba(255,255,255,0.06) !important;
      color-scheme: ${{p.scheme}} !important;
      font-family: "${{cfg.font}}", "Manrope", "Segoe UI", sans-serif !important;
    }}
    body {{
      background-color: ${{p.surface}} !important;
      color: ${{p.text}} !important;
    }}
    .tabbed-pane-header, .toolbar {{
      background-color: ${{p.shell}} !important;
      border-color: ${{p.border}} !important;
    }}
    .tabbed-pane-header-tab.selected {{
      color: ${{p.accent}} !important;
    }}
    .tabbed-pane-tab-slider {{
      background-color: ${{p.accent}} !important;
    }}
  `;
  return true;
}})();
"""


class AveorDevToolsPanel(QFrame):
    """In-browser Aveor-styled DevTools dock panel inside the main viewport row."""

    popout_requested = Signal()
    closed = Signal()

    def __init__(self, mode: str, accent: str, parent=None):
        super().__init__(parent)
        self.setObjectName("ZenSidebar")
        self.setMinimumWidth(340)
        self.setVisible(False)
        self._mode = mode
        self._accent = accent
        self._target_page = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        head = QHBoxLayout()
        head.setContentsMargins(4, 0, 2, 0)
        head.setSpacing(8)
        self.icon_lbl = QLabel(self)
        self.icon_lbl.setFixedSize(18, 18)
        self.lbl_title = QLabel("DevTools", self)
        self.lbl_title.setObjectName("SectionTitle")
        self.btn_popout = QPushButton("", self)
        self.btn_popout.setObjectName("TabCloseBtn")
        self.btn_popout.setToolTip("Открыть в отдельном окне Aveor")
        self.btn_popout.clicked.connect(self.popout_requested.emit)
        self.btn_close = QPushButton("", self)
        self.btn_close.setObjectName("TabCloseBtn")
        self.btn_close.setToolTip("Закрыть DevTools (F12)")
        self.btn_close.clicked.connect(self.detach)
        head.addWidget(self.icon_lbl)
        head.addWidget(self.lbl_title, 1)
        head.addWidget(self.btn_popout)
        head.addWidget(self.btn_close)
        lay.addLayout(head)

        self.dev_view = CefWebView(self)
        self.dev_view.loadFinished.connect(lambda _ok: self._inject_devtools_theme())
        lay.addWidget(self.dev_view, 1)

        self.update_theme(mode, accent)

    def _inject_devtools_theme(self):
        js = build_devtools_theme_js(self._mode, self._accent)
        self.dev_view.page().runJavaScript(js)

    def update_theme(self, mode: str, accent: str):
        self._mode = mode
        self._accent = accent
        p = build_m3_palette(mode, accent)
        self.icon_lbl.setPixmap(load_m3_pixmap("spark", p["primary"], 16))
        self.btn_popout.setIcon(load_m3_icon("external", p["on_surface_variant"], 13))
        self.btn_close.setIcon(load_m3_icon("close", p["on_surface_variant"], 13))
        self.dev_view.page().setBackgroundColor(QColor(p["surface"]))
        self._inject_devtools_theme()

    def attach(self, target_page, title: str):
        if self._target_page is not None and self._target_page is not target_page:
            try:
                self._target_page.setDevToolsPage(None)
            except RuntimeError:
                pass
        self._target_page = target_page
        clean = (title or "Страница")[:36]
        self.lbl_title.setText(f"DevTools — {clean}")
        target_page.setDevToolsPage(self.dev_view.page())
        self.setVisible(True)
        self._inject_devtools_theme()
        QTimer.singleShot(350, self._inject_devtools_theme)

    def detach(self):
        if self._target_page is not None:
            try:
                self._target_page.setDevToolsPage(None)
            except RuntimeError:
                pass
            self._target_page = None
        if not self.isHidden():
            self.hide()
            self.closed.emit()


class AveorDevToolsWindow(QMainWindow):
    """Frameless rounded Aveor DevTools window with Material 3 DevTools theming."""

    dock_requested = Signal(object)

    def __init__(self, target_page, title: str, mode: str, accent: str, shape_style: str = "expressive", parent=None):
        super().__init__(parent)
        self._target_page = target_page
        self._mode = mode
        self._accent = accent
        self._shape_style = shape_style
        self._drag_pos: QPoint | None = None

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
        )
        self.resize(1040, 680)
        self.setWindowTitle(f"DevTools — {title or 'Aveor'}")

        self.window_frame = QFrame(self)
        self.window_frame.setObjectName("WindowFrame")
        self.window_frame.setProperty("maximized", "false")
        root = QVBoxLayout(self.window_frame)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.header = QFrame(self.window_frame)
        self.header.setObjectName("TitleHeader")
        self.header.setFixedHeight(40)
        self.header.installEventFilter(self)
        h_lay = QHBoxLayout(self.header)
        h_lay.setContentsMargins(12, 4, 8, 4)
        h_lay.setSpacing(8)

        self.lbl_icon = QLabel(self.header)
        self.lbl_icon.setFixedSize(18, 18)
        self.lbl_title = QLabel(f"DevTools — {title or 'Страница'}", self.header)
        self.lbl_title.setObjectName("SectionTitle")

        self.btn_dock = QPushButton("Встроить", self.header)
        self.btn_dock.setObjectName("WorkspacePill")
        self.btn_dock.clicked.connect(lambda: self.dock_requested.emit(self))

        self.btn_min = QPushButton("", self.header)
        self.btn_min.setObjectName("WinBtn")
        self.btn_min.setIconSize(QSize(14, 14))
        self.btn_min.clicked.connect(self.showMinimized)

        self.btn_max = QPushButton("", self.header)
        self.btn_max.setObjectName("WinBtn")
        self.btn_max.setIconSize(QSize(13, 13))
        self.btn_max.clicked.connect(lambda: self.showNormal() if self.isMaximized() else self.showMaximized())

        self.btn_close = QPushButton("", self.header)
        self.btn_close.setObjectName("WinCloseBtn")
        self.btn_close.setIconSize(QSize(14, 14))
        self.btn_close.clicked.connect(self.close)

        h_lay.addWidget(self.lbl_icon)
        h_lay.addWidget(self.lbl_title, 1)
        h_lay.addWidget(self.btn_dock)
        h_lay.addWidget(self.btn_min)
        h_lay.addWidget(self.btn_max)
        h_lay.addWidget(self.btn_close)
        root.addWidget(self.header)

        self.dev_view = CefWebView(self.window_frame)
        self.dev_view.loadFinished.connect(lambda _ok: self._inject_devtools_theme())
        root.addWidget(self.dev_view, 1)

        self.setCentralWidget(self.window_frame)
        if target_page is not None:
            target_page.setDevToolsPage(self.dev_view.page())
        self.update_theme(mode, accent, shape_style)
        QTimer.singleShot(350, self._inject_devtools_theme)

    def _inject_devtools_theme(self):
        self.dev_view.page().runJavaScript(build_devtools_theme_js(self._mode, self._accent))

    def update_theme(self, mode: str, accent: str, shape_style: str = "expressive"):
        self._mode = mode
        self._accent = accent
        self._shape_style = shape_style
        p = build_m3_palette(mode, accent)
        muted = p["on_surface_variant"]
        self.lbl_icon.setPixmap(load_m3_pixmap("spark", p["primary"], 16))
        self.btn_min.setIcon(load_m3_icon("minimize", muted, 14))
        self.btn_max.setIcon(load_m3_icon("restore" if self.isMaximized() else "maximize", muted, 13))
        self.btn_close.setIcon(load_m3_icon("close", muted, 14))
        self.dev_view.page().setBackgroundColor(QColor(p["surface"]))
        apply_windows_dwm_style(int(self.winId()), mode == "dark")
        self._update_mask()
        self._inject_devtools_theme()

    def _update_mask(self):
        if self.isMaximized() or self.isFullScreen():
            self.clearMask()
            return
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        rad = float(get_shape_tokens(self._shape_style).get("window", 16))
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, w, h), rad, rad)
        self.setMask(QRegion(path.toFillPolygon().toPolygon()))

    def showEvent(self, event):
        super().showEvent(event)
        apply_windows_dwm_style(int(self.winId()), self._mode == "dark")
        self._update_mask()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_mask()

    def changeEvent(self, event):
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "window_frame"):
            is_max = self.isMaximized()
            self.window_frame.setProperty("maximized", "true" if is_max else "false")
            self.window_frame.style().unpolish(self.window_frame)
            self.window_frame.style().polish(self.window_frame)
            p = build_m3_palette(self._mode, self._accent)
            self.btn_max.setIcon(load_m3_icon("restore" if is_max else "maximize", p["on_surface_variant"], 13))
            self._update_mask()
        super().changeEvent(event)

    def eventFilter(self, obj, event):
        if obj is self.header:
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                if self.windowHandle() is not None and not self.windowHandle().startSystemMove():
                    self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                return True
            if event.type() == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton:
                self.showNormal() if self.isMaximized() else self.showMaximized()
                return True
            if event.type() == QEvent.Type.MouseMove and self._drag_pos is not None:
                self.move(event.globalPosition().toPoint() - self._drag_pos)
                return True
            if event.type() == QEvent.Type.MouseButtonRelease:
                self._drag_pos = None
                return True
        return super().eventFilter(obj, event)

    def closeEvent(self, event):
        if self._target_page is not None:
            try:
                self._target_page.setDevToolsPage(None)
            except RuntimeError:
                pass
            self._target_page = None
        super().closeEvent(event)


class ToggleSwitch(QPushButton):
    """Material 3 Expressive pill toggle switch."""

    def __init__(self, checked: bool = False, mode: str = "dark", accent: str = "#d8c8fa", parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self._mode = mode
        self._accent = accent
        self.setFixedSize(44, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("border:none; background:transparent;")

    def set_theme(self, mode: str, accent: str):
        self._mode = mode
        self._accent = accent
        self.update()

    def paintEvent(self, event):
        p = build_m3_palette(self._mode, self._accent)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = self.isChecked()
        rect = self.rect().adjusted(1, 1, -1, -1)
        track_color = QColor(p["primary"]) if on else QColor(p["surface_container_high"])
        border_color = QColor(p["primary"]) if on else QColor(p["outline_strong"])
        painter.setPen(border_color)
        painter.setBrush(track_color)
        painter.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)

        knob_d = 16 if on else 14
        knob_x = rect.right() - knob_d - 3 if on else rect.left() + 4
        knob_y = rect.center().y() - knob_d / 2
        knob_color = QColor(p["on_primary"]) if on else QColor(p["on_surface_variant"])
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(knob_color)
        painter.drawEllipse(QRectF(knob_x, knob_y, knob_d, knob_d))


class Author404Overlay(QFrame):
    """Overlay showing the author 404 logo card on command '404'."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FloatingCard")
        self.setVisible(False)
        self.setStyleSheet("background: rgba(10, 10, 12, 0.86); border-radius: 20px;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 18)
        lay.setSpacing(10)

        top = QHBoxLayout()
        lbl_cap = QLabel("404 — Name found", self)
        lbl_cap.setStyleSheet("color: #f1f0f3; font-weight: 600; font-size: 13px; border: none; background: transparent;")
        btn_close = QPushButton("×", self)
        btn_close.setFixedSize(26, 26)
        btn_close.setStyleSheet("background: rgba(255,255,255,0.1); color: #f1f0f3; border-radius: 13px; font-size: 15px; border: none;")
        btn_close.clicked.connect(self.hide)
        top.addWidget(lbl_cap, 1)
        top.addWidget(btn_close)
        lay.addLayout(top)

        self.img_lbl = QLabel(self)
        self.img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_lbl.setStyleSheet("border: none; background: transparent;")
        lay.addWidget(self.img_lbl, 1)

    def show_image(self, image_path: str):
        pix = QPixmap(image_path)
        if not pix.isNull():
            self.img_lbl.setPixmap(
                pix.scaled(520, 380, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            )
        parent = self.parentWidget()
        if parent is not None:
            w, h = min(580, max(340, parent.width() - 60)), min(440, max(260, parent.height() - 60))
            self.resize(w, h)
            self.move((parent.width() - w) // 2, (parent.height() - h) // 2)
        self.setVisible(True)
        self.raise_()
        fade_in_widget(self, 200)


class PawOverlayWidget(QWidget):
    """Animated paw prints walking across the browser window for command 'Poli'."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setVisible(False)
        self._paws: list[tuple[float, float, float, float]] = []  # x, y, angle_deg, alpha
        self._step_idx = 0
        self._timer = QTimer(self)
        self._timer.setInterval(180)
        self._timer.timeout.connect(self._tick)

    def start_paws(self, accent: str = "#d8c8fa"):
        self._accent = accent
        self._paws.clear()
        self._step_idx = 0
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(0, 0, parent.width(), parent.height())
        self.setVisible(True)
        self.raise_()
        self._timer.start()

    def _tick(self):
        w, h = max(1, self.width()), max(1, self.height())
        if self._step_idx < 18:
            t = self._step_idx / 17.0
            base_x = 60 + t * (w - 120)
            base_y = h - 70 - t * (h - 140)
            offset = 18 if self._step_idx % 2 == 0 else -18
            self._paws.append((base_x + offset, base_y - offset * 0.5, -35.0, 1.0))
            self._step_idx += 1
        updated = []
        for x, y, ang, a in self._paws:
            na = a - 0.055
            if na > 0.02:
                updated.append((x, y, ang, na))
        self._paws = updated
        self.update()
        if self._step_idx >= 18 and not self._paws:
            self._timer.stop()
            self.setVisible(False)

    def paintEvent(self, event):
        if not self._paws:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        base_col = QColor(getattr(self, "_accent", "#d8c8fa"))
        for x, y, ang, alpha in self._paws:
            painter.save()
            painter.translate(x, y)
            painter.rotate(ang)
            col = QColor(base_col)
            col.setAlphaF(max(0.0, min(1.0, alpha)))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(col)
            # Main pad
            painter.drawEllipse(QRectF(-9, -4, 18, 14))
            # Four toe beans
            for tx, ty in ((-10, -11), (-4, -15), (4, -15), (10, -11)):
                painter.drawEllipse(QRectF(tx - 3.2, ty - 3.8, 6.4, 7.6))
            painter.restore()
