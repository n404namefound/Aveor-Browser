# -*- mode: python ; coding: utf-8 -*-
import os
from pathlib import Path
import sys
import cefpython3

root = Path(SPECPATH)
cef_hook_dir = Path(cefpython3.__file__).resolve().parent / "examples" / "pyinstaller"
if not (cef_hook_dir / "hook-cefpython3.py").is_file():
    raise SystemExit(f"Missing hook-cefpython3.py in {cef_hook_dir}")


def _drop_duplicate_cef_dlls(binaries, datas):
    """Drop CEF DLL copies from cefpython3/ so libcef.dll loads from _internal/ next to icudtl.dat and subprocess.exe."""
    top_level = {
        os.path.basename(dest).lower()
        for dest, _, _ in binaries + datas
        if not os.path.dirname(dest)
    }
    return [
        (dest, src, typecode)
        for dest, src, typecode in binaries
        if not (
            os.path.dirname(dest) == "cefpython3"
            and os.path.basename(dest).lower() in top_level
        )
    ]


icon_datas = [
    (str(p), "icons")
    for p in sorted((root / "icons").glob("*"))
    if p.is_file() and not p.name.startswith("_arrow_")
]
font_datas = [
    (str(p), "fonts")
    for p in sorted((root / "fonts").glob("*"))
    if p.is_file()
]

datas = [
    (str(root / "newtab.html"), "."),
    (str(root / "search.html"), "."),
    *icon_datas,
    *font_datas,
]

hiddenimports = [
    "addons",
    "browser_navigation",
    "browser_sessions",
    "browser_tabs",
    "chrome_extensions",
    "config",
    "downloads_dialog",
    "engine",
    "engine.cef_backend",
    "extensions",
    "history_dialog",
    "i18n",
    "power_tools",
    "register_windows",
    "security_data",
    "settings_dialog",
    "suggestions",
    "theme",
    "widgets",
    "zenit_search",
]

a = Analysis(
    [str(root / "browser.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[str(cef_hook_dir)],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tests",
        "tkinter",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebEngineQuick",
        "PySide6.QtWebChannel",
    ],
    noarchive=False,
    optimize=0,
)

if not os.environ.get("PYINSTALLER_CEFPYTHON3_HOOK_SUCCEEDED"):
    raise SystemExit("Error: hook-cefpython3.py did not execute or failed")

if sys.platform == "win32":
    a.binaries = _drop_duplicate_cef_dlls(a.binaries, a.datas)
    if not any(os.path.basename(dest).lower() == "subprocess.exe" for dest, _, _ in a.binaries + a.datas):
        raise SystemExit("Error: subprocess.exe missing from PyInstaller bundle")
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Aveor",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=str(root / "version_info.txt"),
    icon=str(root / "icons" / "aveor.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Aveor",
)
