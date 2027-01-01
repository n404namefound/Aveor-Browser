import json
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus
import weakref

from PySide6.QtCore import QCoreApplication, QThread, QTimer, Signal

import config as app_config

HISTORY_PATH = app_config.DATA_DIR / "history.json"

_SUGGEST_CACHE: dict[tuple[str, str], list[str]] = {}
_SUGGEST_CACHE_LOCK = threading.Lock()
_SHARED_HISTORY_MANAGERS: weakref.WeakValueDictionary[str, "HistoryManager"] = weakref.WeakValueDictionary()
_LIVE_HISTORY_MANAGERS: weakref.WeakSet["HistoryManager"] = weakref.WeakSet()


def _resolve_hist_key(path: Path) -> str:
    try:
        return str(path.resolve())
    except (OSError, ValueError):
        return str(path)


def get_shared_history_manager(path: Path | None = None, limit: int = 500) -> "HistoryManager":
    target = path if path is not None else HISTORY_PATH
    key = _resolve_hist_key(target)
    existing = _SHARED_HISTORY_MANAGERS.get(key)
    if existing is not None:
        return existing
    mgr = HistoryManager(path=path, limit=limit)
    _SHARED_HISTORY_MANAGERS[key] = mgr
    return mgr


def _fetch_opensearch_list(url: str, timeout: float = 2.0) -> list[str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        },
    )
    with app_config.urlopen_with_proxy(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if isinstance(data, list) and len(data) > 1 and isinstance(data[1], list):
        return [str(item).strip() for item in data[1] if str(item).strip()]
    return []


def get_cached_suggestions(query: str, engine: str = "Google") -> list[str] | None:
    key = (engine, query.strip().lower())
    with _SUGGEST_CACHE_LOCK:
        cached = _SUGGEST_CACHE.get(key)
        return list(cached) if cached is not None else None


def fetch_search_suggestions(query: str, engine: str = "Google", limit: int = 7) -> list[str]:
    """Fetch live search autocomplete suggestions for the selected search engine with fallback."""
    q = query.strip()
    if not q:
        return []

    cache_key = (engine, q.lower())
    with _SUGGEST_CACHE_LOCK:
        if cache_key in _SUGGEST_CACHE:
            return list(_SUGGEST_CACHE[cache_key][:limit])

    encoded = quote_plus(q)
    endpoints = {
        "Google": f"https://suggestqueries.google.com/complete/search?client=firefox&hl=ru&q={encoded}",
        "DuckDuckGo": f"https://duckduckgo.com/ac/?q={encoded}&type=list",
    }

    order = []
    for candidate in (engine, "Google", "DuckDuckGo"):
        if candidate in endpoints and candidate not in order:
            order.append(candidate)

    for eng_name in order:
        try:
            items = _fetch_opensearch_list(endpoints[eng_name])
            if items:
                deduped: list[str] = []
                seen: set[str] = set()
                for s in items:
                    low = s.lower()
                    if low not in seen:
                        seen.add(low)
                        deduped.append(s)
                    if len(deduped) >= limit:
                        break
                with _SUGGEST_CACHE_LOCK:
                    if len(_SUGGEST_CACHE) > 250:
                        _SUGGEST_CACHE.clear()
                    _SUGGEST_CACHE[cache_key] = list(deduped)
                return list(deduped)
        except Exception:
            continue
    return []


class HistoryManager:
    """Stores visited pages with timestamps and visit frequency."""

    def __init__(self, path: Path | None = None, limit: int = 500):
        self.path = path if path is not None else HISTORY_PATH
        self.limit = limit
        self.items: list[dict[str, Any]] = self._load()
        self._dirty: bool = False
        self._save_timer: QTimer | None = None
        _LIVE_HISTORY_MANAGERS.add(self)

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _sync_siblings(self, *, cleared: bool = False) -> None:
        key = _resolve_hist_key(self.path)
        for mgr in list(_LIVE_HISTORY_MANAGERS):
            if mgr is self or _resolve_hist_key(mgr.path) != key:
                continue
            if cleared:
                mgr._dirty = False
                if mgr._save_timer is not None and mgr._save_timer.isActive():
                    mgr._save_timer.stop()
                mgr.items.clear()
            else:
                mgr.items = [dict(x) for x in self.items]

    def _save(self) -> None:
        self._dirty = False
        if self._save_timer is not None and self._save_timer.isActive():
            self._save_timer.stop()
        try:
            app_config.atomic_write_text(
                self.path,
                json.dumps(self.items, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            self._sync_siblings(cleared=False)
        except OSError:
            pass

    def schedule_save(self, delay_ms: int = 3000) -> None:
        self._dirty = True
        if QCoreApplication.instance() is None:
            self._save()
            return
        if self._save_timer is None:
            self._save_timer = QTimer()
            self._save_timer.setSingleShot(True)
            self._save_timer.timeout.connect(self._save)
        self._save_timer.start(delay_ms)

    def flush(self) -> None:
        if self._dirty:
            self._save()

    def add(self, title: str, url: str) -> None:
        if not url or url.startswith(("file://", "about:", "data:", "devtools://")):
            return
        prev_visits = 0
        filtered = []
        for x in self.items:
            if x.get("url") == url:
                prev_visits = int(x.get("visits", 1))
            else:
                filtered.append(x)
        filtered.insert(
            0,
            {
                "title": (title or url).strip(),
                "url": url,
                "visited_at": time.time(),
                "visits": prev_visits + 1,
            },
        )
        self.items = filtered[: self.limit]
        self.schedule_save()

    def remove(self, url: str) -> None:
        self.items = [x for x in self.items if x.get("url") != url]
        self._save()

    def clear(self) -> None:
        self._dirty = False
        if self._save_timer is not None and self._save_timer.isActive():
            self._save_timer.stop()
        self.items.clear()
        if self.path.exists():
            self.path.unlink(missing_ok=True)
        self._sync_siblings(cleared=True)

    def match(self, query: str, limit: int = 4) -> list[dict[str, Any]]:
        q = query.lower().strip()
        if not q:
            return self.items[:limit]
        return [
            x
            for x in self.items
            if q in str(x.get("title", "")).lower() or q in str(x.get("url", "")).lower()
        ][:limit]

    def top_sites(self, limit: int = 6) -> list[dict[str, Any]]:
        seen_hosts: set[str] = set()
        result: list[dict[str, Any]] = []
        ranked = sorted(
            self.items,
            key=lambda x: (int(x.get("visits", 1)), float(x.get("visited_at", 0))),
            reverse=True,
        )
        for item in ranked:
            url = str(item.get("url", ""))
            host = url.split("/")[2] if "://" in url and len(url.split("/")) > 2 else url
            if host and host not in seen_hosts:
                seen_hosts.add(host)
                result.append(item)
            if len(result) >= limit:
                break
        return result


class SuggestWorker(QThread):
    """Fetches live search suggestions asynchronously."""

    results_ready = Signal(str, list)

    def __init__(self, query: str, engine: str = "Google", parent=None):
        super().__init__(parent)
        self.query = query
        self.engine = engine

    def run(self):
        if self.isInterruptionRequested():
            return
        q = self.query.strip()
        if not q:
            return
        suggestions = fetch_search_suggestions(q, engine=self.engine, limit=7)
        if not self.isInterruptionRequested():
            self.results_ready.emit(q, suggestions)
