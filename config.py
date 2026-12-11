"""
config.py — IceCat Show Companion v4.1.0
Clean-slate rewrite. Handles all app constants, colour themes,
default config values, and the ConfigManager persistence layer.
"""

import json, shutil, copy, os, threading, logging
from pathlib import Path
from datetime import datetime

log = logging.getLogger("icecat.config")

# ── Version ──────────────────────────────────────────────────────
VERSION       = "6.3.1"
APP_NAME      = "Broadcast Backpack"
SHOW_NAME     = "My Show"
PRANKCAST_URL = "https://prankcast.com"
STREAM_HOST   = "broadcast.dialtribe.com"
STREAM_PORT   = 80

# ── Paths ─────────────────────────────────────────────────────────
BASE_DIR      = Path(__file__).parent
ASSET_DIR     = BASE_DIR / "assets"
_OLD_DATA_DIR = Path.home() / "IceCatCompanion_v4_1"   # pre-rebrand name
DATA_DIR      = Path.home() / "BroadcastBackpack"

def _migrate_data_dir():
    """One-time move from the pre-rebrand folder name to the current
    one, preserving config/logs/recordings/sessions for existing
    installs. Safe to call on every startup — a no-op once migrated,
    and never overwrites an existing BroadcastBackpack folder."""
    try:
        if _OLD_DATA_DIR.exists() and not DATA_DIR.exists():
            _OLD_DATA_DIR.rename(DATA_DIR)
    except Exception:
        pass  # worst case, a fresh DATA_DIR gets created below as usual

_migrate_data_dir()

CONFIG_FILE   = DATA_DIR / "config.json"
SESSION_DIR   = DATA_DIR / "sessions"
RECORDING_DIR = DATA_DIR / "recordings"
AUTOSAVE_DIR  = DATA_DIR / "autosave"
LOG_DIR       = DATA_DIR / "logs"
ANALYTICS_DIR = DATA_DIR / "analytics"
MARKERS_DIR   = DATA_DIR / "markers"
BACKUP_RECORDINGS_DIR = DATA_DIR / "backup_recordings"


# Tkinter reports punctuation keys using their X11 symbolic names (e.g.
# the "-" key is keysym "minus"), but the `keyboard` library doesn't
# reliably recognize all of these names — "minus" specifically fails
# with an internal unicode mismatch inside that library itself ("Key
# name '−' is not mapped to any known key" — that's a mathematical
# minus sign, U+2212, not the actual hyphen the key produces).
# Translating to the literal character sidesteps that whole class of
# name mismatch, not just this one key. Shared between the hotkey
# capture UI (ui_dialogs.py) and hotkey registration (main.py) so a
# key typed here is handled identically whether it's being captured
# for the first time or read back from an already-saved config.
PUNCT_KEYSYM_TO_CHAR = {
    "minus": "-", "equal": "=", "plus": "+",
    "bracketleft": "[", "bracketright": "]",
    "grave": "`", "quoteright": "'", "apostrophe": "'",
    "comma": ",", "period": ".", "slash": "/",
    "backslash": "\\", "semicolon": ";",
}


def normalize_hotkey_combo(combo: str) -> str:
    """Translate the actual key portion of a "Ctrl+Shift+minus"-style
    combo string (only the last segment — never the modifier names)
    through PUNCT_KEYSYM_TO_CHAR. Safe to call on any combo, including
    ones that don't need translation."""
    if not combo:
        return combo
    parts = combo.split("+")
    parts[-1] = PUNCT_KEYSYM_TO_CHAR.get(parts[-1], parts[-1])
    return "+".join(parts)


def get_show_data_dir(cfg_config: dict) -> Path:
    """Where session logs, markers, and backup recordings actually
    save. Defaults to the normal app data folder, but if the user has
    set a custom "show_data_folder" in Settings (e.g. a specific
    drive/folder where their show data lives), everything that would
    otherwise go under DATA_DIR uses that instead. Callers append
    their own subfolder (e.g. get_show_data_dir(cfg) / "sessions")."""
    custom = (cfg_config or {}).get("show_data_folder", "")
    if custom:
        try:
            return Path(custom)
        except Exception:
            pass
    return DATA_DIR
QUEUE_STATE_FILE = DATA_DIR / "queue_state.json"

# ── Colour themes ─────────────────────────────────────────────────
THEMES = {
    "Classic": {
        # True Windows default — light gray system look
        "bg":         "#F0F0F0",      # Standard Windows light gray
        "bg2":        "#E8E8E8",      # Slightly darker for secondary panels
        "surface":    "#FFFFFF",      # White content areas
        "elevated":   "#FAFAFA",      # Raised surfaces
        "border":     "#A0A0A0",      # Standard gray border
        "border_hi":  "#808080",      # Darker border for emphasis
        "blue":       "#0066CC",      # Windows link blue
        "blue_mid":   "#0078D4",      # Windows accent blue
        "blue_light": "#3399FF",      # Light accent
        "blue_hi":    "#66B3FF",      # Highlight accent
        "amber":      "#E67E00",      # Orange accent
        "amber_hi":   "#FF9933",      # Orange highlight
        "text":       "#000000",      # Black text
        "text_dim":   "#606060",      # Gray text
        "text_hi":    "#000000",      # Highlighted text (black)
        "red":        "#D02020",      # Error/stop red
        "red_dim":    "#A01010",      # Dim red
        "green":      "#208020",      # Success green
        "green_dim":  "#105010",      # Dim green
        "gold":       "#C09000",      # Gold accent
        "panic":      "#CC0000",      # Panic red
        "neutral":    "#D4D4D4",      # Neutral button face
        "btn":        "#E1E1E1",      # Button background
        "btn_hover":  "#CCCCCC",      # Button hover
        "pinned":     "#D8E8D8",      # Pinned area (subtle green tint)
        "shine":      "#FFFFFF",      # Highlight shine
        "shadow":     "#808080",      # Shadow
    },
    "Slate Broadcast": {
        # Medium charcoal with clear panel separation
        "bg":         "#1e2024",      # Darkest — main window frame
        "bg2":        "#282c32",      # Panel backgrounds (noticeably lighter)
        "surface":    "#32363c",      # Content areas (clear separation)
        "elevated":   "#3c4248",      # Hover/raised surfaces
        "border":     "#4a5058",      # Panel borders (more visible)
        "border_hi":  "#5a6268",      # Highlighted borders
        "blue":       "#2c5f8a",      # Accent dark
        "blue_mid":   "#4080aa",      # Accent mid
        "blue_light": "#5a9ec0",      # Accent light
        "blue_hi":    "#7dbdd8",      # Accent highlight
        "amber":      "#d4944a",      # Secondary accent
        "amber_hi":   "#e8b06a",      # Secondary highlight
        "text":       "#e8ecf0",      # Primary text (brighter)
        "text_dim":   "#8a9099",      # Dimmed text
        "text_hi":    "#ffffff",      # Highlighted text
        "red":        "#c75050",      # Error/stop
        "red_dim":    "#7a2828",      # Dim red
        "green":      "#4aaa6a",      # Success/go
        "green_dim":  "#286a40",      # Dim green
        "gold":       "#d4aa40",      # Gold accent
        "panic":      "#c03030",      # Panic red
        "neutral":    "#3c4248",      # Neutral
        "btn":        "#3a4046",      # Button background (distinct from bg2)
        "btn_hover":  "#4a5258",      # Button hover
        "pinned":     "#2a3a2a",      # Pinned area
        "shine":      "#5a6268",      # Highlight shine
        "shadow":     "#14161a",      # Shadow
    },
    "Darkmode Blue": {
        "bg":         "#060b14",
        "bg2":        "#0a1220",
        "surface":    "#0e1a2e",
        "elevated":   "#132238",
        "border":     "#1a2e4a",
        "border_hi":  "#1e3a5f",
        "blue":       "#1c3d78",
        "blue_mid":   "#2a55a8",
        "blue_light": "#4070c8",
        "blue_hi":    "#5585d5",
        "amber":      "#f0a020",
        "amber_hi":   "#ffbb40",
        "text":       "#c8d8f0",
        "text_dim":   "#4a6688",
        "text_hi":    "#e8f0ff",
        "red":        "#e02233",
        "red_dim":    "#881122",
        "green":      "#20b85a",
        "green_dim":  "#126835",
        "gold":       "#ffd700",
        "panic":      "#cc0000",
        "neutral":    "#112030",
        "btn":        "#0e1c30",
        "btn_hover":  "#162840",
        "pinned":     "#1a2e00",
        "shine":      "#1e3a5f",
        "shadow":     "#040810",
    },
}

# ── Font scale — used across all UI files ────────────────────────
# Import these instead of hardcoding sizes everywhere.
# F_SM  = small labels, timestamps, hints      (9pt)
# F_MD  = body text, buttons, log entries      (10pt)
# F_LG  = important buttons, section content   (11pt bold)
# F_HDR = section headers, primary labels      (13pt bold)
# F_MONO_SM = monospace small (timers, code)   (10pt)
# F_MONO_LG = monospace large (live timer)     (18pt bold)
F_SM      = ("Segoe UI", 9)
F_SM_B    = ("Segoe UI", 9,  "bold")
F_MD      = ("Segoe UI", 10)
F_MD_B    = ("Segoe UI", 10, "bold")
F_LG      = ("Segoe UI", 11)
F_LG_B    = ("Segoe UI", 11, "bold")
F_HDR     = ("Segoe UI", 13, "bold")
F_MONO_SM = ("Courier New", 10)
F_MONO_MD = ("Courier New", 14, "bold")
F_MONO_LG = ("Courier New", 18, "bold")
C: dict = dict(THEMES["Classic"])

# ── FX defaults ───────────────────────────────────────────────────
DEFAULT_FX = {
    "volume":   {"enabled": False, "value": 1.0},
    "pitch":    {"enabled": False, "value": 0.0},
    "speed":    {"enabled": False, "value": 1.0},
    "reverb":   {"enabled": False, "value": 0.3},
    "echo":     {"enabled": False, "value": 0.3},
    "lowpass":  {"enabled": False, "value": 4000.0},
    "highpass": {"enabled": False, "value": 200.0},
}

# ── Recorder FX defaults ──────────────────────────────────────────
DEFAULT_RECORDER_FX = {
    "chipmunk": {"semitones": 6.0,   "speed": 1.35},
    "deep":     {"semitones": -6.0,  "speed": 0.72},
    "reverb":   {"room_size": 0.75,  "wet": 0.5},
    "echo":     {"delay": 0.4,       "feedback": 0.45, "mix": 0.5},
    "lofi":     {"lowpass": 3200.0,  "highpass": 500.0},
    "reverse":  {},
}

DEFAULT_GROUPS = [
    {"name": "Jingles", "rows": 2, "cols": 8, "color": ""},
    {"name": "Drops",   "rows": 2, "cols": 8, "color": ""},
    {"name": "Music",   "rows": 2, "cols": 8, "color": ""},
    {"name": "SFX",     "rows": 2, "cols": 8, "color": ""},
]


def _slot(i: int, pinned=False) -> dict:
    labels = ["Intro","Outro","Stinger","Break",
              "Bumper","Theme","Promo","Fanfare",
              "Pin 9","Pin 10"]
    return {
        "label":      (labels[i] if pinned and i < len(labels)
                       else f"Sound {i+1}"),
        "file":       "",
        "color":      "",
        "text_color": "",
        "loop":       False,
        "overlap":    False,
        "hotkey":     "",
        "fx":         copy.deepcopy(DEFAULT_FX),
    }


def _total_slots(groups: list) -> int:
    return sum(g.get("rows", 2) * g.get("cols", 8) for g in groups)


DEFAULT_CHECKLIST = [
    {"label": "OBS running",              "done": False},
    {"label": "Voicemeeter routing OK",   "done": False},
    {"label": "Rocket Broadcaster ready", "done": False},
    {"label": "Mixxx loaded",             "done": False},
    {"label": "MicroSIP connected",       "done": False},
    {"label": "Discord announced",        "done": False},
]

DEFAULT_CONFIG = {
    # Meta
    "version":              VERSION,
    "first_run":            True,

    # Window
    "window_width":         1600,
    "window_height":        960,
    "opacity":              1.0,
    "font_size":            11,

    # Visual
    "color_theme":          "Classic",
    "bg_color":             "#F0F0F0",

    # Show profile
    "show_name":            "My Show",
    "episode_number":       1,
    "title_template":       "Episode {n} — {date}",
    "prankcast_url":        PRANKCAST_URL,
    "prankcast_username":   "",
    "segue_enabled":        False,
    "segue_threshold_db":   -30.0,
    "segue_window_pct":     5.0,
    "backup_recording_enabled":       False,
    "backup_recording_chunk_minutes": 90,
    "show_data_folder":               "",

    # Audio
    "audio_output_device":  "Default (System)",
    "audio_input_device":   "Default (System)",
    "recording_format":     "wav",
    "recordings_folder":    str(RECORDING_DIR),
    "fade_duration":        3.0,
    "log_audio_min_secs":   30,

    # Tell the user when a newer release is on GitHub (one request at launch)
    "check_for_updates":    True,

    # Autosave
    "autosave_interval":    5,
    "log_autosave_interval":120,

    # Soundboard
    "soundboard_groups":    DEFAULT_GROUPS,
    "soundboard_locked":    False,
    "pinned_count":         8,
    "music_bank_name":      "Music",

    # Playback modes
    "touch_play_mode":      False,   # Single click = play, click again = stop
    "automix_enabled":      False,   # Auto-crossfade between queue tracks
    "automix_crossfade_sec": 3,      # Crossfade duration in seconds

    # Independent volumes
    "board_volume":         1.0,     # Soundboard FX volume (0.0 - 1.0)
    "queue_volume":         1.0,     # Queue/music volume (0.0 - 1.0)
    "board_gain_db":        0,       # Soundboard gain boost/cut in dB (-60 to +12, 0=unity)

    # Hotkeys
    "hotkeys": {
        "go_live":      "ctrl+shift+l",
        "panic":        "ctrl+shift+p",
        "mute":         "ctrl+shift+m",
        "timestamp":    "ctrl+shift+t",
        "gold_moment":  "ctrl+shift+g",
        "mini_mode":    "ctrl+shift+z",
    },

    # Mic
    "mic_input_device":     "Default (System)",
    "mic_duck_level":       0.3,

    # Whether the person routes audio through Voicemeeter (or a similar
    # virtual mixer) or directly — drives which guidance text shows for
    # each device picker in the Audio Routing panel. Doesn't change any
    # actual behavior by itself, just which help text is shown.
    "audio_setup_mode":     "voicemeeter",   # "voicemeeter" | "direct"

    # Mic processing — real-time NoiseGate/Compressor/Limiter chain,
    # plus optional live Pitch and Reverb.
    # Off by default: nothing changes until this is explicitly enabled
    # and an output device (a VB-Cable input) is selected.
    "mic_processing": {
        "enabled":         False,
        "preset":          "broadcast",   # gentle / broadcast / aggressive
        "output_device":   "",            # e.g. "CABLE-B" — substring match
        "pitch_semitones": 0.0,           # -12 to +12, 0 = unaffected
        "reverb_amount":   0.0,           # 0.0-1.0 wet mix, 0 = unaffected
    },

    # Auto sound leveling — LUFS-based loudness analysis for soundboard
    # and queue/deck audio, so everything plays back at a consistent
    # perceived volume regardless of how it was originally mixed.
    "auto_loudness_enabled":  True,
    "loudness_target_lufs":   -16.0,
    "loudness_cache":         {},   # file path -> {lufs, gain_db, gain_mult}

    # MIDI controller (e.g. Akai APC Mini MK2)
    "midi_enabled":         False,
    "midi_input_device":    "",
    "midi_output_device":   "",   # "" = same as input (typical for class-compliant devices)
    "midi_grid_mirror_soundboard": True,  # uncheck to use the grid as fully custom buttons instead
    "midi_mappings": {
        # action_id -> {"type": "note"|"cc", "number": int}
        # Soundboard grid pads are handled separately (they mirror
        # whatever bank is currently shown), not stored here.
    },
    # Fixed pad -> exact soundboard slot bindings, used only when grid
    # mirror is OFF. Each entry: {"note": int, "bank": int, "slot": int,
    # "on_color": str, "off_color": str, "blink_speed": str}. Unlike
    # mirror mode, these always trigger the same slot regardless of
    # which bank is currently shown on screen.
    "midi_slot_mappings": [],

    # Notes
    "note_tabs":            ["Show Notes", "Premises & Ideas"],
    "notes_content":        {"Show Notes": "", "Premises & Ideas": ""},

    # Countdown
    "countdown_presets":    [5, 10, 15, 30],

    # Quick Folders
    "folders": [
        {"label": f"Folder {i+1}", "path": "", "color": "", "text_color": ""}
        for i in range(6)
    ],

    # Websites
    "websites": [
        {"label": "Prankcast",  "url": "https://prankcast.com"},
        {"label": "Radio.co",   "url": "https://radio.co"},
        {"label": "TuneIn",     "url": "https://tunein.com"},
    ],

    # Discord
    "discord_webhook":      "",
    "discord_message":      "🔴 We're LIVE on Prankcast! {url}",
    "discord_enabled":      False,

    # Prankcast API (Dec 2026) — token from Prankcast → Settings →
    # Developers → API token. Chat logging needs the token; the live
    # badge works without one (token just makes it refresh faster).
    "prankcast_api_token":            "",
    "prankcast_chat_log_enabled":     True,
    "prankcast_status_badge_enabled": True,

    # VoIP.ms — show-line routing automation
    "voipms_enabled":         False,
    "voipms_api_username":    "",
    "voipms_api_password":    "",
    "voipms_did":             "",
    "voipms_live_routing":    "",   # e.g. "queue:7"
    "voipms_offline_routing": "",   # e.g. "ivr:3"

    # Snippets (kept for copy-paste blocks)
    "snippets": [
        {"label": "Prankcast Link", "text": "https://prankcast.com/your-username"},
        {"label": "Support Link",   "text": "Support the show: (your link here)"},
    ],

    # Browser preference
    "browser_preference":   "",

    # Session
    "timestamp_format":     "%H:%M:%S",
    "session_folder":       str(SESSION_DIR),

    # Recorder FX
    "recorder_fx_settings": copy.deepcopy(DEFAULT_RECORDER_FX),

    # Button customisation {type:index → {color, text_color, label}}
    "button_custom":        {},

    # Soundboard data — starts with 508 slots for new configs; grows automatically
    # (see _migrate) up to audio.SOUNDBOARD_MAX_SLOTS (4092) as banks require.
    # Channels 4092-4095 are reserved for FX/recorder/queue/Deck B.
    "soundboard":   [_slot(i) for i in range(508)],
    "pinned_slots": [_slot(i, pinned=True) for i in range(10)],

    # ── Soundboard appearance ────────────────────────────────────
    "playing_btn_color":        "",          # "" = auto-lighten
    "playing_btn_blink":        False,
    "playing_btn_blink_rate":   "medium",    # slow / medium / fast
    "bank_tab_highlight_color": "#0078d4",
    "bank_tab_highlight_bg":    "",          # "" = auto
    "nowplaying_flash_secs":    30,
    "custom_theme":             {},

    # ── Experimental features ─────────────────────────────────────
    # Icecast streaming
    "stream_host":           "broadcast.dialtribe.com",
    "stream_port":           80,
    "stream_mount":          "/live",
    "stream_user":           "source",
    "stream_password":       "",
    "stream_bitrate":        128,
    "stream_samplerate":     44100,
    "stream_audio_device":   "default",
    "stream_auto_reconnect": True,
    "stream_reconnect_attempts": 5,
    "stream_mask_numbers":   False,

    # Pre-show checklist
    "checklist":             DEFAULT_CHECKLIST,
    "checklist_enforce":     False,

    # Analytics
    "analytics_enabled":     True,

    # Marker export
    "marker_timezone":       "America/New_York",
}


# ═══════════════════════════════════════════════════════════════
# CONFIG MANAGER
# ═══════════════════════════════════════════════════════════════

class ConfigManager:

    def __init__(self):
        for d in [DATA_DIR, SESSION_DIR, RECORDING_DIR,
                  AUTOSAVE_DIR, LOG_DIR, ANALYTICS_DIR, MARKERS_DIR,
                  BACKUP_RECORDINGS_DIR]:
            d.mkdir(parents=True, exist_ok=True)
        # Serializes save() across threads. save() is called from ~74
        # sites including background workers (e.g. the loudness analyzer
        # thread writing loudness_cache), so two threads could otherwise
        # interleave writes to config.json and leave it truncated/corrupt.
        self._save_lock = threading.Lock()
        self.config = self._load()

    # ── Load / save ───────────────────────────────────────────────

    def _load(self) -> dict:
        if CONFIG_FILE.exists():
            try:
                with open(CONFIG_FILE, encoding="utf-8") as f:
                    saved = json.load(f)
                base = copy.deepcopy(DEFAULT_CONFIG)
                self._deep_merge(base, saved)
                self._migrate(base)
                return base
            except Exception as e:
                print(f"Config load error: {e}")
        return copy.deepcopy(DEFAULT_CONFIG)

    def save(self):
        # Lock + atomic write. The lock stops concurrent saves from
        # different threads interleaving. The temp-then-replace pattern
        # means config.json is never left half-written even if the app
        # is killed mid-save: os.replace is atomic on the same
        # filesystem, so readers always see either the complete old file
        # or the complete new one — never a truncated JSON that fails to
        # load on next launch (which would silently reset settings).
        with self._save_lock:
            tmp = f"{CONFIG_FILE}.tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.config, f, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, CONFIG_FILE)
            except Exception as e:
                print(f"Config save error: {e}")
                try:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                except Exception:
                    pass

    def backup(self) -> str | None:
        """Manual backup — called from Settings dialog."""
        self.save()
        ts  = datetime.now().strftime("%Y%m%d_%H%M%S")
        dst = DATA_DIR / f"config_backup_{ts}.json"
        try:
            shutil.copy2(CONFIG_FILE, dst)
            return str(dst)
        except Exception as e:
            log.warning("config.py:backup: %s", e)
            return None

    def startup_backup(self, keep: int = 5):
        """Automatic backup on every launch — keeps the last `keep` copies."""
        if not CONFIG_FILE.exists():
            return
        try:
            backup_dir = DATA_DIR / "config_backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            ts  = datetime.now().strftime("%Y%m%d_%H%M%S")
            dst = backup_dir / f"config_{ts}.json"
            shutil.copy2(CONFIG_FILE, dst)
            backups = sorted(backup_dir.glob("config_*.json"), reverse=True)
            for old in backups[keep:]:
                try:
                    old.unlink()
                except Exception as e:
                    log.warning("config.py:startup_backup: %s", e)
                    pass
        except Exception as e:
            log.warning("config.py:startup_backup: %s", e)
            pass

    # ── Migration from older versions ─────────────────────────────

    def _migrate(self, cfg: dict):
        """Bring any older config up to current schema."""
        # Ensure all soundboard slots exist for every bank
        needed = max(_total_slots(cfg["soundboard_groups"]), 256)
        # Cap at 4092 (audio.SOUNDBOARD_MAX_SLOTS) — channels 4092-4095 are
        # reserved for FX/recorder/queue/Deck B. This is a generous safety
        # ceiling, not a practical limit for any real soundboard setup.
        needed = min(needed, 4092)
        while len(cfg["soundboard"]) < needed:
            cfg["soundboard"].append(_slot(len(cfg["soundboard"])))

        # Ensure fx + text_color on all slots
        for slot in cfg["soundboard"] + cfg.get("pinned_slots", []):
            slot.setdefault("fx", copy.deepcopy(DEFAULT_FX))
            slot.setdefault("text_color", "")
            slot.setdefault("color", "")

        # Ensure pinned slots match count
        pc = cfg.get("pinned_count", 8)
        while len(cfg["pinned_slots"]) < pc:
            cfg["pinned_slots"].append(
                _slot(len(cfg["pinned_slots"]), pinned=True))

        # Ensure note_tabs and notes_content aligned
        for tab in cfg.get("note_tabs", []):
            cfg.setdefault("notes_content", {}). \
                setdefault(tab, "")

        # Ensure groups have color field
        for g in cfg.get("soundboard_groups", []):
            g.setdefault("color", "")

        # Migrate old audio_device key
        if "audio_device" in cfg:
            cfg.setdefault("audio_output_device", cfg.pop("audio_device"))

        # v4.1.0 new fields with safe defaults
        cfg.setdefault("show_name",         SHOW_NAME)
        cfg.setdefault("episode_number",    1)
        cfg.setdefault("title_template",    "Episode {n} — {date}")
        cfg.setdefault("prankcast_username", "")
        cfg.setdefault("recorder_fx_settings",
                       copy.deepcopy(DEFAULT_RECORDER_FX))
        cfg.setdefault("button_custom",     {})
        cfg.setdefault("countdown_presets", [5, 10, 15, 30])
        cfg.setdefault("recordings_folder", str(RECORDING_DIR))
        cfg.setdefault("recording_format",  "wav")
        cfg.setdefault("websites",          DEFAULT_CONFIG["websites"])
        cfg.setdefault("color_theme",       "Classic")
        cfg.setdefault("note_tabs",
                       ["Show Notes", "Premises & Ideas"])
        cfg.setdefault("mic_processing",
                       copy.deepcopy(DEFAULT_CONFIG["mic_processing"]))
        for _k, _v in DEFAULT_CONFIG["mic_processing"].items():
            cfg["mic_processing"].setdefault(_k, _v)
        cfg.setdefault("midi_slot_mappings", [])
        cfg.setdefault("auto_loudness_enabled", True)
        cfg.setdefault("loudness_target_lufs", -16.0)
        cfg.setdefault("loudness_cache", {})
        cfg.setdefault("audio_setup_mode", "voicemeeter")

    def _deep_merge(self, base: dict, override: dict):
        for k, v in override.items():
            if k in base and isinstance(base[k], dict) and isinstance(v, dict):
                self._deep_merge(base[k], v)
            else:
                base[k] = v

    # ── Theme ─────────────────────────────────────────────────────

    def apply_theme(self, name: str = None):
        """Update global C dict with chosen theme palette."""
        n = name or self.config.get("color_theme", "Classic")
        if n == "Custom":
            custom = self.config.get("custom_theme", {})
            # Fall back to Classic for any missing keys
            palette = dict(THEMES["Classic"])
            palette.update(custom)
        else:
            palette = THEMES.get(n, THEMES["Classic"])
        C.update(palette)
        self.config["bg_color"] = palette["bg"]
        return palette

    # ── Soundboard helpers ────────────────────────────────────────

    def bank_range(self, bank_idx: int) -> tuple[int, int]:
        """Return (start_abs_index, slot_count) for a bank. If bank_idx
        is out of range (e.g. a stale MIDI slot mapping referencing a
        bank that's since been deleted), returns a count of 0 rather
        than silently pointing at bank 0's slots — every caller guards
        with `0 <= slot < count`, so a 0 count makes the bad reference
        reject cleanly instead of triggering the wrong sound."""
        start = 0
        for i, g in enumerate(self.config["soundboard_groups"]):
            size = g.get("rows", 2) * g.get("cols", 8)
            if i == bank_idx:
                return start, size
            start += size
        return start, 0

    def bank_of_slot(self, abs_idx: int) -> tuple[int, int]:
        """Reverse of bank_range: given an absolute soundboard slot index,
        return (bank_idx, offset_within_bank). Falls back to (0, abs_idx)
        if the index doesn't fall within any known bank."""
        start = 0
        for i, g in enumerate(self.config["soundboard_groups"]):
            size = g.get("rows", 2) * g.get("cols", 8)
            if start <= abs_idx < start + size:
                return i, abs_idx - start
            start += size
        return 0, abs_idx

    def export_bank(self, bank_idx: int) -> dict:
        start, count = self.bank_range(bank_idx)
        g = self.config["soundboard_groups"][bank_idx]
        return {
            "name":  g["name"],
            "rows":  g["rows"],
            "cols":  g["cols"],
            "color": g.get("color", ""),
            "slots": copy.deepcopy(
                self.config["soundboard"][start:start + count]),
        }

    def import_bank(self, bank_idx: int, data: dict):
        start, count = self.bank_range(bank_idx)
        for j, slot in enumerate(data.get("slots", [])[:count]):
            if start + j < len(self.config["soundboard"]):
                self.config["soundboard"][start + j] = slot

    # ── Button custom helpers ─────────────────────────────────────

    def get_btn_custom(self, btn_type: str, index: int = 0) -> dict:
        key = f"{btn_type}:{index}"
        return self.config.get("button_custom", {}).get(key, {})

    def set_btn_custom(self, btn_type: str, index: int, data: dict):
        key = f"{btn_type}:{index}"
        bc  = self.config.setdefault("button_custom", {})
        if data:
            bc[key] = data
        else:
            bc.pop(key, None)

    def has_any_custom_colors(self) -> bool:
        return any("color" in v
                   for v in self.config.get("button_custom", {}).values())

    def clear_custom_colors(self):
        for d in self.config.get("button_custom", {}).values():
            d.pop("color", None)
            d.pop("text_color", None)

    # ── Post-show helpers ─────────────────────────────────────────

    def format_title(self, duration_str: str = "") -> str:
        """Render title template with current episode number and date."""
        tmpl = self.config.get(
            "title_template", "Episode {n} — {date}")
        n    = self.config.get("episode_number", 1)
        date = datetime.now().strftime("%B %d, %Y")
        return (tmpl
                .replace("{n}",        str(n))
                .replace("{date}",     date)
                .replace("{duration}", duration_str)
                .replace("{show}",     self.config.get("show_name", SHOW_NAME)))

    def increment_episode(self):
        self.config["episode_number"] = \
            self.config.get("episode_number", 1) + 1


# ── Colour utilities ──────────────────────────────────────────────

def lighten(hex_col: str, factor: float = 1.3) -> str:
    h       = hex_col.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return "#{:02x}{:02x}{:02x}".format(
        min(255, int(r * factor)),
        min(255, int(g * factor)),
        min(255, int(b * factor)))


def darken(hex_col: str, factor: float = 0.7) -> str:
    """Darken a hex colour by multiplying each channel by factor (< 1.0 = darker)."""
    h       = hex_col.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return "#{:02x}{:02x}{:02x}".format(
        max(0, int(r * factor)),
        max(0, int(g * factor)),
        max(0, int(b * factor)))


def fs(cfg, delta: int = 0) -> int:
    return max(8, cfg.config.get("font_size", 11) + delta)


# ── Bipolar boost/trim mapping ─────────────────────────────────────
# Used by the soundboard Boost/Trim slider: 0dB (unity) sits at the
# exact middle of the slider. Below middle cuts down to near-silence;
# above middle boosts up to +12dB. The slider itself stays a plain
# 0.0-1.0 control — these just convert to/from the actual dB value so
# "unity" can be pinned in the middle even though the range is
# asymmetric (a lot more room to cut than to boost).
BOOST_MIN_DB = -60.0
BOOST_MAX_DB = 12.0


def boost_db_to_raw(db: float) -> float:
    db = max(BOOST_MIN_DB, min(BOOST_MAX_DB, db))
    if db <= 0:
        return 0.5 * (db - BOOST_MIN_DB) / (0 - BOOST_MIN_DB)
    return 0.5 + 0.5 * (db / BOOST_MAX_DB)


def boost_raw_to_db(raw: float) -> float:
    raw = max(0.0, min(1.0, raw))
    if raw <= 0.5:
        return BOOST_MIN_DB + (raw / 0.5) * (0 - BOOST_MIN_DB)
    return ((raw - 0.5) / 0.5) * BOOST_MAX_DB


def boost_db_label(db: float) -> str:
    if db > 0.05:
        return f"+{db:.0f} dB"
    if db < -0.05:
        return f"{db:.0f} dB"
    return "0 dB"
