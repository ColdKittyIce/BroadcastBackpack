# Building Broadcast Backpack (Windows .exe)

PyInstaller only builds for the OS it runs on, so the `.exe` has to be built
**on a Windows machine** — it can't be cross-compiled from Mac/Linux.

## 1. One-time setup

```bat
cd C:\path\to\BroadcastBackpack
pip install -r requirements.txt
pip install pyinstaller
```

## 2. Build

```bat
pyinstaller Broadcast_Backpack.spec --clean --noconfirm
```

This produces:

```
dist\Broadcast_Backpack\
    Broadcast_Backpack.exe   <- run this
    help.html
    IceCats_Voicemeeter_Setup.png
    (all bundled runtime files)
```

## 3. Test it

```bat
cd dist\Broadcast_Backpack
Broadcast_Backpack.exe
```

Check `%USERPROFILE%\BroadcastBackpack\logs\` if it crashes on startup — the
log there will show the real traceback even with `console=False`.

## 4. Package for release

```bat
cd dist
powershell Compress-Archive -Path Broadcast_Backpack -DestinationPath Broadcast_Backpack_v6.2.0.zip
```

Rename `v6.2.0` to whatever `VERSION` is currently set to in `config.py`.

## 5. Publish to GitHub

Using GitHub Desktop:
1. Commit the updated source files (`.py`, `.spec`, `requirements.txt`, docs)
   to `main` — **do not** commit `dist/`, `build/`, or the zip (see `.gitignore`).
2. Push.
3. On github.com → your repo → **Releases** → **Draft a new release**.
4. Tag it (e.g. `v6.2.0`), title it, attach `Broadcast_Backpack_v6.2.0.zip`
   as a release asset, and publish.

The README's "Download" link (`../../releases/latest`) will automatically
point at whatever you just published — no README edit needed unless the
version number is mentioned elsewhere in the text.

## New modules bundled in this build

Since the last packaged release, these were added to the app and are now
covered by the spec's `hiddenimports` / `datas`:

| Module | Purpose |
|---|---|
| `midi.py` | Akai APC Mini MK2 integration (mido) |
| `bpm.py` | Deck BPM/waveform analysis (pedalboard) |
| `loudness.py` | LUFS loudness metering (pyloudnorm) |
| `backup_recorder.py` | Rotating MP3 backup recorder (sounddevice + lameenc) |
| `chat_dock.py` | Win32 window docking for the Prankcast chat panel |
| `prankcast_chat.py` | Pywebview-based Prankcast chat window/dock |
| `ui_tooltip.py` | Shared tooltip widget used across all UI files |
| `ui_toast.py` | Toast notification popups |
| `ui_midi_learn.py` | MIDI-learn / button configuration dialog |

If you add another new top-level `.py` module in the future, add its name to
the `hiddenimports` list in `Broadcast_Backpack.spec` — PyInstaller's static
analysis misses modules that are only ever imported inside a function (which
most of these are, for optional-dependency safety).

## Troubleshooting

- **`ModuleNotFoundError` at runtime for something like `pedalboard` /
  `pyloudnorm` / `mido` / `pywebview`**: it's an optional dependency imported
  lazily inside a `try/except`. Add it to `hiddenimports` in the spec and
  rebuild with `--clean`.
- **Missing `customtkinter` theme JSON / blank UI**: make sure
  `collect_data_files("customtkinter")` in the spec ran — it needs
  `customtkinter` importable in the same Python environment you run
  PyInstaller from.
- **Antivirus flags the exe / SmartScreen warning**: normal for unsigned
  PyInstaller executables. Code-signing is a separate (paid cert) step, not
  something PyInstaller adds automatically.
