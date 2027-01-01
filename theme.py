import ctypes
import math
import sys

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
_LOADED_FONT_FAMILIES: list[str] = []
_STYLESHEET_CACHE: dict[tuple[str, str, str, str, int], str] = {}
_PALETTE_CACHE: dict[tuple[str, str], dict[str, str]] = {}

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
    """Register all bundled fonts in fonts/ once without network access and return primary family."""
    global _APP_FONT_FAMILY
    if _APP_FONT_FAMILY is not None:
        return _APP_FONT_FAMILY
    _LOADED_FONT_FAMILIES.clear()
    if FONTS_DIR.is_dir():
        font_files = sorted(
            [p for p in FONTS_DIR.iterdir() if p.is_file() and p.suffix.lower() in (".ttf", ".otf")],
            key=lambda p: (0 if "googlesans" in p.stem.lower() else 1, p.name.lower()),
        )
        for font_path in font_files:
            fid = QFontDatabase.addApplicationFont(str(font_path))
            if fid != -1:
                for fam in QFontDatabase.applicationFontFamilies(fid):
                    if fam and fam not in _LOADED_FONT_FAMILIES:
                        _LOADED_FONT_FAMILIES.append(fam)
    if _LOADED_FONT_FAMILIES:
        _APP_FONT_FAMILY = _LOADED_FONT_FAMILIES[0]
        return _APP_FONT_FAMILY
    _APP_FONT_FAMILY = "Segoe UI Variable"
    return _APP_FONT_FAMILY


def get_font_stack() -> str:
    """Return CSS/QSS font-family stack prioritizing bundled fonts with Segoe UI Variable fallback."""
    primary = load_app_font()
    families: list[str] = []
    for fam in [primary, *_LOADED_FONT_FAMILIES, "Segoe UI Variable", "Segoe UI"]:
        if fam and fam not in families:
            families.append(fam)
    quoted = ", ".join(f'"{f}"' for f in families)
    return f"{quoted}, sans-serif"


def get_typography_tokens(base_size: int = 13) -> dict[str, dict[str, int | str]]:
    """Return Material 3 Expressive typography scale (Display, Headline, Title, Body, Label)."""
    scale = max(11, int(base_size)) - 13
    return {
        "Display": {"size": max(28, 36 + scale * 2), "weight": 600, "line_height": max(34, 44 + scale * 2)},
        "Headline": {"size": max(20, 24 + scale), "weight": 600, "line_height": max(26, 32 + scale)},
        "Title": {"size": max(15, 17 + scale), "weight": 500, "line_height": max(22, 24 + scale)},
        "Body": {"size": max(12, 13 + scale), "weight": 400, "line_height": max(18, 20 + scale)},
        "Label": {"size": max(11, 12 + scale), "weight": 500, "line_height": max(15, 16 + scale)},
    }


def get_spacing_tokens(density: str = "comfortable") -> dict[str, int]:
    """Return 4px/8px grid spacing tokens for layouts and controls."""
    if density == "compact":
        return {"xxs": 4, "xs": 4, "sm": 8, "md": 12, "lg": 16, "xl": 24}
    return {"xxs": 4, "xs": 8, "sm": 12, "md": 16, "lg": 24, "xl": 32}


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


def _normalize_hex(hex_color: str, fallback: str = "#d8c8fa") -> str:
    h = (hex_color or "").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return fallback
    try:
        int(h, 16)
        return f"#{h.lower()}"
    except ValueError:
        return fallback


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    norm = _normalize_hex(hex_color)
    return (int(norm[1:3], 16), int(norm[3:5], 16), int(norm[5:7], 16))


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, r)):02x}{max(0, min(255, g)):02x}{max(0, min(255, b)):02x}"


def _srgb_to_lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _lin_to_srgb(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055


def _hex_to_lch(hex_color: str) -> tuple[float, float, float]:
    """Convert sRGB hex to perceptual CIE LCH (Tone 0..100, Chroma, Hue deg)."""
    r8, g8, b8 = _hex_to_rgb(hex_color)
    r, g, b = _srgb_to_lin(r8 / 255.0), _srgb_to_lin(g8 / 255.0), _srgb_to_lin(b8 / 255.0)
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883

    def _f(t: float) -> float:
        return t ** (1.0 / 3.0) if t > (216.0 / 24389.0) else ((24389.0 / 27.0) * t + 16.0) / 116.0

    fx, fy, fz = _f(x), _f(y), _f(z)
    tone = max(0.0, min(100.0, 116.0 * fy - 16.0))
    a = 500.0 * (fx - fy)
    b_lab = 200.0 * (fy - fz)
    chroma = math.hypot(a, b_lab)
    hue = math.degrees(math.atan2(b_lab, a)) % 360.0
    return (tone, chroma, hue)


def _lch_to_lin_rgb(tone: float, chroma: float, hue_deg: float) -> tuple[float, float, float]:
    rad = math.radians(hue_deg)
    a = chroma * math.cos(rad)
    b_lab = chroma * math.sin(rad)
    fy = (tone + 16.0) / 116.0
    fx = a / 500.0 + fy
    fz = fy - b_lab / 200.0

    def _finv(t: float) -> float:
        t3 = t * t * t
        return t3 if t3 > (216.0 / 24389.0) else (116.0 * t - 16.0) / (24389.0 / 27.0)

    x = 0.95047 * _finv(fx)
    y = _finv(fy)
    z = 1.08883 * _finv(fz)
    r = 3.2404542 * x - 1.5371385 * y - 0.4985314 * z
    g = -0.9692660 * x + 1.8760108 * y + 0.0415560 * z
    b = 0.0556434 * x - 0.2040259 * y + 1.0572252 * z
    return (r, g, b)


def _tone_to_hex(hue_deg: float, chroma: float, tone: float) -> str:
    """Map M3 (Hue, Chroma, Tone 0..100) into sRGB gamut, clamping chroma cleanly if out-of-gamut."""
    t = max(0.0, min(100.0, tone))
    if t <= 0.01:
        return "#000000"
    if t >= 99.99:
        return "#ffffff"
    r, g, b = _lch_to_lin_rgb(t, chroma, hue_deg)
    if -1e-4 <= r <= 1.0 + 1e-4 and -1e-4 <= g <= 1.0 + 1e-4 and -1e-4 <= b <= 1.0 + 1e-4:
        return _rgb_to_hex(
            int(round(_lin_to_srgb(r) * 255)),
            int(round(_lin_to_srgb(g) * 255)),
            int(round(_lin_to_srgb(b) * 255)),
        )
    lo, hi = 0.0, max(0.0, chroma)
    for _ in range(16):
        mid = (lo + hi) * 0.5
        mr, mg, mb = _lch_to_lin_rgb(t, mid, hue_deg)
        if 0.0 <= mr <= 1.0 and 0.0 <= mg <= 1.0 and 0.0 <= mb <= 1.0:
            lo = mid
        else:
            hi = mid
    r, g, b = _lch_to_lin_rgb(t, lo, hue_deg)
    return _rgb_to_hex(
        int(round(_lin_to_srgb(r) * 255)),
        int(round(_lin_to_srgb(g) * 255)),
        int(round(_lin_to_srgb(b) * 255)),
    )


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
    """Compute WCAG 2.1 relative luminance in [0.0, 1.0]."""
    r8, g8, b8 = _hex_to_rgb(hex_color)
    return 0.2126 * _srgb_to_lin(r8 / 255.0) + 0.7152 * _srgb_to_lin(g8 / 255.0) + 0.0722 * _srgb_to_lin(b8 / 255.0)


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = _luminance(fg_hex)
    l2 = _luminance(bg_hex)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def _ensure_contrast(
    fg_hex: str,
    bg_hex: str,
    min_ratio: float = 4.5,
    prefer_light: bool | None = None,
) -> str:
    """Adjust perceptual Tone until WCAG contrast ratio against bg reaches min_ratio."""
    fg = _normalize_hex(fg_hex)
    bg = _normalize_hex(bg_hex)
    if _contrast_ratio(fg, bg) >= min_ratio:
        return fg
    tone, chroma, hue = _hex_to_lch(fg)
    bg_tone, _, _ = _hex_to_lch(bg)
    go_light = (bg_tone < 50.0) if prefer_light is None else prefer_light
    step = 3.0 if go_light else -3.0
    cur_t = tone
    for _ in range(36):
        cur_t = max(0.0, min(100.0, cur_t + step))
        cand = _tone_to_hex(hue, chroma, cur_t)
        if _contrast_ratio(cand, bg) >= min_ratio:
            return cand
        if cur_t in (0.0, 100.0):
            break
    white_cr = _contrast_ratio("#ffffff", bg)
    dark_cr = _contrast_ratio("#111113", bg)
    return "#ffffff" if white_cr >= dark_cr else "#111113"


def _contrast_text(bg_hex: str) -> str:
    dark_txt = "#1c1824"
    light_txt = "#ffffff"
    return dark_txt if _contrast_ratio(dark_txt, bg_hex) >= _contrast_ratio(light_txt, bg_hex) else light_txt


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
    """Generate official Material 3 5-key tonal palette (Neutral, NeutralVariant, Primary, Secondary, Tertiary)."""
    seed = _normalize_hex(accent)
    cache_key = ("light" if mode == "light" else "dark", seed)
    cached = _PALETTE_CACHE.get(cache_key)
    if cached is not None:
        return dict(cached)
    _seed_t, seed_c, seed_h = _hex_to_lch(seed)

    p_chroma = max(36.0, min(seed_c, 72.0)) if seed_c >= 6.0 else 0.0
    s_chroma = min(16.0, seed_c * 0.40) if seed_c >= 6.0 else 0.0
    t_hue = (seed_h + 60.0) % 360.0
    t_chroma = max(24.0, min(seed_c * 0.60, 48.0)) if seed_c >= 6.0 else 0.0
    n_chroma = 4.0 if seed_c >= 6.0 else 0.0
    nv_chroma = 8.0 if seed_c >= 6.0 else 0.0

    if mode == "light":
        surface = _tone_to_hex(seed_h, n_chroma, 98.0)
        surf_lowest = "#ffffff"
        surf_low = _tone_to_hex(seed_h, n_chroma, 96.0)
        surf_med = _tone_to_hex(seed_h, n_chroma, 94.0)
        surf_high = _tone_to_hex(seed_h, n_chroma, 92.0)
        surf_highest = _tone_to_hex(seed_h, n_chroma, 90.0)
        on_surface = _tone_to_hex(seed_h, n_chroma, 10.0)
        on_surface_variant = _ensure_contrast(_tone_to_hex(seed_h, nv_chroma, 30.0), surf_med, 4.5, prefer_light=False)
        outline = _tone_to_hex(seed_h, nv_chroma, 50.0)
        outline_variant = _tone_to_hex(seed_h, nv_chroma, 80.0)
        outline_strong = _tone_to_hex(seed_h, nv_chroma, 68.0)

        primary = _ensure_contrast(_tone_to_hex(seed_h, p_chroma, 40.0), surf_med, 4.5, prefer_light=False)
        on_primary = _contrast_text(primary)
        primary_container = _tone_to_hex(seed_h, p_chroma, 90.0)
        on_primary_container = _ensure_contrast(_tone_to_hex(seed_h, p_chroma, 10.0), primary_container, 4.5, prefer_light=False)
        secondary_container = _tone_to_hex(seed_h, s_chroma, 90.0)
        on_secondary_container = _ensure_contrast(_tone_to_hex(seed_h, s_chroma, 10.0), secondary_container, 4.5, prefer_light=False)
        tertiary_container = _tone_to_hex(t_hue, t_chroma, 90.0)
        on_tertiary_container = _ensure_contrast(_tone_to_hex(t_hue, t_chroma, 10.0), tertiary_container, 4.5, prefer_light=False)
        tertiary = _ensure_contrast(_tone_to_hex(t_hue, t_chroma, 40.0), surface, 4.5, prefer_light=False)
        error = "#b3261e"
        on_error = "#ffffff"
        error_container = "#f9dedc"
        on_error_container = "#410e0b"
        pal = {
            "shell": surf_med,
            "titlebar": surf_med,
            "surface": surface,
            "surface_container_lowest": surf_lowest,
            "surface_container_low": surf_low,
            "surface_container": surf_med,
            "surface_container_high": surf_high,
            "surface_container_highest": surf_highest,
            "on_surface": on_surface,
            "on_surface_variant": on_surface_variant,
            "outline": outline,
            "outline_variant": outline_variant,
            "outline_variant_hex": outline_variant,
            "outline_strong": outline_strong,
            "primary": primary,
            "on_primary": on_primary,
            "primary_container": primary_container,
            "on_primary_container": on_primary_container,
            "secondary_container": secondary_container,
            "on_secondary_container": on_secondary_container,
            "tertiary_container": tertiary_container,
            "on_tertiary_container": on_tertiary_container,
            "primary_hover": _mix(primary_container, on_primary_container, 0.08),
            "hover_layer": _rgba(on_surface, 0.08),
            "pressed_layer": _rgba(on_surface, 0.12),
            "tertiary": tertiary,
            "error": error,
            "on_error": on_error,
            "error_container": error_container,
            "on_error_container": on_error_container,
            "success": "#0d9468",
            "warning": "#d97706",
            "danger": error,
            "danger_container": error_container,
        }
        if len(_PALETTE_CACHE) > 64:
            _PALETTE_CACHE.clear()
        _PALETTE_CACHE[cache_key] = pal
        return dict(pal)

    surf_lowest = _tone_to_hex(seed_h, n_chroma, 4.0)
    surface = _tone_to_hex(seed_h, n_chroma, 6.0)
    surf_low = _tone_to_hex(seed_h, n_chroma, 10.0)
    surf_med = _tone_to_hex(seed_h, n_chroma, 12.0)
    surf_high = _tone_to_hex(seed_h, n_chroma, 17.0)
    surf_highest = _tone_to_hex(seed_h, n_chroma, 22.0)
    on_surface = _tone_to_hex(seed_h, n_chroma, 90.0)
    on_surface_variant = _ensure_contrast(_tone_to_hex(seed_h, nv_chroma, 80.0), surf_med, 4.5, prefer_light=True)
    outline = _tone_to_hex(seed_h, nv_chroma, 60.0)
    outline_variant = _tone_to_hex(seed_h, nv_chroma, 30.0)
    outline_strong = _tone_to_hex(seed_h, nv_chroma, 40.0)

    primary = _ensure_contrast(_tone_to_hex(seed_h, p_chroma, 80.0), surf_med, 4.5, prefer_light=True)
    on_primary = _ensure_contrast(_tone_to_hex(seed_h, p_chroma, 20.0), primary, 4.5, prefer_light=False)
    primary_container = _tone_to_hex(seed_h, p_chroma, 30.0)
    on_primary_container = _ensure_contrast(_tone_to_hex(seed_h, p_chroma, 90.0), primary_container, 4.5, prefer_light=True)
    secondary_container = _tone_to_hex(seed_h, s_chroma, 30.0)
    on_secondary_container = _ensure_contrast(_tone_to_hex(seed_h, s_chroma, 90.0), secondary_container, 4.5, prefer_light=True)
    tertiary_container = _tone_to_hex(t_hue, t_chroma, 30.0)
    on_tertiary_container = _ensure_contrast(_tone_to_hex(t_hue, t_chroma, 90.0), tertiary_container, 4.5, prefer_light=True)
    tertiary = _ensure_contrast(_tone_to_hex(t_hue, t_chroma, 80.0), surface, 4.5, prefer_light=True)
    error = "#f2b8b5"
    on_error = "#601410"
    error_container = "#8c1d18"
    on_error_container = "#f9dedc"
    pal = {
        "shell": surf_med,
        "titlebar": surf_med,
        "surface": surface,
        "surface_container_lowest": surf_lowest,
        "surface_container_low": surf_low,
        "surface_container": surf_med,
        "surface_container_high": surf_high,
        "surface_container_highest": surf_highest,
        "on_surface": on_surface,
        "on_surface_variant": on_surface_variant,
        "outline": outline,
        "outline_variant": outline_variant,
        "outline_variant_hex": outline_variant,
        "outline_strong": outline_strong,
        "primary": primary,
        "on_primary": on_primary,
        "primary_container": primary_container,
        "on_primary_container": on_primary_container,
        "secondary_container": secondary_container,
        "on_secondary_container": on_secondary_container,
        "tertiary_container": tertiary_container,
        "on_tertiary_container": on_tertiary_container,
        "primary_hover": _mix(primary_container, on_primary_container, 0.08),
        "hover_layer": _rgba(on_surface, 0.08),
        "pressed_layer": _rgba(on_surface, 0.12),
        "tertiary": tertiary,
        "error": error,
        "on_error": on_error,
        "error_container": error_container,
        "on_error_container": on_error_container,
        "success": "#34d399",
        "warning": "#fbbf24",
        "danger": error,
        "danger_container": error_container,
    }
    if len(_PALETTE_CACHE) > 64:
        _PALETTE_CACHE.clear()
    _PALETTE_CACHE[cache_key] = pal
    return dict(pal)


def get_shape_tokens(shape_style: str) -> dict[str, int]:
    """Return Material 3 Expressive corner radius tokens (xs, sm, md, lg, xl, full + semantic keys)."""
    if shape_style == "sharp":
        return {
            "xs": 4, "sm": 8, "md": 12, "lg": 14, "xl": 18, "full": 999,
            "pill": 12, "card": 14, "tile": 12, "tab": 10, "viewport": 14, "window": 10,
        }
    if shape_style == "balanced":
        return {
            "xs": 4, "sm": 8, "md": 12, "lg": 16, "xl": 24, "full": 999,
            "pill": 18, "card": 16, "tile": 14, "tab": 14, "viewport": 16, "window": 14,
        }
    return {
        "xs": 4, "sm": 8, "md": 12, "lg": 16, "xl": 26, "full": 999,
        "pill": 20, "card": 16, "tile": 16, "tab": 14, "viewport": 16, "window": 16,
    }


def export_css_tokens(mode: str, accent: str, shape_style: str = "expressive") -> dict[str, str]:
    """Return CSS custom properties (--md-sys-color-*, --md-sys-shape-*) matching build_m3_palette."""
    p = build_m3_palette(mode, accent)
    s = get_shape_tokens(shape_style)
    tokens = {
        "--md-sys-color-surface": p["surface"],
        "--md-sys-color-surface-container-lowest": p["surface_container_lowest"],
        "--md-sys-color-surface-container-low": p["surface_container_low"],
        "--md-sys-color-surface-container": p["surface_container"],
        "--md-sys-color-surface-container-high": p["surface_container_high"],
        "--md-sys-color-surface-container-highest": p["surface_container_highest"],
        "--md-sys-color-primary": p["primary"],
        "--md-sys-color-on-primary": p["on_primary"],
        "--md-sys-color-primary-container": p["primary_container"],
        "--md-sys-color-on-primary-container": p["on_primary_container"],
        "--md-sys-color-secondary-container": p["secondary_container"],
        "--md-sys-color-on-secondary-container": p["on_secondary_container"],
        "--md-sys-color-tertiary-container": p["tertiary_container"],
        "--md-sys-color-on-tertiary-container": p["on_tertiary_container"],
        "--md-sys-color-on-surface": p["on_surface"],
        "--md-sys-color-on-surface-variant": p["on_surface_variant"],
        "--md-sys-color-outline": p["outline"],
        "--md-sys-color-outline-variant": p["outline_variant"],
        "--md-sys-color-error": p["error"],
        "--md-sys-color-on-error": p["on_error"],
        "--md-sys-color-error-container": p["error_container"],
        "--md-sys-color-on-error-container": p["on_error_container"],
        "--md-sys-shape-xs": f"{s['xs']}px",
        "--md-sys-shape-sm": f"{s['sm']}px",
        "--md-sys-shape-md": f"{s['md']}px",
        "--md-sys-shape-lg": f"{s['lg']}px",
        "--md-sys-shape-xl": f"{s['xl']}px",
        "--md-sys-shape-full": "9999px",
    }
    return tokens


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

    font_stack = get_font_stack()
    p = build_m3_palette(mode, accent)
    s = get_shape_tokens(shape_style)
    sp = get_spacing_tokens(density)
    typo = get_typography_tokens(font_size)
    ov_r, ov_g, ov_b = _hex_to_rgb(p["on_surface_variant"])
    sb_idle = f"rgba({ov_r}, {ov_g}, {ov_b}, 0.20)"
    sb_hover = f"rgba({ov_r}, {ov_g}, {ov_b}, 0.48)"
    sb_pressed = p["primary"]
    is_compact = density == "compact"
    pad_v = sp["xxs"] if is_compact else sp["xs"]
    omni_h = 38 if is_compact else 42
    icon_btn_sz = 34 if is_compact else 36
    btn_rad = s["sm"] if shape_style == "sharp" else (s["md"] if shape_style == "balanced" else s["lg"])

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
    font-family: {font_stack};
    font-size: {typo["Body"]["size"]}px;
}}
QDialog, QMenu, QToolTip {{
    font-size: {typo["Label"]["size"]}px;
    font-family: {font_stack};
}}
QLabel, QPushButton, QLineEdit, QComboBox, QSpinBox, QCheckBox, QListWidget, QPlainTextEdit, QTextEdit {{
    font-family: {font_stack};
}}
QDialog QLabel, QDialog QPushButton, QDialog QCheckBox, QDialog QListWidget, QDialog QComboBox, QDialog QLineEdit {{
    font-size: {typo["Label"]["size"]}px;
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
    border: 1.5px solid transparent;
    border-radius: {s["lg"]}px;
    padding: 12px 16px;
    text-align: left;
    font-weight: 500;
}}
QPushButton#HoverCardBtn:hover {{
    background-color: {_mix(p["surface_container_high"], p["primary"], 0.14)};
    color: {p["on_surface"]};
    border: 1.5px solid {_rgba(p["primary"], 0.55)};
}}
QPushButton#HoverCardBtn:checked {{
    background-color: {p["secondary_container"]};
    color: {p["on_secondary_container"]};
    border: 1.5px solid {p["primary"]};
}}
QFrame#OnboardingCard {{
    background-color: {p["surface_container_low"]};
    border: none;
    border-radius: {s["xl"]}px;
}}
QFrame#StepPill {{
    background-color: {p["surface_container_highest"]};
    border-radius: 4px;
}}
QFrame#StepPill[state="done"] {{
    background-color: {p["primary_container"]};
}}
QFrame#StepPill[state="active"] {{
    background-color: {p["primary"]};
}}
QDialog {{
    background-color: {p["surface"]};
    color: {p["on_surface"]};
}}
QWidget#SettingsPage, QScrollArea, QScrollArea > QWidget > QWidget {{
    background-color: transparent;
    color: {p["on_surface"]};
    border: none;
}}
QFrame#TitleHeader {{
    background-color: {p["surface_container"]};
    border: none;
}}
QFrame#NavToolbar {{
    background-color: {p["surface_container"]};
}}
QFrame#TopBarDivider {{
    background-color: transparent;
    min-width: 6px;
    max-width: 6px;
    min-height: 18px;
    max-height: 18px;
}}
QFrame#BookmarksBar {{
    background-color: {p["surface_container"]};
    border: none;
}}
QFrame#ZenSidebar {{
    background-color: {p["surface_container"]};
    border: none;
    border-radius: {s["card"]}px;
}}
QFrame#SideDrawer {{
    background-color: {p["surface_container_low"]};
    border: none;
    border-radius: {s["card"]}px;
}}
QFrame#WebContainer {{
    background-color: {p["surface"]};
    border: none;
    border-radius: {s["viewport"]}px;
}}
QFrame#SplitPaneBar {{
    background-color: {p["surface_container"]};
    border-bottom: none;
}}
QSplitter::handle {{
    background-color: transparent;
    width: 10px;
}}
QSplitter::handle:hover {{
    background-color: transparent;
}}
QFrame#Hairline {{
    background-color: transparent;
    max-height: 4px;
    min-height: 4px;
}}
QFrame#Card {{
    background-color: {p["surface_container_low"]};
    border: none;
    border-radius: {s["lg"]}px;
}}
QFrame#FloatingCard {{
    background-color: {p["surface"]};
    border: 1px solid {_rgba(p["outline_variant"], 0.45)};
    border-radius: {s["xl"]}px;
}}
QFrame#ToastCard {{
    background-color: {p["surface_container_highest"]};
    border: 1px solid {p["outline_variant"]};
    border-radius: {s["lg"]}px;
}}
QFrame#M3FloatingToolbar {{
    background-color: {p["surface_container_high"]};
    border: 1px solid {p["outline_variant"]};
    border-radius: {s["pill"]}px;
}}
QFrame#M3FloatingToolbar[vibrant="true"] {{
    background-color: {p["primary_container"]};
    border: 1px solid {p["outline_variant"]};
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
QPushButton#IconBtn:pressed {{
    border-radius: 10px;
}}
QPushButton#IconBtn[active="true"] {{
    background-color: {p["secondary_container"]};
    color: {p["on_secondary_container"]};
    border-radius: 12px;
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
QPushButton#FilledButton, QPushButton#AccentButton {{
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
QPushButton#FilledButton:hover, QPushButton#AccentButton:hover {{
    background-color: {_mix(p["primary"], p["on_primary"], 0.10)};
}}
QPushButton#SidebarNewTabBtn {{
    background-color: {p["primary"]};
    color: {p["on_primary"]};
    border: none;
    border-radius: {s["lg"]}px;
    min-height: 40px;
    max-height: 40px;
    padding: 0px {sp["lg"]}px;
    font-size: {font_size + 1}px;
    font-weight: 500;
    text-align: left;
}}
QPushButton#SidebarNewTabBtn[compact="true"] {{
    padding: 0px;
    text-align: center;
}}
QPushButton#SidebarNewTabBtn:hover {{
    background-color: {_mix(p["primary"], p["on_primary"], 0.10)};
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
    background-color: {p["surface_container_low"]};
    border: none;
    border-radius: 18px;
    min-height: 44px;
    padding: 0px;
    text-align: left;
}}
QPushButton#WorkspaceSwitcherBtn:hover {{
    background-color: {p["surface_container_high"]};
    border: none;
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
    background-color: {p["error_container"]};
    color: {p["on_error_container"]};
    border: 1px solid transparent;
    border-radius: {btn_rad}px;
    min-height: 34px;
    max-height: 34px;
    padding: 0px 16px;
    font-size: {font_size}px;
    font-weight: 500;
}}
QPushButton#DangerButton:hover {{
    background-color: {p["error"]};
    color: {p["on_error"]};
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
    background-color: {p["secondary_container"]};
    color: {p["on_secondary_container"]};
    border: none;
    font-weight: 500;
}}

/* Omnibox */
QFrame#Omnibox {{
    background-color: {p["surface_container_high"]};
    border: 1.5px solid transparent;
    border-radius: {omni_h // 2}px;
    min-height: {omni_h}px;
    max-height: {omni_h}px;
}}
QFrame#Omnibox:hover {{
    background-color: {p["surface_container_highest"]};
    border: 1.5px solid transparent;
}}
QFrame#Omnibox:focus-within {{
    border: 1.5px solid {p["primary"]};
    background-color: {p["surface_container_high"]};
}}
QLineEdit#PaletteInput {{
    background-color: {p["surface_container_high"]};
    color: {p["on_surface"]};
    border: 1.5px solid transparent;
    border-radius: 23px;
    min-height: 46px;
    max-height: 46px;
    padding: 0px 18px;
    font-size: {typo["Title"]["size"]}px;
    selection-background-color: {p["primary"]};
    selection-color: {p["on_primary"]};
}}
QLineEdit#PaletteInput:focus {{
    border: 1.5px solid {p["primary"]};
    background-color: {p["surface_container_high"]};
}}
QLineEdit#SearchBar {{
    background-color: {p["surface_container_high"]};
    color: {p["on_surface"]};
    border: 1.5px solid transparent;
    border-radius: 20px;
    min-height: 40px;
    max-height: 40px;
    padding: 0px 16px;
    font-size: {font_size}px;
    selection-background-color: {p["primary"]};
    selection-color: {p["on_primary"]};
}}
QLineEdit#SearchBar:focus {{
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
    background-color: transparent;
    border: none;
    border-radius: {s["tile"]}px;
}}
QFrame#HTabPill:hover {{
    background-color: {p["surface_container_high"]};
    border: none;
}}
QFrame#HTabPill[active="true"] {{
    background-color: {p["secondary_container"]};
    border: none;
}}
QLabel#HTabTitle {{
    background-color: transparent;
    color: {p["on_surface_variant"]};
    font-size: {max(11, font_size - 1)}px;
    font-weight: 400;
}}
QFrame#HTabPill[active="true"] QLabel#HTabTitle {{
    color: {p["on_secondary_container"]};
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
    color: {p["on_primary_container"]};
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
    background: {_mix(p["primary"], p["on_primary"], 0.14)};
}}

/* Inputs & Controls — Material 3 Expressive Filled Text Fields */
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTextEdit {{
    background-color: {p["surface_container_high"]};
    color: {p["on_surface"]};
    border: 1.5px solid transparent;
    border-radius: {s["md"]}px;
    padding: 8px 14px;
    selection-background-color: {p["primary"]};
    selection-color: {p["on_primary"]};
}}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover {{
    background-color: {p["surface_container_highest"]};
}}
QLineEdit:focus, QComboBox:focus, QComboBox:on, QSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: 1.5px solid {p["primary"]};
    background-color: {p["surface_container_high"]};
}}
QComboBox::drop-down {{
    border: none;
    width: 28px;
}}
QComboBox::down-arrow {{
    image: url({arrow_path.as_posix()});
    width: 14px;
    height: 14px;
}}
QComboBox QAbstractItemView {{
    background-color: {p["surface_container_high"]};
    color: {p["on_surface"]};
    border: 1px solid {_rgba(p["outline_variant"], 0.65)};
    border-radius: {s["lg"]}px;
    padding: 6px;
    selection-background-color: {p["secondary_container"]};
    selection-color: {p["on_secondary_container"]};
    outline: none;
}}
QComboBox QAbstractItemView::item {{
    padding: 9px 14px;
    min-height: 22px;
    border-radius: 10px;
    margin: 2px 0px;
}}
QComboBox QAbstractItemView::item:hover,
QComboBox QAbstractItemView::item:selected {{
    background-color: {p["secondary_container"]};
    color: {p["on_secondary_container"]};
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
    padding: 10px 14px;
    border-radius: 14px;
    margin: 2px 0px;
}}
QListWidget#SuggestList::item:hover, QListWidget#SuggestList::item:selected {{
    background-color: {p["primary_container"]};
    color: {p["on_primary_container"]};
}}
QListWidget#SettingsNav {{
    background-color: {p["surface_container"]};
    border: none;
    border-radius: {s["lg"]}px;
    padding: 10px 8px;
    outline: none;
}}
QListWidget#SettingsNav::item {{
    padding: 10px 14px;
    border-radius: 20px;
    color: {p["on_surface_variant"]};
    font-weight: 500;
    margin: 2px 0px;
}}
QListWidget#SettingsNav::item:hover {{
    background-color: {p["surface_container_high"]};
    color: {p["on_surface"]};
}}
QListWidget#SettingsNav::item:selected {{
    background-color: {p["secondary_container"]};
    color: {p["on_secondary_container"]};
    font-weight: 600;
}}

/* Find Bar & Status Bubble */
QFrame#FindBar {{
    background-color: {p["surface_container"]};
    border-bottom: none;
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

/* Context Menus — M3 Expressive Vertical Menus (Standard & Vibrant) */
QMenu {{
    background-color: {p["surface_container_high"]};
    color: {p["on_surface"]};
    border: 1px solid {_rgba(p["outline_variant"], 0.65)};
    border-radius: {s["lg"]}px;
    padding: 6px;
}}
QMenu[vibrant="true"] {{
    background-color: {p["tertiary_container"]};
    color: {p["on_tertiary_container"]};
}}
QMenu::item {{
    padding: 9px 22px 9px 16px;
    border-radius: 10px;
    margin: 2px 0px;
}}
QMenu::item:selected {{
    background-color: {p["secondary_container"]};
    color: {p["on_secondary_container"]};
}}
QMenu::separator {{
    height: 1px;
    background: {_rgba(p["outline_variant"], 0.55)};
    margin: 5px 12px;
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

/* Scrollbars — thin translucent M3E bars */
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 4px 1px;
}}
QScrollBar::handle:vertical {{
    background: {sb_idle};
    border-radius: 3px;
    min-height: 28px;
    margin: 0px 2px;
}}
QScrollBar::handle:vertical:hover {{
    background: {sb_hover};
    margin: 0px 0px;
}}
QScrollBar::handle:vertical:pressed {{
    background: {sb_pressed};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 8px;
    margin: 1px 4px;
}}
QScrollBar::handle:horizontal {{
    background: {sb_idle};
    border-radius: 3px;
    min-width: 28px;
    margin: 2px 0px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {sb_hover};
    margin: 0px 0px;
}}
QScrollBar::handle:horizontal:pressed {{
    background: {sb_pressed};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: none;
    width: 0px;
}}

/* Typography */
QLabel#DisplayText {{
    font-size: {typo["Display"]["size"]}px;
    font-weight: {typo["Display"]["weight"]};
    color: {p["on_surface"]};
}}
QLabel#HeadlineText {{
    font-size: {typo["Headline"]["size"]}px;
    font-weight: {typo["Headline"]["weight"]};
    color: {p["on_surface"]};
}}
QLabel#TitleText, QLabel#SectionTitle {{
    font-size: {typo["Title"]["size"]}px;
    font-weight: {typo["Title"]["weight"]};
    color: {p["on_surface"]};
}}
QLabel#BodyText {{
    font-size: {typo["Body"]["size"]}px;
    font-weight: {typo["Body"]["weight"]};
    color: {p["on_surface"]};
}}
QLabel#LabelText {{
    font-size: {typo["Label"]["size"]}px;
    font-weight: {typo["Label"]["weight"]};
    color: {p["on_surface_variant"]};
}}
QLabel#AccentTitle {{
    font-size: {font_size + 1}px;
    font-weight: 500;
    color: {p["on_primary_container"] if mode == "light" else p["primary"]};
}}
QLabel#MutedText {{
    color: {p["on_surface_variant"]};
    font-size: {typo["Label"]["size"]}px;
}}
QLabel#SidebarHeader {{
    font-size: {typo["Label"]["size"]}px;
    font-weight: 600;
    color: {p["on_surface_variant"]};
}}
"""
    _STYLESHEET_CACHE[cache_key] = css
    return css
