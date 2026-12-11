[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

# 🎒 Broadcast Backpack

**All-in-one live broadcast production tool for solo internet radio and prank call hosts.**

Built to replace a messy desk of open windows with one focused interface — dual-deck music player, soundboard, tape recorder, session log, mic control, Icecast streaming, live chat, call logging, and post-show marker export. All wired together and talking to each other.

Built for **[The Chill With IceCat](https://prankcast.com/icecat)** — 300+ episodes of live prank calls on Prankcast. This tool runs the show.

> 📺 **[Watch the feature overview on YouTube](https://youtube.com/live/D2DV7TiNq1g)**

---

## Download

**[⬇ Download the latest Windows release](../../releases/latest)**

Extract the zip and run `Broadcast_Backpack.exe` — nothing else to install. Requires Windows 10 or 11.

Prefer to run from source, or want to adapt the code? See [Run from Source](#run-from-source) below.

---

## What's new in v6.3

- **Update notices (6.3.1)** — the app tells you when a new version is out, with a Download button; turn it off or check by hand in Settings → About
- **Formatted in-app help (6.3.1)** — the built-in Help Guide now has headings, lists, tables and a contents sidebar, and is fully up to date
- **One ON AIR badge (6.3.1)** — app, Prankcast and show-line status in a single badge, so the recorder's effect buttons fit again
- **Prankcast username setting (6.3.1)** — set it once in Settings → Show
- **Live chat in the session log** — paste your Prankcast API token (Settings → Integrations) and every chat message during your show lands in the session log next to your calls and sound cues, saved with the session text
- **Prankcast live check** — the ON AIR badge shows whether Prankcast itself has you on air, with your live listener count, and warns you if your stream isn't reaching Prankcast
- **Docked chat fixes** — the Chat tab shows up on the first click, and its player stays muted so your own stream can't leak back into the broadcast (video still plays, silently)
- **Window remembers its place** — reopens at the same size and position (or maximized), always fitted to the screen
- **Simpler MicroSIP setup** — the app folder can have spaces in its path now; the call hook is kept in your data folder automatically
- **Steadier meters** — the mic and broadcast level meters ignore corrupt audio blocks instead of spiking
- **Sturdier Settings** — if a Settings tab ever fails to load, it shows the error instead of going blank

## Highlights from earlier versions

- **Board Gain** — global soundboard boost (0-12 dB) so clips cut through queue music without ducking
- **Independent volume faders** — BOARD slider (horizontal, by search) and QUEUE fader (vertical, with VU meter) with smooth fade buttons
- **Smart Call Marker Merge** — marker export merges call start/end into single range markers with accurate duration
- **Theme overhaul** — Classic theme now matches Windows defaults, Slate Broadcast improved for better contrast, Custom themes start from Classic colors
- **Unified hotkeys** — all 23 hotkey actions configured in Settings → Hotkeys tab
- **Icecast streaming** — stream directly to Prankcast from inside the Companion. GO LIVE waits for stream confirmation before starting your show timer.
- **Pre-show checklist** — configurable readiness checklist before you go live
- **Marker export** — converts your session log to Adobe Audition or Audacity marker files
- **Show analytics** — per-show stats saved after every session with a historical dashboard
- **Call logging** — Start Call / End Call buttons in the session log. Works with any phone or VoIP app.
- **MicroSIP auto-setup wizard** — configures MicroSIP to log calls automatically

---

## Features

**Soundboard**
- Multi-bank button grid (Jingles, Drops, Music, SFX) with drag & drop assignment
- Per-button FX chain — reverb, pitch shift, speed, delay, low/high pass (right-click → FX Editor)
- Pinned row for sounds you need in every segment
- BOARD volume slider with fade button; Board Gain setting (0-12 dB boost)
- Lock mode — prevents accidental changes during a live show
- Export/import banks as JSON
- Customisable button colors and labels

**Music Queue**
- Auto-advancing playlist with drag-to-reorder
- Full transport controls — ⏮ ▶ ⏸ ⏹ ⏭
- Independent QUEUE volume fader with VU meter and fade button

**Tape Recorder**
- Record from any Windows input device
- FX buttons — Chipmunk, Deep, Reverb, Echo, Lo-Fi, Reverse
- Save as WAV or MP3

**Mic Panel**
- Mute/unmute your actual Windows audio device (Voicemeeter compatible)
- Live VU meter and gain slider
- Duck button — smooth fade down/up for caller segments

**Session Log**
- Auto-timestamps every sound played, call, stamp, and live event
- 📞 Start Call / End Call buttons — works with any phone app
- Custom 📌 stamp notes mid-show
- ⭐ Gold Moment hotkey
- Export full log as text

**Streaming** *(new in v4.1)*
- Icecast streaming engine with auto-reconnect
- GO LIVE timer anchored to stream connection, not button press
- Stream status shown in header

**Pre-Show Checklist** *(new in v4.1)*
- Configurable list of go-live readiness checks
- Resets between shows

**Marker Export** *(new in v4.1)*
- Exports session log as markers for Adobe Audition (.csv) or Audacity (.txt)
- Show start/end auto-fill from your stream session
- Merges MicroSIP call CSV data
- Accessible from the post-show dialog

**Show Analytics** *(new in v4.1)*
- Per-show JSON stats — duration, sounds played, calls, gold moments
- Historical dashboard

**And more** — Bits Board, Notes tabs, Quick Copy snippets, Quick Folders, Website launcher, Countdown timer, Hotkeys, 4 colour themes, Mini Mode

---

## Run from Source

For development, or if you'd rather not use the packaged `.exe`.

Requires **Python 3.10+** on **Windows 10 or 11**.

```
pip install -r requirements.txt
python main.py
```

Or double-click `Launch_Broadcast_Backpack.bat`.

**For streaming and FX (optional but recommended):**
```
pip install sounddevice lameenc pedalboard
```

**Building your own .exe:** a PyInstaller spec (`Broadcast_Backpack.spec`) is included:
```
pip install pyinstaller
pyinstaller Broadcast_Backpack.spec --noconfirm
```
Output lands in `dist/Broadcast_Backpack/`. Pushing a version tag (e.g. `v6.3.0`) also triggers `.github/workflows/release.yml`, which builds this automatically on a Windows GitHub Actions runner and publishes it as a Release — see that workflow file if you're setting up your own fork.

---

## Quick Setup

1. Launch the app
2. **Settings → Audio** — select your output device and mic input
3. **Settings → Streaming** — enter your Prankcast Icecast details (Prankcast → Settings → Broadcast → your show → Icecast: address, port, `source`/`source`, and your Mount — the mount is your stream key)
4. **Settings → Show** — set your show name and Prankcast username
5. **Settings → Integrations** *(optional)* — paste your Prankcast API token for live chat logging and a faster live badge
6. Right-click soundboard buttons to assign audio files
7. Work through the Pre-Show Checklist before going live
8. Hit **GO LIVE** — the app connects to stream, then starts your timer

Full documentation: **Help menu → Open Help Guide** (also opens as `help.html` in any browser)

---

## Hotkeys

| Action | Default |
|---|---|
| Go Live / End Live | `Ctrl+Shift+L` |
| Panic (Stop All) | `Ctrl+Shift+P` |
| Mute Toggle | `Ctrl+Shift+M` |
| Add Timestamp | `Ctrl+Shift+T` |
| Gold Moment | `Ctrl+Shift+G` |
| Toggle Mini Mode | `Ctrl+Shift+Z` |
| Undo last slot change | `Ctrl+Z` |
| Open Settings | `Ctrl+,` |

All hotkeys are customisable in **Settings → Hotkeys**.

---

## Compatible With

Designed to sit alongside your existing broadcast stack:

- [Voicemeeter](https://vb-audio.com/Voicemeeter/) — audio routing
- [MicroSIP](https://www.microsip.org/) — VoIP calls (auto-setup wizard included)
- Rocket Broadcaster — streaming
- Mixxx — DJ software
- OBS — video/streaming
- Discord — guests
- Adobe Audition / Audacity — post-show editing (marker export)

---

## Adapting This for Your Own Setup

This tool is built around a specific stack (Prankcast, Voicemeeter, MicroSIP) but the code is fully open. If your setup is different, the source is clean and well-structured — drop it into an AI assistant and ask it to adapt the routing, SIP client, or stream target to match what you're running. The core broadcast logic is stack-agnostic.

---

## Files & Data

All user data lives in `%USERPROFILE%\BroadcastBackpack\`:

| Folder | Contents |
|---|---|
| `config.json` | All settings and soundboard layout |
| `config_backups\` | Auto-backups on every launch (last 5 kept) |
| `recordings\` | Tape recorder saves |
| `sessions\` | Session log auto-saves |
| `analytics\` | Per-show JSON stats |
| `markers\` | Exported marker files |
| `logs\icecat.log` | Error log |

If you're upgrading from an older version, your existing data folder (`IceCatCompanion_v4_1`) is migrated to this location automatically on first launch — nothing to do by hand.

---

## Troubleshooting

**Soundboard not playing** — Settings → Audio → Output Device — select your correct playback device

**Mic mute not working** — Settings → Audio → Mic Input Device — select your microphone

**FX not working** — run `pip install pedalboard`. In the FX Editor make sure the checkbox is ticked.

**Stream shows two recordings on Prankcast** — update to v4.1. Fixed in this version.

**MicroSIP not logging calls** — re-run the MicroSIP Setup Wizard (Settings → Integrations) with MicroSIP closed, then check `call_hook_debug.log` in `%USERPROFILE%\BroadcastBackpack\`.

**Full error details** — `%USERPROFILE%\BroadcastBackpack\logs\icecat.log`

---

## About

The Chill With IceCat airs every Thursday 7–9pm EST on [Prankcast](https://prankcast.com/icecat). 300+ episodes of live prank calls. This tool was built to run the show and got good enough to share.

---

## License

MIT — see [LICENSE](LICENSE) for details.
