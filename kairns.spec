# PyInstaller spec for the Kairns standalone executable.
#
# Build with: pyinstaller kairns.spec
# Output:     dist/kairns (onefile executable)
#
# kairns/routes.py's _pkg_dir() looks for bundled static/templates under
# sys._MEIPASS/kairns/... when frozen — the `datas` entries below are what
# put them there, mirroring the source tree's kairns/static, kairns/templates
# layout so the same lookup code works in both source and frozen runs.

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
    hiddenimports=[],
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
