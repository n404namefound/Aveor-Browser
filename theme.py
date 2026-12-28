import ctypes
import sys
from pathlib import Path

from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QFontDatabase, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from config import BUNDLE_DIR, DATA_DIR, IS_FROZEN

ICONS_DIR = BUNDLE_DIR / "icons"
FONTS_DIR = BUNDLE_DIR / "fonts"
ARROW_CACHE_DIR = (DATA_DIR / "cache") if IS_FROZEN else ICONS_DIR

_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}
_PIXMAP_CACHE: dict[tuple[str, str, int], QPixmap] = {}
_APP_FONT_FAMILY: str | None = None
_STYLESHEET_CACHE: dict[tuple[str, str, str, str, int], str] = {}

THEME_PRESETS = [
    {"id": "easy_lavender", "name": "Easy Lavender", "mode": "dark", "accent": "#d8c8fa"},
    {"id": "crimson_neon", "name": "Crimson Neon", "mode": "dark", "accent": "#ff2e63"},
    {"id": "obsidian_violet", "name": "Obsidian Violet", "mode": "dark", "accent": "#a78bfa"},
    {"id": "zen_ocean", "name": "Zen Ocean", "mode": "dark", "accent": "#38bdf8"},
    {"id": "emerald_glass", "name": "Emerald Glass", "mode": "dark", "accent": "#34d399"},
    {"id": "amber_dusk", "name": "Amber Dusk", "mode": "dark", "accent": "#fbbf24"},
    {"id": "porcelain_light", "name": "Porcelain Light", "mode": "light", "accent": "#6366f1"},
]


def load_app_font() -> str:
    """Register bundled Google Sans font once without internet access and return family name."""
    global _APP_FONT_FAMILY
    if _APP_FONT_FAMILY is not None:
        return _APP_FONT_FAMILY
    ttf = FONTS_DIR / "GoogleSans.ttf"
    if ttf.exists():
        fid = QFontDatabase.addApplicationFont(str(ttf))
        if fid != -1:
            families = QFontDatabase.applicationFontFamilies(fid)
            _APP_FONT_FAMILY = families[0] if families else "Google Sans"
            return _APP_FONT_FAMILY
    _APP_FONT_FAMILY = "Segoe UI"
    return _APP_FONT_FAMILY


def load_m3_pixmap(name: str, color: str, size: int = 18) -> QPixmap:
    """Render an SVG icon at 2x resolution for crisp HiDPI quality and cache it."""
    key = (name, color.lower(), size)
    cached = _PIXMAP_CACHE.get(key)
    if cached is not None:
        return cached

    svg_path = ICONS_DIR / f"{name}.svg"
    if not svg_path.exists():
        return QPixmap()

    svg_text = svg_path.read_text(encoding="utf-8").replace("currentColor", color)
    renderer = QSvgRenderer(QByteArray(svg_text.encode("utf-8")))
    dpr = 2
    px_size = size * dpr
    pixmap = QPixmap(QSize(px_size, px_size))
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(dpr)

    _PIXMAP_CACHE[key] = pixmap
    return pixmap


def load_m3_icon(name: str, color: str, size: int = 18) -> QIcon:
    """Load and cache a crisp HiDPI tinted SVG icon."""
    key = (name, color.lower(), size)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    pm = load_m3_pixmap(name, color, size)
    if pm.isNull():
        return QIcon()
    icon = QIcon(pm)
    _ICON_CACHE[key] = icon
    return icon


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return (216, 200, 250)
    try:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return (216, 200, 250)


def _rgba(hex_color: str, alpha: float) -> str:
    r, g, b = _hex_to_rgb(hex_color)
    return f"rgba({r}, {g}, {b}, {alpha:.2f})"


def _mix(hex1: str, hex2: str, t: float) -> str:
    r1, g1, b1 = _hex_to_rgb(hex1)
    r2, g2, b2 = _hex_to_rgb(hex2)
    r = max(0, min(255, int(r1 + (r2 - r1) * t)))
    g = max(0, min(255, int(g1 + (g2 - g1) * t)))
    b = max(0, min(255, int(b1 + (b2 - b1) * t)))
    return f"#{r:02x}{g:02x}{b:02x}"


def _luminance(hex_color: str) -> float:
    r, g, b = _hex_to_rgb(hex_color)
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255.0


def _contrast_text(bg_hex: str) -> str:
    return "#29203a" if _luminance(bg_hex) > 0.62 else "#f1f0f3"


def apply_windows_dwm_style(hwnd: int, dark: bool = True) -> None:
    """Enable subtle Windows DWM drop shadow and dark/rounded window hints safely."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        dwmapi = ctypes.windll.dwmapi

        class _MARGINS(ctypes.Structure):
            _fields_ = [
                ("cxLeftWidth", ctypes.c_int),
                ("cxRightWidth", ctypes.c_int),
                ("cyTopHeight", ctypes.c_int),
                ("cyBottomHeight", ctypes.c_int),
            ]

        margins = _MARGINS(1, 1, 1, 1)
        dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))

        dark_val = ctypes.c_int(1 if dark else 0)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark_val), ctypes.sizeof(dark_val))

        # Windows 11 rounded corners (ignored cleanly on Windows 10)
        corner_pref = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner_pref), ctypes.sizeof(corner_pref))
    except Exception:
        pass


def build_m3_palette(mode: str, accent: str) -> dict[str, str]:
    """Build cohesive Material 3 + Arc/Glass semantic design tokens."""
    if mode == "light":
        return {
            "shell": _mix("#eef1f7", accent, 0.045),
            "titlebar": _mix("#e5e9f2", accent, 0.055),
            "surface": "#ffffff",
            "surface_container_lowest": "#ffffff",
            "surface_container_low": _mix("#f7f9fc", accent, 0.03),
            "surface_container": _mix("#ebeef6", accent, 0.05),
            "surface_container_high": _mix("#dfe4f0", accent, 0.07),
            "surface_container_highest": _mix("#d3d9e8", accent, 0.09),
            "on_surface": "#141720",
            "on_surface_variant": "#52586a",
            "outline": "#7b8296",
            "outline_variant": "rgba(20, 23, 32, 0.10)",
            "outline_strong": "rgba(20, 23, 32, 0.18)",
            "primary": accent,
            "primary_container": _rgba(accent, 0.16),
            "on_primary_container": _mix(accent, "#141720", 0.55),
            "primary_hover": _rgba(accent, 0.25),
            "on_primary": _contrast_text(accent),
            "tertiary": _mix(accent, "#ff6b6b", 0.35),
            "success": "#10b981",
            "warning": "#f59e0b",
            "danger": "#ef4444",
            "danger_container": "rgba(239, 68, 68, 0.14)",
        }

    is_default_lavender = accent.strip().lower() == "#d8c8fa"
    return {
        "shell": "#111113",
        "titlebar": "#111113",
        "surface": "#171719",
        "surface_container_lowest": "#202023",
        "surface_container_low": "#202023",
        "surface_container": "#202023",
        "surface_container_high": "#2c2c31",
        "surface_container_highest": "#343439",
        "on_surface": "#f1f0f3",
        "on_surface_variant": "#bab9c2",
        "outline": "#777780",
        "outline_variant": "#343439",
        "outline_strong": "#53535b",
        "primary": accent,
        "primary_container": "#343043" if is_default_lavender else _mix("#202023", accent, 0.24),
        "on_primary_container": "#d8c8fa" if is_default_lavender else _mix(accent, "#f1f0f3", 0.65),
        "primary_hover": "#423c55" if is_default_lavender else _rgba(accent, 0.29),
        "on_primary": "#29203a" if is_default_lavender else _contrast_text(accent),
        "tertiary": _mix(accent, "#fb7185", 0.35),
        "success": "#34d399",
        "warning": "#fbbf24",
        "danger": "#fb7185",
        "danger_container": "rgba(251, 113, 133, 0.16)",
    }


def get_shape_tokens(shape_style: str) -> dict[str, int]:
    if shape_style == "sharp":
        return {"pill": 10, "card": 16, "tile": 16, "tab": 12, "viewport": 16, "window": 10}
    if shape_style == "balanced":
        return {"pill": 18, "card": 22, "tile": 16, "tab": 16, "viewport": 26, "window": 14}
    return {"pill": 20, "card": 24, "tile": 18, "tab": 16, "viewport": 28, "window": 16}


def build_stylesheet(
    mode: str,
    accent: str,
    shape_style: str = "expressive",
    density: str = "comfortable",
    font_size: int = 13,
) -> str:
    cache_key = (mode, accent.lower(), shape_style, density, int(font_size))
    cached = _STYLESHEET_CACHE.get(cache_key)
    if cached is not None:
        return cached

    font_family = load_app_font()
    p = build_m3_palette(mode, accent)
    s = get_shape_tokens(shape_style)
    is_compact = density == "compact"
    pad_v = 4 if is_compact else 6
    omni_h = 36 if is_compact else 40
    icon_btn_sz = 34 if is_compact else 36
    btn_rad = 8 if shape_style == "sharp" else (12 if shape_style == "balanced" else 16)

    ARROW_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    arrow_path = ARROW_CACHE_DIR / f"_arrow_{mode}.svg"
    chevron_src = ICONS_DIR / "chevron_down.svg"
    if chevron_src.exists():
        arrow_svg = chevron_src.read_text(encoding="utf-8").replace(
            "currentColor", p["on_surface_variant"]
        )
        if not arrow_path.exists() or arrow_path.read_text(encoding="utf-8") != arrow_svg:
            arrow_path.write_text(arrow_svg, encoding="utf-8")

    css = f"""
QMainWindow, QWidget#RootShell {{
    background-color: {p["shell"]};
    color: {p["on_surface"]};
    font-family: "{font_family}", "Segoe UI", sans-serif;
    font-size: {font_size}px;
}}
QDialog, QMenu, QToolTip {{
    font-size: 12px;
    font-family: "{font_family}", "Segoe UI", sans-serif;
}}
QLabel, QPushButton, QLineEdit, QComboBox, QSpinBox, QCheckBox, QListWidget, QPlainTextEdit, QTextEdit {{
    font-family: "{font_family}", "Segoe UI", sans-serif;
}}
QDialog QLabel, QDialog QPushButton, QDialog QCheckBox, QDialog QListWidget, QDialog QComboBox, QDialog QLineEdit {{
    font-size: 12px;
}}
QLabel {{
    background-color: transparent;
    color: {p["on_surface"]};
}}
QFrame#WindowFrame {{
    background-color: {p["shell"]};
    border: 1.5px solid {p["outline_strong"]};
    border-radius: {s["window"]}px;
}}
QFrame#WindowFrame[maximized="true"] {{
    border: none;
    border-radius: 0px;
}}
QWidget#InternalPageHost {{
    background-color: {p["surface"]};
    color: {p["on_surface"]};
}}
QFrame#MiniPreviewShell {{
    background-color: {p["shell"]};
    border: 1px solid {p["outline_strong"]};
    border-radius: {s["card"]}px;
}}
QPushButton#HoverCardBtn {{
    background-color: {p["surface_container_high"]};
    color: {p["on_surface"]};
    border: 1px solid {p["outline_variant"]};
    border-radius: {s["tile"]}px;
    padding: 10px 14px;
    text-align: left;
    font-weight: 500;
}}
QPushButton#HoverCardBtn:hover {{
    background-color: {p["primary_container"]};
    color: {p["on_primary_container"]};
    border: 1px solid {p["primary"]};
}}
QPushButton#HoverCardBtn:checked {{
    background-color: {p["primary_container"]};
    color: {p["on_primary_container"]};
    border: 1.5px solid {p["primary"]};
}}
QDialog {{
    background-color: {p["surface_container_low"]};
    color: {p["on_surface"]};
}}
QWidget#SettingsPage, QScrollArea, QScrollArea > QWidget > QWidget {{
    background-color: transparent;
    color: {p["on_surface"]};
    border: none;
}}
QFrame#TitleHeader {{
    background-color: {p["titlebar"]};
    border-bottom: 1px solid {p["outline_variant"]};
}}
QFrame#NavToolbar {{
    background-color: {p["shell"]};
}}
QFrame#TopBarDivider {{
    background-color: {p["outline_variant"]};
    min-width: 1px;
    max-width: 1px;
    min-height: 18px;
    max-height: 18px;
}}
QFrame#BookmarksBar {{
    background-color: {p["shell"]};
    border-bottom: 1px solid {p["outline_variant"]};
}}
QFrame#ZenSidebar {{
    background-color: {p["surface_container_lowest"]};
    border: 1px solid {p["outline_variant"]};
    border-radius: {s["card"]}px;
}}
QFrame#SideDrawer {{
    background-color: {p["surface_container_low"]};
    border: 1px solid {p["outline_variant"]};
    border-radius: {s["card"]}px;
}}
QFrame#WebContainer {{
    background-color: {p["surface"]};
    border: none;
    border-radius: {s["viewport"]}px;
}}
QFrame#SplitPaneBar {{
    background-color: {p["surface_container"]};
    border-bottom: 1px solid {p["outline_variant"]};
}}
QSplitter::handle {{
    background-color: {p["outline_variant"]};
    width: 3px;
}}
QSplitter::handle:hover {{
    background-color: {p["primary"]};
}}
QFrame#Hairline {{
    background-color: {p["outline_variant"]};
    max-height: 1px;
    min-height: 1px;
}}
QFrame#Card {{
    background-color: {p["surface_container"]};
    border: 1px solid {p["outline_variant"]};
    border-radius: {s["card"]}px;
}}
QFrame#FloatingCard {{
    background-color: {p["surface_container"]};
    border: 1px solid {p["outline_strong"]};
    border-radius: {s["card"]}px;
}}
QFrame#ToastCard {{
    background-color: {p["surface_container_high"]};
    border: 1px solid {p["outline_strong"]};
    border-radius: {s["pill"]}px;
}}
QToolTip {{
    background-color: {p["surface_container_highest"]};
    color: {p["on_surface"]};
    border: 1px solid {p["outline_strong"]};
    border-radius: 8px;
    padding: 5px 9px;
    font-size: 12px;
}}

/* Buttons */
QPushButton {{
    background-color: transparent;
    color: {p["on_surface"]};
    border: none;
    border-radius: {s["pill"]}px;
    padding: {pad_v}px 12px;
    font-weight: 400;
}}
QPushButton:hover {{
    background-color: {p["surface_container_high"]};
}}
QPushButton:pressed {{
    background-color: {p["primary_container"]};
}}
QPushButton:disabled {{
    color: {p["outline"]};
}}
QPushButton#IconBtn {{
    border-radius: {icon_btn_sz // 2}px;
    padding: 0px;
    min-width: {icon_btn_sz}px;
    max-width: {icon_btn_sz}px;
    min-height: {icon_btn_sz}px;
    max-height: {icon_btn_sz}px;
}}
QPushButton#IconBtn[active="true"] {{
    background-color: {p["primary_container"]};
    color: {p["on_primary_container"]};
}}
QPushButton#WinBtn, QPushButton#WinCloseBtn {{
    background-color: transparent;
    border-radius: 14px;
    min-width: 32px;
    max-width: 32px;
    min-height: 26px;
    max-height: 26px;
    padding: 0px;
}}
QPushButton#WinBtn:hover {{
    background-color: {p["surface_container_high"]};
}}
QPushButton#WinCloseBtn:hover {{
    background-color: #e11d48;
}}
QPushButton#TonalButton {{
    background-color: {p["primary_container"]};
    color: {p["on_primary_container"]};
    border: 1px solid transparent;
    border-radius: {btn_rad}px;
    min-height: 34px;
    max-height: 34px;
    padding: 0px 14px;
    font-size: {font_size}px;
    font-weight: 500;
}}
QPushButton#TonalButton:hover {{
    background-color: {p["primary_hover"]};
}}
QPushButton#FilledButton {{
    background-color: {p["primary"]};
    color: {p["on_primary"]};
    border: 1px solid transparent;
    border-radius: {btn_rad}px;
    min-height: 34px;
    max-height: 34px;
    padding: 0px 14px;
    font-size: {font_size}px;
    font-weight: 500;
}}
QPushButton#FilledButton:hover {{
    background-color: {_mix(accent, "#ffffff", 0.12)};
}}
QPushButton#SidebarNewTabBtn {{
    background-color: {p["primary"]};
    color: {p["on_primary"]};
    border: none;
    border-radius: 17px;
    min-height: 38px;
    max-height: 38px;
    padding: 0px 16px;
    font-size: {font_size + 1}px;
    font-weight: 500;
    text-align: left;
}}
QPushButton#SidebarNewTabBtn[compact="true"] {{
    padding: 0px;
    text-align: center;
}}
QPushButton#SidebarNewTabBtn:hover {{
    background-color: {_mix(accent, "#ffffff", 0.12)};
}}
QLabel#BrandIconTile {{
    background-color: {p["surface_container_high"]};
    border-radius: 13px;
}}
QLabel#BrandTitle {{
    color: {p["on_surface"]};
    font-size: 21px;
    font-weight: 500;
    letter-spacing: -0.6px;
}}
QPushButton#WorkspaceSwitcherBtn {{
    background-color: {p["surface"]};
    border: 1px solid {p["outline_variant"]};
    border-radius: 18px;
    min-height: 44px;
    padding: 0px;
    text-align: left;
}}
QPushButton#WorkspaceSwitcherBtn:hover {{
    background-color: {p["surface_container_high"]};
    border: 1px solid {p["outline_strong"]};
}}
QLabel#WorkspaceIconBadge {{
    background-color: {p["surface_container_high"]};
    border-radius: 11px;
}}
QLabel#WorkspaceName {{
    color: {p["on_surface"]};
    font-size: {font_size}px;
    font-weight: 500;
}}
QPushButton#DangerButton {{
    background-color: {p["danger_container"]};
    color: {p["danger"]};
    border: 1px solid transparent;
    border-radius: {btn_rad}px;
    min-height: 34px;
    max-height: 34px;
    padding: 0px 14px;
    font-size: {font_size}px;
    font-weight: 500;
}}
QPushButton#DangerButton:hover {{
    background-color: {p["danger"]};
    color: #ffffff;
}}
QPushButton#EssentialTile {{
    background-color: {p["surface_container"]};
    color: {p["on_surface"]};
    border: 1px solid {p["outline_variant"]};
    border-radius: {btn_rad}px;
    min-height: 34px;
    max-height: 34px;
    padding: 0px 14px;
    font-size: {font_size}px;
    font-weight: 500;
}}
QPushButton#EssentialTile:hover {{
    background-color: {p["surface_container_high"]};
    border: 1px solid {p["primary_container"]};
}}
QPushButton#BookmarkChip {{
    background-color: transparent;
    color: {p["on_surface_variant"]};
    border-radius: 8px;
    padding: 3px 9px;
    font-size: {max(11, font_size - 1)}px;
    font-weight: 400;
}}
QPushButton#BookmarkChip:hover {{
    background-color: {p["surface_container_high"]};
    color: {p["on_surface"]};
}}
QPushButton#WorkspacePill {{
    background-color: transparent;
    color: {p["on_surface_variant"]};
    border: 1px solid transparent;
    border-radius: 14px;
    padding: 4px 12px;
    min-height: 26px;
    max-height: 26px;
    font-size: 12px;
    font-weight: 400;
}}
QPushButton#WorkspacePill:hover {{
    background-color: {p["surface_container_high"]};
    color: {p["on_surface"]};
}}
QPushButton#WorkspacePill[active="true"] {{
    background-color: {p["primary_container"]};
    color: {p["on_primary_container"]};
    border: 1px solid {_rgba(accent, 0.35)};
    font-weight: 500;
}}

/* Omnibox */
QFrame#Omnibox {{
    background-color: {p["surface"]};
    border: 1px solid {p["outline_variant"]};
    border-radius: {omni_h // 2}px;
    min-height: {omni_h}px;
    max-height: {omni_h}px;
}}
QFrame#Omnibox:hover {{
    background-color: {p["surface_container_high"]};
    border: 1px solid {p["outline_strong"]};
}}
QFrame#Omnibox:focus-within {{
    border: 1.5px solid {p["primary"]};
    background-color: {p["surface_container_high"]};
}}
QPushButton#SecurityPill {{
    background-color: {p["surface_container_high"]};
    color: {p["on_surface_variant"]};
    border-radius: 11px;
    padding: 2px 8px;
    min-height: 22px;
    max-height: 22px;
    font-size: 11px;
    font-weight: 500;
}}
QPushButton#SecurityPill:hover {{
    background-color: {p["primary_container"]};
    color: {p["on_primary_container"]};
}}
QLineEdit#UrlInput {{
    background-color: transparent;
    color: {p["on_surface"]};
    border: none;
    padding: 0px 4px;
    font-size: {font_size}px;
    selection-background-color: {p["primary"]};
    selection-color: {p["on_primary"]};
}}
QPushButton#OmniActionBtn {{
    background-color: transparent;
    border-radius: 12px;
    min-width: 24px;
    max-width: 24px;
    min-height: 24px;
    max-height: 24px;
    padding: 0px;
}}
QPushButton#OmniActionBtn:hover {{
    background-color: {p["surface_container_highest"]};
}}
QPushButton#ZoomBadge {{
    background-color: {p["primary_container"]};
    color: {p["on_primary_container"]};
    border-radius: 9px;
    padding: 2px 7px;
    font-size: 11px;
    font-weight: 500;
}}
QLabel#KbdBadge {{
    background-color: {p["surface_container_lowest"]};
    color: {p["on_surface_variant"]};
    border: 1px solid {p["outline_variant"]};
    border-radius: 7px;
    padding: 2px 7px;
    font-size: 11px;
    font-weight: 500;
}}

/* Horizontal Custom Tab Pills */
QFrame#HTabPill {{
    background-color: {p["surface"]};
    border: 1px solid {p["outline_variant"]};
    border-radius: {s["tile"]}px;
}}
QFrame#HTabPill:hover {{
    background-color: {p["surface_container"]};
    border: 1px solid {p["outline"]};
}}
QFrame#HTabPill[active="true"] {{
    background-color: {p["surface_container_high"]};
    border: 1px solid {p["primary_container"]};
}}
QLabel#HTabTitle {{
    background-color: transparent;
    color: {p["on_surface_variant"]};
    font-size: {max(11, font_size - 1)}px;
    font-weight: 400;
}}
QFrame#HTabPill[active="true"] QLabel#HTabTitle {{
    color: {p["on_surface"]};
    font-weight: 500;
}}

/* Vertical Tab List */
QListWidget#ZenTabList {{
    background-color: transparent;
    border: none;
    outline: none;
}}
QListWidget#ZenTabList::item {{
    background-color: transparent;
    color: {p["on_surface_variant"]};
    border-radius: 12px;
    padding: 0px;
    margin: 2px 0px;
}}
QListWidget#ZenTabList::item:hover {{
    background-color: {p["surface_container_high"]};
    color: {p["on_surface"]};
}}
QListWidget#ZenTabList::item:selected {{
    background-color: {p["primary_container"]};
    color: {p["on_primary_container"]};
}}
QLabel#TabTitle {{
    background-color: transparent;
    color: {p["on_surface_variant"]};
    font-size: {font_size}px;
    font-weight: 500;
}}
QLabel#TabTitle[active="true"] {{
    color: {p["primary"]};
    font-weight: 500;
}}
QLabel#PinBadge {{
    background-color: {p["primary_container"]};
    color: {p["on_primary_container"]};
    border-radius: 6px;
    padding: 2px 7px;
    font-size: 11px;
    font-weight: 500;
}}
QPushButton#TabCloseBtn {{
    background-color: transparent;
    border-radius: 10px;
    min-width: 20px;
    max-width: 20px;
    min-height: 20px;
    max-height: 20px;
    padding: 0px;
}}
QPushButton#TabCloseBtn:hover {{
    background-color: {p["surface_container_highest"]};
}}

/* Sliders */
QSlider::groove:horizontal {{
    height: 6px;
    background: {p["surface_container_high"]};
    border-radius: 3px;
}}
QSlider::sub-page:horizontal {{
    background: {p["primary"]};
    border-radius: 3px;
}}
QSlider::handle:horizontal {{
    background: {p["primary"]};
    border: 2px solid {p["surface"]};
    width: 16px;
    height: 16px;
    margin: -5px 0px;
    border-radius: 9px;
}}
QSlider::handle:horizontal:hover {{
    background: {_mix(accent, "#ffffff", 0.16)};
}}

/* Inputs & Controls */
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTextEdit {{
    background-color: {p["surface"]};
    color: {p["on_surface"]};
    border: 1px solid {p["outline_variant"]};
    border-radius: {s["tile"]}px;
    padding: 7px 12px;
    selection-background-color: {p["primary"]};
    selection-color: {p["on_primary"]};
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: 1.5px solid {p["primary"]};
}}
QComboBox::drop-down {{
    border: none;
    width: 26px;
}}
QComboBox::down-arrow {{
    image: url({arrow_path.as_posix()});
    width: 14px;
    height: 14px;
}}
QComboBox QAbstractItemView {{
    background-color: {p["surface_container"]};
    color: {p["on_surface"]};
    border: 1px solid {p["outline_strong"]};
    border-radius: 10px;
    padding: 4px;
    selection-background-color: {p["primary_container"]};
    selection-color: {p["on_primary_container"]};
    outline: none;
}}
QComboBox QAbstractItemView::item {{
    padding: 6px 10px;
    border-radius: 6px;
}}
QComboBox QAbstractItemView::item:hover,
QComboBox QAbstractItemView::item:selected {{
    background-color: {p["primary_container"]};
    color: {p["on_primary_container"]};
}}
QSpinBox::up-button, QSpinBox::down-button {{
    background-color: transparent;
    border: none;
    width: 18px;
}}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
    background-color: {p["primary_container"]};
}}
QCheckBox {{
    spacing: 10px;
    color: {p["on_surface"]};
}}
QCheckBox::indicator {{
    width: 18px;
    height: 18px;
    border-radius: 6px;
    border: 1.5px solid {p["outline"]};
    background-color: transparent;
}}
QCheckBox::indicator:hover {{
    border-color: {p["primary"]};
}}
QCheckBox::indicator:checked {{
    background-color: {p["primary"]};
    border-color: {p["primary"]};
}}

/* Suggest & Command Lists */
QListWidget#SuggestList {{
    background-color: transparent;
    color: {p["on_surface"]};
    border: none;
    outline: none;
}}
QListWidget#SuggestList::item {{
    padding: 6px 10px;
    border-radius: 10px;
    margin: 1px 0px;
}}
QListWidget#SuggestList::item:hover, QListWidget#SuggestList::item:selected {{
    background-color: {p["primary_container"]};
    color: {p["on_primary_container"]};
}}
QListWidget#SettingsNav {{
    background-color: {p["surface_container_lowest"]};
    border: 1px solid {p["outline_variant"]};
    border-radius: {s["card"]}px;
    padding: 6px;
    outline: none;
}}
QListWidget#SettingsNav::item {{
    padding: 10px 12px;
    border-radius: 10px;
    color: {p["on_surface_variant"]};
    font-weight: 400;
    margin: 2px 0px;
}}
QListWidget#SettingsNav::item:hover {{
    background-color: {p["surface_container"]};
    color: {p["on_surface"]};
}}
QListWidget#SettingsNav::item:selected {{
    background-color: {p["primary_container"]};
    color: {p["on_primary_container"]};
    font-weight: 500;
}}

/* Find Bar & Status Bubble */
QFrame#FindBar {{
    background-color: {p["surface_container"]};
    border-bottom: 1px solid {p["outline_variant"]};
}}
QLabel#StatusBubble {{
    background-color: {p["surface_container"]};
    color: {p["on_surface_variant"]};
    border: 1px solid {p["outline_variant"]};
    border-top-right-radius: 10px;
    padding: 4px 10px;
    font-size: 11px;
}}
QLabel#BadgeCount {{
    background-color: {p["primary"]};
    color: {p["on_primary"]};
    border-radius: 8px;
    padding: 1px 5px;
    font-size: 10px;
    font-weight: 500;
}}

/* Context Menus */
QMenu {{
    background-color: {p["surface_container"]};
    color: {p["on_surface"]};
    border: 1px solid {p["outline_strong"]};
    border-radius: {s["tile"]}px;
    padding: 6px;
}}
QMenu::item {{
    padding: 7px 20px 7px 14px;
    border-radius: 8px;
}}
QMenu::item:selected {{
    background-color: {p["primary_container"]};
    color: {p["on_primary_container"]};
}}
QMenu::separator {{
    height: 1px;
    background: {p["outline_variant"]};
    margin: 4px 8px;
}}

/* Progress Bar */
QProgressBar {{
    background-color: transparent;
    border: none;
    max-height: 2px;
    min-height: 2px;
}}
QProgressBar::chunk {{
    background-color: {p["primary"]};
}}

/* Scrollbars */
QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {p["outline_variant"]};
    border-radius: 3px;
    min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{
    background: {p["outline"]};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 6px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: {p["outline_variant"]};
    border-radius: 3px;
    min-width: 24px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {p["outline"]};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: none;
    width: 0px;
}}

/* Typography */
QLabel#SectionTitle {{
    font-size: {font_size + 2}px;
    font-weight: 500;
    color: {p["on_surface"]};
}}
QLabel#AccentTitle {{
    font-size: {font_size + 1}px;
    font-weight: 500;
    color: {p["on_primary_container"] if mode == "light" else p["primary"]};
}}
QLabel#MutedText {{
    color: {p["on_surface_variant"]};
    font-size: {max(11, font_size - 1)}px;
}}
QLabel#SidebarHeader {{
    font-size: 13px;
    font-weight: 500;
    color: {p["on_surface_variant"]};
}}
"""
    _STYLESHEET_CACHE[cache_key] = css
    return css
