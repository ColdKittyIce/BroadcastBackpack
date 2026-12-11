# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for Broadcast Backpack.

Build (on Windows, in this folder):
    pip install -r requirements.txt
    pip install pyinstaller
    pyinstaller Broadcast_Backpack.spec --clean

Output:
    dist\Broadcast_Backpack\Broadcast_Backpack.exe
"""

import customtkinter
from PyInstaller.utils.hooks import collect_data_files
import os

block_cipher = None

# customtkinter ships its own theme json / assets — must be bundled
ctk_datas = collect_data_files("customtkinter")

# tkinterdnd2 ships tcl/tk binaries for drag-and-drop
tkdnd_datas = collect_data_files("tkinterdnd2")

datas = [
    ("help.html", "."),
    ("call_hook.py", "."),
    *ctk_datas,
    *tkdnd_datas,
]

# Optional: bundle the assets folder (logo.png etc.) if it exists locally
if os.path.isdir("assets"):
    datas.append(("assets", "assets"))

# Optional: bundle the Voicemeeter setup reference image if present
if os.path.isfile("IceCats_Voicemeeter_Setup.png"):
    datas.append(("IceCats_Voicemeeter_Setup.png", "."))

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=[
        # -- this project's own modules (imported lazily/locally in main.py etc.) --
        "config",
        "audio",
        "network",
        "streaming",
        "analytics",
        "backup_recorder",
        "prankcast_chat",
        "prankcast_api",
        "voipms",
        "chat_dock",
        "midi",
        "bpm",
        "loudness",
        "call_hook",
        "ui_bottom",
        "ui_decks",
        "ui_dialogs",
        "ui_exp_features",
        "ui_header",
        "ui_help",
        "update_check",
        "ui_midi_learn",
        "ui_right_panel",
        "ui_soundboard",
        "ui_toast",
        "ui_tooltip",

        # -- UI / windowing --
        "customtkinter",
        "tkinterdnd2",

        # -- audio engine --
        "pygame",
        "pygame.mixer",
        "pygame.sndarray",
        "sounddevice",
        "numpy",
        "scipy",
        "scipy.signal",
        "pedalboard",
        "pedalboard.io",
        "pydub",
        "lameenc",
        "pyloudnorm",

        # -- images --
        "PIL",
        "PIL.Image",
        "PIL._tkinter_finder",

        # -- MIDI (Akai APC Mini MK2) --
        "mido",
        "mido.backends.rtmidi",

        # -- networking / integrations --
        "requests",
        "keyboard",
        "pyperclip",
        "pycaw",
        "comtypes",

        # -- docked Prankcast chat (separate process) --
        "pywebview",
        "multiprocessing",

        # -- experimental build extras (harmless if unused in v2.0) --
        "pandas",
        "pytz",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["matplotlib", "tkinter.test"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Broadcast_Backpack",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,          # no console window
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="assets/icon.ico" if os.path.isfile("assets/icon.ico") else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="Broadcast_Backpack",
)
