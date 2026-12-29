# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH)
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
    *collect_submodules("PySide6.QtWebEngineCore"),
    *collect_submodules("PySide6.QtWebEngineWidgets"),
]

a = Analysis(
    [str(root / "browser.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tests", "tkinter"],
    noarchive=False,
    optimize=0,
)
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
