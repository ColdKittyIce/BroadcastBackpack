"""
main.py — IceCat Show Companion v4.1.0
Application entry point and main window orchestrator.
"""

import os, sys, time, logging, threading
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

import customtkinter as ctk
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("dark-blue")

import tkinter as tk
from tkinter import messagebox

from config import (
    ConfigManager, C, VERSION, APP_NAME,
    LOG_DIR, DATA_DIR, STREAM_HOST, STREAM_PORT,
    ANALYTICS_DIR, BACKUP_RECORDINGS_DIR, normalize_hotkey_combo,
    boost_raw_to_db
)
from audio   import AudioManager, RecorderManager, MicManager, MicProcessor
from ui_midi_learn import flash_widget
from network import NetworkMonitor, DiscordWebhook, MicroSIPListener
from voipms  import VoipMsClient
from streaming import StreamEngine, StreamState
from analytics import AnalyticsManager
from prankcast_api import StatusPoller, ChatPoller
import update_check

# ── DnD ───────────────────────────────────────────────────────────
try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    HAS_DND = True
except ImportError:
    HAS_DND = False

# ── Hotkeys ───────────────────────────────────────────────────────
try:
    import keyboard as kb
    HAS_KEYBOARD = True
except ImportError:
    HAS_KEYBOARD = False


def _setup_logging():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    fh = RotatingFileHandler(
        LOG_DIR / "icecat.log",
        maxBytes=2_000_000, backupCount=3,
        encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter(
        "%(asctime)s  %(levelname)-7s  %(name)s  %(message)s"))
    ch = logging.StreamHandler()
    ch.setLevel(logging.WARNING)
    root.addHandler(fh)
    root.addHandler(ch)


log = logging.getLogger("icecat.main")


# ═══════════════════════════════════════════════════════════════
# APPLICATION
# ═══════════════════════════════════════════════════════════════

class IceCatApp(ctk.CTk if not HAS_DND else TkinterDnD.Tk):

    def __init__(self):
        super().__init__()

        # ── Config + theme ────────────────────────────────────────
        self.cfg      = ConfigManager()
        self.cfg.startup_backup()
        self.cfg.apply_theme()

        # ── Audio ─────────────────────────────────────────────────
        out_dev = self.cfg.config.get("audio_output_device","")
        if out_dev == "Default (System)": out_dev = ""
        self.audio    = AudioManager()
        self.audio.attach_loudness(self.cfg)
        if out_dev:
            self.audio.reinit(out_dev)
        # Initialize independent volumes from config
        self.audio.set_board_volume(self.cfg.config.get("board_volume", 1.0))
        self.audio.set_queue_volume(self.cfg.config.get("queue_volume", 1.0))
        self.audio.set_board_gain_db(self.cfg.config.get("board_gain_db", 0))
        
        self.recorder = RecorderManager(
            self.cfg.config.get(
                "recordings_folder",
                str(DATA_DIR / "recordings")))
        self.mic = MicManager(self.cfg)
        self.mic_processor = MicProcessor(self.cfg)
        # If processing was left enabled from a previous session,
        # start it shortly after launch (after the window/toast exist)
        # rather than blocking startup on it.
        self.after(2000, self._maybe_autostart_mic_processing)
        # Quietly ask GitHub whether a newer release exists
        self.after(8000, self._check_for_updates)

        # ── Network ───────────────────────────────────────────────
        self.net      = NetworkMonitor(STREAM_HOST, STREAM_PORT)
        self.microsip = MicroSIPListener(self)
        self.discord  = DiscordWebhook()
        self.voipms   = VoipMsClient()

        # ── Streaming + Analytics ─────────────────────────────────
        self.stream    = StreamEngine(self.cfg.config)
        self.stream.set_status_callback(self._on_stream_state)
        self.analytics = AnalyticsManager(ANALYTICS_DIR)

        # ── Backup recording (safety net if the stream connection dies) ──
        from backup_recorder import BackupRecorder
        self.backup_recorder = BackupRecorder(self.cfg.config,
                                              BACKUP_RECORDINGS_DIR)

        # ── Prankcast chat (pinned window + docked tab, own processes) ──
        from prankcast_chat import ChatWindowManager, DockedChatWindowManager
        self.chat_window        = ChatWindowManager()
        self.chat_window_docked = DockedChatWindowManager()

        # ── State ─────────────────────────────────────────────────
        self._live         = False
        self._live_start   = None
        self._live_wall    = None   # wall-clock datetime of GO LIVE
        self._live_h = self._live_m = self._live_s = 0
        self._stream_pending = False  # True while waiting for stream to connect
        self._stream_failsafe_job = None
        self._cd_running   = False
        self._cd_total     = 0
        self._cd_end       = 0.0
        self._sw_running   = False
        self._sw_paused    = False
        self._sw_start     = 0.0
        self._sw_elapsed   = 0.0
        self._sw_laps      = []
        self._mini_mode    = False
        self._mini_win     = None
        self._undo_stack:  list = []

        # ── Window ────────────────────────────────────────────────
        self.title(f"{APP_NAME}  v{VERSION}")
        self._restore_window_geometry()
        self.minsize(1100, 700)
        self.configure(bg=C["bg"])
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        op = self.cfg.config.get("opacity", 1.0)
        if op < 1.0:
            self.attributes("-alpha", op)

        # Store app ref on root for child widgets
        self._app = self

        # Global "click a control to MIDI-learn it" mode (Mixxx-style).
        # OFF by default so nothing about existing click behavior changes.
        self.midi_learn_mode = False
        # Which MIDI-mapped action_ids are physically held down right
        # now, for the HELD/Active LED color and on-screen flash.
        # Which MIDI-mapped action_ids/notes are physically held down
        # right now, for the HELD/Active LED color and on-screen flash.
        # Maps key -> timestamp added, so a held state auto-expires
        # (see _midi_is_held below) if a controller/mode never sends a
        # release message for some reason — otherwise a single dropped
        # release would lock that pad's LED on HELD forever.
        self._midi_active_actions = {}
        # Last (color, behavior) or button-LED state actually sent per
        # note, so the LED tick only sends when something changed —
        # repeatedly re-sending an unchanged "blink" command every tick
        # can reset the pad's blink animation on the hardware before it
        # ever completes a visible on/off cycle.
        self._led_last_sent = {}
        # control_id -> on-screen widget, so a physical MIDI press can
        # flash it. Populated by ui_midi_learn.attach_midi_learn().
        self.midi_flash_widgets = {}

        # ── Build UI ──────────────────────────────────────────────
        self._build_ui()

        # ── DnD root handler ─────────────────────────────────────
        if HAS_DND:
            try:
                self.drop_target_register(DND_FILES)
                self.dnd_bind("<<Drop>>", self._on_dnd_drop)
            except Exception as e:
                log.warning(f"DnD register: {e}")

        # ── Hotkeys ───────────────────────────────────────────────
        self.register_hotkeys()

        # ── Network monitor ───────────────────────────────────────
        self.net.start(on_change=self._on_net_change)
        self.microsip.start()

        # ── Prankcast API (status badge + live chat logging) ─────
        # Pollers run on their own threads; every callback is bounced
        # onto the UI thread with .after(0, ...) before touching widgets.
        self._pc_live_seen       = False
        self._pc_mismatch_count  = 0
        self._pc_mismatch_warned = False
        self._pc_chat_count      = 0
        self.pc_status = StatusPoller(
            get_handle=lambda: self.cfg.config.get("prankcast_username", ""),
            get_token=lambda: self.cfg.config.get("prankcast_api_token", ""),
            on_update=lambda res: self.after(0, self._on_pc_status, res))
        self.pc_chat = ChatPoller(
            get_token=lambda: self.cfg.config.get("prankcast_api_token", ""),
            on_messages=lambda msgs: self.after(0, self._on_pc_chat, msgs),
            on_error=lambda text, fatal: self.after(
                0, self._on_pc_chat_error, text, fatal))
        self.apply_prankcast_settings()

        # ── Timers ───────────────────────────────────────────────
        self.after(500,  self._tick_live)
        self.after(750,  self._tick_countdown)
        self.after(250,  self._tick_stopwatch)
        self.after(5000, self._autosave_config)

        log.info(f"{APP_NAME} v{VERSION} started")

    # ── UI Build ──────────────────────────────────────────────────

    def _build_ui(self):
        from ui_header      import HeaderFrame, MenuBarFrame
        from ui_soundboard  import SoundboardFrame
        from ui_right_panel import RightPanel
        from ui_bottom      import BottomStrip
        from ui_decks       import MixerView
        from ui_toast       import ToastManager

        # Toast notification system — attach to root so toasts overlay
        # any tab content. Must be created BEFORE child frames so notify()
        # is safe to call from anywhere downstream during build.
        self.toast = ToastManager(self)

        # Menu bar
        self.menu_bar = MenuBarFrame(self, self)
        self.menu_bar.pack(fill="x", side="top")

        # Header — full width
        self.header = HeaderFrame(self, self)
        self.header.pack(fill="x", side="top")
        tk.Frame(self, bg=C["border"], height=1).pack(fill="x", side="top")

        # ── Tab bar (SOUNDBOARD | MIXER) ──────────────────────────
        tab_bar = tk.Frame(self, bg=C["bg2"], height=36)
        tab_bar.pack(fill="x", side="top")
        tab_bar.pack_propagate(False)

        self._active_tab = tk.StringVar(value="soundboard")

        def _tab_btn(parent, label, key):
            def _switch():
                self._active_tab.set(key)
                _refresh_tabs()
            b = tk.Button(
                parent, text=label,
                bg=C["bg2"], fg=C["text_dim"],
                activebackground=C["blue_mid"],
                activeforeground=C["text_hi"],
                relief="flat", bd=0, padx=20,
                font=("Segoe UI", 11, "bold"),
                cursor="hand2",
                command=_switch)
            b.pack(side="left", fill="y")
            return b

        self._tab_btn_board  = _tab_btn(tab_bar, "🎛  SOUNDBOARD", "soundboard")
        self._tab_btn_mixer  = _tab_btn(tab_bar, "🎚  MIXER",      "mixer")
        tk.Frame(tab_bar, bg=C["border"], width=1).pack(side="left", fill="y")

        def _refresh_tabs():
            active = self._active_tab.get()
            for btn, key in ((self._tab_btn_board, "soundboard"),
                             (self._tab_btn_mixer,  "mixer")):
                if key == active:
                    btn.configure(bg=C["blue_mid"], fg=C["text_hi"],
                                  font=("Segoe UI", 11, "bold"))
                else:
                    btn.configure(bg=C["bg2"], fg=C["text_dim"],
                                  font=("Segoe UI", 11, "normal"))
            if active == "soundboard":
                self._mixer_outer.pack_forget()
                self._board_outer.pack(fill="both", expand=True, side="top")
            else:
                self._board_outer.pack_forget()
                self._mixer_outer.pack(fill="both", expand=True, side="top")

        tk.Frame(tab_bar, bg=C["border"], height=2).pack(
            side="bottom", fill="x")

        # ── Outer row: content LEFT | right panel RIGHT ────────────
        outer = tk.Frame(self, bg=C["bg"])
        outer.pack(fill="both", expand=True, side="top")

        # Right panel — always visible
        self.right_panel = RightPanel(
            outer, self.cfg, self.audio,
            mic=self.mic,
            app=self,
            get_elapsed=self._get_elapsed_str,
            get_is_live=lambda: self._live)
        self.right_panel.pack(side="right", fill="y")
        tk.Frame(outer, bg=C["border"], width=1).pack(side="right", fill="y")

        # Content area — tabs swap here
        content = tk.Frame(outer, bg=C["bg"])
        content.pack(side="left", fill="both", expand=True)

        # ── SOUNDBOARD tab content ─────────────────────────────────
        self._board_outer = tk.Frame(content, bg=C["bg"])

        # Bottom strip lives inside soundboard tab
        self.bottom = BottomStrip(
            self._board_outer, self.cfg, self.audio,
            get_elapsed=self._get_elapsed_str,
            get_is_live=lambda: self._live)
        self.bottom.pack(fill="x", side="bottom")
        tk.Frame(self._board_outer, bg=C["border"], height=1).pack(
            fill="x", side="bottom")

        self.soundboard = SoundboardFrame(
            self._board_outer, self.cfg, self.audio,
            session_log=self.right_panel.session_log, app=self)
        self.soundboard.pack(fill="both", expand=True)

        # ── MIXER tab content ──────────────────────────────────────
        self._mixer_outer = tk.Frame(content, bg=C["bg"])

        self.mixer = MixerView(
            self._mixer_outer, self.cfg, self.audio,
            session_log=self.right_panel.session_log, app=self)
        self.mixer.pack(fill="both", expand=True)

        # Show soundboard tab first
        _refresh_tabs()

        # Wire references
        self.bottom.session_log       = self.right_panel.session_log
        self.bottom.notes.session_log = self.right_panel.session_log
        # queue_panel points to mixer for hotkey compat
        self.queue_panel              = self.mixer

        # ── MIDI controller (e.g. Akai APC Mini MK2) ────────────────
        from midi import MidiManager
        self.midi = MidiManager(self.cfg)
        if self.cfg.config.get("midi_enabled", False):
            in_dev  = self.cfg.config.get("midi_input_device", "")
            out_dev = self.cfg.config.get("midi_output_device", "") or in_dev
            if in_dev:
                try:
                    if self.midi.connect(in_dev, out_dev):
                        self.register_midi()
                except Exception as e:
                    log.warning(f"main.py:__init__ MIDI connect: {e}")
        self._midi_action_led_tick()

    # ── Live / broadcast ──────────────────────────────────────────

    def _update_local_record_btn(self, is_recording: bool):
        """Reflect local/backup-recording state on the header's record
        indicator IF the header actually implements an updater for it.

        The header currently has no dedicated local-record status
        button — update_local_record_btn was referenced from three
        places but never existed on HeaderFrame, so calling it raised
        AttributeError. In _end_live that call sat *before* the
        Post-Show dialog with no try/except, so whenever backup
        recording was running, ending the show threw here and the
        Post-Show dialog never appeared. Routing every call through
        this guard means a missing header method can never again block
        show start/end; if a real indicator button is added later,
        this lights it up automatically with no further changes."""
        fn = getattr(self.header, "update_local_record_btn", None)
        if callable(fn):
            try:
                fn(is_recording)
            except Exception as e:
                log.warning("main.py:_update_local_record_btn: %s", e)

    def toggle_local_record(self):
        """The header's Record button, under GO LIVE — records a show
        locally to a rotating-chunk MP3, completely independent of
        going live/streaming. Same underlying BackupRecorder the
        automatic live-show backup uses; this is just a manual, direct
        way to start/stop it without touching the stream at all."""
        try:
            if self.backup_recorder.is_running():
                self.backup_recorder.stop()
            else:
                self.backup_recorder.start()
            self._update_local_record_btn(
                self.backup_recorder.is_running())
        except Exception as e:
            log.warning("main.py:toggle_local_record: %s", e)

    def manual_go_live(self):
        if self._live:
            self._end_live()
        elif self._stream_pending:
            # Cancel the pending stream connection
            self._stream_pending = False
            if self._stream_failsafe_job:
                self.after_cancel(self._stream_failsafe_job)
                self._stream_failsafe_job = None
            threading.Thread(target=self.stream.stop, daemon=True).start()
            self.header.set_on_air(False)
            log.info("GO LIVE cancelled by user")
        else:
            self._start_live()

    def _start_live(self):
        """Phase 1 — attempt stream connection. Timer starts when stream confirms LIVE."""
        self._stream_pending = True
        self.header.set_connecting()

        # Failsafe — if stream hasn't connected within 20s, start anyway
        self._stream_failsafe_job = self.after(
            20_000, self._stream_failsafe)

        # Start stream in background
        threading.Thread(target=self.stream.start, daemon=True).start()
        log.info("GO LIVE pressed — awaiting stream connection")

    def _stream_failsafe(self):
        """Start the show timer even if stream never connected."""
        if not self._stream_pending:
            return
        log.warning("Stream did not connect within 20s — starting show anyway")
        self._stream_pending = False
        self._stream_failsafe_job = None
        self._begin_live(stream_ok=False)

    def _begin_live(self, stream_ok: bool = True):
        """Phase 2 — officially start the show clock and session log."""
        self._live       = True
        self._live_start = time.monotonic()
        self._live_wall  = datetime.now()
        self._live_h = self._live_m = self._live_s = 0
        self.header.set_on_air(True)
        self.right_panel.session_log.log_live_start()

        # Prankcast API — reset per-show state, start chat logging
        self._pc_live_seen       = False
        self._pc_mismatch_count  = 0
        self._pc_mismatch_warned = False
        self._pc_chat_count      = 0
        try:
            self.apply_prankcast_settings()
        except Exception as e:
            log.warning("main.py:_begin_live prankcast: %s", e)

        if self.cfg.config.get("backup_recording_enabled", False):
            try:
                self.backup_recorder.start()
                self._update_local_record_btn(True)
            except Exception as e:
                log.warning("main.py:_begin_live backup_recorder: %s", e)

        # Analytics
        self.analytics.start_show(self._live_wall)

        if not stream_ok:
            self.right_panel.session_log.log_event(
                "⚠ Stream did not connect — show started without stream")

        # Discord notification
        if self.cfg.config.get("discord_enabled"):
            self.discord.fire(
                self.cfg.config.get("discord_webhook",""),
                self.cfg.config.get("discord_message",""),
                self.cfg.config.get("prankcast_url",""))

        # VoIP.ms show-line routing automation
        try:
            if self.cfg.config.get("voipms_enabled", False):
                self.voipms.set_routing(
                    self.cfg.config.get("voipms_api_username", ""),
                    self.cfg.config.get("voipms_api_password", ""),
                    self.cfg.config.get("voipms_did", ""),
                    self.cfg.config.get("voipms_live_routing", ""),
                    on_result=lambda ok, msg: self.after(
                        0, self._voipms_on_result, ok, msg, True))
        except Exception as e:
            log.warning("main.py:_begin_live voipms: %s", e)

        log.info("LIVE started")

    def _end_live(self):
        self._live           = False
        self._stream_pending = False
        if self._stream_failsafe_job:
            self.after_cancel(self._stream_failsafe_job)
            self._stream_failsafe_job = None

        # VoIP.ms show-line routing automation
        try:
            if self.cfg.config.get("voipms_enabled", False):
                self.voipms.set_routing(
                    self.cfg.config.get("voipms_api_username", ""),
                    self.cfg.config.get("voipms_api_password", ""),
                    self.cfg.config.get("voipms_did", ""),
                    self.cfg.config.get("voipms_offline_routing", ""),
                    on_result=lambda ok, msg: self.after(
                        0, self._voipms_on_result, ok, msg, False))
        except Exception as e:
            log.warning("main.py:_end_live voipms: %s", e)

        dur_str   = (f"{self._live_h:02d}:"
                     f"{self._live_m:02d}:"
                     f"{self._live_s:02d}")
        elapsed_s = (time.monotonic() - self._live_start
                     if self._live_start else 0)

        # Each end-of-show cleanup step is guarded individually so that
        # one failure can't prevent the Post-Show dialog from appearing.
        # The dialog is the thing the host actually needs at end of show
        # (title/description to post, marker export, archive) — it must
        # be the one step that always fires. A prior bug where an
        # undefined header method threw here silently swallowed the
        # whole back half of this method, including the dialog.
        try:
            self.header.set_on_air(False)
        except Exception as e:
            log.warning("main.py:_end_live set_on_air: %s", e)
        try:
            self.right_panel.session_log.log_live_end(dur_str)
        except Exception as e:
            log.warning("main.py:_end_live log_live_end: %s", e)
        self._live_h = self._live_m = self._live_s = 0
        try:
            self.header.update_live(0, 0, 0)
        except Exception as e:
            log.warning("main.py:_end_live update_live: %s", e)

        # Prankcast API — stop chat logging, note the count, refresh badge
        try:
            self.pc_chat.stop()
            if self._pc_chat_count:
                self.right_panel.session_log.log_event(
                    f"💬 {self._pc_chat_count} chat message(s) logged "
                    f"this show")
            self.after(8000, self.pc_status.check_now)
        except Exception as e:
            log.warning("main.py:_end_live prankcast: %s", e)

        # Stop stream
        try:
            threading.Thread(target=self.stream.stop, daemon=True).start()
        except Exception as e:
            log.warning("main.py:_end_live stream stop: %s", e)

        try:
            if self.backup_recorder.is_running():
                threading.Thread(target=self.backup_recorder.stop,
                                 daemon=True).start()
                self._update_local_record_btn(False)
        except Exception as e:
            log.warning("main.py:_end_live backup_recorder: %s", e)

        # Analytics
        try:
            self.analytics.end_show(elapsed_s)
        except Exception as e:
            log.warning("main.py:_end_live end_show: %s", e)

        log.info(f"LIVE ended — {dur_str}")
        self._show_post_dialog(dur_str)

    def _voipms_on_result(self, success: bool, message: str, live: bool):
        """Callback for VoIP.ms show-line routing updates — always runs
        on the main thread via .after()."""
        if success:
            self.header.set_show_line_status("live" if live else "offline")
            self.right_panel.session_log.log_event(message)
        else:
            self.header.set_show_line_status("error")
            self.right_panel.session_log.log_event(f"⚠ {message}")
            self.toast.show(message, level="warning")

    def _tick_live(self):
        if self._live and self._live_start:
            elapsed      = time.monotonic() - self._live_start
            self._live_h = int(elapsed // 3600)
            self._live_m = int((elapsed % 3600) // 60)
            self._live_s = int(elapsed % 60)
            self.header.update_live(
                self._live_h, self._live_m, self._live_s)
        self.after(500, self._tick_live)

    def _get_elapsed_str(self) -> str:
        if not self._live:
            return ""
        return (f"{self._live_h:02d}:"
                f"{self._live_m:02d}:"
                f"{self._live_s:02d}")

    # ── Prankcast API ─────────────────────────────────────────────

    def apply_prankcast_settings(self):
        """Start/stop the status badge and chat logging to match
        Settings. Safe to call any time (startup, GO LIVE, Settings
        save)."""
        c = self.cfg.config
        if c.get("prankcast_status_badge_enabled", True):
            self.pc_status.start()
        else:
            self.pc_status.stop()
            self.header.set_prankcast_status("disabled")

        want_chat = (self._live
                     and c.get("prankcast_chat_log_enabled", True)
                     and bool(c.get("prankcast_api_token", "").strip()))
        if want_chat and not self.pc_chat.is_running():
            self.pc_chat.start(from_now=True)
            log.info("Prankcast chat logging started")
        elif not want_chat and self.pc_chat.is_running():
            self.pc_chat.stop()
            log.info("Prankcast chat logging stopped")

    def _on_pc_status(self, res: dict):
        """Status API result — runs on the UI thread."""
        if not self.cfg.config.get("prankcast_status_badge_enabled", True):
            return
        if not res.get("ok"):
            self.header.set_prankcast_status("error")
            return
        if res["live"]:
            self._pc_mismatch_count = 0
            self.header.set_prankcast_status("live", res.get("listeners", 0))
            if self._live and not self._pc_live_seen:
                self._pc_live_seen = True
                title = res.get("title", "")
                self.right_panel.session_log.log_event(
                    "✅ Prankcast shows you live"
                    + (f" — {title}" if title else ""))
            return
        # Prankcast says off air.
        live_for = (time.monotonic() - self._live_start
                    if (self._live and self._live_start) else 0)
        if self._live and live_for > 60:
            # Give Prankcast a minute to catch up after GO LIVE, then
            # warn once if two checks in a row still say off air.
            self._pc_mismatch_count += 1
            self.header.set_prankcast_status("mismatch")
            if self._pc_mismatch_count >= 2 and not self._pc_mismatch_warned:
                self._pc_mismatch_warned = True
                msg = "Prankcast doesn't show you live — check the stream"
                self.right_panel.session_log.log_event(f"⚠ {msg}")
                try:
                    self.toast.show(msg, level="warning")
                except Exception as e:
                    log.warning("main.py:_on_pc_status toast: %s", e)
        else:
            self.header.set_prankcast_status("offline")

    def _on_pc_chat(self, msgs: list):
        """New chat messages — runs on the UI thread."""
        if not self._live:
            return
        sl = self.right_panel.session_log
        for m in msgs:
            try:
                if m.get("type") == "server":
                    continue                   # room notices, not chat
                a  = m.get("author") or {}
                rt = m.get("reply_to")
                sl.log_chat(
                    a.get("name") or "?",
                    m.get("text") or "",
                    kind=("bot" if (m.get("type") == "bot"
                                    or a.get("is_bot")) else "message"),
                    reply_to=(rt.get("name", "")
                              if isinstance(rt, dict) else ""),
                    whisper=bool(m.get("whisper")),
                    image=bool(m.get("image_url")))
                self._pc_chat_count += 1
            except Exception as e:
                log.warning("main.py:_on_pc_chat: %s", e)

    def _on_pc_chat_error(self, text: str, fatal: bool):
        log.warning(text)
        if self._live:
            self.right_panel.session_log.log_event(f"⚠ {text}")
        if fatal:
            try:
                self.toast.show(text, level="warning")
            except Exception as e:
                log.warning("main.py:_on_pc_chat_error toast: %s", e)

    # ── Post-show dialog ──────────────────────────────────────────

    def _show_post_dialog(self, dur_str: str):
        from ui_dialogs import PostShowDialog
        summary   = self.right_panel.session_log.get_summary_text()
        log_lines = self.right_panel.session_log.entries_as_lines()
        self.after(400, lambda: PostShowDialog(
            self, self.cfg,
            duration_str=dur_str,
            session_summary=summary,
            log_lines=log_lines,
            go_live_wall=self._live_wall))

    # ── Panic ─────────────────────────────────────────────────────

    def panic(self):
        self.audio.stop_all()
        self.soundboard.stop_all()
        if self.recorder.state == "playing":
            self.recorder.stop_playback()
        self.header.flash_red()
        self.right_panel.session_log.log_event("🚨 PANIC")
        self.analytics.record_panic()
        log.warning("PANIC fired")

    # ── Pause / Resume all audio ───────────────────────────────────

    def toggle_pause_all(self):
        """Pause or resume everything currently playing — soundboard
        sounds and both decks. Decks are paused/resumed through their
        own _play_pause() so their elapsed-time tracking and play/pause
        icon stay correct; a channel that's already paused reports
        get_busy()==False in pygame, so decks must be paused BEFORE the
        global pygame pause, and resumed AFTER the global unpause, or
        _play_pause() will misread their state and restart the track."""
        if not getattr(self, "_paused_all", False):
            self._paused_decks = []
            try:
                for deck in (self.mixer.deck_a, self.mixer.deck_b):
                    if deck._playing:
                        deck._play_pause()
                        self._paused_decks.append(deck)
            except Exception as e:
                log.warning("main.py:toggle_pause_all (pause decks): %s", e)
            try:
                self.audio.pause_all()
                self.audio.notify_pause_all()
            except Exception as e:
                log.warning("main.py:toggle_pause_all (pause audio): %s", e)
            self._paused_all = True
            self.header.set_pause_state(True)
        else:
            try:
                self.audio.unpause_all()
                self.audio.notify_resume_all()
            except Exception as e:
                log.warning("main.py:toggle_pause_all (unpause audio): %s", e)
            try:
                for deck in getattr(self, "_paused_decks", []):
                    if deck._paused:
                        deck._play_pause()
            except Exception as e:
                log.warning("main.py:toggle_pause_all (resume decks): %s", e)
            self._paused_decks = []
            self._paused_all = False
            self.header.set_pause_state(False)

    # ── Stop all audio ──────────────────────────────────────────────

    def stop_all_audio(self):
        """Hard-stop everything — soundboard sounds and both decks.
        Unlike toggle_pause_all(), this is not resumable: decks reset
        to their stopped state via their own _stop() (which correctly
        resets elapsed time, seek bar, and icon), and any pending pause
        state is cleared since there's nothing left to resume."""
        try:
            self.mixer.deck_a._stop()
            self.mixer.deck_b._stop()
        except Exception as e:
            log.warning("main.py:stop_all_audio (decks): %s", e)
        try:
            self.soundboard.stop_all()
        except Exception as e:
            log.warning("main.py:stop_all_audio (soundboard): %s", e)
        try:
            self.audio.stop_all()
        except Exception as e:
            log.warning("main.py:stop_all_audio (audio): %s", e)
        self._paused_all = False
        self._paused_decks = []
        try:
            self.header.set_pause_state(False)
        except Exception as e:
            log.warning("main.py:stop_all_audio (reset pause btn): %s", e)

    # ── Notify (toast + log) ──────────────────────────────────────

    def notify(self, msg: str, level: str = "info",
               action_label: str = None, on_action=None):
        """
        Show a non-intrusive toast notification AND log it.
        Safe to call from any thread.
        level: "info" | "warn" | "error"

        Optional action_label + on_action adds an in-toast button
        (e.g. an "Undo" button for destructive actions).
        """
        log_fn = {"info":  log.info,
                  "warn":  log.warning,
                  "error": log.error}.get(level, log.info)
        try: log_fn(msg)
        except Exception: pass
        try:
            if getattr(self, "toast", None):
                self.toast.show(msg, level, action_label, on_action)
        except Exception:
            pass  # toast must never break the caller

    # ── Mute ─────────────────────────────────────────────────────

    def toggle_mute(self):
        muted = self.audio.toggle_mute()
        self.header.set_mute_state(muted)
        if self._mini_win:
            try:
                self._mini_win.update_mute(muted)
            except Exception as e:
                log.warning("main.py:toggle_mute: %s", e)

    # ── Volume ────────────────────────────────────────────────────

    def set_master_volume(self, v):
        self.audio.set_master_volume(float(v))

    # ── Countdown ────────────────────────────────────────────────

    def start_countdown(self):
        try:
            raw = self.right_panel.bits_section.cd_entry.get().strip()
        except Exception:
            return
        parts = raw.split(":")
        try:
            if len(parts) == 2:
                mm, ss = int(parts[0]), int(parts[1])
            elif len(parts) == 1:
                mm, ss = int(parts[0]), 0
            else:
                return
        except ValueError:
            return
        total = mm * 60 + ss
        if total <= 0:
            return
        self._cd_total   = total
        self._cd_end     = time.monotonic() + total
        self._cd_running = True
        self.right_panel.session_log.log_countdown_start(mm, ss)

    def quick_countdown(self, minutes: int):
        self._cd_total   = minutes * 60
        self._cd_end     = time.monotonic() + self._cd_total
        self._cd_running = True

    def stop_countdown(self):
        self._cd_running = False
        self.header.update_countdown(0, 0, urgent=False)

    def _tick_countdown(self):
        if self._cd_running:
            remaining = self._cd_end - time.monotonic()
            if remaining <= 0:
                self._cd_running = False
                self.header.update_countdown(0, 0, urgent=False)
                self.right_panel.session_log.log_countdown_end()
            else:
                mm = int(remaining // 60)
                ss = int(remaining % 60)
                self.header.update_countdown(
                    mm, ss, urgent=remaining <= 30)
        self.after(500, self._tick_countdown)

    # ── Stopwatch ───────────────────────────────────────────────

    def start_stopwatch(self):
        """Start or resume stopwatch."""
        if self._sw_running:
            return
        if self._sw_paused:
            # Resume from pause
            self._sw_start = time.monotonic() - self._sw_elapsed
        else:
            # Fresh start
            self._sw_start = time.monotonic()
            self._sw_elapsed = 0.0
            self._sw_laps.clear()
        self._sw_running = True
        self._sw_paused = False

    def pause_stopwatch(self):
        """Pause stopwatch, preserving elapsed time."""
        if self._sw_running:
            self._sw_elapsed = time.monotonic() - self._sw_start
            self._sw_running = False
            self._sw_paused = True

    def reset_stopwatch(self):
        """Stop and reset stopwatch to zero."""
        self._sw_running = False
        self._sw_paused = False
        self._sw_elapsed = 0.0
        self._sw_start = 0.0
        self._sw_laps.clear()
        self.header.update_stopwatch(0, 0)

    def lap_stopwatch(self):
        """Record current time as a lap marker and log it."""
        if self._sw_running or self._sw_paused:
            elapsed = self._sw_elapsed if self._sw_paused else (time.monotonic() - self._sw_start)
            mm = int(elapsed // 60)
            ss = int(elapsed % 60)
            lap_str = f"{mm:02d}:{ss:02d}"
            lap_num = len(self._sw_laps) + 1
            self._sw_laps.append(elapsed)
            # Log to session log
            self.right_panel.session_log.log_event(f"📌 Lap {lap_num}: {lap_str}")

    def _tick_stopwatch(self):
        if self._sw_running:
            elapsed = time.monotonic() - self._sw_start
            mm = int(elapsed // 60)
            ss = int(elapsed % 60)
            self.header.update_stopwatch(mm, ss)
        self.after(250, self._tick_stopwatch)

    # ── Mini mode ─────────────────────────────────────────────────

    def toggle_mini_mode(self):
        if self._mini_mode:
            self._exit_mini()
        else:
            self._enter_mini()

    def _enter_mini(self):
        from ui_header import MiniModeWindow
        self._mini_mode = True
        self.withdraw()
        self._mini_win  = MiniModeWindow(self, self)

    def _exit_mini(self):
        self._mini_mode = False
        if self._mini_win:
            try:
                self._mini_win.close()
            except Exception as e:
                log.warning("main.py:_exit_mini close: %s", e)
            try:
                self._mini_win.destroy()
            except Exception as e:
                log.warning("main.py:_exit_mini: %s", e)
            self._mini_win = None
        self.deiconify()
        self.lift()

    # ── DnD ───────────────────────────────────────────────────────

    def _on_dnd_drop(self, e):
        raw   = e.data
        paths = self.tk.splitlist(raw)
        x, y  = e.x_root, e.y_root
        w     = self.winfo_containing(x, y)

        for path in paths:
            path = path.strip().strip("{}")
            if not path:
                continue

            # Route to soundboard button
            if w and hasattr(w, "handle_drop"):
                w.handle_drop(path)
                continue

            # Walk up widget tree
            parent = w
            while parent:
                if hasattr(parent, "route_drop"):
                    parent.route_drop(w, path)
                    break
                try:
                    parent = parent.master
                except Exception as e:
                    log.warning("main.py:_on_dnd_drop: %s", e)
                    break
            else:
                # Default: add to Deck A in mixer
                self.mixer.add_file(path, deck="A")

    # ── Network callback ──────────────────────────────────────────

    def _on_net_change(self, connected: bool):
        # Networks dropping mid-stream matters during a live show.
        if connected:
            self.notify("Internet connection restored", "info")
        else:
            self.notify("Internet connection lost", "error")

    # ── Hotkeys ───────────────────────────────────────────────────

    def register_hotkeys(self):
        if not HAS_KEYBOARD:
            return
        try:
            kb.unhook_all()
        except Exception as e:
            log.warning("main.py:register_hotkeys: %s", e)
        hk = self.cfg.config.get("hotkeys", {})
        
        # Map action IDs to handler functions
        bindings = {
            "go_live":         self.manual_go_live,
            "panic":           self.panic,
            "pause_all":       self.toggle_pause_all,
            "stop_all":        self.stop_all_audio,
            "mute_mic":        self._hotkey_mute_mic,
            "timestamp":       self._hotkey_timestamp,
            "gold_moment":     self._hotkey_gold,
            "mini_mode":       self.toggle_mini_mode,
            "cough":           self._hotkey_cough,
            "lock_duck":       self._hotkey_lock_duck,
            "queue_play":      self._hotkey_queue_play,
            "queue_play_b":    self._hotkey_queue_play_b,
            "queue_next":      self._hotkey_queue_next,
            "record_toggle":   self._hotkey_record_toggle,
            "countdown_toggle": self._hotkey_countdown_toggle,
            "stopwatch_lap":   self._hotkey_stopwatch_lap,
            "hotkey_legend":   self._hotkey_show_legend,
            "bank_prev":       self._hotkey_bank_prev,
            "bank_next":       self._hotkey_bank_next,
            "recorder_play":   self._hotkey_recorder_play,
            "recorder_stop":   self._hotkey_recorder_stop,
            "recorder_loop":   self._hotkey_recorder_loop,
            "recorder_fx_chipmunk": lambda: self._hotkey_recorder_fx("chipmunk"),
            "recorder_fx_deep":     lambda: self._hotkey_recorder_fx("deep"),
            "recorder_fx_reverb":   lambda: self._hotkey_recorder_fx("reverb"),
            "recorder_fx_echo":     lambda: self._hotkey_recorder_fx("echo"),
            "recorder_fx_lofi":     lambda: self._hotkey_recorder_fx("lofi"),
            "recorder_fx_reverse":  lambda: self._hotkey_recorder_fx("reverse"),
            "deck_a_prev": self._hotkey_deck_a_prev,
            "deck_a_next": self._hotkey_deck_a_next,
            "deck_b_prev": self._hotkey_deck_b_prev,
            "deck_b_next": self._hotkey_deck_b_next,
        }

        # Add pinned button hotkeys (1-8)
        for i in range(1, 9):
            bindings[f"pinned_{i}"] = lambda idx=i-1: self._hotkey_pinned(idx)

        for key, fn in bindings.items():
            combo = normalize_hotkey_combo(hk.get(key, ""))
            if combo:
                try:
                    kb.add_hotkey(combo, fn, suppress=False)
                except Exception as e:
                    log.warning(f"Hotkey '{combo}': {e}")

        # PTT Duck — needs press AND release, and must support combos
        # like "ctrl+f3". on_press_key/on_release_key only accept a
        # single key name, not modifier combos, so use add_hotkey with
        # trigger_on_release for both halves instead.
        ptt_combo = normalize_hotkey_combo(hk.get("ptt_duck", ""))
        if ptt_combo:
            try:
                kb.add_hotkey(
                    ptt_combo,
                    lambda: self._hotkey_ptt_duck_press(),
                    suppress=False, trigger_on_release=False)
                kb.add_hotkey(
                    ptt_combo,
                    lambda: self._hotkey_ptt_duck_release(),
                    suppress=False, trigger_on_release=True)
            except Exception as e:
                log.warning(f"PTT Duck hotkey '{ptt_combo}': {e}")

    def _hotkey_pinned(self, idx):
        """Play pinned button by index (0-7)."""
        try:
            self.soundboard.play_pinned(idx)
        except Exception as e:
            log.warning("main.py:_hotkey_pinned: %s", e)

    def _hotkey_cough(self):
        """Trigger cough button (push-to-talk mute)."""
        try:
            self.header.mic_panel._cough_press()
        except Exception as e:
            log.warning("main.py:_hotkey_cough: %s", e)

    def _hotkey_mute_mic(self):
        """Toggle mic mute (the actual mic, not master audio output)."""
        try:
            self.header.mic_panel._toggle_mute()
        except Exception as e:
            log.warning("main.py:_hotkey_mute_mic: %s", e)

    # ── MIDI controller ──────────────────────────────────────────────

    def register_midi(self):
        """Wire MIDI note/CC bindings from config, plus the soundboard
        grid (if grid-mirror is enabled). MIDI callbacks fire on the
        listener thread, so every handler hops back to the main thread
        via self.after(0, ...) before touching any Tkinter widget or
        app state.

        With grid-mirror ON (default), the pad grid always triggers
        whatever's currently shown in that grid position on the
        Soundboard tab — the same way grid controllers like this
        typically mirror the current view in other software (e.g.
        Ableton's Session View). With it OFF, pads are left completely
        free — every pad, Track button, and Scene button can be
        individually assigned to any action below, turning the
        controller into a plain custom control panel instead."""
        if not getattr(self, "midi", None) or not self.midi.connected:
            return
        self.midi.clear_bindings()
        self._led_last_sent.clear()
        # Physically blank every pad/button LED before rebinding. Without
        # this, switching from Mirror mode to Custom mode (or back) left
        # stale LEDs lit on any pad that isn't part of the new mode's
        # mappings — clear_bindings() only drops the press handlers, and
        # _led_last_sent.clear() only resets our own "last sent" cache,
        # neither of which sends an actual off command to the hardware.
        # The periodic LED tick only ever touches pads it has a mapping
        # for, so an unmapped pad left lit here would otherwise never
        # get turned off again.
        self.midi.all_pads_off()
        self.midi.all_buttons_off()

        from midi import PAD_NOTE_MIN, PAD_NOTE_MAX

        if self.cfg.config.get("midi_grid_mirror_soundboard", True):
            def _pad_handler(is_press, note):
                if is_press:
                    self.after(0, lambda: self.soundboard.midi_trigger_pad(note))

            for note in range(PAD_NOTE_MIN, PAD_NOTE_MAX + 1):
                self.midi.bind_note(note, lambda p, n=note: _pad_handler(p, n))

        # Momentary (hold) actions — press engages, release disengages
        momentary = {
            "cough":    (lambda: self.header.mic_panel._cough_press(),
                        lambda: self.header.mic_panel._cough_release()),
            "ptt_duck": (lambda: self._hotkey_ptt_duck_press(),
                        lambda: self._hotkey_ptt_duck_release()),
        }
        # One-shot actions — fire once on press only
        one_shot = {
            "lock_duck":   lambda: self.header.mic_panel._duck_toggle(),
            "mute_mic":    self._hotkey_mute_mic,
            "pause_all":   self.toggle_pause_all,
            "stop_all":    self.stop_all_audio,
            "panic":       self.panic,
            "go_live":     self.manual_go_live,
            "auto_dj":     lambda: self.mixer._toggle_auto_dj(),
            "deck_a_play": lambda: self.mixer.deck_a._play_pause(),
            "deck_a_stop": lambda: self.mixer.deck_a._stop(),
            "deck_b_play": lambda: self.mixer.deck_b._play_pause(),
            "deck_b_stop": lambda: self.mixer.deck_b._stop(),
            "pinned_1": lambda: self.soundboard.play_pinned(0),
            "pinned_2": lambda: self.soundboard.play_pinned(1),
            "pinned_3": lambda: self.soundboard.play_pinned(2),
            "pinned_4": lambda: self.soundboard.play_pinned(3),
            "pinned_5": lambda: self.soundboard.play_pinned(4),
            "pinned_6": lambda: self.soundboard.play_pinned(5),
            "pinned_7": lambda: self.soundboard.play_pinned(6),
            "pinned_8": lambda: self.soundboard.play_pinned(7),
            "bank_prev":     self._hotkey_bank_prev,
            "bank_next":     self._hotkey_bank_next,
            "record_toggle": self._hotkey_record_toggle,
            "recorder_play": self._hotkey_recorder_play,
            "recorder_stop": self._hotkey_recorder_stop,
            "recorder_loop": self._hotkey_recorder_loop,
            "recorder_fx_chipmunk": lambda: self._hotkey_recorder_fx("chipmunk"),
            "recorder_fx_deep":     lambda: self._hotkey_recorder_fx("deep"),
            "recorder_fx_reverb":   lambda: self._hotkey_recorder_fx("reverb"),
            "recorder_fx_echo":     lambda: self._hotkey_recorder_fx("echo"),
            "recorder_fx_lofi":     lambda: self._hotkey_recorder_fx("lofi"),
            "recorder_fx_reverse":  lambda: self._hotkey_recorder_fx("reverse"),
            "deck_a_prev": self._hotkey_deck_a_prev,
            "deck_a_next": self._hotkey_deck_a_next,
            "deck_b_prev": self._hotkey_deck_b_prev,
            "deck_b_next": self._hotkey_deck_b_next,
        }
        # Continuous (fader) actions
        cc_actions = {
            "mic_gain":     lambda v: self.mic.set_gain(v),
            "board_volume": lambda v: (
                self.audio.set_board_volume(v),
                self.cfg.config.__setitem__("board_volume", v)),
            "queue_volume": lambda v: (
                self.audio.set_queue_volume(v),
                self.cfg.config.__setitem__("queue_volume", v)),
            "crossfader": lambda v: (
                self.mixer.crossfader._slider.set(v),
                self.mixer.crossfader._on_slide(v)),
            "master_volume": lambda v: self.audio.set_master_volume(v),
            "board_gain": lambda v: (
                self.audio.set_board_gain_db(boost_raw_to_db(v)),
                self.cfg.config.__setitem__(
                    "board_gain_db", boost_raw_to_db(v))),
            "deck_b_volume": lambda v: (
                self.audio.set_deck_b_volume(v),
                self.cfg.config.__setitem__("deck_b_volume", v)),
            "duck_fade": lambda v: self.audio.set_performance_fade(v),
        }

        mappings = self.cfg.config.get("midi_mappings", {})
        for action_id, m in mappings.items():
            mtype = m.get("type")
            num   = m.get("number")
            if num is None:
                continue
            try:
                if mtype == "note" and action_id in momentary:
                    press_fn, release_fn = momentary[action_id]
                    def _handler(is_press, aid=action_id,
                                p=press_fn, r=release_fn):
                        if is_press:
                            self._midi_mark_held(aid)
                            self._midi_flash(aid)
                            self.after(0, p)
                        else:
                            self._midi_clear_held(aid)
                            self.after(0, r)
                    self.midi.bind_note(num, _handler)
                elif mtype == "note" and action_id in one_shot:
                    fn = one_shot[action_id]
                    def _handler(is_press, aid=action_id, f=fn):
                        if is_press:
                            self._midi_mark_held(aid)
                            self._midi_flash(aid)
                            self.after(0, f)
                        else:
                            self._midi_clear_held(aid)
                    self.midi.bind_note(num, _handler)
                elif mtype == "cc" and action_id in cc_actions:
                    fn = cc_actions[action_id]
                    self.midi.bind_cc(
                        num, lambda v, f=fn: self.after(0, lambda: f(v)))
            except Exception as e:
                log.warning(f"main.py:register_midi ({action_id}): {e}")

        log.info(f"MIDI registered: {len(mappings)} action mapping(s) "
                 f"+ {PAD_NOTE_MAX - PAD_NOTE_MIN + 1} grid pads")

        # Fixed pad -> exact soundboard slot bindings (custom/non-mirror
        # mode only). Unlike the mirror handler above, these always
        # trigger the same slot regardless of which bank is on screen.
        if not self.cfg.config.get("midi_grid_mirror_soundboard", True):
            slot_maps = self.cfg.config.get("midi_slot_mappings", [])
            for sm in slot_maps:
                note = sm.get("note")
                bank = sm.get("bank")
                slot = sm.get("slot")
                if note is None or bank is None or slot is None:
                    continue
                try:
                    start, count = self.cfg.bank_range(bank)
                except Exception as e:
                    log.warning(f"main.py:register_midi slot map: {e}")
                    continue
                if not (0 <= slot < count):
                    continue
                abs_idx = start + slot

                def _slot_handler(is_press, idx=abs_idx, n=note):
                    key = f"__slot_note_{n}__"
                    if is_press:
                        self._midi_mark_held(key)
                        self.after(0, lambda: self.soundboard.play_slot_absolute(idx))
                    else:
                        self._midi_clear_held(key)

                self.midi.bind_note(note, _slot_handler)

    def _set_pad_color_cached(self, note, color, behavior):
        key = ("pad", note)
        want = (color, behavior)
        if self._led_last_sent.get(key) == want:
            return
        self._led_last_sent[key] = want
        self.midi.set_pad_color(note, color, behavior=behavior)

    def _set_button_led_cached(self, note, state):
        key = ("btn", note)
        if self._led_last_sent.get(key) == state:
            return
        self._led_last_sent[key] = state
        self.midi.set_button_led(note, state)

    def _midi_action_led_tick(self):
        """LED feedback for mapped action buttons.

        Track/Scene buttons: solid = assigned (idle or one-shot, since
        there's nothing else to show), blink = the mapped action is
        currently engaged, off = nothing assigned to that note at all
        (simply never touched, so it stays at the hardware's own
        power-on default). Grid pads (0-63) keep their separate full
        RGB on/off-color behavior, customizable per action in
        Settings → MIDI, and only apply to actions with a real
        idle/engaged state (a one-shot action has no state to color)."""
        try:
            if getattr(self, "midi", None) and self.midi.connected:
                from midi import PAD_NOTE_MAX, TRACK_BTN_NOTES, SCENE_BTN_NOTES
                mappings = self.cfg.config.get("midi_mappings", {})

                def _state_for(action_id):
                    try:
                        if action_id == "cough":
                            return self.mic.is_muted()
                        if action_id == "ptt_duck":
                            return self.header.mic_panel._ptt_held
                        if action_id == "lock_duck":
                            return self.header.mic_panel._duck_toggled
                        if action_id == "mute_mic":
                            return self.mic.is_muted()
                        if action_id == "pause_all":
                            return getattr(self, "_paused_all", False)
                        if action_id == "auto_dj":
                            return getattr(self.mixer, "_auto_dj", False)
                        if action_id == "deck_a_play":
                            return self.mixer.deck_a._playing
                        if action_id == "deck_b_play":
                            return self.mixer.deck_b._playing
                        if action_id == "record_toggle":
                            return self.header.tape_recorder.recorder.state == "recording"
                        if action_id == "recorder_loop":
                            return self.header.tape_recorder._loop
                        if action_id.startswith("recorder_fx_"):
                            fx_key = action_id[len("recorder_fx_"):]
                            return fx_key in self.header.tape_recorder._active_fx
                    except Exception:
                        return None
                    return None  # one-shot actions: no persistent state

                for action_id, m in mappings.items():
                    if m.get("type") != "note":
                        continue
                    note = m.get("number")
                    if note is None:
                        continue
                    state  = _state_for(action_id)
                    active = self._midi_is_held(action_id)

                    if note <= PAD_NOTE_MAX:
                        init_ch  = m.get("initial_channel", 2)
                        init_col = m.get("initial_color", 0)
                        act_ch   = m.get("activated_channel", 6)
                        act_col  = m.get("activated_color", 21)
                        deact_ch  = m.get("deactivated_channel", init_ch)
                        deact_col = m.get("deactivated_color", init_col)

                        if action_id in self._SOUND_TYPE_ACTIONS:
                            # "Sound"-type control: color is driven by
                            # whether audio is ACTUALLY playing right
                            # now, not by press/toggle state — and it
                            # always blinks while playing regardless of
                            # the Activated Bright/Blink # (that field
                            # only picks the color, not whether it
                            # blinks).
                            if active:
                                self._set_pad_color_cached(note, act_col, 6)
                            elif self._sound_is_playing(action_id):
                                blink_ch = act_ch if act_ch >= 11 else 12
                                self._set_pad_color_cached(note, act_col, blink_ch)
                            else:
                                self._set_pad_color_cached(note, deact_col, deact_ch)
                        elif active:
                            # HELD — physically pressed right now,
                            # regardless of toggle/one-shot state.
                            self._set_pad_color_cached(note, act_col, act_ch)
                        elif state is None:
                            # Pure one-shot with no persistent state —
                            # show the Initial color as a baseline so
                            # the pad isn't dark just because it's
                            # mapped to a trigger rather than a toggle.
                            self._set_pad_color_cached(note, init_col, init_ch)
                        else:
                            if state:
                                self._set_pad_color_cached(note, act_col, act_ch)
                            else:
                                self._set_pad_color_cached(note, deact_col, deact_ch)
                    elif note in TRACK_BTN_NOTES or note in SCENE_BTN_NOTES:
                        # HELD (physically pressed) takes priority over
                        # the toggle state; a plain one-shot with no
                        # state at all still shows "on" (assigned/idle)
                        # rather than going dark.
                        playing = (self._sound_is_playing(action_id)
                                  if action_id in self._SOUND_TYPE_ACTIONS
                                  else state)
                        if active:
                            led_state = "blink"
                        elif playing:
                            led_state = "blink"
                        else:
                            led_state = "on"
                        self._set_button_led_cached(note, led_state)

                # Fixed pad -> soundboard-slot LEDs (custom/non-mirror
                # mode only) — lit while that exact slot is playing.
                if not self.cfg.config.get(
                        "midi_grid_mirror_soundboard", True):
                    for sm in self.cfg.config.get("midi_slot_mappings", []):
                        note = sm.get("note")
                        bank = sm.get("bank")
                        slot = sm.get("slot")
                        if note is None or bank is None or slot is None:
                            continue
                        try:
                            start, count = self.cfg.bank_range(bank)
                        except Exception:
                            continue
                        if not (0 <= slot < count):
                            continue
                        abs_idx  = start + slot
                        playing  = self.audio.is_playing(abs_idx)
                        held     = self._midi_is_held(f"__slot_note_{note}__")
                        init_ch   = sm.get("initial_channel", 2)
                        init_col  = sm.get("initial_color", 0)
                        act_ch    = sm.get("activated_channel", 6)
                        act_col   = sm.get("activated_color", 21)
                        deact_ch  = sm.get("deactivated_channel", init_ch)
                        deact_col = sm.get("deactivated_color", init_col)
                        if held:
                            self._set_pad_color_cached(note, act_col, 6)
                        elif playing:
                            blink_ch = act_ch if act_ch >= 11 else 12
                            self._set_pad_color_cached(note, act_col, blink_ch)
                        else:
                            self._set_pad_color_cached(note, deact_col, deact_ch)
        except Exception as e:
            log.warning(f"main.py:_midi_action_led_tick: {e}")
        if self.winfo_exists():
            self.after(200, self._midi_action_led_tick)

    def _hotkey_queue_play(self):
        """Play/pause the last-active deck. Falls back to Deck A."""
        try:
            last = getattr(self.mixer, "_last_active_deck", None)
            target = last if last is not None else self.mixer.deck_a
            target._play_pause()
        except Exception as e:
            log.warning("main.py:_hotkey_queue_play: %s", e)

    def _hotkey_queue_play_b(self):
        """Play/pause Deck B explicitly."""
        try:
            self.mixer.deck_b._play_pause()
        except Exception as e:
            log.warning("main.py:_hotkey_queue_play_b: %s", e)

    def _hotkey_ptt_duck_press(self):
        """PTT Duck key pressed — duck audio down."""
        try:
            self.after(0, self.header.mic_panel._ptt_duck_press)
        except Exception as e:
            log.warning("main.py:_hotkey_ptt_duck_press: %s", e)

    def _hotkey_ptt_duck_release(self):
        """PTT Duck key released — restore audio."""
        try:
            self.after(0, self.header.mic_panel._ptt_duck_release)
        except Exception as e:
            log.warning("main.py:_hotkey_ptt_duck_release: %s", e)

    def _hotkey_lock_duck(self):
        """Toggle lock duck."""
        try:
            self.after(0, self.header.mic_panel._duck_toggle)
        except Exception as e:
            log.warning("main.py:_hotkey_lock_duck: %s", e)

    def _hotkey_queue_next(self):
        """Skip to next track on Deck A."""
        try:
            self.mixer.deck_a._next()
        except Exception as e:
            log.warning("main.py:_hotkey_queue_next: %s", e)

    def _hotkey_record_toggle(self):
        """Toggle recording. (Previously called self.header.toggle_record(),
        which didn't exist anywhere — this was silently failing.)"""
        try:
            self.header.tape_recorder._on_rec()
        except Exception as e:
            log.warning("main.py:_hotkey_record_toggle: %s", e)

    def _hotkey_bank_prev(self):
        """Scroll to the previous soundboard bank."""
        try:
            self.soundboard._prev_bank()
        except Exception as e:
            log.warning("main.py:_hotkey_bank_prev: %s", e)

    def _hotkey_bank_next(self):
        """Scroll to the next soundboard bank."""
        try:
            self.soundboard._next_bank()
        except Exception as e:
            log.warning("main.py:_hotkey_bank_next: %s", e)

    def _hotkey_deck_a_prev(self):
        try:
            self.mixer.deck_a._prev()
        except Exception as e:
            log.warning("main.py:_hotkey_deck_a_prev: %s", e)

    def _hotkey_deck_a_next(self):
        try:
            self.mixer.deck_a._next()
        except Exception as e:
            log.warning("main.py:_hotkey_deck_a_next: %s", e)

    def _hotkey_deck_b_prev(self):
        try:
            self.mixer.deck_b._prev()
        except Exception as e:
            log.warning("main.py:_hotkey_deck_b_prev: %s", e)

    def _hotkey_deck_b_next(self):
        try:
            self.mixer.deck_b._next()
        except Exception as e:
            log.warning("main.py:_hotkey_deck_b_next: %s", e)

    _MIDI_HELD_TIMEOUT = 2.5  # seconds — a real press rarely holds this
                              # long for a "tap to trigger" style control;
                              # past this we assume a release was missed.

    def _midi_mark_held(self, key):
        self._midi_active_actions[key] = time.monotonic()

    def _midi_clear_held(self, key):
        self._midi_active_actions.pop(key, None)

    def _midi_is_held(self, key):
        ts = self._midi_active_actions.get(key)
        if ts is None:
            return False
        if time.monotonic() - ts > self._MIDI_HELD_TIMEOUT:
            self._midi_active_actions.pop(key, None)
            return False
        return True

    _SOUND_TYPE_ACTIONS = {
        "deck_a_play", "deck_b_play",
        "pinned_1", "pinned_2", "pinned_3", "pinned_4",
        "pinned_5", "pinned_6", "pinned_7", "pinned_8",
    }

    def _sound_is_playing(self, action_id):
        """Real playback state for a 'sound'-type control — used to
        drive its LED (always blinks while genuinely playing) rather
        than a press/toggle flag."""
        try:
            if action_id == "deck_a_play":
                return bool(self.mixer.deck_a._playing)
            if action_id == "deck_b_play":
                return bool(self.mixer.deck_b._playing)
            if action_id.startswith("pinned_"):
                from audio import PINNED_SLOT_BASE
                n = int(action_id.split("_")[1]) - 1
                return self.audio.is_playing(PINNED_SLOT_BASE + n)
        except Exception as e:
            log.warning("main.py:_sound_is_playing(%s): %s", action_id, e)
        return False

    def _midi_flash(self, action_id):
        """Briefly flash the on-screen widget bound to this action_id,
        if one is registered, so a physical MIDI press gets visible
        feedback in the app regardless of the control's LED color."""
        try:
            widget = self.midi_flash_widgets.get(action_id)
            if widget is not None:
                flash_widget(widget)
        except Exception as e:
            log.warning("main.py:_midi_flash(%s): %s", action_id, e)

    def toggle_midi_learn_mode(self):
        """Flip the global 'click a control to MIDI-learn it' mode.
        While ON, right-clicking a learnable control opens the MIDI
        Learn popup for it instead of that control's normal behavior
        (if it has one for right-click); while OFF, every control
        behaves exactly as it always has."""
        self.midi_learn_mode = not self.midi_learn_mode
        try:
            if hasattr(self.header, "set_midi_learn_indicator"):
                self.header.set_midi_learn_indicator(self.midi_learn_mode)
        except Exception as e:
            log.warning("main.py:toggle_midi_learn_mode: %s", e)
        try:
            mixer_sec = getattr(self.right_panel, "mixer", None)
            if mixer_sec is not None and hasattr(mixer_sec, "set_midi_learn_indicator"):
                mixer_sec.set_midi_learn_indicator(self.midi_learn_mode)
        except Exception as e:
            log.warning("main.py:toggle_midi_learn_mode: %s", e)

    def _hotkey_recorder_play(self):
        """Play the current recording (opens the recordings popup if
        nothing is loaded yet — same as clicking Play on-screen)."""
        try:
            self.header.tape_recorder._on_play()
        except Exception as e:
            log.warning("main.py:_hotkey_recorder_play: %s", e)

    def _hotkey_recorder_stop(self):
        """Stop recording or playback."""
        try:
            self.header.tape_recorder._on_stop()
        except Exception as e:
            log.warning("main.py:_hotkey_recorder_stop: %s", e)

    def _hotkey_recorder_loop(self):
        """Toggle loop on recorder playback."""
        try:
            self.header.tape_recorder._on_loop()
        except Exception as e:
            log.warning("main.py:_hotkey_recorder_loop: %s", e)

    def _hotkey_recorder_fx(self, key: str):
        """Toggle a recorder FX preset (chipmunk/deep/reverb/echo/lofi/reverse)."""
        try:
            self.header.tape_recorder._toggle_fx(key)
        except Exception as e:
            log.warning("main.py:_hotkey_recorder_fx(%s): %s", key, e)

    def _hotkey_countdown_toggle(self):
        """Toggle countdown: stop it if running, otherwise start it from
        the MM:SS field. Previously called self.header._countdown_start_stop(),
        which never existed on HeaderFrame — the countdown control lives
        on the app (start_countdown/stop_countdown), so the hotkey was
        silently doing nothing."""
        try:
            if self._cd_running:
                self.stop_countdown()
            else:
                self.start_countdown()
        except Exception as e:
            log.warning("main.py:_hotkey_countdown_toggle: %s", e)

    def _hotkey_stopwatch_lap(self):
        """Mark stopwatch lap."""
        try:
            self.lap_stopwatch()
        except Exception as e:
            log.warning("main.py:_hotkey_stopwatch_lap: %s", e)

    def _hotkey_show_legend(self):
        """Show hotkey legend overlay."""
        try:
            self._show_hotkey_legend()
        except Exception as e:
            log.warning("main.py:_hotkey_show_legend: %s", e)

    def _show_hotkey_legend(self):
        """Display a semi-transparent overlay showing all hotkeys."""
        hk = self.cfg.config.get("hotkeys", {})
        if not hk:
            return
        
        # Create overlay window
        overlay = tk.Toplevel(self)
        overlay.title("Hotkey Legend")
        overlay.attributes("-topmost", True)
        overlay.attributes("-alpha", 0.9)
        overlay.configure(bg=C["surface"])
        overlay.geometry("350x450")
        
        tk.Label(overlay, text="⌨  HOTKEY LEGEND", 
                 bg=C["surface"], fg=C["text"],
                 font=("Segoe UI", 14, "bold")).pack(pady=10)
        
        # Build legend
        action_names = dict(HotkeyDialog.ACTIONS) if 'HotkeyDialog' in dir() else {
            "pinned_1": "Pinned 1", "pinned_2": "Pinned 2", "pinned_3": "Pinned 3",
            "pinned_4": "Pinned 4", "pinned_5": "Pinned 5", "pinned_6": "Pinned 6",
            "pinned_7": "Pinned 7", "pinned_8": "Pinned 8",
            "go_live": "GO LIVE", "cough": "COUGH", "panic": "PANIC",
            "break_on": "BREAK", "break_off": "BACK",
            "queue_play": "Queue Play/Pause", "queue_next": "Queue Next",
            "record_toggle": "Recording", "countdown_toggle": "Countdown",
            "stopwatch_lap": "Stopwatch Lap", "mute_mic": "Mute Mic",
            "hotkey_legend": "This Legend",
        }
        
        for action_id, combo in hk.items():
            name = action_names.get(action_id, action_id)
            row = tk.Frame(overlay, bg=C["surface"])
            row.pack(fill="x", padx=20, pady=2)
            tk.Label(row, text=name, bg=C["surface"], fg=C["text"],
                     font=("Segoe UI", 11), anchor="w", width=25).pack(side="left")
            tk.Label(row, text=combo, bg=C["elevated"], fg=C["amber"],
                     font=("Consolas", 11, "bold"), padx=8, pady=2).pack(side="right")
        
        tk.Button(overlay, text="Close", bg=C["btn"], fg=C["text"],
                  font=("Segoe UI", 11), relief="flat", padx=20, pady=5,
                  command=overlay.destroy).pack(pady=15)
        
        # Close on Escape
        overlay.bind("<Escape>", lambda e: overlay.destroy())
        overlay.focus_set()

    def _hotkey_timestamp(self):
        try:
            self.bottom.notes._insert_timestamp()
        except Exception as e:
            log.warning("main.py:_hotkey_timestamp: %s", e)

    def _hotkey_gold(self):
        try:
            self.bottom.notes._insert_gold()
        except Exception as e:
            log.warning("main.py:_hotkey_gold: %s", e)

    # ── Window opacity ────────────────────────────────────────────

    def set_opacity(self, v: float):
        self.attributes("-alpha", max(0.2, min(1.0, float(v))))

    def apply_bg_color(self):
        self.configure(bg=C["bg"])

    def refresh_theme(self):
        """Refresh UI components after theme change (no restart required)."""
        # Update main window background
        self.configure(bg=C["bg"])
        
        # Refresh header
        try:
            self.header.refresh_theme()
        except Exception as e:
            log.warning("main.py:refresh_theme: %s", e)
        
        # Refresh soundboard (already has full_refresh)
        try:
            self.soundboard.full_refresh()
        except Exception as e:
            log.warning("main.py:refresh_theme: %s", e)
        
        # Refresh right panel
        try:
            self.right_panel.refresh_theme()
        except Exception as e:
            log.warning("main.py:refresh_theme: %s", e)
        
        # Refresh bottom panel
        try:
            self.bottom.refresh_theme()
        except Exception as e:
            log.warning("main.py:refresh_theme: %s", e)
        
        log.info("Theme refreshed without restart")

    # ── Window size / position memory ─────────────────────────────
    # Saves where the window was, how big, and whether it was maximized,
    # then restores exactly that on launch. Previously only width and
    # height were saved and no position, so a near-full-screen window
    # got dropped wherever Windows chose and its bottom ended up behind
    # the taskbar. Everything here is in real screen pixels (winfo_* and
    # the raw Tk wm_geometry call), so CustomTkinter's display scaling
    # can't make the window drift in size between launches.

    _TITLEBAR_ALLOWANCE = 40   # room for the Windows title bar + border

    @staticmethod
    def _work_area_at(x, y):
        """(left, top, right, bottom) of the usable area (screen minus
        taskbar) of the monitor containing point (x, y). Returns None if
        that point isn't on any connected monitor, or off Windows."""
        if sys.platform != "win32":
            return None
        try:
            import ctypes
            from ctypes import wintypes

            class _MONITORINFO(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD),
                            ("rcMonitor", wintypes.RECT),
                            ("rcWork", wintypes.RECT),
                            ("dwFlags", wintypes.DWORD)]

            user32 = ctypes.windll.user32
            user32.MonitorFromPoint.restype = wintypes.HMONITOR
            user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
            hmon = user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 0)
            if not hmon:                      # 0 = MONITOR_DEFAULTTONULL
                return None
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                return None
            r = mi.rcWork
            return (r.left, r.top, r.right, r.bottom)
        except Exception as e:
            log.warning("main.py:_work_area_at: %s", e)
            return None

    def _primary_work_area(self):
        area = self._work_area_at(0, 0)
        if area:
            return area
        return (0, 0, self.winfo_screenwidth(), self.winfo_screenheight())

    def _restore_window_geometry(self):
        cfg = self.cfg.config
        try:
            w = int(cfg.get("window_width", 1600))
            h = int(cfg.get("window_height", 960))
            x = cfg.get("window_x")
            y = cfg.get("window_y")
            maximized = bool(cfg.get("window_maximized", False))

            area = None
            if x is not None and y is not None:
                # Must be on a monitor that's still connected — check
                # a point just inside the window's top-left corner.
                area = self._work_area_at(int(x) + 20, int(y) + 20)
            placed = area is not None
            if not placed:
                area = self._primary_work_area()
            left, top, right, bottom = area
            avail_w = right - left
            avail_h = bottom - top - self._TITLEBAR_ALLOWANCE

            # Never bigger than the usable screen.
            w = max(1100, min(w, avail_w))
            h = max(700,  min(h, avail_h))

            if placed:
                x = int(x); y = int(y)
            else:
                # First run, or saved spot is on a monitor that's gone:
                # center on the main screen.
                x = left + (avail_w - w) // 2
                y = top + max(0, (avail_h - h) // 2)

            # Keep the whole window, title bar included, on screen.
            x = max(left, min(x, right - w))
            y = max(top,  min(y, bottom - h - self._TITLEBAR_ALLOWANCE))

            tk.Wm.wm_geometry(self, f"{w}x{h}+{x}+{y}")
            if maximized:
                self.after(50, lambda: tk.Wm.wm_state(self, "zoomed"))
        except Exception as e:
            log.warning("main.py:_restore_window_geometry: %s", e)
            try:
                tk.Wm.wm_geometry(self, "1600x960")
            except Exception:
                pass

    def _save_window_geometry(self):
        """Record maximized state, and — only while the window is in its
        normal (not maximized/minimized) state — its size and position.
        That way un-maximizing later returns to your last normal size."""
        try:
            state = tk.Wm.wm_state(self)
            self.cfg.config["window_maximized"] = (state == "zoomed")
            if state == "normal":
                # wm_geometry gives the content size plus the position of
                # the OUTER frame — the same thing wm_geometry sets on
                # restore. (winfo_x/y measure from below the title bar,
                # which would make the window creep down every launch.)
                import re
                # Tk writes e.g. "1600x960+120+40" or "1600x960+-8+-8"
                # (a "+" then a possibly negative number).
                m = re.match(r"(\d+)x(\d+)([+-])(-?\d+)([+-])(-?\d+)",
                             tk.Wm.wm_geometry(self))
                if m:
                    self.cfg.config["window_width"]  = int(m.group(1))
                    self.cfg.config["window_height"] = int(m.group(2))
                    # "-" would mean "measured from the right/bottom
                    # edge" — Tk doesn't report that on Windows, but if
                    # it ever does, skip saving the position rather than
                    # save it wrong.
                    if m.group(3) == "+" and m.group(5) == "+":
                        self.cfg.config["window_x"] = int(m.group(4))
                        self.cfg.config["window_y"] = int(m.group(6))
        except Exception as e:
            log.warning("main.py:_save_window_geometry: %s", e)

    # ── Config autosave ───────────────────────────────────────────

    def _autosave_config(self):
        try:
            self.bottom.notes.save_all()
            self._save_window_geometry()
            self.cfg.save()
        except Exception as e:
            log.warning(f"Autosave: {e}")
            self.notify(f"Autosave failed: {e}", "error")
        self.after(5 * 60 * 1000, self._autosave_config)

    # ── Undo ─────────────────────────────────────────────────────

    def undo_last(self):
        if not self._undo_stack:
            return
        source, idx, slot = self._undo_stack.pop()
        self.cfg.config[source][idx] = slot
        try:
            self.cfg.save()
        except Exception as e:
            log.warning("main.py:undo_last save: %s", e)
            self.notify(f"Couldn't save after undo: {e}", "error")
        try:
            self.soundboard.full_refresh()
        except Exception as e:
            log.warning("main.py:undo_last: %s", e)
        self.notify("Undid last soundboard change", "info")

    # ── Settings ─────────────────────────────────────────────────

    def open_settings(self, tab: str = None):
        from ui_dialogs import SettingsWindow
        sw = SettingsWindow(self, self.cfg, self)
        if tab:
            try:
                sw._tabs.set(tab)
            except Exception as e:
                log.warning("main.py:open_settings: %s", e)

    def open_stream_settings(self):
        self.open_settings(tab="Streaming")

    def open_marker_export(self):
        from ui_exp_features import MarkerExportDialog
        try:
            log_lines = self.right_panel.session_log.entries_as_lines()
        except Exception as e:
            log.warning("main.py:open_marker_export: %s", e)
            log_lines = []
        dur_str = (f"{self._live_h:02d}:{self._live_m:02d}:{self._live_s:02d}"
                   if self._live else "")
        MarkerExportDialog(self, self.cfg, log_lines,
                           self._live_wall, dur_str)

    def open_analytics(self):
        from ui_exp_features import AnalyticsDashboardDialog
        AnalyticsDashboardDialog(self, self.analytics)

    def _on_stream_state(self, state: StreamState, message: str):
        """Called from background thread — bounce to main thread."""
        def _update():
            try:
                sl = self.right_panel.session_log
                if state == StreamState.LIVE:
                    # Cancel failsafe timer
                    if self._stream_failsafe_job:
                        self.after_cancel(self._stream_failsafe_job)
                        self._stream_failsafe_job = None
                    # If still pending, this is the trigger to begin the show
                    if self._stream_pending:
                        self._stream_pending = False
                        self._begin_live(stream_ok=True)
                    # Log clean message — no credentials or mount details
                    sl.log_event("📡 Stream connected")
                    self.analytics.record_stream_live()

                elif state == StreamState.RECONNECTING:
                    sl.log_event("📡 Stream reconnecting…")
                    self.analytics.record_stream_reconnect()

                elif state == StreamState.ERROR:
                    sl.log_event("⚠ Stream error — check Tools → Stream Settings")
                    # If still pending, start show anyway
                    if self._stream_pending:
                        self._stream_pending = False
                        if self._stream_failsafe_job:
                            self.after_cancel(self._stream_failsafe_job)
                            self._stream_failsafe_job = None
                        self._begin_live(stream_ok=False)

                elif state == StreamState.IDLE and self._live:
                    sl.log_event("📡 Stream stopped")

            except Exception as e:
                log.warning("main.py:_update: %s", e)
                pass
        self.after(0, _update)

    # ── Close ────────────────────────────────────────────────────

    # ── Mic processing (compressor chain) ───────────────────────────

    def _check_for_updates(self):
        """Background check for a newer GitHub release; shows a toast
        with a Download button if there is one. Never blocks or nags."""
        if not self.cfg.config.get("check_for_updates", True):
            return

        def _found(version, url):
            def _show():
                import webbrowser
                self.toast.show(
                    f"{APP_NAME} {version} is available "
                    f"(you have v{VERSION}).",
                    "info", "Download", lambda: webbrowser.open(url))
            self.after(0, _show)

        update_check.check_async(VERSION, _found)

    def _maybe_autostart_mic_processing(self):
        if self.cfg.config.get("mic_processing", {}).get("enabled", False):
            self.set_mic_processing_enabled(True)

    def set_mic_processing_enabled(self, enabled: bool):
        """Start or stop the real-time mic compressor chain. Persists
        the enabled flag so it resumes automatically next launch."""
        mp_cfg = self.cfg.config.setdefault("mic_processing", {})
        mp_cfg["enabled"] = enabled
        self.cfg.save()

        if not enabled:
            self.mic_processor.stop()
            return

        input_dev  = self.cfg.config.get("mic_input_device", "Default (System)")
        output_dev = mp_cfg.get("output_device", "")
        if not output_dev:
            self.notify(
                "Select a mic processing output device in Settings → "
                "Audio before enabling.", "warning")
            mp_cfg["enabled"] = False
            self.cfg.save()
            return

        ok = self.mic_processor.start(input_dev, output_dev)
        if not ok:
            self.notify(
                f"Mic processing failed to start: "
                f"{self.mic_processor.last_error}", "error")
            mp_cfg["enabled"] = False
            self.cfg.save()

    def _on_close(self):
        if self._live:
            if not messagebox.askyesno(
                    "Still Live!",
                    "You are currently LIVE.\n\n"
                    "End the show and exit?",
                    icon="warning"):
                return
            self._end_live()

        try:
            self.pc_chat.stop()
            self.pc_status.stop()
        except Exception as e:
            log.warning("main.py:_on_close prankcast: %s", e)

        try:
            self.bottom.notes.save_all()
        except Exception as e:
            log.warning("main.py:_on_close: %s", e)
            pass
        try:
            self.mixer._save_queue_state()
        except Exception as e:
            log.warning("main.py:_on_close queue save: %s", e)
            pass
        self._save_window_geometry()
        self.cfg.save()

        if HAS_KEYBOARD:
            try:
                kb.unhook_all()
            except Exception as e:
                log.warning("main.py:_on_close: %s", e)
                pass
        try:
            if getattr(self, "midi", None) and self.midi.connected:
                self.midi.all_pads_off()
                self.midi.all_buttons_off()
                self.midi.disconnect()
        except Exception as e:
            log.warning("main.py:_on_close MIDI: %s", e)
        self.net.stop()
        if hasattr(self, "microsip"):
            self.microsip.stop()

        # Close the Prankcast chat window process(es) if open
        try:
            self.chat_window.close()
        except Exception as e:
            log.warning("main.py:_on_close chat window: %s", e)
            pass
        try:
            self.chat_window_docked.close()
        except Exception as e:
            log.warning("main.py:_on_close docked chat window: %s", e)
            pass

        # Stop stream if running
        try:
            self.stream.stop()
        except Exception as e:
            log.warning("main.py:_on_close: %s", e)
            pass

        # Always restore mic to unmuted on exit
        try:
            self.mic.set_mute(False)
        except Exception as e:
            log.warning("main.py:_on_close: %s", e)
            pass

        # Stop the mic processing stream if it's running
        try:
            self.mic_processor.stop()
        except Exception as e:
            log.warning("main.py:_on_close: %s", e)
            pass

        # Clean up audio resources to prevent memory leaks
        try:
            self.recorder.cleanup()
        except Exception as e:
            log.warning("main.py:_on_close: %s", e)
            pass
        try:
            self.audio.cleanup()
        except Exception as e:
            log.warning("main.py:_on_close: %s", e)
            pass

        self.destroy()


# ═══════════════════════════════════════════════════════════════
# ENTRY POINT
# ═══════════════════════════════════════════════════════════════

def _install_call_hook():
    """Keep a copy of call_hook.py in the app data folder
    (%USERPROFILE%\\BroadcastBackpack), whose path has no spaces.

    MicroSIP can't run a hook from a path containing spaces, even when
    it's quoted. This used to be handled by copying the entire app
    folder to an underscored name and relaunching from there on every
    start, which left two copies of the app that silently overwrote
    each other. Now only the small hook script is copied, the app runs
    from wherever it lives, and the MicroSIP wizard points MicroSIP at
    this copy. Refreshed on each launch so it never goes stale."""
    import shutil
    try:
        src = Path(__file__).resolve().parent / "call_hook.py"
        dst = DATA_DIR / "call_hook.py"
        if not src.exists():
            return
        if (not dst.exists()
                or dst.read_bytes() != src.read_bytes()):
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src), str(dst))
            log.info("Installed MicroSIP call hook at %s", dst)
    except Exception as e:
        log.warning("main.py:_install_call_hook: %s", e)


def main():
    _setup_logging()
    log.info(f"Starting {APP_NAME} v{VERSION}")
    log.info("Running from: %s", Path(__file__).resolve().parent)
    _install_call_hook()

    try:
        app = IceCatApp()

        # Ctrl+Z undo
        app.bind("<Control-z>", lambda e: app.undo_last())
        # Ctrl+, settings
        app.bind("<Control-comma>",
                 lambda e: app.open_settings())
        # Ctrl+Shift+Z mini mode (keyboard fallback)
        app.bind("<Control-Shift-Z>",
                 lambda e: app.toggle_mini_mode())

        app.mainloop()
    except Exception as e:
        log.critical(f"Fatal error: {e}", exc_info=True)
        try:
            messagebox.showerror(
                "Fatal Error",
                f"{APP_NAME} encountered a fatal error:\n\n{e}\n\n"
                f"Check logs at:\n{LOG_DIR}")
        except Exception as e:
            log.warning("main.py:main: %s", e)
            pass
        sys.exit(1)


if __name__ == "__main__":
    # Required for multiprocessing.Process to work correctly once this
    # app is frozen into an exe with PyInstaller (used by the Prankcast
    # chat window, which runs in its own process). No-op on non-Windows
    # or when running unfrozen from source, so it's always safe to call.
    import multiprocessing
    multiprocessing.freeze_support()
    main()
