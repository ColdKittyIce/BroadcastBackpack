# -*- mode: python ; coding: utf-8 -*-
"""
Broadcast_Backpack.spec — PyInstaller build spec for Broadcast Backpack.

Build on Windows, from the project root:
    pip install -r requirements.txt
    pip install pyinstaller
    pyinstaller Broadcast_Backpack.spec --noconfirm

Output lands in dist/Broadcast_Backpack/ — that whole folder is the
portable distribution. Zip it up; Broadcast_Backpack.exe is the entry
point inside it. This is also exactly what the GitHub Actions release
workflow (.github/workflows/release.yml) runs automatically.

If you add a custom app icon, put it at assets/icon.ico — it'll be
picked up automatically. Without one, PyInstaller uses its default.
"""

import os
from PyInstaller.utils.hooks import collect_all

block_cipher = None

datas = [
    ('help.html', '.'),
]
if os.path.exists('assets'):
    datas.append(('assets', 'assets'))
binaries = []
hiddenimports = [
    'pycaw',
    'comtypes',
    'comtypes.stream',
    'PIL._tkinter_finder',
]

# Packages that ship non-Python assets (theme JSON, native binaries,
# platform-specific backends) that PyInstaller's default analysis
# sometimes misses. Pulling in everything for these up front is a lot
# more reliable than debugging missing-file errors one at a time after
# a "works here, breaks on a clean machine" report.
for pkg in ('customtkinter', 'tkinterdnd2', 'pywebview', 'pedalboard', 'mido'):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

_icon = 'assets/icon.ico' if os.path.exists('assets/icon.ico') else None

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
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
    [],
    exclude_binaries=True,
    name='Broadcast_Backpack',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    icon=_icon,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Broadcast_Backpack',
)
