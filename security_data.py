"""Менеджер паролей, правила доменов, резервное копирование профиля и зашифрованная синхронизация Aveor."""
from __future__ import annotations

import base64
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
import uuid
import zipfile
import zlib

import config as app_config

_SYNC_MAGIC = b"AVEOR_SYNC_V1\n"
_ENC_MAGIC = b"AVEOR_ENC_V1"
_DPAPI_MAGIC = b"AVEOR_DPAPI1"
_LOCAL_FALLBACK_MAGIC = b"AVEOR_LOCL1"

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


def encrypt_bytes_with_password(raw: bytes, password: str) -> bytes:
    """Encrypt bytes using PBKDF2-HMAC-SHA256 + SHA256-CTR + HMAC-SHA256."""
    if not password:
        raise ValueError("Пароль шифрования не может быть пустым")
    salt = os.urandom(16)
    enc_key, mac_key = _derive_keys(password, salt)
    stream = _keystream(enc_key, len(raw))
    ct = bytes(a ^ b for a, b in zip(raw, stream))
    body = _ENC_MAGIC + salt + ct
    tag = hmac.new(mac_key, body, hashlib.sha256).digest()
    return body + tag


def decrypt_bytes_with_password(blob: bytes, password: str) -> bytes:
    """Verify HMAC and decrypt payload encrypted with encrypt_bytes_with_password."""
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
    return bytes(a ^ b for a, b in zip(ct, stream))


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
    if dp is not None:
        return _DPAPI_MAGIC + dp
    return _LOCAL_FALLBACK_MAGIC + encrypt_bytes_with_password(raw, _local_machine_secret())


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


class PasswordManager:
    """Encrypted local password vault stored in DATA_DIR / 'passwords.aveor'."""

    def __init__(self, path: Path | None = None):
        self._explicit_path = path
        self.entries: list[dict[str, str]] = []
        self.load()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else app_config.DATA_DIR / "passwords.aveor"

    def load(self):
        self.entries = []
        if not self.path.exists():
            return
        try:
            raw = unprotect_local_vault(self.path.read_bytes())
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, list):
                self.entries = [e for e in data if isinstance(e, dict) and e.get("domain") and e.get("username")]
        except Exception:
            self.entries = []

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.entries, ensure_ascii=False, indent=2).encode("utf-8")
        self.path.write_bytes(protect_local_vault(payload))

    def list_all(self) -> list[dict[str, str]]:
        return [dict(e) for e in self.entries]

    def match_domain(self, host: str) -> list[dict[str, str]]:
        clean = _normalize_host(host)
        if not clean:
            return []
        matched = []
        for e in self.entries:
            d = _normalize_host(e.get("domain", ""))
            if d == clean or clean.endswith("." + d):
                matched.append(dict(e))
        return matched

    def add_or_update(self, domain: str, username: str, password: str, origin: str = "") -> dict[str, str]:
        clean_dom = _normalize_host(domain)
        user = (username or "").strip()
        if not clean_dom or not user or not password:
            raise ValueError("Домен, логин и пароль обязательны")
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        for e in self.entries:
            if _normalize_host(e.get("domain", "")) == clean_dom and e.get("username") == user:
                e["password"] = password
                e["origin"] = origin or e.get("origin", "")
                e["updated_at"] = now
                self.save()
                return dict(e)
        entry = {
            "id": uuid.uuid4().hex[:12],
            "domain": clean_dom,
            "origin": origin or f"https://{clean_dom}",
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
        self.entries = []
        if self.path.exists():
            try:
                self.path.unlink()
            except OSError:
                self.save()

    def import_entries(self, items: list[dict[str, str]], merge: bool = True):
        if not merge:
            self.entries = []
        for item in items:
            if isinstance(item, dict) and item.get("domain") and item.get("username") and item.get("password"):
                self.add_or_update(
                    item["domain"],
                    item["username"],
                    item["password"],
                    item.get("origin", ""),
                )


class DomainRulesManager:
    """Per-domain behavior rules (adblock mode, dark mode, popups, zoom, JS)."""

    def __init__(self, path: Path | None = None):
        self._explicit_path = path
        self.rules: dict[str, dict] = {}
        self.load()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else app_config.DATA_DIR / "domain_rules.json"

    def load(self):
        self.rules = {}
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in data.items():
                    if isinstance(k, str) and isinstance(v, dict):
                        self.rules[_normalize_host(k)] = self._sanitize_rule(v)
        except Exception:
            self.rules = {}

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.rules, ensure_ascii=False, indent=2), encoding="utf-8")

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


def create_profile_backup_zip(dest_zip: Path) -> Path:
    """Create a portable ZIP backup of Aveor user configuration, bookmarks, rules, vault, and extensions."""
    data_dir = app_config.DATA_DIR
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    files_to_include = [
        app_config.CONFIG_PATH,
        app_config.SESSION_PATH,
        app_config.DOWNLOADS_PATH,
        data_dir / "history.json",
        data_dir / "passwords.aveor",
        data_dir / "domain_rules.json",
    ]
    ext_dir = data_dir / "extensions"
    with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in files_to_include:
            if f.exists() and f.is_file():
                zf.write(f, arcname=f.name)
        if ext_dir.exists() and ext_dir.is_dir():
            for p in ext_dir.rglob("*"):
                if p.is_file():
                    zf.write(p, arcname=str(Path("extensions") / p.relative_to(ext_dir)))
    return dest_zip


def restore_profile_backup_zip(src_zip: Path) -> list[str]:
    """Restore profile files from a backup ZIP safely inside DATA_DIR (zip-slip safe)."""
    data_dir = app_config.DATA_DIR.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    restored: list[str] = []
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
                target = (data_dir / rel).resolve()
                if not target.is_relative_to((data_dir / "extensions").resolve()):
                    continue
            elif len(rel.parts) == 1 and rel.name in allowed_top:
                if rel.name == app_config.CONFIG_PATH.name:
                    target = app_config.CONFIG_PATH
                elif rel.name == app_config.SESSION_PATH.name:
                    target = app_config.SESSION_PATH
                elif rel.name == app_config.DOWNLOADS_PATH.name:
                    target = app_config.DOWNLOADS_PATH
                else:
                    target = data_dir / rel.name
            else:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(info.filename))
            restored.append(info.filename)
    return restored


def export_sync_bundle(dest_file: Path, password: str) -> Path:
    """Export an encrypted .aveor sync package containing config, bookmarks, passwords, rules, and custom scripts."""
    cfg = app_config.BrowserConfig.load()
    pw_mgr = PasswordManager()
    rules_mgr = DomainRulesManager()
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
    dest_file.parent.mkdir(parents=True, exist_ok=True)
    dest_file.write_bytes(_SYNC_MAGIC + encrypted)
    return dest_file


def import_sync_bundle(src_file: Path, password: str, merge: bool = True) -> dict[str, int]:
    """Decrypt and import a .aveor sync bundle into the current profile."""
    raw = src_file.read_bytes()
    if not raw.startswith(_SYNC_MAGIC):
        raise ValueError("Файл не является пакетом синхронизации Aveor")
    compressed = decrypt_bytes_with_password(raw[len(_SYNC_MAGIC) :], password)
    payload = json.loads(zlib.decompress(compressed).decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Повреждённый пакет синхронизации")

    cfg = app_config.BrowserConfig.load()
    inc_cfg = payload.get("config", {})
    if isinstance(inc_cfg, dict):
        if merge:
            seen_bm = {(b.get("title"), b.get("url")) for b in cfg.bookmarks}
            for b in inc_cfg.get("bookmarks", []):
                if isinstance(b, dict) and (b.get("title"), b.get("url")) not in seen_bm:
                    cfg.bookmarks.append(b)
                    seen_bm.add((b.get("title"), b.get("url")))
            for ws in inc_cfg.get("workspaces", []):
                if isinstance(ws, str) and ws not in cfg.workspaces:
                    cfg.workspaces.append(ws)
            for wl in inc_cfg.get("adblock_whitelist", []):
                if isinstance(wl, str) and wl not in cfg.adblock_whitelist:
                    cfg.adblock_whitelist.append(wl)
        else:
            for k, v in inc_cfg.items():
                if hasattr(cfg, k):
                    setattr(cfg, k, v)
        cfg.save()

    pw_mgr = PasswordManager()
    pw_list = payload.get("passwords", [])
    pw_count = 0
    if isinstance(pw_list, list):
        pw_mgr.import_entries(pw_list, merge=merge)
        pw_count = len(pw_list)

    rules_mgr = DomainRulesManager()
    rules_dict = payload.get("domain_rules", {})
    rules_count = 0
    if isinstance(rules_dict, dict):
        if not merge:
            rules_mgr.rules = {}
        for dom, r in rules_dict.items():
            if isinstance(dom, str) and isinstance(r, dict):
                rules_mgr.set_rule(dom, r)
                rules_count += 1

    ext_dir = app_config.DATA_DIR / "extensions"
    ext_files = payload.get("extensions", {})
    if isinstance(ext_files, dict) and ext_files:
        ext_dir.mkdir(parents=True, exist_ok=True)
        for name, code in ext_files.items():
            if isinstance(name, str) and name.endswith(".js") and "/" not in name and "\\" not in name and isinstance(code, str):
                (ext_dir / name).write_text(code, encoding="utf-8")

    return {"passwords": pw_count, "domain_rules": rules_count}
