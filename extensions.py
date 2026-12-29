from dataclasses import dataclass
from pathlib import Path
import threading
from typing import Any, Callable
from urllib.parse import urlparse

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWebEngineCore import (
    QWebEngineProfile,
    QWebEngineScript,
)

import config as app_config

EXTENSIONS_DIR = app_config.DATA_DIR / "extensions"

AD_HOSTS = (
    "doubleclick.net",
    "googlesyndication.com",
    "googleadservices.com",
    "adservice.google.com",
    "pagead2.googlesyndication.com",
    "ads.youtube.com",
    "an.yandex.ru",
    "mc.yandex.ru",
    "adfox.ru",
    "taboola.com",
    "outbrain.com",
    "criteo.com",
    "criteo.net",
    "amazon-adsystem.com",
    "adnxs.com",
    "pubmatic.com",
    "rubiconproject.com",
    "openx.net",
    "scorecardresearch.com",
    "quantserve.com",
    "hotjar.com",
    "mixpanel.com",
    "amplitude.com",
    "segment.io",
    "connect.facebook.net",
    "pixel.facebook.com",
    "analytics.tiktok.com",
    "ads.tiktok.com",
    "ads-twitter.com",
    "static.ads-twitter.com",
    "clarity.ms",
    "moatads.com",
    "zedo.com",
    "adroll.com",
    "casalemedia.com",
    "bidswitch.net",
    "mgid.com",
)


AD_HOSTS_SET = frozenset(AD_HOSTS)


@dataclass
class ExtensionInfo:
    ext_id: str
    name: str
    description: str
    script_path: Path


BUILTIN_EXTENSIONS = {
    "adblock_lite.js": (
        "adblock_lite",
        "AdBlock Shield",
        "Блокирует рекламные/трекерные домены и скрывает баннеры на страницах.",
        """
(function() {
  if (location.protocol === 'file:') return;
  const style = document.createElement('style');
  style.id = 'aveor-adblock-cosmetic';
  style.textContent = `
    .ytp-ad-overlay-container, .ytd-display-ad-renderer,
    ytd-promoted-sparkles-web-renderer, ytd-ad-slot-renderer,
    #masthead-ad, [id^="google_ads_iframe"],
    ins.adsbygoogle[data-ad-status="unfilled"],
    .ad-banner, .sponsored-card { display: none !important; }
  `;
  (document.head || document.documentElement).appendChild(style);
})();
""".strip(),
    ),
    "youtube_enhancer.js": (
        "youtube_enhancer",
        "YouTube Enhancer",
        "Авто-пропуск рекламы и быстрый PiP (Alt+P).",
        """
(function() {
  if (!location.hostname.includes('youtube.com')) return;
  let savedState = null;
  setInterval(() => {
    const skip = document.querySelector('.ytp-skip-ad-button, .ytp-ad-skip-button, .ytp-ad-skip-button-modern');
    if (skip) skip.click();
    const adPlaying = document.querySelector('.ad-showing video');
    if (adPlaying && isFinite(adPlaying.duration) && adPlaying.duration > 0) {
      if (!savedState) {
        savedState = {
          video: adPlaying,
          muted: adPlaying.muted,
          playbackRate: adPlaying.playbackRate,
        };
      }
      adPlaying.muted = true;
      adPlaying.playbackRate = 8.0;
    } else if (savedState) {
      const v = document.querySelector('video') || savedState.video;
      if (v) {
        v.muted = savedState.muted;
        v.playbackRate = savedState.playbackRate;
      }
      savedState = null;
    }
  }, 900);
})();
""".strip(),
    ),
    "force_dark.js": (
        "force_dark",
        "Smart Dark Pages",
        "Умная тёмная тема для светлых сайтов (не инвертирует уже тёмные сайты и медиа).",
        """
(function() {
  if (location.protocol === 'file:') return;
  const applyIfLight = () => {
    const bg = getComputedStyle(document.body || document.documentElement).backgroundColor;
    const m = bg.match(/\\d+/g);
    if (m && m.length >= 3) {
      const lum = (0.299 * +m[0] + 0.587 * +m[1] + 0.114 * +m[2]) / 255;
      const alpha = m.length >= 4 ? +m[3] : 1;
      if (alpha > 0.2 && lum < 0.35) return;
    }
    if (document.getElementById('aveor-force-dark')) return;
    const style = document.createElement('style');
    style.id = 'aveor-force-dark';
    style.textContent = `
      html { filter: invert(0.92) hue-rotate(180deg) !important; background: #101218 !important; }
      img, video, picture, canvas, svg, iframe, [style*="background-image"] {
        filter: invert(1) hue-rotate(180deg) !important;
      }
    `;
    (document.head || document.documentElement).appendChild(style);
  };
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', applyIfLight, { once: true });
  } else {
    applyIfLight();
  }
})();
""".strip(),
    ),
    "pip_shortcut.js": (
        "pip_shortcut",
        "Picture-in-Picture (Alt+P)",
        "Быстрый запуск «Картинка в картинке» для любого видео на странице по Alt+P.",
        """
(function() {
  document.addEventListener('keydown', (e) => {
    if (e.altKey && (e.key === 'p' || e.key === 'P' || e.key === 'з' || e.key === 'З')) {
      const vids = Array.from(document.querySelectorAll('video')).filter(v => v.readyState > 0);
      const vid = vids.find(v => !v.paused) || vids[0];
      if (!vid) return;
      e.preventDefault();
      if (document.pictureInPictureElement) {
        document.exitPictureInPicture().catch(() => {});
      } else if (vid.requestPictureInPicture) {
        vid.requestPictureInPicture().catch(() => {});
      }
    }
  });
})();
""".strip(),
    ),
}


class AdBlockInterceptor(QObject):
    """Network-level ad/tracker blocker with per-site whitelist and thread-safe GUI signal."""

    request_blocked = Signal(str, str)

    def __init__(self, enabled: bool = True, on_blocked: Callable[[str, str], None] | None = None):
        super().__init__()
        self._lock = threading.Lock()
        self.enabled = enabled
        self.whitelist: set[str] = set()
        self.total_blocked = 0
        self.blocked_by_site: dict[str, int] = {}
        self.on_blocked = on_blocked
        if on_blocked is not None:
            self.request_blocked.connect(on_blocked, Qt.ConnectionType.QueuedConnection)

    def set_whitelist(self, domains: list[str]) -> None:
        new_wl = {d.lower().removeprefix("www.") for d in domains if d}
        with self._lock:
            self.whitelist = new_wl

    def _is_whitelisted(self, first_party_host: str) -> bool:
        h = first_party_host.lower().removeprefix("www.")
        with self._lock:
            wl = self.whitelist
        return any(h == w or h.endswith("." + w) for w in wl)

    def _host_matches_ad(self, host: str) -> bool:
        if host in AD_HOSTS_SET:
            return True
        idx = host.find(".")
        while idx != -1:
            if host[idx + 1 :] in AD_HOSTS_SET:
                return True
            idx = host.find(".", idx + 1)
        return False

    def should_block_url(self, request_url: str, first_party_url: str = "") -> bool:
        if not self.enabled:
            return False
        req_host = (urlparse(request_url).hostname or "").lower()
        if not req_host or not self._host_matches_ad(req_host):
            return False
        first_party = (urlparse(first_party_url).hostname or "").lower()
        if first_party and self._is_whitelisted(first_party):
            return False
        site_key = first_party or req_host
        with self._lock:
            self.total_blocked += 1
            self.blocked_by_site[site_key] = self.blocked_by_site.get(site_key, 0) + 1
        try:
            self.request_blocked.emit(site_key, req_host)
        except RuntimeError:
            pass
        return True

    def interceptRequest(self, info: Any):
        req_url = info.requestUrl().toString() if hasattr(info, "requestUrl") else ""
        first_party = info.firstPartyUrl().toString() if hasattr(info, "firstPartyUrl") else ""
        if self.should_block_url(req_url, first_party):
            info.block(True)


class ExtensionManager:
    """Manages built-in and custom .js / .user.js extensions via QWebEngineScript."""

    def __init__(
        self,
        profile: QWebEngineProfile,
        on_blocked: Callable[[str, str], None] | None = None,
        extensions_dir: Path | None = None,
    ):
        self.profile = profile
        self.extensions_dir = extensions_dir or EXTENSIONS_DIR
        self.interceptor = AdBlockInterceptor(enabled=True, on_blocked=on_blocked)
        self.profile.setUrlRequestInterceptor(self.interceptor)

    def _ensure_builtins(self, refresh: bool = False):
        self.extensions_dir.mkdir(parents=True, exist_ok=True)

    def list_extensions(self) -> list[ExtensionInfo]:
        result: list[ExtensionInfo] = []
        builtin_by_id: dict[str, str] = {}
        for fname, (ext_id, name, desc, _code) in BUILTIN_EXTENSIONS.items():
            builtin_by_id[ext_id] = fname
            result.append(ExtensionInfo(ext_id, name, desc, self.extensions_dir / fname))
        if self.extensions_dir.exists():
            builtin_names = {k.lower() for k in BUILTIN_EXTENSIONS}
            for path in sorted(self.extensions_dir.glob("*.js")):
                if path.name.lower() in builtin_names:
                    continue
                ext_id = path.stem.replace(".user", "")
                name = ext_id.replace("_", " ").title()
                desc = f"Пользовательский скрипт ({path.name})"
                result.append(ExtensionInfo(ext_id, name, desc, path))
        return result

    def apply(self, enabled_ids: list[str], whitelist: list[str] | None = None):
        self.interceptor.enabled = "adblock_lite" in enabled_ids
        if whitelist is not None:
            self.interceptor.set_whitelist(whitelist)
        scripts = self.profile.scripts()
        scripts.clear()
        builtin_code_by_id = {ext_id: code for ext_id, _name, _desc, code in BUILTIN_EXTENSIONS.values()}
        for ext in self.list_extensions():
            if ext.ext_id not in enabled_ids:
                continue
            code = builtin_code_by_id.get(ext.ext_id)
            if code is None:
                try:
                    code = ext.script_path.read_text(encoding="utf-8")
                except OSError:
                    continue
            script = QWebEngineScript()
            script.setName(ext.ext_id)
            script.setSourceCode(code)
            script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
            script.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld)
            script.setRunsOnSubFrames(False)
            scripts.insert(script)
