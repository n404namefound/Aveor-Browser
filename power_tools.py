"""Автоматизация действий, планировщик сайтов, статистика, диагностика и changelog Aveor."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import platform
import re
import socket
import sys
import urllib.error
import urllib.request
import uuid

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from PySide6 import __version__ as PYSIDE_VERSION
from PySide6.QtCore import QCoreApplication, QTimer
from PySide6.QtWebEngineCore import qWebEngineChromiumVersion

import config as app_config

APP_VERSION = "1.1.1"
UPDATE_PUBLIC_KEY_HEX = "201d43c3db9eb8f5d672bf9f23b91584b091efec19fe6e6f9d531c62ab350919"

CHANGELOG: list[dict[str, object]] = [
    {
        "version": "1.1.1",
        "date": "2026-12-29",
        "items": [
            "Безопасность паролей: изоляция в UserWorld + QWebChannel, автозаполнение только по клику и только для HTTPS",
            "Подтверждение импорта (JSON/ZIP/.aveor) и разрешений Chrome-расширений перед установкой",
            "Проверка обновлений по Ed25519-подписи и SHA-256, защита аргументов --untrusted-args",
            "Надёжность данных: атомарная запись, .bak для битых файлов, шифрование AES-256-GCM (PBKDF2 600k) и только DPAPI",
            "Возвращена песочница Chromium, сборка onedir и установщик Inno Setup без прав администратора",
            "Удалён Яндекс из поиска и подсказок, отключены подсказки в инкогнито и утечки фавиконок, XML через defusedxml",
        ],
        "items_en": [
            "Password security: UserWorld + QWebChannel isolation, click-only HTTPS autofill",
            "Confirmation dialogs for imports (JSON/ZIP/.aveor) and Chrome extension permissions",
            "Signed updates via Ed25519 + SHA-256 and --untrusted-args isolation",
            "Data safety: atomic writes, .bak backups for corrupt files, AES-256-GCM (600k PBKDF2), DPAPI-only local vault",
            "Chromium sandbox restored, onedir build, and per-user Inno Setup installer",
            "Removed Yandex from search/suggestions, disabled incognito suggestions & favicon leaks, defusedxml XML parsing",
        ],
    },
    {
        "version": "1.1.0",
        "date": "2026-12-28",
        "items": [
            "Клонирование вкладок (Ctrl+Shift+D), история закрытых окон (Ctrl+Alt+N) и восстановление после сбоя",
            "Плавающий режим окна (Ctrl+Alt+F) и drag-and-drop вкладок, ссылок и файлов",
            "Менеджер паролей (DPAPI/PBKDF2), правила для доменов и политики разрешений по умолчанию",
            "Резервное копирование профиля (.zip) и зашифрованная синхронизация (.aveor)",
            "Автоматизация действий, планировщик сайтов, статистика и диагностика системы",
            "Конструктор интерфейса, локализация RU/EN и пасхалки/команды поиска",
            "Исправление Google 429 (/sorry/index) и совместимости запуска на других ПК",
        ],
    },
    {
        "version": "1.0.0",
        "date": "2026-12-27",
        "items": [
            "Первый стабильный релиз Aveor Browser с поисковиком Zenit",
            "Оверлеи Настроек, Истории и Загрузок поверх активной вкладки",
            "Встроенный DevTools в стиле Aveor, AdBlock и расширения",
        ],
    },
]

CHANGELOG_EN: list[dict[str, object]] = [
    {
        "version": "1.1.0",
        "date": "2026-12-28",
        "items": [
            "Tab cloning (Ctrl+Shift+D), closed windows history (Ctrl+Alt+N) and crash recovery",
            "Floating window mode (Ctrl+Alt+F) and drag-and-drop for tabs, links and files",
            "Password manager (DPAPI/PBKDF2), domain rules and default permission policies",
            "Profile backup (.zip) and encrypted sync bundle (.aveor)",
            "Action automation macros, site scheduler, statistics and diagnostics",
            "UI Builder with live preview, RU/EN localization and search commands",
            "Fix Google 429 (/sorry/index) fallback and cross-PC startup compatibility",
        ],
    },
    {
        "version": "1.0.0",
        "date": "2026-12-27",
        "items": [
            "First stable Aveor Browser release with built-in Zenit search",
            "In-tab overlays for Settings, History and Downloads",
            "Aveor-themed DevTools, AdBlock and userscript extensions",
        ],
    },
]


def format_changelog(lang: str = "ru") -> str:
    src = CHANGELOG_EN if (lang or "ru").lower().startswith("en") else CHANGELOG
    lines = []
    for rel in src:
        lines.append(f"v{rel['version']} ({rel['date']}):")
        for item_txt in rel["items"]:
            lines.append(f"  • {item_txt}")
    return "\n".join(lines)


class AutomationManager:
    """Stores and manages user action automation macros in DATA_DIR / 'automations.json'."""

    def __init__(self, path: Path | None = None):
        self._explicit_path = path
        self.macros: list[dict] = []
        self.load()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else app_config.DATA_DIR / "automations.json"

    def load(self):
        self.macros = []
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                self.macros = [m for m in data if isinstance(m, dict) and m.get("name")]
        except Exception:
            self.macros = []

    def save(self):
        app_config.atomic_write_text(self.path, json.dumps(self.macros, ensure_ascii=False, indent=2), encoding="utf-8")

    def add_macro(self, name: str, target_url: str, steps: list[dict]) -> dict:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("Укажите название сценария")
        entry = {
            "id": uuid.uuid4().hex[:10],
            "name": clean_name,
            "target_url": (target_url or "").strip(),
            "steps": [s for s in steps if isinstance(s, dict) and s.get("type")],
        }
        self.macros.append(entry)
        self.save()
        return dict(entry)

    def delete_macro(self, macro_id: str) -> bool:
        before = len(self.macros)
        self.macros = [m for m in self.macros if m.get("id") != macro_id]
        if len(self.macros) != before:
            self.save()
            return True
        return False

    def list_macros(self) -> list[dict]:
        return [dict(m) for m in self.macros]

    @staticmethod
    def build_steps_js(steps: list[dict]) -> str:
        """Compile automation steps into a safe async JS runner for QWebEnginePage."""
        steps_json = json.dumps(steps, ensure_ascii=False)
        return f"""(async function() {{
  const steps = {steps_json};
  const sleep = (ms) => new Promise(r => setTimeout(r, Math.max(0, Math.min(ms || 0, 15000))));
  for (const st of steps) {{
    try {{
      if (st.type === 'wait') {{
        await sleep(Number(st.ms || 500));
      }} else if (st.type === 'click' && st.selector) {{
        const el = document.querySelector(st.selector);
        if (el) el.click();
      }} else if (st.type === 'fill' && st.selector) {{
        const el = document.querySelector(st.selector);
        if (el) {{
          el.value = String(st.value || '');
          el.dispatchEvent(new Event('input', {{ bubbles: true }}));
          el.dispatchEvent(new Event('change', {{ bubbles: true }}));
        }}
      }} else if (st.type === 'scroll') {{
        window.scrollBy({{ top: Number(st.y || 400), behavior: 'smooth' }});
      }}
    }} catch (e) {{}}
  }}
  return steps.length;
}})();"""


class SiteScheduler:
    """Schedules recurring website opens by HH:MM time in DATA_DIR / 'scheduler.json'."""

    def __init__(self, path: Path | None = None):
        self._explicit_path = path
        self.tasks: list[dict] = []
        self.load()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else app_config.DATA_DIR / "scheduler.json"

    def load(self):
        self.tasks = []
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                self.tasks = [t for t in data if isinstance(t, dict) and t.get("url") and t.get("time")]
        except Exception:
            self.tasks = []

    def save(self):
        app_config.atomic_write_text(self.path, json.dumps(self.tasks, ensure_ascii=False, indent=2), encoding="utf-8")

    def add_task(self, url: str, time_hhmm: str, title: str = "") -> dict:
        clean_url = (url or "").strip()
        hhmm = (time_hhmm or "").strip()
        if not clean_url or not hhmm or len(hhmm) != 5 or ":" not in hhmm:
            raise ValueError("Укажите URL и время в формате ЧЧ:ММ")
        hh, mm = hhmm.split(":", 1)
        if not (hh.isdigit() and mm.isdigit() and 0 <= int(hh) <= 23 and 0 <= int(mm) <= 59):
            raise ValueError("Некорректное время (используйте ЧЧ:ММ)")
        task = {
            "id": uuid.uuid4().hex[:10],
            "title": (title or clean_url).strip(),
            "url": clean_url,
            "time": f"{int(hh):02d}:{int(mm):02d}",
            "enabled": True,
            "last_run_date": "",
        }
        self.tasks.append(task)
        self.save()
        return dict(task)

    def delete_task(self, task_id: str) -> bool:
        before = len(self.tasks)
        self.tasks = [t for t in self.tasks if t.get("id") != task_id]
        if len(self.tasks) != before:
            self.save()
            return True
        return False

    def due_tasks(self, now: datetime | None = None) -> list[dict]:
        cur = now or datetime.now()
        today = cur.strftime("%Y-%m-%d")
        cur_hhmm = cur.strftime("%H:%M")
        due: list[dict] = []
        changed = False
        for t in self.tasks:
            if not t.get("enabled", True):
                continue
            if t.get("time") == cur_hhmm and t.get("last_run_date") != today:
                t["last_run_date"] = today
                due.append(dict(t))
                changed = True
        if changed:
            self.save()
        return due


class StatsManager:
    """Tracks local browsing statistics in DATA_DIR / 'stats.json'."""

    def __init__(self, path: Path | None = None):
        self._explicit_path = path
        self.data: dict = {
            "launches": 0,
            "pages_loaded": 0,
            "ads_blocked": 0,
            "domains": {},
        }
        self._dirty: bool = False
        self._save_timer: QTimer | None = None
        self.load()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else app_config.DATA_DIR / "stats.json"

    def load(self):
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.data["launches"] = int(raw.get("launches", 0))
                self.data["pages_loaded"] = int(raw.get("pages_loaded", 0))
                self.data["ads_blocked"] = int(raw.get("ads_blocked", 0))
                doms = raw.get("domains", {})
                self.data["domains"] = doms if isinstance(doms, dict) else {}
        except Exception:
            pass

    def save(self):
        self._dirty = False
        if self._save_timer is not None and self._save_timer.isActive():
            self._save_timer.stop()
        try:
            app_config.atomic_write_text(self.path, json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def schedule_save(self, delay_ms: int = 3000) -> None:
        self._dirty = True
        if QCoreApplication.instance() is None:
            self.save()
            return
        if self._save_timer is None:
            self._save_timer = QTimer()
            self._save_timer.setSingleShot(True)
            self._save_timer.timeout.connect(self.save)
        self._save_timer.start(delay_ms)

    def flush(self) -> None:
        if self._dirty:
            self.save()

    def record_launch(self):
        self.data["launches"] = int(self.data.get("launches", 0)) + 1
        self.schedule_save()

    def record_page(self, host: str):
        clean = (host or "").strip().lower().removeprefix("www.")
        self.data["pages_loaded"] = int(self.data.get("pages_loaded", 0)) + 1
        if clean:
            doms = self.data.setdefault("domains", {})
            doms[clean] = int(doms.get(clean, 0)) + 1
        self.schedule_save()

    def record_blocked(self, count: int = 1):
        self.data["ads_blocked"] = int(self.data.get("ads_blocked", 0)) + count

    def top_domains(self, limit: int = 8) -> list[tuple[str, int]]:
        doms = self.data.get("domains", {})
        return sorted(doms.items(), key=lambda kv: kv[1], reverse=True)[:limit]

    def reset(self):
        self.data = {"launches": 0, "pages_loaded": 0, "ads_blocked": 0, "domains": {}}
        self.save()


def _dir_size_mb(path: Path) -> float:
    if not path.exists():
        return 0.0
    total = 0
    try:
        for p in path.rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return round(total / (1024 * 1024), 2)


def run_diagnostics(check_network: bool = True, lang: str = "ru") -> dict[str, str]:
    """Collect runtime diagnostics for Aveor Browser."""
    is_en = (lang or "ru").lower().startswith("en")
    dns_status = "Skipped" if is_en else "Пропущено"
    if check_network:
        try:
            socket.getaddrinfo("example.com", 443, proto=socket.IPPROTO_TCP)
            dns_status = "OK (DNS available)" if is_en else "OK (DNS доступен)"
        except Exception as exc:
            dns_status = f"DNS error: {exc}" if is_en else f"Ошибка DNS: {exc}"

    startup_log = app_config.DATA_DIR / "startup.log"
    last_log = "No startup errors recorded" if is_en else "Ошибок старта не зафиксировано"
    if startup_log.exists():
        try:
            lines = [ln for ln in startup_log.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
            if lines:
                last_log = lines[-1][:140]
        except OSError:
            pass

    size_unit = "MB" if is_en else "МБ"
    return {
        "app_version": APP_VERSION,
        "python": sys.version.split()[0],
        "pyside6": PYSIDE_VERSION,
        "chromium": qWebEngineChromiumVersion(),
        "os": f"{platform.system()} {platform.release()}",
        "data_dir": str(app_config.DATA_DIR),
        "profile_size_mb": f"{_dir_size_mb(app_config.DATA_DIR / 'profile_data')} {size_unit}",
        "network_dns": dns_status,
        "startup_log": last_log,
    }


def _parse_version(ver: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", ver or "")]
    return tuple(nums) if nums else (0,)


def verify_update_manifest(
    manifest_bytes: bytes,
    signature_bytes: bytes,
    public_key_hex: str = UPDATE_PUBLIC_KEY_HEX,
    current_version: str = APP_VERSION,
) -> dict[str, object]:
    """Verify Ed25519 signature over update.json and validate its fields and version."""
    try:
        pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        pub.verify(signature_bytes, manifest_bytes)
    except (ValueError, InvalidSignature) as exc:
        raise ValueError("Недействительная подпись обновления (Ed25519)") from exc

    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except Exception as exc:
        raise ValueError("Повреждённый update.json") from exc
    if not isinstance(manifest, dict):
        raise ValueError("Некорректный формат update.json")

    version = str(manifest.get("version") or "").strip().lstrip("vV")
    filename = str(manifest.get("filename") or "").strip()
    sha256_hex = str(manifest.get("sha256") or "").strip().lower()
    size = manifest.get("size")

    if not version or _parse_version(version) <= _parse_version(current_version):
        raise ValueError(f"Версия обновления ({version or '?'}) не новее текущей ({current_version})")
    expected_name = f"Aveor-Setup-{version}.exe"
    if filename != expected_name or "/" in filename or "\\" in filename:
        raise ValueError(f"Неожиданное имя файла обновления: {filename}")
    if len(sha256_hex) != 64 or not all(c in "0123456789abcdef" for c in sha256_hex):
        raise ValueError("Некорректный SHA-256 в update.json")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ValueError("Некорректный размер файла в update.json")

    return {
        "version": version,
        "filename": filename,
        "sha256": sha256_hex,
        "size": size,
    }


def _fetch_https_bytes(url: str, timeout: int = 15, max_bytes: int = 1024 * 1024) -> bytes:
    if not url.startswith("https://"):
        raise ValueError("Only HTTPS URLs are allowed")
    req = urllib.request.Request(url, headers={"User-Agent": f"AveorBrowser/{APP_VERSION}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("Response exceeds maximum allowed size")
    return data


def check_github_updates(
    repo: str = "n404namefound/Aveor-Browser",
    timeout: int = 8,
) -> dict[str, object]:
    """Query GitHub Releases API and verify signed update.json manifest."""
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"AveorBrowser/{APP_VERSION}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {
                "ok": True,
                "has_update": False,
                "no_releases": True,
                "current_version": APP_VERSION,
                "latest_version": APP_VERSION,
                "notes": "",
                "download_url": "",
                "manifest": None,
                "html_url": f"https://github.com/{repo}/releases",
            }
        return {"ok": False, "error": f"HTTP {exc.code}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    assets_by_name: dict[str, str] = {}
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if name and url.startswith("https://"):
            assets_by_name[name] = url

    manifest_url = assets_by_name.get("update.json", "")
    sig_url = assets_by_name.get("update.json.sig", "")
    if not manifest_url or not sig_url:
        return {"ok": False, "error": "В релизе отсутствуют update.json или update.json.sig"}

    try:
        manifest_bytes = _fetch_https_bytes(manifest_url, timeout=timeout)
        sig_bytes = _fetch_https_bytes(sig_url, timeout=timeout)
        manifest = verify_update_manifest(manifest_bytes, sig_bytes)
    except ValueError as exc:
        tag = str(data.get("tag_name") or data.get("name") or "").strip().lstrip("vV")
        if tag and _parse_version(tag) <= _parse_version(APP_VERSION):
            return {
                "ok": True,
                "has_update": False,
                "no_releases": False,
                "current_version": APP_VERSION,
                "latest_version": APP_VERSION,
                "notes": "",
                "download_url": "",
                "manifest": None,
                "html_url": str(data.get("html_url") or f"https://github.com/{repo}/releases"),
            }
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    latest = str(manifest["version"])
    expected_asset = str(manifest["filename"])
    download_url = assets_by_name.get(expected_asset, "")
    if not download_url:
        return {"ok": False, "error": f"В релизе отсутствует файл {expected_asset}"}

    return {
        "ok": True,
        "has_update": True,
        "no_releases": False,
        "current_version": APP_VERSION,
        "latest_version": latest,
        "notes": str(data.get("body") or "").strip(),
        "download_url": download_url,
        "manifest": manifest,
        "html_url": str(data.get("html_url") or f"https://github.com/{repo}/releases"),
    }


def download_update_asset(
    url: str,
    expected_sha256: str = "",
    expected_size: int = 0,
    expected_filename: str = "",
    dest_dir: Path | None = None,
    timeout: int = 60,
) -> Path:
    """Download a signed release installer over HTTPS and verify size + SHA-256."""
    if not url.startswith("https://"):
        raise ValueError("Only HTTPS download URLs are allowed")
    sha_expected = (expected_sha256 or "").strip().lower()
    if len(sha_expected) != 64 or expected_size <= 0:
        raise ValueError("Отсутствуют контрольная сумма SHA-256 или размер файла")
    target_dir = dest_dir or (app_config.DATA_DIR / "updates")
    target_dir.mkdir(parents=True, exist_ok=True)
    filename = Path(expected_filename or url.split("?")[0]).name or "Aveor-Update.exe"
    dest = target_dir / filename
    req = urllib.request.Request(url, headers={"User-Agent": f"AveorBrowser/{APP_VERSION}"})
    hasher = hashlib.sha256()
    total = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > expected_size:
                    raise ValueError("Размер загруженного файла превышает ожидаемый")
                out.write(chunk)
                hasher.update(chunk)
        if total != expected_size:
            raise ValueError(f"Несовпадение размера файла ({total} != {expected_size})")
        if hasher.hexdigest().lower() != sha_expected:
            raise ValueError("Несовпадение SHA-256 загруженного обновления")
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    return dest
