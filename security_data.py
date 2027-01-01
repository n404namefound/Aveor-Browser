"""Менеджер паролей, правила доменов, резервное копирование профиля и зашифрованная синхронизация Aveor."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import struct
import sys
from urllib.parse import urlsplit
import uuid
import weakref
import zipfile
import zlib

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import config as app_config

_SYNC_MAGIC = b"AVEOR_SYNC_V1\n"
_SYNC_V2_MAGIC = b"AVEOR_SYNC_V2\n"
_ENC_MAGIC = b"AVEOR_ENC_V1"
_ENC_V2_MAGIC = b"AVEOR_ENC_V2"
_ENC_V2_HEADER_FMT = ">12sI16s12s"
_ENC_V2_HEADER_LEN = struct.calcsize(_ENC_V2_HEADER_FMT)
_PBKDF2_V2_ITERATIONS = 600_000
_DPAPI_MAGIC = b"AVEOR_DPAPI1"
_LOCAL_FALLBACK_MAGIC = b"AVEOR_LOCL1"

BUILTIN_EXTENSION_FILES = frozenset(
    {"adblock_lite.js", "youtube_enhancer.js", "force_dark.js", "pip_shortcut.js"}
)
MAX_ZIP_ENTRY_BYTES = 16 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES = 64 * 1024 * 1024
MAX_SYNC_DECOMPRESSED_BYTES = 32 * 1024 * 1024


def _read_zip_member_bounded(zf: zipfile.ZipFile, info: zipfile.ZipInfo, remaining: int) -> bytes:
    if info.file_size > MAX_ZIP_ENTRY_BYTES or info.file_size > remaining:
        raise ValueError(f"Файл в архиве слишком большой: {info.filename}")
    chunks: list[bytes] = []
    total = 0
    limit = min(MAX_ZIP_ENTRY_BYTES, remaining)
    with zf.open(info, "r") as fp:
        while True:
            chunk = fp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise ValueError(f"Превышен лимит распаковки архива: {info.filename}")
            chunks.append(chunk)
    return b"".join(chunks)


def _decompress_zlib_bounded(data: bytes, max_bytes: int = MAX_SYNC_DECOMPRESSED_BYTES) -> bytes:
    decomp = zlib.decompressobj()
    out = decomp.decompress(data, max_bytes + 1)
    if len(out) > max_bytes or decomp.unconsumed_tail:
        raise ValueError("Превышен допустимый размер распакованного пакета")
    out_tail = decomp.flush(max_bytes - len(out) + 1)
    if len(out) + len(out_tail) > max_bytes:
        raise ValueError("Превышен допустимый размер распакованного пакета")
    return out + out_tail

DEFAULT_DOMAIN_RULE = {
    "adblock": "default",      # "default", "allow", "strict"
    "dark_mode": "default",    # "default", "force", "off"
    "popups": "default",       # "default", "allow", "block"
    "zoom": 1.0,               # 0.5 .. 2.5
    "js_enabled": True,
}


def _derive_keys(password: str, salt: bytes, iterations: int = 120_000) -> tuple[bytes, bytes]:
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, dklen=64)
    return dk[:32], dk[32:]


def _keystream(enc_key: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hashlib.sha256(enc_key + struct.pack(">Q", counter)).digest())
        counter += 1
    return bytes(out[:length])


def _derive_v2_key(password: str, salt: bytes, iterations: int = _PBKDF2_V2_ITERATIONS) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, dklen=32)


def encrypt_bytes_with_password(raw: bytes, password: str, iterations: int = _PBKDF2_V2_ITERATIONS) -> bytes:
    """Encrypt bytes using PBKDF2-HMAC-SHA256 (600k) + AES-256-GCM with header as AAD."""
    if not password:
        raise ValueError("Пароль шифрования не может быть пустым")
    salt = os.urandom(16)
    nonce = os.urandom(12)
    header = struct.pack(_ENC_V2_HEADER_FMT, _ENC_V2_MAGIC, iterations, salt, nonce)
    key = _derive_v2_key(password, salt, iterations)
    ct = AESGCM(key).encrypt(nonce, raw, header)
    return header + ct


def _decrypt_v1(blob: bytes, password: str) -> bytes:
    min_len = len(_ENC_MAGIC) + 16 + 32
    if len(blob) < min_len or not blob.startswith(_ENC_MAGIC):
        raise ValueError("Неверный формат зашифрованных данных")
    body = blob[:-32]
    tag = blob[-32:]
    salt = body[len(_ENC_MAGIC) : len(_ENC_MAGIC) + 16]
    ct = body[len(_ENC_MAGIC) + 16 :]
    enc_key, mac_key = _derive_keys(password, salt)
    expected = hmac.new(mac_key, body, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("Неверный пароль или повреждённый файл")
    stream = _keystream(enc_key, len(ct))
    return bytes(a ^ b for a, b in zip(ct, stream, strict=True))


def decrypt_bytes_with_password(blob: bytes, password: str) -> bytes:
    """Decrypt AVEOR_ENC_V2 (AES-256-GCM + AAD) or legacy AVEOR_ENC_V1 payload."""
    if blob.startswith(_ENC_V2_MAGIC):
        if len(blob) < _ENC_V2_HEADER_LEN + 16:
            raise ValueError("Повреждённый заголовок зашифрованных данных")
        header = blob[:_ENC_V2_HEADER_LEN]
        ct = blob[_ENC_V2_HEADER_LEN:]
        _magic, iterations, salt, nonce = struct.unpack(_ENC_V2_HEADER_FMT, header)
        if iterations < 100_000:
            raise ValueError("Недопустимое число итераций PBKDF2")
        key = _derive_v2_key(password, salt, iterations)
        try:
            return AESGCM(key).decrypt(nonce, ct, header)
        except InvalidTag as exc:
            raise ValueError("Неверный пароль или повреждённый файл") from exc
    if blob.startswith(_ENC_MAGIC):
        return _decrypt_v1(blob, password)
    raise ValueError("Неверный формат зашифрованных данных")


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _dpapi_protect(raw: bytes) -> bytes | None:
    if sys.platform != "win32":
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(raw, len(raw))
        in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
        out_blob = _DATA_BLOB()
        if not crypt32.CryptProtectData(
            ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob)
        ):
            return None
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return None


def _dpapi_unprotect(blob: bytes) -> bytes | None:
    if sys.platform != "win32":
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(blob, len(blob))
        in_blob = _DATA_BLOB(len(blob), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
        out_blob = _DATA_BLOB()
        if not crypt32.CryptUnprotectData(
            ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob)
        ):
            return None
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return None


def _local_machine_secret() -> str:
    user = os.environ.get("USERNAME", "aveor")
    comp = os.environ.get("COMPUTERNAME", "local")
    return f"aveor-local-vault::{user}@{comp}::{uuid.getnode()}"


def protect_local_vault(raw: bytes) -> bytes:
    dp = _dpapi_protect(raw)
    if dp is None:
        raise RuntimeError("DPAPI недоступен — сохранение локального хранилища паролей невозможно")
    return _DPAPI_MAGIC + dp


def unprotect_local_vault(blob: bytes) -> bytes:
    if blob.startswith(_DPAPI_MAGIC):
        plain = _dpapi_unprotect(blob[len(_DPAPI_MAGIC) :])
        if plain is not None:
            return plain
        raise ValueError("Не удалось расшифровать локальное хранилище DPAPI")
    if blob.startswith(_LOCAL_FALLBACK_MAGIC):
        return decrypt_bytes_with_password(blob[len(_LOCAL_FALLBACK_MAGIC) :], _local_machine_secret())
    raise ValueError("Неизвестный формат хранилища паролей")


def _normalize_host(host: str) -> str:
    return (host or "").strip().lower().removeprefix("www.")


def normalize_https_origin(url_or_origin: str) -> tuple[str, str, int] | None:
    """Return canonical (scheme, host_without_www, port) for HTTPS URLs, else None."""
    raw = (url_or_origin or "").strip()
    if not raw:
        return None
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return None
    if parsed.scheme.lower() != "https":
        return None
    host = _normalize_host(parsed.hostname or "")
    if not host:
        return None
    try:
        port = parsed.port or 443
    except ValueError:
        return None
    return ("https", host, port)


def format_https_origin(origin_key: tuple[str, str, int]) -> str:
    scheme, host, port = origin_key
    return f"{scheme}://{host}" if port == 443 else f"{scheme}://{host}:{port}"


_SHARED_PW_MANAGERS: weakref.WeakValueDictionary[str, "PasswordManager"] = weakref.WeakValueDictionary()
_SHARED_DOMAIN_MANAGERS: weakref.WeakValueDictionary[str, "DomainRulesManager"] = weakref.WeakValueDictionary()
_LIVE_PW_MANAGERS: weakref.WeakSet["PasswordManager"] = weakref.WeakSet()
_LIVE_DOMAIN_MANAGERS: weakref.WeakSet["DomainRulesManager"] = weakref.WeakSet()


def _resolve_sec_key(path: Path) -> str:
    try:
        return str(path.resolve())
    except (OSError, ValueError):
        return str(path)


def get_shared_password_manager(path: Path | None = None) -> "PasswordManager":
    target = path if path is not None else app_config.DATA_DIR / "passwords.aveor"
    key = _resolve_sec_key(target)
    existing = _SHARED_PW_MANAGERS.get(key)
    if existing is not None:
        return existing
    mgr = PasswordManager(path=path)
    _SHARED_PW_MANAGERS[key] = mgr
    return mgr


def get_shared_domain_rules_manager(path: Path | None = None) -> "DomainRulesManager":
    target = path if path is not None else app_config.DATA_DIR / "domain_rules.json"
    key = _resolve_sec_key(target)
    existing = _SHARED_DOMAIN_MANAGERS.get(key)
    if existing is not None:
        return existing
    mgr = DomainRulesManager(path=path)
    _SHARED_DOMAIN_MANAGERS[key] = mgr
    return mgr


def _sync_sibling_pw_managers(source: "PasswordManager") -> None:
    key = _resolve_sec_key(source.path)
    for mgr in list(_LIVE_PW_MANAGERS):
        if mgr is not source and _resolve_sec_key(mgr.path) == key:
            mgr.load()


def _sync_sibling_domain_managers(source: "DomainRulesManager") -> None:
    key = _resolve_sec_key(source.path)
    for mgr in list(_LIVE_DOMAIN_MANAGERS):
        if mgr is not source and _resolve_sec_key(mgr.path) == key:
            mgr.load()


def reload_live_security_managers() -> None:
    """Reload all live PasswordManager/DomainRulesManager instances after restore/import."""
    pw_key = _resolve_sec_key(app_config.DATA_DIR / "passwords.aveor")
    dr_key = _resolve_sec_key(app_config.DATA_DIR / "domain_rules.json")
    for mgr in list(_LIVE_PW_MANAGERS):
        if _resolve_sec_key(mgr.path) == pw_key:
            mgr.load()
    for mgr in list(_LIVE_DOMAIN_MANAGERS):
        if _resolve_sec_key(mgr.path) == dr_key:
            mgr.load()


class PasswordManager:
    """Encrypted local password vault stored in DATA_DIR / 'passwords.aveor'."""

    def __init__(self, path: Path | None = None):
        self._explicit_path = path
        self.entries: list[dict[str, str]] = []
        self.read_only: bool = False
        self.load_error: str = ""
        _LIVE_PW_MANAGERS.add(self)
        self.load()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else app_config.DATA_DIR / "passwords.aveor"

    def load(self):
        self.entries = []
        self.read_only = False
        self.load_error = ""
        if not self.path.exists():
            return
        try:
            blob = self.path.read_bytes()
            raw = unprotect_local_vault(blob)
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, list):
                raise ValueError("Формат списка паролей повреждён")
            self.entries = [e for e in data if isinstance(e, dict) and e.get("domain") and e.get("username")]
            if blob.startswith(_LOCAL_FALLBACK_MAGIC):
                bak = self.path.with_name(f"{self.path.name}.v1.bak")
                if not bak.exists():
                    app_config.atomic_write_bytes(bak, blob)
                try:
                    self.save()
                except Exception:
                    pass
        except Exception as exc:
            bak = app_config.backup_corrupt_file(self.path)
            self.entries = []
            self.read_only = True
            self.load_error = (
                f"Не удалось расшифровать {self.path.name} (копия: {bak.name if bak else 'нет'}). "
                f"Запись заблокирована: {exc}"
            )

    def save(self):
        if self.read_only:
            raise RuntimeError(self.load_error or "Хранилище паролей повреждено — запись заблокирована")
        payload = json.dumps(self.entries, ensure_ascii=False, indent=2).encode("utf-8")
        app_config.atomic_write_bytes(self.path, protect_local_vault(payload))
        _sync_sibling_pw_managers(self)

    def list_all(self) -> list[dict[str, str]]:
        return [dict(e) for e in self.entries]

    @staticmethod
    def _entry_origin_key(entry: dict[str, str]) -> tuple[str, str, int] | None:
        raw_origin = (entry.get("origin") or "").strip()
        if raw_origin:
            return normalize_https_origin(raw_origin)
        clean_dom = _normalize_host(entry.get("domain", ""))
        return ("https", clean_dom, 443) if clean_dom else None

    def match_domain(self, host: str) -> list[dict[str, str]]:
        clean = _normalize_host(host)
        if not clean:
            return []
        matched = []
        for e in self.entries:
            d = _normalize_host(e.get("domain", ""))
            if d == clean:
                matched.append(dict(e))
        return matched

    def match_origin(self, url_or_origin: str) -> list[dict[str, str]]:
        target = normalize_https_origin(url_or_origin)
        if target is None:
            return []
        matched = []
        for e in self.entries:
            if self._entry_origin_key(e) == target:
                matched.append(dict(e))
        return matched

    def add_or_update(self, domain: str, username: str, password: str, origin: str = "") -> dict[str, str]:
        raw_dom = (domain or "").strip()
        raw_origin = (origin or "").strip()
        if not raw_origin and ("://" in raw_dom or "/" in raw_dom or ":" in raw_dom):
            probe = raw_dom if "://" in raw_dom else f"https://{raw_dom}"
            parsed_dom = normalize_https_origin(probe)
            if parsed_dom is not None:
                raw_dom = parsed_dom[1]
                raw_origin = format_https_origin(parsed_dom)
        clean_dom = _normalize_host(raw_dom)
        user = (username or "").strip()
        if not clean_dom or not user or not password:
            raise ValueError("Домен, логин и пароль обязательны")
        if raw_origin:
            origin_key = normalize_https_origin(raw_origin)
            if origin_key is None:
                raise ValueError("Только HTTPS-сайты поддерживают сохранение паролей")
            clean_dom = origin_key[1]
            canon_origin = format_https_origin(origin_key)
        else:
            origin_key = ("https", clean_dom, 443)
            canon_origin = f"https://{clean_dom}"
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        for e in self.entries:
            if self._entry_origin_key(e) == origin_key and e.get("username") == user:
                e["domain"] = clean_dom
                e["password"] = password
                e["origin"] = canon_origin
                e["updated_at"] = now
                self.save()
                return dict(e)
        entry = {
            "id": uuid.uuid4().hex[:12],
            "domain": clean_dom,
            "origin": canon_origin,
            "username": user,
            "password": password,
            "updated_at": now,
        }
        self.entries.insert(0, entry)
        self.save()
        return dict(entry)

    def delete(self, entry_id: str) -> bool:
        before = len(self.entries)
        self.entries = [e for e in self.entries if e.get("id") != entry_id]
        if len(self.entries) != before:
            self.save()
            return True
        return False

    def clear(self):
        if self.read_only:
            raise RuntimeError(self.load_error or "Хранилище паролей повреждено — запись заблокирована")
        self.entries = []
        if self.path.exists():
            try:
                self.path.unlink()
            except OSError:
                self.save()
                return
        _sync_sibling_pw_managers(self)

    def import_entries(self, items: list[dict[str, str]], merge: bool = True, replace_existing: bool = True) -> int:
        if not merge:
            self.entries = []
        existing_keys = {
            (self._entry_origin_key(e), e.get("username", ""))
            for e in self.entries
        }
        changed = 0
        for item in items:
            if isinstance(item, dict) and item.get("domain") and item.get("username") and item.get("password"):
                clean_dom = _normalize_host(item["domain"])
                origin = item.get("origin", "")
                origin_key = normalize_https_origin(origin) if origin else ("https", clean_dom, 443)
                if origin_key is None:
                    continue
                key = (origin_key, (item["username"] or "").strip())
                if not replace_existing and key in existing_keys:
                    continue
                self.add_or_update(
                    item["domain"],
                    item["username"],
                    item["password"],
                    origin,
                )
                existing_keys.add(key)
                changed += 1
        return changed


class DomainRulesManager:
    """Per-domain behavior rules (adblock mode, dark mode, popups, zoom, JS)."""

    def __init__(self, path: Path | None = None):
        self._explicit_path = path
        self.rules: dict[str, dict] = {}
        self.read_only: bool = False
        self.load_error: str = ""
        _LIVE_DOMAIN_MANAGERS.add(self)
        self.load()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else app_config.DATA_DIR / "domain_rules.json"

    def load(self):
        self.rules = {}
        self.read_only = False
        self.load_error = ""
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("domain_rules.json должен быть JSON-объектом")
            for k, v in data.items():
                if isinstance(k, str) and isinstance(v, dict):
                    self.rules[_normalize_host(k)] = self._sanitize_rule(v)
        except Exception as exc:
            bak = app_config.backup_corrupt_file(self.path)
            self.rules = {}
            self.read_only = True
            self.load_error = (
                f"Повреждён {self.path.name} (копия: {bak.name if bak else 'нет'}). "
                f"Запись заблокирована: {exc}"
            )

    def save(self):
        if self.read_only:
            raise RuntimeError(self.load_error or "Файл правил доменов повреждён — запись заблокирована")
        app_config.atomic_write_text(
            self.path,
            json.dumps(self.rules, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        _sync_sibling_domain_managers(self)

    @staticmethod
    def _sanitize_rule(raw: dict) -> dict:
        rule = dict(DEFAULT_DOMAIN_RULE)
        if raw.get("adblock") in ("default", "allow", "strict"):
            rule["adblock"] = raw["adblock"]
        if raw.get("dark_mode") in ("default", "force", "off"):
            rule["dark_mode"] = raw["dark_mode"]
        if raw.get("popups") in ("default", "allow", "block"):
            rule["popups"] = raw["popups"]
        try:
            z = float(raw.get("zoom", 1.0))
            rule["zoom"] = max(0.5, min(2.5, round(z, 2)))
        except (TypeError, ValueError):
            rule["zoom"] = 1.0
        rule["js_enabled"] = bool(raw.get("js_enabled", True))
        return rule

    def match(self, host: str) -> dict | None:
        clean = _normalize_host(host)
        if not clean:
            return None
        if clean in self.rules:
            return dict(self.rules[clean])
        # Support wildcard or parent domain rules (e.g. *.example.com or example.com)
        parts = clean.split(".")
        for i in range(1, len(parts)):
            sub = ".".join(parts[i:])
            if f"*.{sub}" in self.rules:
                return dict(self.rules[f"*.{sub}"])
            if sub in self.rules:
                return dict(self.rules[sub])
        return None

    def set_rule(self, domain: str, rule_data: dict) -> dict:
        clean = _normalize_host(domain)
        if not clean:
            raise ValueError("Укажите домен")
        sanitized = self._sanitize_rule(rule_data)
        self.rules[clean] = sanitized
        self.save()
        return dict(sanitized)

    def delete_rule(self, domain: str) -> bool:
        clean = _normalize_host(domain)
        if clean in self.rules:
            del self.rules[clean]
            self.save()
            return True
        return False

    def list_rules(self) -> dict[str, dict]:
        return {k: dict(v) for k, v in sorted(self.rules.items())}


def create_profile_backup_zip(dest_zip: Path, password: str = "") -> Path:
    """Create a portable ZIP backup of Aveor user configuration, bookmarks, rules, vault, and extensions."""
    data_dir = app_config.DATA_DIR
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    files_to_include = [
        app_config.CONFIG_PATH,
        app_config.SESSION_PATH,
        app_config.DOWNLOADS_PATH,
        data_dir / "history.json",
        data_dir / "domain_rules.json",
    ]
    pw_path = data_dir / "passwords.aveor"
    ext_dir = data_dir / "extensions"
    import tempfile

    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest_zip.name}.", suffix=".tmp", dir=str(dest_zip.parent))
    os.close(fd)
    tmp_zip = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for f in files_to_include:
                if f.exists() and f.is_file():
                    zf.write(f, arcname=f.name)
            if pw_path.exists() and pw_path.is_file():
                if password:
                    pw_mgr = get_shared_password_manager(pw_path)
                    if pw_mgr.read_only:
                        raise RuntimeError(pw_mgr.load_error or "Не удалось прочитать passwords.aveor для бэкапа")
                    payload = json.dumps(pw_mgr.list_all(), ensure_ascii=False, indent=2).encode("utf-8")
                    zf.writestr("passwords.aveor", encrypt_bytes_with_password(payload, password))
                else:
                    zf.write(pw_path, arcname="passwords.aveor")
            if ext_dir.exists() and ext_dir.is_dir():
                for p in ext_dir.rglob("*"):
                    if p.is_file():
                        zf.write(p, arcname=str(Path("extensions") / p.relative_to(ext_dir)))
        os.replace(tmp_zip, dest_zip)
    except Exception:
        tmp_zip.unlink(missing_ok=True)
        raise
    return dest_zip


def _is_safe_extension_relpath(rel: Path) -> bool:
    return (
        len(rel.parts) == 2
        and rel.parts[0] == "extensions"
        and rel.name.lower().endswith(".js")
        and rel.name.lower() not in BUILTIN_EXTENSION_FILES
    )


def inspect_profile_backup_zip(src_zip: Path) -> dict[str, object]:
    """Inspect a profile backup ZIP without modifying local files."""
    extensions: list[str] = []
    proxy_enabled = False
    allow_permissions: list[str] = []
    domain_rules_count = 0
    passwords_present = False
    files: list[str] = []
    remaining = MAX_ZIP_TOTAL_BYTES
    allowed_top = {
        app_config.CONFIG_PATH.name,
        app_config.SESSION_PATH.name,
        app_config.DOWNLOADS_PATH.name,
        "history.json",
        "passwords.aveor",
        "domain_rules.json",
    }
    with zipfile.ZipFile(src_zip, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = Path(info.filename)
            if rel.is_absolute() or ".." in rel.parts:
                continue
            if rel.parts[0] == "extensions":
                if not _is_safe_extension_relpath(rel):
                    continue
                raw = _read_zip_member_bounded(zf, info, remaining)
                remaining -= len(raw)
                extensions.append(rel.name)
                files.append(info.filename)
            elif len(rel.parts) == 1 and rel.name in allowed_top:
                raw = _read_zip_member_bounded(zf, info, remaining)
                remaining -= len(raw)
                files.append(info.filename)
                if rel.name == app_config.CONFIG_PATH.name:
                    try:
                        cfg_raw = json.loads(raw.decode("utf-8"))
                        if isinstance(cfg_raw, dict):
                            proxy_enabled = bool(cfg_raw.get("proxy_enabled", False))
                            perms = cfg_raw.get("permission_defaults")
                            if isinstance(perms, dict):
                                allow_permissions = [str(k) for k, v in perms.items() if v == "allow"]
                    except Exception:
                        pass
                elif rel.name == "domain_rules.json":
                    try:
                        dr = json.loads(raw.decode("utf-8"))
                        if isinstance(dr, dict):
                            domain_rules_count = len(dr)
                    except Exception:
                        pass
                elif rel.name == "passwords.aveor":
                    passwords_present = True
    return {
        "extensions": extensions,
        "proxy_enabled": proxy_enabled,
        "allow_permissions": allow_permissions,
        "domain_rules_count": domain_rules_count,
        "passwords_present": passwords_present,
        "files": files,
    }


def restore_profile_backup_zip(
    src_zip: Path,
    *,
    include_extensions: bool = False,
    include_proxy: bool = False,
    include_allow_permissions: bool = False,
    include_domain_rules: bool = True,
    password: str = "",
) -> list[str]:
    """Restore profile files from a backup ZIP safely inside DATA_DIR (zip-slip, size & rollback safe)."""
    data_dir = app_config.DATA_DIR.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    staged: list[tuple[Path, bytes, str]] = []
    remaining = MAX_ZIP_TOTAL_BYTES
    allowed_top = {
        app_config.CONFIG_PATH.name,
        app_config.SESSION_PATH.name,
        app_config.DOWNLOADS_PATH.name,
        "history.json",
        "passwords.aveor",
        "domain_rules.json",
    }
    with zipfile.ZipFile(src_zip, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = Path(info.filename)
            if rel.is_absolute() or ".." in rel.parts:
                continue
            if rel.parts[0] == "extensions":
                if not include_extensions or not _is_safe_extension_relpath(rel):
                    continue
                target = (data_dir / rel).resolve()
                if not target.is_relative_to((data_dir / "extensions").resolve()):
                    continue
                raw = _read_zip_member_bounded(zf, info, remaining)
                remaining -= len(raw)
            elif len(rel.parts) == 1 and rel.name in allowed_top:
                if rel.name == "domain_rules.json" and not include_domain_rules:
                    continue
                raw = _read_zip_member_bounded(zf, info, remaining)
                remaining -= len(raw)
                if rel.name == app_config.CONFIG_PATH.name:
                    target = app_config.CONFIG_PATH
                    try:
                        cfg_raw = json.loads(raw.decode("utf-8"))
                        if isinstance(cfg_raw, dict):
                            sanitized = app_config.BrowserConfig.sanitize_raw(cfg_raw)
                            if not include_proxy:
                                sanitized["proxy_enabled"] = False
                                sanitized["proxy"] = ""
                            if not include_allow_permissions:
                                perms = sanitized.get("permission_defaults") or {}
                                sanitized["permission_defaults"] = {
                                    k: ("ask" if v == "allow" else v) for k, v in perms.items()
                                }
                            raw = json.dumps(sanitized, ensure_ascii=False, indent=2).encode("utf-8")
                    except Exception:
                        continue
                elif rel.name == app_config.SESSION_PATH.name:
                    target = app_config.SESSION_PATH
                elif rel.name == app_config.DOWNLOADS_PATH.name:
                    target = app_config.DOWNLOADS_PATH
                elif rel.name == "passwords.aveor":
                    target = data_dir / rel.name
                    if raw.startswith(_ENC_MAGIC) or raw.startswith(_ENC_V2_MAGIC):
                        if not password:
                            raise ValueError("Для восстановления зашифрованных паролей из ZIP требуется пароль")
                        plain = decrypt_bytes_with_password(raw, password)
                        raw = protect_local_vault(plain)
                    elif not (raw.startswith(_DPAPI_MAGIC) or raw.startswith(_LOCAL_FALLBACK_MAGIC)):
                        raise ValueError("Повреждённый формат passwords.aveor в архиве")
                else:
                    target = data_dir / rel.name
            else:
                continue
            staged.append((target, raw, info.filename))

    app_config.backup_profile_files()
    restored: list[str] = []
    for target, raw, fname in staged:
        app_config.atomic_write_bytes(target, raw)
        restored.append(fname)
    reload_live_security_managers()
    return restored


def export_sync_bundle(dest_file: Path, password: str) -> Path:
    """Export an encrypted .aveor sync package containing config, bookmarks, passwords, rules, and custom scripts."""
    cfg = app_config.BrowserConfig.load()
    pw_mgr = get_shared_password_manager()
    rules_mgr = get_shared_domain_rules_manager()
    ext_dir = app_config.DATA_DIR / "extensions"
    ext_files: dict[str, str] = {}
    if ext_dir.exists():
        for p in sorted(ext_dir.glob("*.js")):
            try:
                ext_files[p.name] = p.read_text(encoding="utf-8")
            except OSError:
                pass
    payload = {
        "version": 1,
        "exported_at": datetime.now().isoformat(),
        "config": cfg.__dict__,
        "passwords": pw_mgr.list_all(),
        "domain_rules": rules_mgr.list_rules(),
        "extensions": ext_files,
    }
    compressed = zlib.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"), level=6)
    encrypted = encrypt_bytes_with_password(compressed, password)
    app_config.atomic_write_bytes(dest_file, _SYNC_V2_MAGIC + encrypted)
    return dest_file


def _load_sync_payload(src_file: Path, password: str, migrate_v1: bool = False) -> dict:
    raw = src_file.read_bytes()
    if raw.startswith(_SYNC_V2_MAGIC):
        enc_part = raw[len(_SYNC_V2_MAGIC) :]
        is_v1 = enc_part.startswith(_ENC_MAGIC)
    elif raw.startswith(_SYNC_MAGIC):
        enc_part = raw[len(_SYNC_MAGIC) :]
        is_v1 = True
    else:
        raise ValueError("Файл не является пакетом синхронизации Aveor")
    compressed = decrypt_bytes_with_password(enc_part, password)
    payload = json.loads(_decompress_zlib_bounded(compressed).decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Повреждённый пакет синхронизации")
    if migrate_v1 and is_v1:
        bak = src_file.with_name(f"{src_file.name}.v1.bak")
        if not bak.exists():
            app_config.atomic_write_bytes(bak, raw)
        reencrypted = encrypt_bytes_with_password(compressed, password)
        app_config.atomic_write_bytes(src_file, _SYNC_V2_MAGIC + reencrypted)
    return payload


def inspect_sync_bundle(src_file: Path, password: str) -> dict[str, object]:
    """Decrypt and summarize a .aveor sync bundle without modifying local files."""
    payload = _load_sync_payload(src_file, password, migrate_v1=True)
    inc_cfg = payload.get("config", {})
    proxy_enabled = False
    allow_permissions: list[str] = []
    if isinstance(inc_cfg, dict):
        proxy_enabled = bool(inc_cfg.get("proxy_enabled", False))
        perms = inc_cfg.get("permission_defaults")
        if isinstance(perms, dict):
            allow_permissions = [str(k) for k, v in perms.items() if v == "allow"]
    pw_mgr = get_shared_password_manager()
    existing_keys = {(pw_mgr._entry_origin_key(e), e.get("username", "")) for e in pw_mgr.entries}
    pw_new = 0
    pw_replace = 0
    for item in payload.get("passwords", []) or []:
        if isinstance(item, dict) and item.get("domain") and item.get("username") and item.get("password"):
            clean_dom = _normalize_host(item["domain"])
            origin = item.get("origin", "")
            origin_key = normalize_https_origin(origin) if origin else ("https", clean_dom, 443)
            if origin_key is None:
                continue
            key = (origin_key, (item["username"] or "").strip())
            if key in existing_keys:
                pw_replace += 1
            else:
                pw_new += 1
    rules_dict = payload.get("domain_rules", {})
    domain_rules_count = len(rules_dict) if isinstance(rules_dict, dict) else 0
    ext_files = payload.get("extensions", {})
    extensions = [
        name
        for name in (ext_files.keys() if isinstance(ext_files, dict) else [])
        if isinstance(name, str)
        and name.lower().endswith(".js")
        and "/" not in name
        and "\\" not in name
        and name.lower() not in BUILTIN_EXTENSION_FILES
    ]
    return {
        "extensions": extensions,
        "proxy_enabled": proxy_enabled,
        "allow_permissions": allow_permissions,
        "domain_rules_count": domain_rules_count,
        "passwords_new": pw_new,
        "passwords_replace": pw_replace,
    }


def import_sync_bundle(
    src_file: Path,
    password: str,
    merge: bool = True,
    *,
    include_extensions: bool = False,
    include_proxy: bool = False,
    include_allow_permissions: bool = False,
    include_domain_rules: bool = True,
    replace_passwords: bool = False,
) -> dict[str, int]:
    """Decrypt and import a .aveor sync bundle into the current profile."""
    payload = _load_sync_payload(src_file, password, migrate_v1=True)

    pw_mgr = get_shared_password_manager()
    pw_list = payload.get("passwords", [])
    if isinstance(pw_list, list) and pw_list and pw_mgr.read_only:
        raise RuntimeError(pw_mgr.load_error or "Хранилище паролей повреждено — импорт заблокирован")

    rules_mgr = get_shared_domain_rules_manager()
    rules_dict = payload.get("domain_rules", {})
    if include_domain_rules and isinstance(rules_dict, dict) and rules_dict and rules_mgr.read_only:
        raise RuntimeError(rules_mgr.load_error or "Файл правил доменов повреждён — импорт заблокирован")

    app_config.backup_profile_files()

    cfg = app_config.BrowserConfig.load()
    inc_cfg = payload.get("config", {})
    if isinstance(inc_cfg, dict):
        sanitized = app_config.BrowserConfig.sanitize_raw(inc_cfg, base=cfg)
        if merge:
            seen_bm = {(b.get("title"), b.get("url")) for b in cfg.bookmarks}
            for b in sanitized.get("bookmarks", []):
                if (b.get("title"), b.get("url")) not in seen_bm:
                    cfg.bookmarks.append(b)
                    seen_bm.add((b.get("title"), b.get("url")))
            for ws in sanitized.get("workspaces", []):
                if ws not in cfg.workspaces:
                    cfg.workspaces.append(ws)
            for wl in sanitized.get("adblock_whitelist", []):
                if wl not in cfg.adblock_whitelist:
                    cfg.adblock_whitelist.append(wl)
            if include_proxy and sanitized.get("proxy_enabled"):
                cfg.proxy_enabled = True
                cfg.proxy = sanitized["proxy"]
            if include_allow_permissions:
                for pk, pv in (sanitized.get("permission_defaults") or {}).items():
                    if pv == "allow":
                        cfg.permission_defaults[pk] = "allow"
        else:
            for k, v in sanitized.items():
                if not include_proxy and k in ("proxy_enabled", "proxy"):
                    continue
                if hasattr(cfg, k):
                    setattr(cfg, k, v)
            if not include_allow_permissions:
                cfg.permission_defaults = {
                    k: ("ask" if v == "allow" else v) for k, v in cfg.permission_defaults.items()
                }
        cfg.save()

    pw_count = 0
    if isinstance(pw_list, list):
        pw_count = pw_mgr.import_entries(pw_list, merge=merge, replace_existing=replace_passwords)

    rules_count = 0
    if include_domain_rules and isinstance(rules_dict, dict):
        if not merge:
            rules_mgr.rules = {}
        for dom, r in rules_dict.items():
            if isinstance(dom, str) and isinstance(r, dict):
                rules_mgr.set_rule(dom, r)
                rules_count += 1

    ext_dir = app_config.DATA_DIR / "extensions"
    ext_files = payload.get("extensions", {})
    if include_extensions and isinstance(ext_files, dict) and ext_files:
        ext_dir.mkdir(parents=True, exist_ok=True)
        for name, code in ext_files.items():
            if (
                isinstance(name, str)
                and name.lower().endswith(".js")
                and "/" not in name
                and "\\" not in name
                and name.lower() not in BUILTIN_EXTENSION_FILES
                and isinstance(code, str)
            ):
                app_config.atomic_write_text(ext_dir / name, code, encoding="utf-8")

    return {"passwords": pw_count, "domain_rules": rules_count}
