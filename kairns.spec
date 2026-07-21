# PyInstaller spec for the Kairns standalone executable.
#
# Build with: pyinstaller kairns.spec
# Output:     dist/kairns (onefile executable)
#
# kairns/routes.py's _pkg_dir() looks for bundled static/templates under
# sys._MEIPASS/kairns/... when frozen — the `datas` entries below are what
# put them there, mirroring the source tree's kairns/static, kairns/templates
# layout so the same lookup code works in both source and frozen runs.
#
# App window: app.py opens a native window via pywebview instead of the
# system browser. pywebview picks its GUI backend at runtime by trying to
# import platform-specific modules (webview.platforms.qt / .cocoa /
# .winforms) — since that's a dynamic, not a static, import, PyInstaller's
# analysis can't discover it on its own and it must be listed in
# hiddenimports explicitly, or the frozen exe fails at startup with "you
# must have either QT or GTK". This project pins the Qt backend
# (requirements.txt: pywebview[qt] -> PySide6) on every OS for one
# consistent, pip-only code path — no system GTK/WebKit packages required
# on the target machine. Building on a different OS than Linux needs the
# matching hiddenimport swapped in (webview.platforms.cocoa on macOS,
# webview.platforms.winforms on Windows) since each depends on packages
# (pyobjc / pythonnet) that only install/import on their own OS.

import sys

block_cipher = None

a = Analysis(
    ["app.py"],
    pathex=[],
    binaries=[],
    datas=[
        ("kairns/static", "kairns/static"),
        ("kairns/templates", "kairns/templates"),
    ],
    hiddenimports=["webview.platforms.qt"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    cipher=block_cipher,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="kairns",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
