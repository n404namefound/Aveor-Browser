"""Встроенный быстрый поисковик Zenit для браузера Aveor."""
import ast
from concurrent.futures import ThreadPoolExecutor
import html
import json
import math
import operator
import re
import urllib.request
import defusedxml.ElementTree as ET
from typing import Any
from urllib.parse import quote_plus

import config as app_config
from theme import build_m3_palette

_TAG_RE = re.compile(r"<[^>]+>")
_HEX_COLOR_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_MATH_FUNCS = {
    "sqrt": math.sqrt,
    "abs": abs,
    "round": round,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "pow": pow,
}
_MATH_CONSTS = {"pi": math.pi, "e": math.e}


def _eval_node(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.Name) and node.id in _MATH_CONSTS:
        return _MATH_CONSTS[node.id]
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_node(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 500:
            raise ValueError("Exponent too large")
        res = _BIN_OPS[type(node.op)](left, right)
        if not math.isfinite(res):
            raise ValueError("Non-finite")
        return res
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _MATH_FUNCS:
        if node.keywords or len(node.args) > 2:
            raise ValueError("Invalid args")
        args = [_eval_node(a) for a in node.args]
        res = float(_MATH_FUNCS[node.func.id](*args))
        if not math.isfinite(res):
            raise ValueError("Non-finite")
        return res
    raise ValueError("Unsupported expression")


def try_eval_math(query: str) -> str | None:
    """Safely evaluate simple arithmetic expressions without eval()."""
    q = query.strip().rstrip("=").strip()
    if not q or len(q) > 80:
        return None
    normalized = re.sub(r"(?<=\d),(?=\d)", ".", q).replace("×", "*").replace("÷", "/")
    if not re.search(r"[+\-*/%^()]|\bsqrt\b|\bsin\b|\bcos\b|\blog\b", normalized):
        return None
    if normalized.replace(".", "", 1).isdigit():
        return None
    try:
        tree = ast.parse(normalized, mode="eval")
        val = _eval_node(tree)
    except Exception:
        return None
    if abs(val - round(val)) < 1e-11:
        return str(int(round(val)))
    return f"{val:.8g}"


def try_parse_color(query: str) -> dict[str, str] | None:
    q = query.strip()
    if not _HEX_COLOR_RE.match(q):
        return None
    h = q.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return {"hex": f"#{h.lower()}", "rgb": f"rgb({r}, {g}, {b})"}


def zenit_backend_url(query: str, backend: str) -> str | None:
    """Return external SERP URL for live web backends, or None for local search.html."""
    enc = quote_plus(query.strip())
    if backend in ("auto", "google"):
        return f"https://www.google.com/search?q={enc}"
    if backend == "duckduckgo":
        return f"https://duckduckgo.com/?q={enc}"
    return None


def _clean_text(raw: str) -> str:
    return " ".join(_TAG_RE.sub("", html.unescape(raw or "")).split())


def _fetch_bytes(url: str, timeout: float = 3.0) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AveorBrowser/1.0 (+https://aveor.local)"},
    )
    with app_config.urlopen_with_proxy(req, timeout=timeout) as resp:
        return resp.read()


def _fetch_json(url: str, timeout: float = 3.0) -> Any:
    return json.loads(_fetch_bytes(url, timeout=timeout).decode("utf-8", "ignore"))


def _fetch_bing_rss(query: str, limit: int = 8) -> list[dict[str, str]]:
    url = f"https://www.bing.com/search?q={quote_plus(query)}&format=rss"
    xml_bytes = _fetch_bytes(url, timeout=3.0)
    root = ET.fromstring(xml_bytes)
    items: list[dict[str, str]] = []
    for node in root.findall("./channel/item")[:limit]:
        title = _clean_text(node.findtext("title") or "")
        link = (node.findtext("link") or "").strip()
        desc = _clean_text(node.findtext("description") or "")
        if title and link.startswith(("http://", "https://")):
            items.append(
                {
                    "title": title,
                    "url": link,
                    "snippet": desc or link,
                    "source": "Веб-поиск Zenit",
                }
            )
    return items


def _fetch_wikipedia(query: str, lang: str = "ru", limit: int = 6) -> list[dict[str, str]]:
    url = (
        f"https://{lang}.wikipedia.org/w/api.php?"
        f"action=query&list=search&srsearch={quote_plus(query)}&utf8=1&format=json&srlimit={limit}"
    )
    data = _fetch_json(url)
    items = []
    for row in data.get("query", {}).get("search", []):
        title = str(row.get("title", "")).strip()
        curid = row.get("pageid")
        snippet = _clean_text(row.get("snippet", ""))
        if not title or not curid:
            continue
        items.append(
            {
                "title": title,
                "url": f"https://{lang}.wikipedia.org/?curid={curid}",
                "snippet": snippet or "Статья в Википедии",
                "source": f"Википедия ({lang.upper()})",
            }
        )
    return items


def _fetch_duckduckgo_ia(query: str) -> dict[str, Any]:
    url = f"https://api.duckduckgo.com/?q={quote_plus(query)}&format=json&no_html=1&skip_disambig=1"
    data = _fetch_json(url)
    abstract = str(data.get("AbstractText") or "").strip()
    heading = str(data.get("Heading") or "").strip()
    abs_url = str(data.get("AbstractURL") or "").strip()
    abs_src = str(data.get("AbstractSource") or "Справка").strip()
    related: list[dict[str, str]] = []
    for topic in data.get("RelatedTopics", [])[:6]:
        if isinstance(topic, dict) and topic.get("Text") and topic.get("FirstURL"):
            txt = str(topic["Text"])
            title = txt.split(" - ", 1)[0][:80]
            related.append(
                {
                    "title": title,
                    "url": str(topic["FirstURL"]),
                    "snippet": txt,
                    "source": "Zenit Индекс",
                }
            )
    return {
        "heading": heading,
        "abstract": abstract,
        "url": abs_url,
        "source": abs_src,
        "related": related,
    }


def build_local_payload(
    query: str,
    bookmarks: list[dict[str, str]] | None = None,
    history_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    q = query.strip()
    ql = q.lower()
    local_matches: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    for bm in bookmarks or []:
        t = str(bm.get("title", ""))
        u = str(bm.get("url", ""))
        if u and (ql in t.lower() or ql in u.lower()) and u not in seen_urls:
            seen_urls.add(u)
            local_matches.append({"kind": "Закладка", "title": t or u, "url": u})

    for h in history_items or []:
        t = str(h.get("title", ""))
        u = str(h.get("url", ""))
        if u and (ql in t.lower() or ql in u.lower()) and u not in seen_urls:
            seen_urls.add(u)
            local_matches.append({"kind": "История", "title": t or u, "url": u})
            if len(local_matches) >= 5:
                break

    enc = quote_plus(q)
    return {
        "query": q,
        "math": try_eval_math(q),
        "color": try_parse_color(q),
        "local": local_matches,
        "engines": [
            {"name": "Google", "url": f"https://www.google.com/search?q={enc}"},
            {"name": "DuckDuckGo", "url": f"https://duckduckgo.com/?q={enc}"},
            {"name": "GitHub", "url": f"https://github.com/search?q={enc}"},
            {"name": "YouTube", "url": f"https://www.youtube.com/results?search_query={enc}"},
        ],
    }


def fetch_zenit_web_results(query: str) -> dict[str, Any]:
    """Fetch public un-gated web/knowledge results for local Zenit summary page."""
    q = query.strip()
    if not q:
        return {"card": None, "results": []}

    results: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    card: dict[str, str] | None = None

    def _safe_bing() -> list[dict[str, str]]:
        try:
            return _fetch_bing_rss(q, limit=6)
        except Exception:
            return []

    def _safe_ddg() -> dict[str, Any]:
        try:
            return _fetch_duckduckgo_ia(q)
        except Exception:
            return {}

    def _safe_wiki(lang: str) -> list[dict[str, str]]:
        try:
            return _fetch_wikipedia(q, lang=lang, limit=6)
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=4) as pool:
        f_bing = pool.submit(_safe_bing)
        f_ddg = pool.submit(_safe_ddg)
        f_wiki_ru = pool.submit(_safe_wiki, "ru")
        f_wiki_en = pool.submit(_safe_wiki, "en")

        for item in f_bing.result():
            if item["url"] not in seen_urls:
                seen_urls.add(item["url"])
                results.append(item)

        ddg = f_ddg.result()
        if ddg.get("abstract"):
            card = {
                "title": ddg["heading"] or q,
                "text": ddg["abstract"],
                "url": ddg.get("url", ""),
                "source": ddg.get("source", "Справка"),
            }
        for item in ddg.get("related", []):
            if item["url"] not in seen_urls:
                seen_urls.add(item["url"])
                results.append(item)

        for wiki in (f_wiki_ru.result(), f_wiki_en.result()):
            for item in wiki:
                if item["url"] not in seen_urls:
                    seen_urls.add(item["url"])
                    results.append(item)
            if wiki and card is None:
                card = {
                    "title": wiki[0]["title"],
                    "text": wiki[0]["snippet"],
                    "url": wiki[0]["url"],
                    "source": wiki[0]["source"],
                }
            if len(results) >= 8:
                break

    return {"card": card, "results": results[:12]}


def build_zenit_overlay_js(
    query: str,
    mode: str,
    accent: str,
    local_payload: dict[str, Any],
) -> str:
    """Build CSP-safe isolated-world JS inserting compact Zenit header ribbon & tab title."""
    cfg = json.dumps(
        {
            "query": query,
            "mode": mode,
            "accent": accent,
            "math": local_payload.get("math"),
            "color": local_payload.get("color"),
            "local": (local_payload.get("local") or [])[:3],
            "engines": (local_payload.get("engines") or [])[:4],
        },
        ensure_ascii=False,
    )
    return f"""
(() => {{
  const data = {cfg};
  if (location.pathname.includes('showcaptcha') || location.hostname.includes('showcaptcha')) {{
    return false;
  }}
  document.title = data.query + ' — Zenit';
  const existing = document.getElementById('aveor-zenit-bar');
  if (existing) existing.remove();
  if (!document.body) return false;

  const dark = data.mode !== 'light';
  const bar = document.createElement('div');
  bar.id = 'aveor-zenit-bar';
  bar.style.cssText = [
    'position:fixed', 'right:18px', 'bottom:16px', 'z-index:2147483640',
    'max-width:calc(100vw - 36px)',
    'display:flex', 'flex-wrap:wrap', 'align-items:center', 'gap:8px',
    'padding:7px 14px',
    'border-radius:999px',
    'font-family:"Google Sans","Segoe UI",system-ui,sans-serif',
    'font-size:12px',
    'background:' + (dark ? 'rgba(23,23,25,0.94)' : 'rgba(248,249,252,0.95)'),
    'color:' + (dark ? '#f1f0f3' : '#141720'),
    'border:1px solid ' + (dark ? '#53535b' : '#c6cede'),
    'box-shadow:0 10px 28px rgba(0,0,0,0.34)',
    'backdrop-filter:blur(10px)'
  ].join(';');

  const brand = document.createElement('span');
  brand.style.cssText = 'display:inline-flex;align-items:center;gap:6px;font-weight:700;margin-right:4px;';
  const dot = document.createElement('span');
  dot.textContent = '✦';
  dot.style.cssText = 'width:20px;height:20px;border-radius:7px;display:inline-flex;align-items:center;justify-content:center;background:' + data.accent + ';color:' + (dark ? '#29203a' : '#ffffff') + ';';
  const titleTxt = document.createElement('span');
  titleTxt.textContent = 'Zenit';
  brand.appendChild(dot);
  brand.appendChild(titleTxt);
  bar.appendChild(brand);

  if (data.math) {{
    const chip = document.createElement('span');
    chip.textContent = '= ' + data.math;
    chip.style.cssText = 'padding:4px 10px;border-radius:999px;font-weight:700;background:' + (dark ? '#343043' : '#e8e2fa') + ';color:' + (dark ? data.accent : '#29203a') + ';';
    bar.appendChild(chip);
  }}

  if (data.color) {{
    const chip = document.createElement('span');
    chip.style.cssText = 'display:inline-flex;align-items:center;gap:6px;padding:3px 10px;border-radius:999px;border:1px solid ' + (dark ? '#343439' : '#cfd5e4') + ';';
    const sw = document.createElement('span');
    sw.style.cssText = 'width:12px;height:12px;border-radius:4px;background:' + data.color.hex + ';';
    const lbl = document.createElement('span');
    lbl.textContent = data.color.hex + ' • ' + data.color.rgb;
    chip.appendChild(sw);
    chip.appendChild(lbl);
    bar.appendChild(chip);
  }}

  for (const loc of (data.local || [])) {{
    const a = document.createElement('a');
    a.href = loc.url;
    a.textContent = loc.kind + ': ' + (loc.title || loc.url).slice(0, 26);
    a.style.cssText = 'padding:4px 10px;border-radius:999px;text-decoration:none;background:' + (dark ? '#202023' : '#ffffff') + ';color:' + (dark ? data.accent : '#3b2d7a') + ';border:1px solid ' + (dark ? '#343439' : '#d8deec') + ';';
    bar.appendChild(a);
  }}

  const spacer = document.createElement('span');
  spacer.style.flex = '1';
  bar.appendChild(spacer);

  for (const eng of (data.engines || [])) {{
    const a = document.createElement('a');
    a.href = eng.url;
    a.textContent = eng.name;
    a.style.cssText = 'padding:4px 10px;border-radius:999px;text-decoration:none;color:' + (dark ? '#bab9c2' : '#4a5063') + ';background:' + (dark ? '#202023' : '#ffffff') + ';border:1px solid ' + (dark ? '#343439' : '#d8deec') + ';';
    bar.appendChild(a);
  }}

  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.textContent = '×';
  closeBtn.style.cssText = 'border:none;background:transparent;color:inherit;font-size:15px;cursor:pointer;padding:0 4px;opacity:0.75;';
  closeBtn.onclick = () => bar.remove();
  bar.appendChild(closeBtn);

  document.body.prepend(bar);
  return true;
}})();
"""


def build_zenit_google_page_js(
    query: str,
    mode: str,
    accent: str,
    local_payload: dict[str, Any],
) -> str:
    """Build CSP-safe isolated-world Zenit Search page powered by live Google answers."""
    is_dark = mode != "light"
    pal = build_m3_palette(mode, accent)
    palette = (
        {
            "bg": "#171719",
            "shell": "#111113",
            "surface": "#202023",
            "elevated": "#2c2c31",
            "border": "#343439",
            "borderStrong": "#53535b",
            "text": "#f1f0f3",
            "muted": "#bab9c2",
            "accent": accent,
            "onAccent": pal["on_primary"],
            "accentSoft": "#343043" if accent.lower() == "#d8c8fa" else pal["primary_container"],
        }
        if is_dark
        else {
            "bg": "#f8f9fc",
            "shell": "#eef1f7",
            "surface": "#ffffff",
            "elevated": "#eef1f7",
            "border": "#dde2ee",
            "borderStrong": "#b8c0d4",
            "text": "#141720",
            "muted": "#52586a",
            "accent": accent,
            "onAccent": pal["on_primary"],
            "accentSoft": pal["primary_container"],
        }
    )
    cfg = json.dumps(
        {
            "query": query,
            "mode": mode,
            "palette": palette,
            "math": local_payload.get("math"),
            "color": local_payload.get("color"),
            "local": (local_payload.get("local") or [])[:4],
            "engines": [
                e for e in (local_payload.get("engines") or []) if e.get("name") != "Google"
            ][:4],
        },
        ensure_ascii=False,
    )
    return f"""
(() => {{
  const data = {cfg};
  if (
    location.pathname.includes('/sorry')
    || location.hostname.includes('showcaptcha')
    || document.getElementById('captcha-form')
    || !location.pathname.startsWith('/search')
  ) {{
    document.documentElement.removeAttribute('data-zenit-cards');
    const s = document.getElementById('aveor-zenit-google-style');
    if (s) s.remove();
    const pg = document.getElementById('aveor-zenit-page');
    if (pg) pg.remove();
    return false;
  }}

  const sp = new URLSearchParams(location.search);
  const liveQuery = (data.query || sp.get('q') || '').trim();
  if (liveQuery) {{
    document.title = liveQuery + ' — Zenit';
  }}

  const tbm = sp.get('tbm') || '';
  const udm = sp.get('udm') || '';
  const isVisualTab = ['isch', 'vid', 'shop', 'bks'].includes(tbm) || ['2', '7', '28', '36'].includes(udm);
  const p = data.palette;

  const cssText = `
    :root {{
      --zg-bg: ${{p.bg}};
      --zg-shell: ${{p.shell}};
      --zg-surface: ${{p.surface}};
      --zg-elevated: ${{p.elevated}};
      --zg-border: ${{p.border}};
      --zg-border-strong: ${{p.borderStrong}};
      --zg-text: ${{p.text}};
      --zg-muted: ${{p.muted}};
      --zg-accent: ${{p.accent}};
      --zg-on-accent: ${{p.onAccent}};
      --zg-accent-soft: ${{p.accentSoft}};
    }}
    html, body {{
      background: var(--zg-bg) !important;
      color: var(--zg-text) !important;
      font-family: "Manrope", "Google Sans", "Segoe UI", system-ui, sans-serif !important;
      margin: 0 !important;
      padding: 0 !important;
    }}
    #searchform, #sfcnt, .sfbg, header[role="banner"], #tads, #bottomads,
    [data-text-ad], #footcnt, #fbar, #promo, .FgNLpb,
    .LoygGf, .xrOgrb, .wYq63b, .X1pLC, .Lrx7Fc, .V4YGke, .ldelsc, [data-zenit-hidden="1"] {{
      display: none !important;
    }}
    html[data-zenit-cards="1"] body > :not(#aveor-zenit-page),
    html[data-zenit-cards="1"] #main,
    html[data-zenit-cards="1"] #cnt,
    html[data-zenit-cards="1"] #top_nav,
    html[data-zenit-cards="1"] #rcnt,
    html[data-zenit-cards="1"] #easter {{
      display: none !important;
    }}
    html[data-zenit-cards="0"] #main,
    html[data-zenit-cards="0"] #cnt,
    html[data-zenit-cards="0"] #rcnt,
    html[data-zenit-cards="0"] #center_col,
    html[data-zenit-cards="0"] #top_nav {{
      background: transparent !important;
      margin-left: 0 !important;
      padding-left: 0 !important;
    }}
    html[data-zenit-cards="0"] #rcnt {{
      max-width: 1120px !important;
      margin: 16px auto !important;
      padding: 0 20px !important;
    }}
    #aveor-zenit-page {{
      min-height: 100vh;
      background: var(--zg-bg);
      color: var(--zg-text);
      font-family: "Manrope", "Google Sans", "Segoe UI", system-ui, sans-serif;
    }}
    #aveor-zenit-page * {{
      box-sizing: border-box;
    }}
    #aveor-zenit-google-header {{
      background: var(--zg-shell);
      border-bottom: 1px solid var(--zg-border);
      padding: 16px 24px 14px 24px;
    }}
    .zg-inner {{
      max-width: 960px;
      margin: 0 auto;
      display: flex;
      flex-direction: column;
      gap: 11px;
    }}
    .zg-row {{
      display: flex;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }}
    .zg-brand {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      font-weight: 700;
      font-size: 16px;
      color: var(--zg-text);
      white-space: nowrap;
    }}
    .zg-dot {{
      width: 28px;
      height: 28px;
      border-radius: 10px;
      background: var(--zg-accent);
      color: var(--zg-on-accent);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      font-size: 14px;
      font-weight: 800;
    }}
    .zg-sub {{
      font-size: 11px;
      font-weight: 600;
      padding: 3px 9px;
      border-radius: 999px;
      background: var(--zg-accent-soft);
      color: var(--zg-accent);
      border: 1px solid var(--zg-border);
    }}
    .zg-pill {{
      flex: 1;
      min-width: 240px;
      display: flex;
      align-items: center;
      gap: 8px;
      height: 44px;
      padding: 0 6px 0 16px;
      border-radius: 22px;
      background: var(--zg-surface);
      border: 1px solid var(--zg-border-strong);
    }}
    .zg-pill:focus-within {{
      border-color: var(--zg-accent);
    }}
    .zg-input {{
      flex: 1;
      border: none !important;
      outline: none !important;
      background: transparent !important;
      color: var(--zg-text) !important;
      font-size: 14px !important;
      font-family: inherit !important;
    }}
    .zg-btn {{
      height: 32px;
      padding: 0 18px;
      border-radius: 16px;
      border: none;
      cursor: pointer;
      font-weight: 700;
      font-size: 13px;
      background: var(--zg-accent);
      color: var(--zg-on-accent);
    }}
    .zg-toggle {{
      height: 32px;
      padding: 0 12px;
      border-radius: 16px;
      border: 1px solid var(--zg-border);
      background: var(--zg-surface);
      color: var(--zg-muted);
      cursor: pointer;
      font-size: 12px;
      font-weight: 500;
      white-space: nowrap;
    }}
    .zg-toggle:hover {{
      color: var(--zg-text);
      border-color: var(--zg-border-strong);
    }}
    .zg-chips {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 7px;
    }}
    .zg-chip {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 5px 12px;
      border-radius: 999px;
      font-size: 12px;
      text-decoration: none;
      background: var(--zg-surface);
      color: var(--zg-muted);
      border: 1px solid var(--zg-border);
    }}
    .zg-chip:hover {{
      color: var(--zg-text);
      border-color: var(--zg-border-strong);
    }}
    .zg-chip.active {{
      background: var(--zg-accent-soft);
      color: var(--zg-accent);
      border-color: var(--zg-accent);
      font-weight: 600;
    }}
    .zg-body {{
      max-width: 960px;
      margin: 0 auto;
      padding: 18px 24px 48px 24px;
      display: flex;
      flex-direction: column;
      gap: 12px;
    }}
    .zg-instant {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
    }}
    .zg-card {{
      padding: 14px 18px;
      border-radius: 20px;
      background: var(--zg-surface);
      border: 1px solid var(--zg-border-strong);
      color: var(--zg-text);
    }}
    .zg-card-label {{
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.4px;
      text-transform: uppercase;
      color: var(--zg-accent);
      margin-bottom: 6px;
    }}
    .zg-card-main {{
      font-size: 15px;
      line-height: 1.55;
      color: var(--zg-text);
      white-space: pre-line;
    }}
    .zg-result {{
      display: flex;
      flex-direction: column;
      gap: 5px;
      padding: 15px 18px;
      border-radius: 18px;
      background: var(--zg-surface);
      border: 1px solid var(--zg-border);
      transition: background 0.14s, border-color 0.14s;
    }}
    .zg-result:hover {{
      background: var(--zg-elevated);
      border-color: var(--zg-border-strong);
    }}
    .zg-host {{
      font-size: 12px;
      color: var(--zg-muted);
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }}
    .zg-title {{
      font-size: 16px;
      font-weight: 600;
      color: var(--zg-accent);
      text-decoration: none;
      line-height: 1.35;
    }}
    .zg-title:hover {{
      text-decoration: underline;
    }}
    .zg-snip {{
      font-size: 13px;
      line-height: 1.5;
      color: var(--zg-muted);
    }}
    .zg-pager {{
      display: flex;
      gap: 10px;
      padding-top: 6px;
    }}
    .zg-note {{
      padding: 14px 16px;
      font-size: 13px;
      color: var(--zg-muted);
    }}
  `;

  let styleEl = document.getElementById('aveor-zenit-google-style');
  if (!styleEl) {{
    styleEl = document.createElement('style');
    styleEl.id = 'aveor-zenit-google-style';
    (document.head || document.documentElement).appendChild(styleEl);
  }}
  if (styleEl.textContent !== cssText) {{
    styleEl.textContent = cssText;
  }}

  if (!document.body) return true;

  function cleanNodeText(el) {{
    if (!el) return '';
    const clone = el.cloneNode(true);
    clone.querySelectorAll('script, style, noscript, svg, template, button').forEach(n => n.remove());
    clone.querySelectorAll('p, li, div, h1, h2, h3, h4, br').forEach(n => n.appendChild(document.createTextNode(' ')));
    return (clone.innerText || clone.textContent || '')
      .replace(/[ \\t\\r\\n]+/g, ' ')
      .trim();
  }}

  function looksLikeCode(txt) {{
    return /^(?:\\(function|function\\s*\\(|var\\s+|let\\s+|const\\s+|window\\.|google\\.|\\/\\*)/.test((txt || '').trim());
  }}

  function cleanHostLabel(href, rawCite) {{
    const c = (rawCite || '').trim().split('›')[0].trim();
    if (c && !c.includes('/goto?') && !c.includes('googleusercontent.com')) {{
      return rawCite.trim().replace(/\\s+/g, ' ');
    }}
    try {{
      const u = new URL(href);
      if (u.hostname.endsWith('google.com') && u.pathname === '/goto') {{
        return 'Ответ Google';
      }}
      return u.hostname.replace(/^www\\./, '');
    }} catch (e) {{
      return '';
    }}
  }}

  function extractGoogleAnswers() {{
    const skipHeads = new Set([
      'ai mode replied:', 'people also ask', 'related searches', 'videos',
      'images', 'short videos', 'news', 'люди также спрашивают', 'похожие запросы',
      'видео', 'картинки', 'новости', 'короткие видео', 'more results', 'ещё результаты'
    ]);
    const items = [];
    const seen = new Set();

    let calcText = '';
    const cwos = document.getElementById('cwos');
    if (cwos && cwos.textContent.trim()) {{
      calcText = cwos.textContent.trim();
    }}

    let summaryText = '';
    const aiBlocks = document.querySelectorAll('[data-attrid="wa:/description"], .V3FYCf, .Fzsovc, .LT6XE');
    for (const ab of aiBlocks) {{
      const txt = cleanNodeText(ab);
      if (txt && txt.length > 24 && !txt.startsWith('Ask anything') && !looksLikeCode(txt)) {{
        summaryText = txt.replace(/^(?:AI Overview\\s*)?(?:AI Mode replied:\\s*)?/i, '').replace(/\\s*Ask anything.*$/is, '').trim().slice(0, 420);
        break;
      }}
    }}

    let headings = Array.from(document.querySelectorAll('#rso h3, #search h3, #botstuff h3, main h3'));
    if (!headings.length) {{
      headings = Array.from(
        document.querySelectorAll(
          '#rso a[href^="http"] [role="heading"], #search a[href^="http"] [role="heading"], main a[href^="http"] [role="heading"], main [role="heading"]'
        )
      );
    }}
    if (!headings.length) {{
      const linkBlocks = document.querySelectorAll('#rso a[href^="http"], #search a[href^="http"], main a[href^="http"]');
      for (const a of linkBlocks) {{
        try {{
          const u = new URL(a.href);
          if (u.hostname.endsWith('google.com') && u.pathname.startsWith('/search')) continue;
        }} catch (_e) {{ continue; }}
        const title = cleanNodeText(a);
        if (!title || title.length < 6 || looksLikeCode(title) || skipHeads.has(title.toLowerCase())) continue;
        if (seen.has(title + '|' + a.href)) continue;
        seen.add(title + '|' + a.href);
        const box = a.closest('.MjjYud, .g, [data-hveid], [data-rpos], article, section') || a.parentElement;
        const citeEl = box ? box.querySelector('cite') : null;
        const hostLabel = cleanHostLabel(a.href, cleanNodeText(citeEl));
        let snip = '';
        if (box) {{
          for (const el of box.querySelectorAll('.VwiC3b, [data-sncf], .IsZvec, p, span')) {{
            const t = cleanNodeText(el);
            if (t.length > 24 && !t.includes(title) && !looksLikeCode(t)) {{ snip = t.slice(0, 240); break; }}
          }}
        }}
        items.push({{ title, url: a.href, host: hostLabel, snip }});
        if (items.length >= 16) break;
      }}
    }}
    for (const h3 of headings) {{
      const title = cleanNodeText(h3);
      if (!title || looksLikeCode(title)) continue;
      if (skipHeads.has(title.toLowerCase())) {{
        if (!summaryText && title.toLowerCase() === 'ai mode replied:') {{
          const box = h3.closest('.MjjYud, .g, [data-hveid]') || h3.parentElement?.parentElement;
          if (box) {{
            const rawTxt = cleanNodeText(box).replace(title, '').trim();
            const cleaned = rawTxt.replace(/Tell me what you're looking for.*$/is, '').trim();
            if (cleaned.length > 24 && !looksLikeCode(cleaned)) summaryText = cleaned.slice(0, 420);
          }}
        }}
        continue;
      }}
      const a = h3.closest('a') || h3.parentElement?.querySelector('a') || h3.closest('.MjjYud, .g, [data-hveid], article')?.querySelector('a[href^="http"]');
      if (!a || !a.href || !a.href.startsWith('http')) continue;
      if (seen.has(title + '|' + a.href)) continue;
      seen.add(title + '|' + a.href);

      const box = h3.closest('.MjjYud, .g, [data-hveid], [data-rpos]') || h3.parentElement?.parentElement;
      const citeEl = box ? box.querySelector('cite') : null;
      const citeTxt = cleanNodeText(citeEl);
      const hostLabel = cleanHostLabel(a.href, citeTxt);

      let snip = '';
      if (box) {{
        const candEls = box.querySelectorAll('.VwiC3b, [data-sncf], .IsZvec, .lEBKkf, .ITZIwc');
        for (const el of candEls) {{
          const t = cleanNodeText(el);
          if (t && !t.includes(title) && t.length > 15 && !looksLikeCode(t)) {{
            snip = t;
            break;
          }}
        }}
        if (!snip) {{
          for (const spEl of box.querySelectorAll('span')) {{
            const t = cleanNodeText(spEl);
            if (t.length > 40 && !t.includes(title) && !looksLikeCode(t) && (!citeTxt || !t.includes(citeTxt))) {{
              snip = t;
              break;
            }}
          }}
        }}
      }}
      if (snip.length > 240) snip = snip.slice(0, 237) + '…';
      items.push({{ title, url: a.href, host: hostLabel, snip }});
      if (items.length >= 16) break;
    }}

    const prevEl = document.getElementById('pnprev');
    const nextEl = document.getElementById('pnnext');
    return {{
      items,
      calcText,
      summaryText,
      prevUrl: prevEl ? prevEl.href : '',
      nextUrl: nextEl ? nextEl.href : '',
    }};
  }}

  function renderZenitPage(forceRedraw) {{
    const g = extractGoogleAnswers();
    const forceRaw = !!window.__AVEOR_ZENIT_FORCE_RAW__ || isVisualTab;
    const useCards = !forceRaw && (g.items.length > 0 || document.readyState !== 'complete');
    document.documentElement.setAttribute('data-zenit-cards', useCards ? '1' : '0');

    const sig = JSON.stringify({{
      q: liveQuery,
      u: useCards,
      f: forceRaw,
      c: g.calcText,
      s: g.summaryText,
      p: g.prevUrl,
      n: g.nextUrl,
      it: g.items.map(x => [x.title, x.url, x.snip]),
    }});
    if (!forceRedraw && window.__AVEOR_ZENIT_RENDER_SIG__ === sig && document.getElementById('aveor-zenit-page')) {{
      return;
    }}
    window.__AVEOR_ZENIT_RENDER_SIG__ = sig;

    let page = document.getElementById('aveor-zenit-page');
    if (!page) {{
      page = document.createElement('div');
      page.id = 'aveor-zenit-page';
      document.body.prepend(page);
    }}

    let header = document.getElementById('aveor-zenit-google-header');
    let preservedVal = null;
    let wasFocused = false;
    const oldInp = document.getElementById('aveor-zenit-search-input');
    if (oldInp && document.activeElement === oldInp) {{
      wasFocused = true;
      preservedVal = oldInp.value;
    }}

    while (page.firstChild) page.removeChild(page.firstChild);

    header = document.createElement('header');
    header.id = 'aveor-zenit-google-header';
    const inner = document.createElement('div');
    inner.className = 'zg-inner';

    const row = document.createElement('div');
    row.className = 'zg-row';
    const brand = document.createElement('div');
    brand.className = 'zg-brand';
    const dot = document.createElement('span');
    dot.className = 'zg-dot';
    dot.textContent = '✦';
    const bTxt = document.createElement('span');
    bTxt.textContent = 'Zenit';
    const sub = document.createElement('span');
    sub.className = 'zg-sub';
    sub.textContent = 'Ответы Google';
    brand.appendChild(dot);
    brand.appendChild(bTxt);
    brand.appendChild(sub);
    row.appendChild(brand);

    const form = document.createElement('form');
    form.id = 'aveor-zenit-search-form';
    form.className = 'zg-pill';
    const inp = document.createElement('input');
    inp.id = 'aveor-zenit-search-input';
    inp.className = 'zg-input';
    inp.type = 'text';
    inp.autocomplete = 'off';
    inp.placeholder = 'Поиск в Zenit через Google…';
    inp.value = preservedVal !== null ? preservedVal : liveQuery;
    const btn = document.createElement('button');
    btn.className = 'zg-btn';
    btn.type = 'submit';
    btn.textContent = 'Найти';
    form.appendChild(inp);
    form.appendChild(btn);
    form.addEventListener('submit', (e) => {{
      e.preventDefault();
      const q = inp.value.trim();
      if (!q) return;
      location.href = 'https://www.google.com/search?q=' + encodeURIComponent(q);
    }});
    row.appendChild(form);

    if (!isVisualTab) {{
      const tog = document.createElement('button');
      tog.type = 'button';
      tog.className = 'zg-toggle';
      tog.textContent = useCards ? 'Оригинал Google' : 'Вид Zenit';
      tog.onclick = () => {{
        window.__AVEOR_ZENIT_FORCE_RAW__ = !window.__AVEOR_ZENIT_FORCE_RAW__;
        renderZenitPage(true);
      }};
      row.appendChild(tog);
    }}
    inner.appendChild(row);

    const chips = document.createElement('div');
    chips.className = 'zg-chips';
    const encQ = encodeURIComponent(liveQuery);
    const tabs = [
      {{ label: 'Все', url: 'https://www.google.com/search?q=' + encQ, active: !tbm && !isVisualTab }},
      {{ label: 'Картинки', url: 'https://www.google.com/search?q=' + encQ + '&tbm=isch', active: tbm === 'isch' || udm === '2' }},
      {{ label: 'Видео', url: 'https://www.google.com/search?q=' + encQ + '&tbm=vid', active: tbm === 'vid' || udm === '7' }},
      {{ label: 'Новости', url: 'https://www.google.com/search?q=' + encQ + '&tbm=nws', active: tbm === 'nws' }},
    ];
    for (const tb of tabs) {{
      const a = document.createElement('a');
      a.className = 'zg-chip' + (tb.active ? ' active' : '');
      a.href = tb.url;
      a.textContent = tb.label;
      chips.appendChild(a);
    }}
    for (const eng of (data.engines || [])) {{
      const a = document.createElement('a');
      a.className = 'zg-chip';
      a.href = eng.url;
      a.textContent = eng.name;
      chips.appendChild(a);
    }}
    inner.appendChild(chips);
    header.appendChild(inner);
    page.appendChild(header);

    if (!useCards) {{
      page.style.minHeight = 'auto';
      if (wasFocused) inp.focus();
      return;
    }}
    page.style.minHeight = '100vh';

    const body = document.createElement('main');
    body.className = 'zg-body';

    if (data.math || data.color || (data.local && data.local.length)) {{
      const inst = document.createElement('div');
      inst.className = 'zg-instant';
      if (data.math) {{
        const mc = document.createElement('div');
        mc.className = 'zg-card';
        const lb = document.createElement('div');
        lb.className = 'zg-card-label';
        lb.textContent = 'Калькулятор Zenit';
        const vl = document.createElement('div');
        vl.className = 'zg-card-main';
        vl.textContent = '= ' + data.math;
        mc.appendChild(lb);
        mc.appendChild(vl);
        inst.appendChild(mc);
      }}
      if (data.color) {{
        const cc = document.createElement('div');
        cc.className = 'zg-card';
        cc.style.display = 'inline-flex';
        cc.style.alignItems = 'center';
        cc.style.gap = '10px';
        const sw = document.createElement('span');
        sw.style.cssText = 'width:18px;height:18px;border-radius:6px;display:inline-block;background:' + data.color.hex + ';';
        const cl = document.createElement('span');
        cl.textContent = data.color.hex + ' • ' + data.color.rgb;
        cc.appendChild(sw);
        cc.appendChild(cl);
        inst.appendChild(cc);
      }}
      for (const loc of (data.local || [])) {{
        const a = document.createElement('a');
        a.className = 'zg-chip';
        a.href = loc.url;
        a.textContent = loc.kind + ': ' + (loc.title || loc.url).slice(0, 32);
        inst.appendChild(a);
      }}
      body.appendChild(inst);
    }}

    if (g.calcText && !data.math) {{
      const cc = document.createElement('div');
      cc.className = 'zg-card';
      const lb = document.createElement('div');
      lb.className = 'zg-card-label';
      lb.textContent = 'Ответ Google';
      const vl = document.createElement('div');
      vl.className = 'zg-card-main';
      vl.textContent = '= ' + g.calcText;
      cc.appendChild(lb);
      cc.appendChild(vl);
      body.appendChild(cc);
    }} else if (g.summaryText) {{
      const sc = document.createElement('div');
      sc.className = 'zg-card';
      const lb = document.createElement('div');
      lb.className = 'zg-card-label';
      lb.textContent = 'Краткий ответ Google';
      const vl = document.createElement('div');
      vl.className = 'zg-card-main';
      vl.textContent = g.summaryText;
      sc.appendChild(lb);
      sc.appendChild(vl);
      body.appendChild(sc);
    }}

    if (!g.items.length) {{
      const note = document.createElement('div');
      note.className = 'zg-note';
      note.textContent = 'Загружаю ответы Google…';
      body.appendChild(note);
    }} else {{
      for (const it of g.items) {{
        const rowEl = document.createElement('article');
        rowEl.className = 'zg-result';
        if (it.host) {{
          const hostEl = document.createElement('div');
          hostEl.className = 'zg-host';
          hostEl.textContent = it.host;
          rowEl.appendChild(hostEl);
        }}
        const aEl = document.createElement('a');
        aEl.className = 'zg-title';
        aEl.href = it.url;
        aEl.textContent = it.title;
        rowEl.appendChild(aEl);
        if (it.snip) {{
          const snEl = document.createElement('div');
          snEl.className = 'zg-snip';
          snEl.textContent = it.snip;
          rowEl.appendChild(snEl);
        }}
        body.appendChild(rowEl);
      }}
      if (g.prevUrl || g.nextUrl) {{
        const pager = document.createElement('div');
        pager.className = 'zg-pager';
        if (g.prevUrl) {{
          const pa = document.createElement('a');
          pa.className = 'zg-chip';
          pa.href = g.prevUrl;
          pa.textContent = '← Назад';
          pager.appendChild(pa);
        }}
        if (g.nextUrl) {{
          const na = document.createElement('a');
          na.className = 'zg-chip active';
          na.href = g.nextUrl;
          na.textContent = 'Следующая страница →';
          pager.appendChild(na);
        }}
        body.appendChild(pager);
      }}
    }}

    page.appendChild(body);
    if (wasFocused) inp.focus();
  }}

  renderZenitPage(true);

  if (!window.__AVEOR_ZENIT_OBS__) {{
    let deb = null;
    const schedule = () => {{
      if (deb) clearTimeout(deb);
      deb = setTimeout(() => {{
        renderZenitPage(false);
      }}, 140);
    }};
    const obs = new MutationObserver((mutations) => {{
      const pageEl = document.getElementById('aveor-zenit-page');
      const hasExternal = mutations.some((m) => !pageEl || !pageEl.contains(m.target));
      if (!hasExternal) return;
      if (document.querySelector('#rso h3, #search h3, main h3, main [role="heading"]') || document.readyState === 'complete') {{
        schedule();
      }}
    }});
    obs.observe(document.body, {{ childList: true, subtree: true }});
    window.__AVEOR_ZENIT_OBS__ = obs;
    setTimeout(schedule, 1200);
  }}
  return true;
}})();
"""
