import json
import os
import re
import base64
import binascii
import shutil
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

LAST_CONFIG_LOAD_ERROR: str = ""
_PROXY_LOCK = threading.Lock()
_RUNTIME_PROXY_ENABLED: bool = False
_RUNTIME_PROXY: str = ""


def set_runtime_proxy(enabled: bool, proxy: str) -> None:
    """Store active proxy settings in memory for background network helpers."""
    global _RUNTIME_PROXY_ENABLED, _RUNTIME_PROXY
    with _PROXY_LOCK:
        _RUNTIME_PROXY_ENABLED = bool(enabled)
        _RUNTIME_PROXY = (proxy or "").strip()


def get_runtime_proxy() -> str:
    """Return active proxy URL string when proxy_enabled is True, else empty string."""
    with _PROXY_LOCK:
        if not _RUNTIME_PROXY_ENABLED or not _RUNTIME_PROXY:
            return ""
        return _RUNTIME_PROXY


def urlopen_with_proxy(req_or_url, timeout: float = 8.0):
    """Open URL with configured proxy (or fail closed if SOCKS is configured for urllib)."""
    proxy = get_runtime_proxy()
    if not proxy:
        return urllib.request.urlopen(req_or_url, timeout=timeout)
    proxy_url = proxy if "://" in proxy else f"http://{proxy}"
    scheme = urlsplit(proxy_url).scheme.lower()
    if scheme not in ("http", "https"):
        raise urllib.error.URLError(f"Unsupported urllib proxy scheme: {scheme}")
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
    )
    return opener.open(req_or_url, timeout=timeout)
_HEX_3_OR_6_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_HEX_COLOR_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_ALLOWED_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")


def _sanitize_hex_color(value: Any, fallback: str = "#d8c8fa", allow_empty: bool = False) -> str:
    raw = str(value or "").strip()
    if not raw and allow_empty:
        return ""
    if not _HEX_3_OR_6_RE.match(raw):
        return "" if allow_empty else fallback
    h = raw[1:]
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return f"#{h.lower()}"


def _sanitize_http_url(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return ""
    if parsed.scheme.lower() in ("http", "https") and parsed.netloc:
        return raw
    return ""


_DATA_IMAGE_RE = re.compile(
    r"^data:image/(png|jpe?g|webp|bmp|gif);base64,([A-Za-z0-9+/=]+)$",
    re.IGNORECASE,
)


def _sanitize_wallpaper_ref(value: Any) -> str:
    raw = str(value or "").strip().replace("\r", "").replace("\n", "")
    if not raw or any(ch in raw for ch in ('"', "`", "{", "}", "<", ">", "(", ")", "\\")):
        return ""
    low = raw.lower()
    if low.startswith("data:image/"):
        m = _DATA_IMAGE_RE.match(raw)
        if not m:
            return ""
        b64_part = m.group(2)
        if len(b64_part) > 16 * 1024 * 1024:
            return ""
        try:
            decoded = base64.b64decode(b64_part, validate=True)
        except (binascii.Error, ValueError):
            return ""
        return raw if decoded else ""
    if ";" in raw or "'" in raw and not low.startswith("file://"):
        return ""
    if low.startswith(("http://", "https://")):
        return raw if _sanitize_http_url(raw) else ""
    if low.startswith("file://"):
        try:
            parsed = urlsplit(raw)
        except ValueError:
            return ""
        path_lower = unquote(parsed.path or "").lower()
        return raw if path_lower.endswith(_ALLOWED_IMAGE_EXTS) else ""
    return ""


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Atomically write bytes via a temporary file in the same directory and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Atomically write text via atomic_write_bytes."""
    atomic_write_bytes(path, text.encode(encoding))


def backup_corrupt_file(path: Path) -> Path | None:
    """Save a .bak copy of a corrupt file before recovery/reset."""
    if not path.exists():
        return None
    bak = path.with_name(f"{path.name}.bak")
    if bak.exists():
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        bak = path.with_name(f"{path.name}.{stamp}.bak")
    try:
        shutil.copy2(path, bak)
        return bak
    except OSError:
        return None


def backup_profile_files(names: tuple[str, ...] | None = None) -> list[Path]:
    """Copy current profile files into DATA_DIR/backups before restore/import."""
    targets = names or (
        CONFIG_PATH.name,
        SESSION_PATH.name,
        DOWNLOADS_PATH.name,
        "history.json",
        "passwords.aveor",
        "domain_rules.json",
    )
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    bak_dir = DATA_DIR / "backups" / f"pre_import_{stamp}"
    copied: list[Path] = []
    for name in targets:
        src = DATA_DIR / name
        if src.exists() and src.is_file():
            bak_dir.mkdir(parents=True, exist_ok=True)
            dst = bak_dir / name
            try:
                shutil.copy2(src, dst)
                copied.append(dst)
            except OSError:
                pass
    return copied

IS_FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_DIR = (
    Path(sys._MEIPASS).resolve()
    if IS_FROZEN and hasattr(sys, "_MEIPASS")
    else Path(__file__).resolve().parent
)
DATA_DIR = (
    Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")).resolve() / "AveorBrowser"
    if IS_FROZEN
    else Path(__file__).resolve().parent
)
if IS_FROZEN:
    DATA_DIR.mkdir(parents=True, exist_ok=True)

BASE_DIR = BUNDLE_DIR
CONFIG_PATH = DATA_DIR / "config.json"
SESSION_PATH = DATA_DIR / "session.json"
DOWNLOADS_PATH = DATA_DIR / "downloads.json"
PROFILE_RESET_MARKER_NAME = ".profile_reset_pending"

SEARCH_ENGINES = {
    "Zenit": "aveor://search?q={query}",
    "Google": "https://www.google.com/search?q={query}",
    "DuckDuckGo": "https://duckduckgo.com/?q={query}",
    "Bing": "https://www.bing.com/search?q={query}",
    "Brave": "https://search.brave.com/search?q={query}",
}

ACCENT_PRESETS = {
    "Easy Lavender": "#d8c8fa",
    "Crimson Neon": "#ff2e63",
    "Expressive Violet": "#a78bfa",
    "Aveor Indigo": "#8ab4f8",
    "Aveor Ocean": "#38bdf8",
    "Emerald Mint": "#34d399",
    "Amber Sun": "#fbbf24",
    "Coral Rose": "#f28b82",
}

NEWTAB_WALLPAPERS = {
    "aurora": "Северное сияние (Aurora)",
    "mesh": "Неоновый градиент (Mesh)",
    "sunset": "Вечерний закат (Sunset)",
    "obsidian": "Глубокий обсидиан (Obsidian)",
    "minimal": "Чистый минимализм",
}

PERFORMANCE_MODES = {
    "eco": "Экономия ОЗУ и GPU",
    "balanced": "Сбалансированный",
    "performance": "Максимум скорости",
}

ZENIT_BACKENDS = {
    "auto": "Zenit поверх Google (живые ответы Google с резервом)",
    "google": "Zenit поверх Google (всегда через Google)",
    "duckduckgo": "На базе DuckDuckGo",
    "local": "Локальная справка Zenit (Википедия + калькулятор)",
}


@dataclass
class BrowserConfig:
    home_url: str = ""
    use_custom_newtab: bool = True
    search_engine: str = "Zenit"
    zenit_backend: str = "auto"  # "auto", "google", "duckduckgo", "local"
    tab_layout: str = "vertical"  # "vertical" (Aveor) or "horizontal" (Chrome)
    sidebar_compact: bool = False
    sidebar_visible: bool = True
    sidebar_width: int = 220
    show_bookmarks_bar: bool = False
    restore_session: bool = True
    theme_mode: str = "dark"  # "dark" or "light"
    accent_color: str = "#d8c8fa"
    shape_style: str = "expressive"  # "expressive", "balanced", "sharp"
    density: str = "compact"  # "comfortable", "compact"
    font_size: int = 12
    language: str = "ru"
    sidebar_position: str = "left"
    toolbar_buttons: list[str] = field(
        default_factory=lambda: [
            "back",
            "forward",
            "reload",
            "home",
            "downloads",
            "extensions",
            "settings",
            "menu",
        ]
    )
    ui_version: int = 3
    newtab_wallpaper: str = "aurora"
    newtab_bg_color: str = ""
    newtab_bg_image: str = ""
    newtab_bg_dim: int = 28
    newtab_bg_blur: int = 0
    newtab_bg_fit: str = "cover"
    newtab_show_clock: bool = True
    newtab_show_bookmarks: bool = True
    autoplay: bool = True
    smooth_scrolling: bool = True
    animations_enabled: bool = True
    performance_mode: str = "balanced"  # "eco", "balanced", "performance"
    hardware_acceleration: bool = True
    tab_sleep_seconds: int = 20
    proxy_enabled: bool = False
    proxy: str = ""
    notes_text: str = ""
    side_panel_url: str = ""
    setup_completed: bool = False
    adblock_whitelist: list[str] = field(default_factory=list)
    permission_defaults: dict[str, str] = field(
        default_factory=lambda: {
            "notifications": "ask",
            "geolocation": "ask",
            "camera": "ask",
            "microphone": "ask",
            "clipboard": "ask",
        }
    )
    password_autofill: bool = True
    enabled_extensions: list[str] = field(
        default_factory=lambda: ["adblock_lite", "youtube_enhancer"]
    )
    workspaces: list[str] = field(default_factory=lambda: ["Основное"])
    bookmarks: list[dict[str, str]] = field(default_factory=list)

    @classmethod
    def is_first_run(cls, path: Path | None = None) -> bool:
        """Return True if browser has never completed initial setup or config does not exist."""
        target = path if path is not None else CONFIG_PATH
        if not target.exists():
            return True
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return True
        if not isinstance(raw, dict):
            return True
        return not bool(raw.get("setup_completed", False))

    @classmethod
    def sanitize_raw(cls, raw: dict[str, Any], base: "BrowserConfig | None" = None) -> dict[str, Any]:
        """Validate and clamp raw config dict using BrowserConfig type/range rules."""
        defaults = asdict(base) if base is not None else asdict(cls())
        merged = {k: raw.get(k, v) for k, v in defaults.items()}
        if merged["tab_layout"] not in ("vertical", "horizontal"):
            merged["tab_layout"] = defaults["tab_layout"]
        if merged["theme_mode"] not in ("dark", "light"):
            merged["theme_mode"] = defaults["theme_mode"]
        merged["accent_color"] = _sanitize_hex_color(
            merged.get("accent_color"),
            fallback=defaults["accent_color"],
            allow_empty=False,
        )
        merged["home_url"] = _sanitize_http_url(merged.get("home_url"))
        merged["side_panel_url"] = _sanitize_http_url(merged.get("side_panel_url"))
        bg_col_raw = str(merged.get("newtab_bg_color") or "").strip()
        merged["newtab_bg_color"] = bg_col_raw if _HEX_COLOR_RE.match(bg_col_raw) else ""
        merged["newtab_bg_image"] = _sanitize_wallpaper_ref(merged.get("newtab_bg_image"))
        if merged["shape_style"] not in ("expressive", "balanced", "sharp"):
            merged["shape_style"] = defaults["shape_style"]
        if merged["density"] not in ("comfortable", "compact"):
            merged["density"] = defaults["density"]
        if merged["newtab_wallpaper"] not in NEWTAB_WALLPAPERS:
            merged["newtab_wallpaper"] = defaults["newtab_wallpaper"]
        if not isinstance(merged.get("newtab_bg_dim"), int) or isinstance(merged.get("newtab_bg_dim"), bool):
            merged["newtab_bg_dim"] = 28
        merged["newtab_bg_dim"] = max(0, min(80, merged["newtab_bg_dim"]))
        if not isinstance(merged.get("newtab_bg_blur"), int) or isinstance(merged.get("newtab_bg_blur"), bool):
            merged["newtab_bg_blur"] = 0
        merged["newtab_bg_blur"] = max(0, min(24, merged["newtab_bg_blur"]))
        if merged.get("newtab_bg_fit") not in ("cover", "contain", "center"):
            merged["newtab_bg_fit"] = "cover"
        if merged["search_engine"] == "Zenith (на базе Google)":
            merged["search_engine"] = "Zenit"
        if merged["search_engine"] not in SEARCH_ENGINES:
            merged["search_engine"] = "Zenit"
        if merged["zenit_backend"] not in ZENIT_BACKENDS:
            merged["zenit_backend"] = "auto"
        if merged["performance_mode"] not in PERFORMANCE_MODES:
            merged["performance_mode"] = "balanced"
        merged["hardware_acceleration"] = bool(merged.get("hardware_acceleration", True))
        merged["animations_enabled"] = bool(merged.get("animations_enabled", True))
        merged["newtab_show_clock"] = bool(merged.get("newtab_show_clock", True))
        merged["newtab_show_bookmarks"] = bool(merged.get("newtab_show_bookmarks", True))
        merged["proxy_enabled"] = bool(merged.get("proxy_enabled", False))
        merged["proxy"] = str(merged.get("proxy") or "").strip()
        if not isinstance(merged["tab_sleep_seconds"], int) or isinstance(merged["tab_sleep_seconds"], bool):
            merged["tab_sleep_seconds"] = 20
        merged["tab_sleep_seconds"] = max(0, min(600, merged["tab_sleep_seconds"]))
        if not isinstance(merged["bookmarks"], list):
            merged["bookmarks"] = defaults["bookmarks"]
        else:
            clean_bms: list[dict[str, str]] = []
            for b in merged["bookmarks"]:
                if not isinstance(b, dict) or not isinstance(b.get("url"), str):
                    continue
                safe_url = _sanitize_http_url(b.get("url"))
                if safe_url:
                    clean_bms.append({"title": str(b.get("title", "")), "url": safe_url})
            merged["bookmarks"] = clean_bms
        if not isinstance(merged["enabled_extensions"], list):
            merged["enabled_extensions"] = defaults["enabled_extensions"]
        else:
            merged["enabled_extensions"] = [str(x) for x in merged["enabled_extensions"] if isinstance(x, str)]
        if not isinstance(merged["adblock_whitelist"], list):
            merged["adblock_whitelist"] = []
        else:
            merged["adblock_whitelist"] = [str(x) for x in merged["adblock_whitelist"] if isinstance(x, str)]
        if not isinstance(merged["workspaces"], list):
            merged["workspaces"] = list(defaults["workspaces"])
        else:
            seen_ws: list[str] = []
            for item in merged["workspaces"]:
                name = str(item).strip()
                if name and name not in seen_ws:
                    seen_ws.append(name)
            merged["workspaces"] = seen_ws or list(defaults["workspaces"])
        if not isinstance(merged["font_size"], int) or isinstance(merged["font_size"], bool):
            merged["font_size"] = 12
        merged["font_size"] = max(11, min(18, merged["font_size"]))
        if not isinstance(merged["sidebar_width"], int) or isinstance(merged["sidebar_width"], bool):
            merged["sidebar_width"] = 220
        merged["sidebar_width"] = max(180, min(360, merged["sidebar_width"]))
        if not isinstance(merged.get("permission_defaults"), dict):
            merged["permission_defaults"] = dict(defaults["permission_defaults"])
        else:
            clean_perms: dict[str, str] = {}
            for k, v in defaults["permission_defaults"].items():
                val = merged["permission_defaults"].get(k, v)
                clean_perms[k] = val if val in ("ask", "allow", "deny") else v
            merged["permission_defaults"] = clean_perms
        if merged.get("language") not in ("ru", "en"):
            merged["language"] = "ru"
        if merged.get("sidebar_position") not in ("left", "right"):
            merged["sidebar_position"] = "left"
        if not isinstance(merged.get("toolbar_buttons"), list):
            merged["toolbar_buttons"] = list(defaults["toolbar_buttons"])
        else:
            merged["toolbar_buttons"] = [str(x) for x in merged["toolbar_buttons"] if isinstance(x, str)]
        merged["setup_completed"] = bool(merged.get("setup_completed", False))
        return merged

    @classmethod
    def load(cls, path: Path | None = None) -> "BrowserConfig":
        global LAST_CONFIG_LOAD_ERROR
        LAST_CONFIG_LOAD_ERROR = ""
        target = path if path is not None else CONFIG_PATH
        if not target.exists():
            cfg = cls()
            cfg.save(target)
            return cfg
        try:
            raw: Any = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("config.json must be a JSON object")
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            bak = backup_corrupt_file(target)
            LAST_CONFIG_LOAD_ERROR = (
                f"Повреждённый {target.name} сохранён в {bak.name if bak else '.bak'}; загружены настройки по умолчанию ({exc})."
            )
            cfg = cls()
            cfg.save(target)
            return cfg

        merged = cls.sanitize_raw(raw)
        if raw.get("ui_version") not in (2, 3):
            merged.update(font_size=12, sidebar_width=220, density="compact", ui_version=3)
        else:
            merged["ui_version"] = 3
        cfg = cls(**merged)
        set_runtime_proxy(cfg.proxy_enabled, cfg.proxy)
        return cfg

    def save(self, path: Path | None = None) -> None:
        target = path if path is not None else CONFIG_PATH
        set_runtime_proxy(self.proxy_enabled, self.proxy)
        atomic_write_text(
            target,
            json.dumps(asdict(self), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def load_session(path: Path | None = None) -> dict[str, Any]:
    target = path if path is not None else SESSION_PATH
    if not target.exists():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_session(data: dict[str, Any], path: Path | None = None) -> None:
    target = path if path is not None else SESSION_PATH
    try:
        atomic_write_text(
            target,
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


def schedule_profile_reset(profile_dir: Path, allowed_root: Path | None = None) -> bool:
    """Create a pending profile reset marker inside the allowed project/data root."""
    root = (allowed_root or DATA_DIR).resolve()
    try:
        if profile_dir.is_symlink():
            return False
        target = profile_dir.resolve()
    except (OSError, ValueError):
        return False
    if target == root or not target.is_relative_to(root):
        return False
    marker = target.parent / PROFILE_RESET_MARKER_NAME
    if marker.is_symlink():
        return False
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(marker, str(target), encoding="utf-8")
        return True
    except OSError:
        return False


def apply_pending_profile_reset(profile_dir: Path, allowed_root: Path | None = None) -> bool:
    """Delete profile directory before CEF init, strictly inside allowed_root."""
    import logging
    import stat

    root = (allowed_root or DATA_DIR).resolve()
    try:
        target = profile_dir.resolve()
    except (OSError, ValueError):
        return False
    marker = target.parent / PROFILE_RESET_MARKER_NAME
    if marker.is_symlink():
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            pass
        return False
    if not marker.exists():
        return False
    if profile_dir.is_symlink() or target == root or not target.is_relative_to(root):
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            pass
        return False
    try:
        marker_raw = marker.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return False
    if marker_raw:
        try:
            marker_target = Path(marker_raw).resolve()
        except (OSError, ValueError):
            marker.unlink(missing_ok=True)
            return False
        if marker_target == root or not marker_target.is_relative_to(root) or marker_target != target:
            try:
                marker.unlink(missing_ok=True)
            except OSError:
                pass
            return False

    errors: list[tuple[str, BaseException]] = []

    def _handle_rm_error(func, path_str: str, exc_info):
        try:
            os.chmod(path_str, stat.S_IWRITE | stat.S_IREAD)
            func(path_str)
        except Exception as exc:
            errors.append((path_str, exc))

    if target.exists():
        try:
            shutil.rmtree(target, onerror=_handle_rm_error)
        except OSError as exc:
            errors.append((str(target), exc))
    if target.exists() or errors:
        logging.getLogger("aveor.config").warning(
            "Pending profile reset incomplete for %s (%d error(s)); keeping marker.",
            target,
            len(errors),
        )
        return False
    try:
        marker.unlink(missing_ok=True)
    except OSError as exc:
        logging.getLogger("aveor.config").warning("Failed to remove profile reset marker %s: %s", marker, exc)
        return False
    return not target.exists() and not marker.exists()


def save_custom_wallpaper(source: str | Path | bytes, ext: str = ".png") -> str:
    """Copy a local image or raw image bytes into DATA_DIR/wallpapers and return its file URI."""
    wp_dir = DATA_DIR / "wallpapers"
    wp_dir.mkdir(parents=True, exist_ok=True)
    if isinstance(source, (bytes, bytearray)):
        suffix = (ext if str(ext).startswith(".") else f".{ext}").lower()
        if suffix not in _ALLOWED_IMAGE_EXTS:
            suffix = ".png"
        dest = wp_dir / f"custom_wallpaper{suffix}"
        atomic_write_bytes(dest, bytes(source))
        return dest.as_uri()
    src_path = Path(source)
    suffix = src_path.suffix.lower() or ".png"
    if suffix not in _ALLOWED_IMAGE_EXTS:
        suffix = ".png"
    dest = wp_dir / f"custom_wallpaper{suffix}"
    if src_path.resolve() != dest.resolve():
        atomic_write_bytes(dest, src_path.read_bytes())
    return dest.as_uri()
