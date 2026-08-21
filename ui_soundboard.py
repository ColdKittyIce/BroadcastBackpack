"""
ui_soundboard.py — IceCat Show Companion v4.1.0
SoundboardFrame  : pinned row + bank tabs + button grid
SoundButton      : individual playback button
Dynamic sizing   : buttons fill their grid — zero dead space
"""

import os, time, tkinter as tk, logging, copy
import customtkinter as ctk
from tkinter import filedialog, messagebox
from pathlib import Path

from config import C, boost_db_to_raw, boost_raw_to_db, boost_db_label, lighten
from audio  import AudioManager, CH_QUEUE, CH_DECK_B, SOUNDBOARD_MAX_SLOTS, PINNED_SLOT_BASE
from ui_toast import notify as _notify
from ui_tooltip import add_tooltip

log = logging.getLogger("icecat.soundboard")

try:
    from tkinterdnd2 import DND_FILES
    HAS_DND = True
except ImportError:
    HAS_DND = False

try:
    from midi import PAD_COLOR, BLINK_SPEED_ORDER, HAS_MIDI
except ImportError:
    PAD_COLOR, BLINK_SPEED_ORDER, HAS_MIDI = {}, ["solid"], False

from ui_midi_learn import open_button_config_dialog

_SLOT_CLIPBOARD = None   # module-level cut/copy buffer


# ═══════════════════════════════════════════════════════════════
# SOUND BUTTON
# ═══════════════════════════════════════════════════════════════

class SoundButton(tk.Frame):
    """
    A single soundboard button.
    Uses tk.Frame + tk.Button so it can stretch to fill grid cells.
    """

    def __init__(self, parent, cfg, audio: AudioManager,
                 slot_source: str, idx: int,
                 session_log=None, on_update=None, app=None):
        super().__init__(parent, bg=C["bg"], bd=0, highlightthickness=0)
        self.cfg          = cfg
        self.audio        = audio
        self.slot_source  = slot_source
        self.idx          = idx
        self.session_log  = session_log
        self.on_update    = on_update or (lambda: None)
        self.app          = app
        self._playing     = False
        self._blink_job   = None
        self._blink_state = False
        self._build()

    @property
    def _channel_idx(self) -> int:
        """Real pygame channel to use for audio-engine calls. Pinned
        slots (self.idx 0-7) get a dedicated offset range so they never
        collide with the same-numbered soundboard slots — self.idx
        itself stays the raw 0-7 index for config/data lookups."""
        if self.slot_source == "pinned_slots":
            return PINNED_SLOT_BASE + self.idx
        return self.idx

    def _playing_color(self) -> str:
        custom = self.cfg.config.get("playing_btn_color", "")
        if custom:
            return custom
        slot  = self._slot()
        color = slot.get("color", "") or C["neutral"]
        return lighten(color, 1.35)

    def _build(self):
        slot  = self._slot()
        color = slot.get("color", "") or C["neutral"]
        tc    = slot.get("text_color", "") or C["text_hi"]
        label = slot.get("label", f"Sound {self.idx+1}")
        font_size = self.cfg.config.get("font_size", 11)

        self._btn = tk.Button(
            self,
            text=label,
            bg=color,
            fg=tc,
            activebackground=lighten(color, 1.25),
            activeforeground=tc,
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Segoe UI", font_size),
            wraplength=95,
            command=self._play,
            anchor="center",
        )
        self._btn.pack(fill="both", expand=True, padx=1, pady=1)
        self._btn.bind("<Button-3>", self._ctx)
        if self.slot_source == "pinned_slots" and self.app is not None:
            registry = getattr(self.app, "midi_flash_widgets", None)
            if registry is None:
                registry = {}
                self.app.midi_flash_widgets = registry
            registry[f"pinned_{self.idx + 1}"] = self._btn
        self.bind("<Button-3>", self._ctx)

    def _slot(self) -> dict:
        return self.cfg.config[self.slot_source][self.idx]

    def refresh(self):
        slot  = self._slot()
        color = slot.get("color", "") or C["neutral"]
        tc    = slot.get("text_color", "") or C["text_hi"]
        label = slot.get("label", f"Sound {self.idx+1}")
        playing_col = self._playing_color()
        self._btn.configure(
            text=label,
            bg=playing_col if self._playing else color,
            fg=tc,
            activebackground=lighten(color, 1.25))

    def _set_playing(self, state: bool):
        self._playing = state
        if state and self.cfg.config.get("playing_btn_blink", False):
            self._start_blink()
        else:
            self._stop_blink()
            self.refresh()

    def _start_blink(self):
        self._stop_blink()
        rates = {"slow": 800, "medium": 450, "fast": 220}
        ms = rates.get(
            self.cfg.config.get("playing_btn_blink_rate", "medium"), 450)
        self._blink_cycle(ms)

    def _blink_cycle(self, ms: int):
        if not self._playing:
            return
        slot  = self._slot()
        color = slot.get("color", "") or C["neutral"]
        self._blink_state = not self._blink_state
        self._btn.configure(
            bg=self._playing_color() if self._blink_state else color)
        self._blink_job = self.after(ms, lambda: self._blink_cycle(ms))

    def _stop_blink(self):
        if self._blink_job:
            try: self.after_cancel(self._blink_job)
            except Exception as e:
                log.warning("ui_soundboard.py:_stop_blink: %s", e)
            self._blink_job = None
        self._blink_state = False

    # ── Playback ──────────────────────────────────────────────────

    def _play(self):
        slot = self._slot()
        path = slot.get("file", "")
        if not path:
            return

        if not os.path.exists(path):
            messagebox.showerror("File Missing",
                                 f"File not found:\n{path}")
            return

        # Touch Play mode: always restart, never toggle-stop
        touch_mode = self.cfg.config.get("touch_play_mode", False)
        
        if self.audio.is_playing(self._channel_idx):
            if touch_mode:
                # Stop and restart
                self.audio.stop(self._channel_idx)
            else:
                # Normal toggle: stop (fading out first if this
                # button's Fade Stop setting is on)
                if slot.get("fade_stop", False):
                    ms = int(self.cfg.config.get("fade_duration", 3.0) * 1000)
                    self.audio.fade_stop(self._channel_idx, ms)
                else:
                    self.audio.stop(self._channel_idx)
                self._set_playing(False)
                return

        ok = self.audio.prepare(
            self._channel_idx, path, slot.get("fx", {}))
        if ok:
            # Apply per-button volume (0.0 to 1.0, default 1.0)
            vol = slot.get("volume", 1.0)
            self.audio.play(
                self._channel_idx,
                loop=slot.get("loop", False),
                overlap=slot.get("overlap", False),
                volume=vol)
            self._set_playing(True)
            dur = self.audio.get_sound_duration(path)
            self.audio.notify_play(
                self._channel_idx, slot["label"],
                self.slot_source, path, dur)
            if self.session_log:
                try:
                    self.session_log.log_sound(
                        slot["label"], path, dur, from_queue=False)
                except Exception as e:
                    log.warning("ui_soundboard.py:_play: %s", e)
                    _notify(self,
                            "Session log entry failed for this sound",
                            "warn")
            # Auto-clear playing state after duration
            if not slot.get("loop") and dur > 0:
                self.after(int(dur * 1000) + 200,
                           lambda: self._set_playing(False))
        else:
            _notify(self,
                    f"Couldn't load \"{slot.get('label', 'sound')}\" "
                    f"({os.path.basename(path)})",
                    "error")

    def _set_playing(self, state: bool):
        self._playing = state
        self.refresh()

    # ── Context menu ──────────────────────────────────────────────

    def _ctx(self, e):
        global _SLOT_CLIPBOARD
        locked = self.cfg.config.get("soundboard_locked", False)
        m = tk.Menu(self, tearoff=0,
                    bg=C["surface"], fg=C["text"],
                    activebackground=C["blue_mid"],
                    activeforeground=C["text_hi"],
                    font=("Segoe UI", 11))

        m.add_command(label="▶  Play / Stop", command=self._play)
        m.add_command(label="⏮  Fade Stop",   command=self._fade)
        m.add_command(label="🎵  Load → Queue", command=self._deck_add)
        m.add_separator()

        if not locked:
            m.add_command(label="📂  Assign File",
                          command=self._assign)
            m.add_command(label="🎨  Customize Button...",
                          command=self._customize)
            m.add_command(label="🎛  FX Editor",
                          command=self._fx_editor)
            slot = self._slot()
            m.add_command(
                label=("☑  Loop: ON"
                       if slot.get("loop") else "☐  Loop: OFF"),
                command=self._toggle_loop)
            m.add_command(
                label=("☑  Overlap: ON"
                       if slot.get("overlap") else "☐  Overlap: OFF"),
                command=self._toggle_overlap)
            m.add_command(
                label=("☑  Fade Stop: ON"
                       if slot.get("fade_stop") else "☐  Fade Stop: OFF"),
                command=self._toggle_fade_stop)
            
            # Volume submenu
            vol_menu = tk.Menu(m, tearoff=0,
                               bg=C["surface"], fg=C["text"],
                               activebackground=C["blue_mid"],
                               font=("Segoe UI", 11))
            cur_vol = slot.get("volume", 1.0)
            for pct in [100, 75, 50, 25, 10]:
                vol_val = pct / 100.0
                prefix = "● " if abs(cur_vol - vol_val) < 0.05 else "   "
                vol_menu.add_command(
                    label=f"{prefix}{pct}%",
                    command=lambda v=vol_val: self._set_volume(v))
            m.add_cascade(label=f"🔊  Volume ({int(cur_vol*100)}%)", menu=vol_menu)
            
            m.add_separator()
            m.add_command(label="✂  Cut",   command=self._cut)
            m.add_command(label="⎘  Copy",  command=self._copy)
            m.add_command(label="📋  Paste",
                          command=self._paste,
                          state="normal" if _SLOT_CLIPBOARD else "disabled")
            m.add_separator()
            m.add_command(label="🗑  Clear Slot", command=self._clear)
            if self.slot_source == "soundboard" and HAS_MIDI:
                m.add_separator()
                m.add_command(label="🎹  Set MIDI Pad...",
                              command=self._open_midi_pad_popup)
            elif self.slot_source == "pinned_slots" and HAS_MIDI:
                m.add_separator()
                m.add_command(
                    label="🎹  Set MIDI / Shortcut...",
                    command=lambda: open_button_config_dialog(
                        self, self.app, f"pinned_{self.idx + 1}",
                        f"Pinned Sound {self.idx + 1}", kind="note",
                        button_type="sound"))
        else:
            m.add_command(label="(Board locked)", state="disabled")

        m.tk_popup(e.x_root, e.y_root)

    # ── Slot operations ───────────────────────────────────────────

    def _assign(self):
        path = filedialog.askopenfilename(
            title="Assign Audio File",
            filetypes=[("Audio", "*.mp3 *.wav *.ogg *.flac"),
                       ("All", "*.*")])
        if path:
            self._assign_file(path)

    def _assign_file(self, path: str):
        self._save_undo()
        s = self.cfg.config[self.slot_source][self.idx]
        s["file"]  = path
        s["label"] = Path(path).stem[:50]
        self.cfg.save()
        self.refresh()
        self.on_update()
        try:
            analyzer = getattr(self.audio, "loudness_analyzer", None)
            if analyzer is not None:
                analyzer.enqueue(path)
        except Exception as e:
            log.warning("ui_soundboard.py:_assign_file loudness: %s", e)

    def _customize(self):
        from ui_dialogs import ButtonSettingsDialog
        slot = self._slot()
        dlg  = ButtonSettingsDialog(
            self.winfo_toplevel(),
            label=slot.get("label",""),
            color=slot.get("color",""),
            text_color=slot.get("text_color",""),
            allow_rename=True)
        self.winfo_toplevel().wait_window(dlg)
        if dlg.result:
            s = self.cfg.config[self.slot_source][self.idx]
            if dlg.result["label"]:
                s["label"] = dlg.result["label"]
            s["color"]      = dlg.result["color"]
            s["text_color"] = dlg.result["text_color"]
            self.cfg.save()
            self.refresh()

    def _fx_editor(self):
        from ui_dialogs import FXPanel
        FXPanel(self.winfo_toplevel(), self.slot_source,
                self.idx, self.cfg, self.audio,
                on_apply=self.refresh)

    def _fade(self):
        ms = int(self.cfg.config.get("fade_duration", 3.0) * 1000)
        self.audio.fade_stop(self._channel_idx, ms)
        self._set_playing(False)

    def _deck_add(self):
        slot = self._slot()
        if slot.get("file"):
            try:
                root = self.winfo_toplevel()
                app  = getattr(root, "_app", None)
                if app and hasattr(app, "mixer"):
                    app.mixer.add_file(slot["file"])
            except Exception as e:
                log.warning("ui_soundboard.py:_deck_add: %s", e)

    def _toggle_loop(self):
        self.cfg.config[self.slot_source][self.idx]["loop"] ^= True
        self.cfg.save()
        self.refresh()

    def _toggle_overlap(self):
        self.cfg.config[self.slot_source][self.idx]["overlap"] ^= True
        self.cfg.save()
        self.refresh()

    def _toggle_fade_stop(self):
        slot = self.cfg.config[self.slot_source][self.idx]
        slot["fade_stop"] = not slot.get("fade_stop", False)
        self.cfg.save()
        self.refresh()

    def _set_volume(self, vol: float):
        """Set per-button volume (0.0 to 1.0)."""
        self.cfg.config[self.slot_source][self.idx]["volume"] = vol
        self.cfg.save()

    def _cut(self):
        global _SLOT_CLIPBOARD
        _SLOT_CLIPBOARD = copy.deepcopy(self._slot())
        self._clear()

    def _copy(self):
        global _SLOT_CLIPBOARD
        _SLOT_CLIPBOARD = copy.deepcopy(self._slot())

    def _paste(self):
        if _SLOT_CLIPBOARD:
            self._save_undo()
            self.cfg.config[self.slot_source][self.idx] = \
                copy.deepcopy(_SLOT_CLIPBOARD)
            self.cfg.save()
            self.refresh()

    def _clear(self):
        slot = self._slot()
        old_label = slot.get("label", f"Sound {self.idx+1}")
        had_file  = bool(slot.get("file"))
        self._save_undo()
        from config import DEFAULT_FX
        self.cfg.config[self.slot_source][self.idx] = {
            "label": f"Sound {self.idx+1}", "file": "",
            "color": "", "text_color": "",
            "loop": False, "overlap": False, "hotkey": "",
            "fade_stop": False,
            "fx": copy.deepcopy(DEFAULT_FX),
        }
        self.cfg.save()
        self.refresh()
        # Only toast if there was actually something to clear
        if had_file:
            try:
                root = self.winfo_toplevel()
                app  = getattr(root, "_app", None)
                if app:
                    _notify(self,
                            f"Cleared \"{old_label}\"",
                            "info",
                            action_label="Undo",
                            on_action=app.undo_last)
            except Exception as e:
                log.warning("ui_soundboard.py:_clear notify: %s", e)

    def _save_undo(self):
        try:
            root = self.winfo_toplevel()
            if hasattr(root, "_app"):
                root._app._undo_stack.append(
                    (self.slot_source, self.idx,
                     copy.deepcopy(self._slot())))
        except Exception as e:
            log.warning("ui_soundboard.py:_save_undo: %s", e)

    # ── Per-button MIDI pad mapping ─────────────────────────────────

    def _find_slot_mapping(self, bank_idx, slot_idx):
        maps = self.cfg.config.get("midi_slot_mappings", [])
        for i, sm in enumerate(maps):
            if sm.get("bank") == bank_idx and sm.get("slot") == slot_idx:
                return i, sm
        return None, None

    def _open_midi_pad_popup(self):
        if not HAS_MIDI:
            return
        if self.app is None:
            messagebox.showwarning(
                "MIDI", "MIDI isn't available for this button.")
            return

        bank_idx, slot_idx = self.cfg.bank_of_slot(self.idx)
        _, existing = self._find_slot_mapping(bank_idx, slot_idx)
        existing = existing or {}
        slot_label = self._slot().get("label", f"Sound {self.idx + 1}")

        popup = ctk.CTkToplevel(self)
        popup.title("Set MIDI Pad")
        popup.geometry("380x560")
        popup.minsize(360, 400)
        popup.resizable(True, True)
        popup.transient(self.winfo_toplevel())
        popup.configure(fg_color=C["bg"])
        popup.grab_set()

        # Reserve footer space first so the Save/Clear/Cancel row can
        # never get squeezed out by the body content above it.
        footer = ctk.CTkFrame(popup, fg_color="transparent")
        footer.pack(side="bottom", fill="x", pady=(6, 10))

        body = ctk.CTkScrollableFrame(popup, fg_color="transparent")
        body.pack(side="top", fill="both", expand=True, padx=4, pady=(4, 0))

        ctk.CTkLabel(
            body, text=f"🎹  {slot_label}",
            font=ctk.CTkFont("Segoe UI", 13, "bold"),
            text_color=C["amber"]).pack(pady=(14, 2))
        ctk.CTkLabel(
            body, text="Not affected by Grid Mirror mode being ON — this "
                        "only fires when Grid Mirror is turned OFF.",
            font=ctk.CTkFont("Segoe UI", 9), text_color=C["text_dim"],
            wraplength=300, justify="center").pack(pady=(0, 10))

        note_row = ctk.CTkFrame(body, fg_color="transparent")
        note_row.pack(pady=4)
        has_note = existing.get("note") is not None
        note_lbl = ctk.CTkLabel(
            note_row, text=(f"Pad {existing['note']}" if has_note
                            else "Not set"),
            width=90, font=ctk.CTkFont("Courier New", 11),
            text_color=C["green"] if has_note else C["text_dim"])
        note_lbl.pack(side="left", padx=(0, 8))
        learn_btn = ctk.CTkButton(
            note_row, text="Learn", width=70, height=26,
            fg_color=C["blue_mid"], hover_color=lighten(C["blue_mid"], 1.2),
            font=ctk.CTkFont("Segoe UI", 10, "bold"))
        learn_btn.pack(side="left")

        state = {"note": existing.get("note")}

        def _start_learn():
            midi = getattr(self.app, "midi", None)
            if midi is None or not midi.connected:
                messagebox.showwarning(
                    "MIDI", "Connect a MIDI input first in "
                            "Settings → MIDI.")
                return
            note_lbl.configure(text="Press pad...", text_color=C["amber"])

            def _on_learned(kind, number):
                def _apply():
                    if kind != "note":
                        note_lbl.configure(text="Not set",
                                           text_color=C["text_dim"])
                        messagebox.showwarning(
                            "MIDI Learn",
                            "That was a fader, not a pad. Try again.")
                        return
                    state["note"] = number
                    note_lbl.configure(text=f"Pad {number}",
                                       text_color=C["green"])
                popup.after(0, _apply)
            midi.start_learn(_on_learned)

        learn_btn.configure(command=_start_learn)

        _states = ["initial", "activated", "deactivated"]
        _state_labels = {"initial": "Initial", "activated": "Activated",
                         "deactivated": "Deactivated"}
        _defaults = {"initial": (2, 0), "activated": (6, 21),
                    "deactivated": (2, 0)}
        _num_vars = {}

        ctk.CTkLabel(
            body, text="BRIGHT/BLINK # (0-15)  +  COLOR # (0-127)",
            font=ctk.CTkFont("Segoe UI", 9, "bold"),
            text_color=C["text_dim"]).pack(pady=(4, 2))

        def _num_row(state_key):
            row = ctk.CTkFrame(body, fg_color="transparent")
            row.pack(pady=3)
            ctk.CTkLabel(row, text=_state_labels[state_key], width=80,
                        font=ctk.CTkFont("Segoe UI", 10),
                        text_color=C["text_dim"]).pack(side="left")
            def_ch, def_col = _defaults[state_key]
            ch_val = existing.get(f"{state_key}_channel", def_ch)
            col_val = existing.get(f"{state_key}_color", def_col)
            ch_var = ctk.StringVar(value=str(ch_val))
            col_var = ctk.StringVar(value=str(col_val))
            ctk.CTkLabel(row, text="Bright/Blink:",
                        font=ctk.CTkFont("Segoe UI", 9),
                        text_color=C["text_dim"]).pack(side="left", padx=(4, 2))
            ctk.CTkEntry(row, textvariable=ch_var, width=40, height=24,
                        font=ctk.CTkFont("Segoe UI", 10)).pack(
                            side="left", padx=(0, 8))
            ctk.CTkLabel(row, text="Color:",
                        font=ctk.CTkFont("Segoe UI", 9),
                        text_color=C["text_dim"]).pack(side="left", padx=(0, 2))
            ctk.CTkEntry(row, textvariable=col_var, width=40, height=24,
                        font=ctk.CTkFont("Segoe UI", 10)).pack(side="left")
            _num_vars[state_key] = (ch_var, col_var)

        for _s in _states:
            _num_row(_s)

        ctk.CTkLabel(
            body, text="Activated always blinks while the sound is "
                        "actually playing — the Bright/Blink # above "
                        "just sets which color, that part is automatic.",
            font=ctk.CTkFont("Segoe UI", 9), text_color=C["text_dim"],
            wraplength=300, justify="center").pack(pady=(4, 4))

        from ui_midi_learn import _open_color_chart, _open_behavior_chart
        chart_row = ctk.CTkFrame(body, fg_color="transparent")
        chart_row.pack(pady=(0, 8))
        ctk.CTkButton(
            chart_row, text="📈  Bright/Blink # Chart", width=160, height=24,
            fg_color=C["btn"], hover_color=C["btn_hover"],
            font=ctk.CTkFont("Segoe UI", 10),
            command=lambda: _open_behavior_chart(popup)).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            chart_row, text="📊  Color # Chart", width=130, height=24,
            fg_color=C["btn"], hover_color=C["btn_hover"],
            font=ctk.CTkFont("Segoe UI", 10),
            command=lambda: _open_color_chart(popup)).pack(side="left")

        def _int_or(var, fallback):
            try:
                return int(var.get().strip())
            except (ValueError, AttributeError):
                return fallback

        def _save():
            if state["note"] is None:
                messagebox.showwarning(
                    "MIDI", "Learn a pad before saving, or use Clear "
                            "Mapping to remove an existing one.")
                return
            maps = self.cfg.config.setdefault("midi_slot_mappings", [])
            row_i, _ = self._find_slot_mapping(bank_idx, slot_idx)
            entry = {
                "note": state["note"],
                "bank": bank_idx,
                "slot": slot_idx,
            }
            for _s, (ch_var, col_var) in _num_vars.items():
                entry[f"{_s}_channel"] = max(0, min(15, _int_or(ch_var, 6)))
                entry[f"{_s}_color"]   = max(0, min(127, _int_or(col_var, 21)))
            if row_i is not None:
                maps[row_i] = entry
            else:
                maps.append(entry)
            self.cfg.save()
            self._reregister_midi()
            popup.destroy()

        def _clear():
            row_i, _ = self._find_slot_mapping(bank_idx, slot_idx)
            if row_i is not None:
                del self.cfg.config["midi_slot_mappings"][row_i]
                self.cfg.save()
                self._reregister_midi()
            popup.destroy()

        ctk.CTkButton(
            footer, text="Save", width=80, height=28,
            fg_color=C["green"], hover_color=lighten(C["green"], 1.15),
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=_save).pack(side="left", padx=(16, 6))
        ctk.CTkButton(
            footer, text="Clear Mapping", width=110, height=28,
            fg_color=C["btn"], hover_color=C["red_dim"],
            font=ctk.CTkFont("Segoe UI", 11),
            command=_clear).pack(side="left", padx=6)
        ctk.CTkButton(
            footer, text="Cancel", width=70, height=28,
            fg_color=C["btn"], hover_color=C["btn_hover"],
            font=ctk.CTkFont("Segoe UI", 11),
            command=popup.destroy).pack(side="left", padx=6)

        popup.focus_set()

    def _reregister_midi(self):
        """Re-apply MIDI bindings immediately so a new/changed/cleared pad
        mapping takes effect without needing to reopen Settings."""
        try:
            if self.app is not None and hasattr(self.app, "register_midi"):
                self.app.register_midi()
        except Exception as e:
            log.warning("ui_soundboard.py:_reregister_midi: %s", e)

    # ── DnD ───────────────────────────────────────────────────────

    def handle_drop(self, path: str):
        path = path.strip().strip("{}")
        if os.path.exists(path):
            self._assign_file(path)


# ═══════════════════════════════════════════════════════════════
# VERTICAL VU METER  — for fader column
# ═══════════════════════════════════════════════════════════════

class VerticalVUMeter(tk.Canvas):
    """Vertical VU meter with peak-hold, placed next to the DJ fader."""
    BARS          = 16
    BAR_W         = 10
    BAR_H         = 6
    GAP           = 2
    PEAK_HOLD_MS  = 400
    DECAY_STEP    = 0.12
    ATTACK_ALPHA  = 0.85

    def __init__(self, parent, audio):
        h = self.BARS * (self.BAR_H + self.GAP)
        super().__init__(parent, width=self.BAR_W, height=h,
                         bg=C["bg2"], highlightthickness=0)
        self.audio       = audio
        self._rects      = []
        self._peak_rect  = None
        self._peak_pos   = 0
        self._peak_timer = 0
        self._level      = 0.0
        self._build()
        self._tick()

    def _build(self):
        colors = ([C["green"]] * 10 + [C["amber"]] * 4 + [C["red"]] * 2)
        for i in range(self.BARS):
            y_bot = self.BARS * (self.BAR_H + self.GAP) - i * (self.BAR_H + self.GAP)
            y_top = y_bot - self.BAR_H
            r = self.create_rectangle(0, y_top, self.BAR_W, y_bot,
                                       fill=C["surface"], outline="")
            self._rects.append((r, colors[i], y_top, y_bot))
        self._peak_rect = self.create_rectangle(0, 0, 0, 0,
                                                 fill=C["amber"], outline="")

    def _tick(self):
        target = self.audio.get_vu_level()
        if target > self._level:
            self._level = self._level * (1 - self.ATTACK_ALPHA) + target * self.ATTACK_ALPHA
        else:
            self._level = max(0.0, self._level - self.DECAY_STEP)
        active = int(self._level * self.BARS)
        for i, (r, col, yt, yb) in enumerate(self._rects):
            self.itemconfig(r, fill=col if i < active else C["surface"])
        if active >= self._peak_pos:
            self._peak_pos   = active
            self._peak_timer = int(self.PEAK_HOLD_MS / 40)
        else:
            if self._peak_timer > 0:
                self._peak_timer -= 1
            else:
                self._peak_pos = max(0, self._peak_pos - 1)
        if self._peak_pos > 0 and self._peak_pos <= self.BARS:
            _, _, yt, yb = self._rects[self._peak_pos - 1]
            pk_col = C["red"] if self._peak_pos >= self.BARS - 1 else C["amber"]
            self.coords(self._peak_rect, 0, yt, self.BAR_W, yb)
            self.itemconfig(self._peak_rect, fill=pk_col)
        else:
            self.coords(self._peak_rect, 0, 0, 0, 0)
        self.after(40, self._tick)


# ═══════════════════════════════════════════════════════════════
# QUEUE PANEL
# ═══════════════════════════════════════════════════════════════

class QueuePanel(ctk.CTkFrame):
    SMART_PREV_SECS = 3
    POLL_MS         = 250

    def __init__(self, parent, cfg, audio, session_log=None):
        super().__init__(parent, fg_color=C["surface"],
                         corner_radius=8, width=215)
        self.cfg             = cfg
        self.audio           = audio
        self.session_log     = session_log
        self._queue          = []
        self._current_idx    = -1
        self._paused         = False
        self._playing        = False
        self._auto_advance   = False
        self._play_start     = 0.0
        self._current_dur    = 0.0      # Duration of current track
        self._crossfade_started = False # Prevent double-trigger
        self._poll_job       = None
        self._drag_data      = {"item": None, "y": 0, "over": None, "line": None}
        self.pack_propagate(False)
        self._build()
        self._start_poll()

    def _build(self):
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=6, pady=(8, 2))
        ctk.CTkLabel(hdr, text="🎶  QUEUE",
                     font=ctk.CTkFont("Segoe UI", 13, "bold"),
                     text_color=C["text"]).pack(side="left")
        self._auto_btn = ctk.CTkButton(
            hdr, text="Auto: OFF", width=72, height=24,
            corner_radius=4, fg_color=C["btn"],
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._toggle_auto)
        self._auto_btn.pack(side="right", padx=(0, 2))
        ctk.CTkButton(hdr, text="Clear", width=52, height=24,
                      corner_radius=4, fg_color=C["btn"],
                      font=ctk.CTkFont("Segoe UI", 11),
                      command=self.clear).pack(side="right")

        transport = ctk.CTkFrame(self, fg_color=C["elevated"], corner_radius=6)
        transport.pack(fill="x", padx=6, pady=(2, 4))
        btn_kw = dict(height=30, corner_radius=4,
                      font=ctk.CTkFont("Segoe UI", 14),
                      fg_color="transparent", hover_color=C["btn_hover"])
        ctk.CTkButton(transport, text="⏮", width=34,
                      command=self._prev, **btn_kw).pack(side="left", padx=1, pady=3)
        self._play_pause_btn = ctk.CTkButton(
            transport, text="▶", width=38, command=self._play_pause,
            height=30, corner_radius=4,
            font=ctk.CTkFont("Segoe UI", 16, "bold"),
            fg_color=C["green"], hover_color=C["green_dim"])
        self._play_pause_btn.pack(side="left", padx=1, pady=3)
        ctk.CTkButton(transport, text="⏹", width=34,
                      command=self._stop, **btn_kw).pack(side="left", padx=1, pady=3)
        ctk.CTkButton(transport, text="⏭", width=34,
                      command=self._next, **btn_kw).pack(side="left", padx=1, pady=3)
        self._status_lbl = ctk.CTkLabel(
            transport, text="", font=ctk.CTkFont("Segoe UI", 11),
            text_color=C["text_dim"])
        self._status_lbl.pack(side="right", padx=4)

        self.list_frame = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.list_frame.pack(fill="both", expand=True, padx=4, pady=(0, 2))

        browse_row = ctk.CTkFrame(self, fg_color="transparent")
        browse_row.pack(fill="x", padx=4, pady=(0, 6))
        ctk.CTkButton(browse_row, text="📂 Browse & Add",
                      height=28, fg_color=C["blue"],
                      font=ctk.CTkFont("Segoe UI", 11, "bold"),
                      command=self._browse_add).pack(fill="x")
        self._refresh_list()

    # ── Public ───────────────────────────────────────────────────

    def add_file(self, path: str):
        path = path.strip().strip("{}")
        if path and os.path.exists(path) and                 Path(path).suffix.lower() in {".mp3", ".wav", ".ogg", ".flac"}:
            label = Path(path).stem[:50]
            self._queue.append(("_file_drop_", path, label))
            self._refresh_list()

    def handle_drop_files(self, paths):
        for p in paths:
            self.add_file(p)

    def add(self, slot_source, idx, label):
        self._queue.append((slot_source, idx, label))
        self._refresh_list()

    def clear(self):
        self._stop()
        self._queue.clear()
        self._current_idx = -1
        self._refresh_list()

    # ── Auto-advance ─────────────────────────────────────────────

    def _toggle_auto(self):
        self._auto_advance = not self._auto_advance
        if self._auto_advance:
            self._auto_btn.configure(text="Auto: ON",  fg_color=C["green"], text_color=C["bg"])
        else:
            self._auto_btn.configure(text="Auto: OFF", fg_color=C["btn"],   text_color=C["text"])

    # ── Transport ────────────────────────────────────────────────

    def _play_pause(self):
        import pygame
        ch = pygame.mixer.Channel(CH_QUEUE)
        if self._paused:
            ch.unpause()
            self._paused = False; self._playing = True
            self._update_transport_btn(); self._update_status("▶ Playing")
            self._refresh_list(); return
        if self._playing and ch.get_busy():
            ch.pause()
            self._paused = True; self._playing = False
            self._update_transport_btn(); self._update_status("⏸ Paused")
            self._refresh_list(); return
        if self._current_idx < 0 and self._queue:
            self._current_idx = 0
        if 0 <= self._current_idx < len(self._queue):
            self._play_track(self._current_idx)

    def _stop(self):
        import pygame
        try: pygame.mixer.Channel(CH_QUEUE).stop()
        except Exception as e:
            log.warning("ui_soundboard.py:_stop: %s", e)
        self._playing = False; self._paused = False
        self._update_transport_btn(); self._update_status("⏹ Stopped")
        self._refresh_list()

    def _next(self):
        if not self._queue: return
        nxt = self._current_idx + 1
        if nxt < len(self._queue):
            self._play_track(nxt)

    def _prev(self):
        if not self._queue: return
        elapsed = (time.monotonic() - self._play_start
                   if (self._playing or self._paused) else 0)
        if elapsed > self.SMART_PREV_SECS or self._current_idx <= 0:
            if 0 <= self._current_idx < len(self._queue):
                self._play_track(self._current_idx)
        else:
            self._play_track(self._current_idx - 1)

    # ── Playback engine ──────────────────────────────────────────

    def _play_track(self, queue_idx):
        import pygame
        if queue_idx < 0 or queue_idx >= len(self._queue):
            return
        try: pygame.mixer.Channel(CH_QUEUE).stop()
        except Exception: pass

        self._current_idx = queue_idx
        self._paused      = False
        self._crossfade_started = False  # Reset for new track
        slot_source, idx, label = self._queue[queue_idx]

        if slot_source == "_file_drop_":
            path = idx
            fx   = {}
        else:
            slot = self.cfg.config[slot_source][idx]
            path = slot.get("file", "")
            fx   = slot.get("fx", {})

        if not path or not os.path.exists(path):
            self._update_status("⚠ File missing")
            self._playing = False; self._update_transport_btn()
            self._refresh_list(); return

        try:
            ok = self.audio.prepare(CH_QUEUE, path, fx)
            if ok:
                self.audio.play(CH_QUEUE)
                dur = self.audio.get_sound_duration(path)
                self._current_dur = dur  # Store duration for automix
                self.audio.notify_play(CH_QUEUE, label, "Queue", path, dur)
                if self.session_log:
                    try: self.session_log.log_sound(
                             label, path, dur, from_queue=True)
                    except Exception: pass
                self._playing    = True
                self._play_start = time.monotonic()
                self._update_transport_btn()
                self._update_status(f"▶ {label[:12]}")
                self._refresh_list()
        except Exception as e:
            log.error(f"Queue play error: {e}")
            self._playing = False
            self._update_transport_btn()
            self._update_status("⚠ Error")

    # ── Browse ───────────────────────────────────────────────────

    def _browse_add(self):
        paths = filedialog.askopenfilenames(
            title="Add files to Queue",
            filetypes=[("Audio files", "*.mp3 *.wav *.ogg *.flac"),
                       ("All files", "*.*")])
        for p in paths:
            self.add_file(p)

    # ── Auto-advance poll ────────────────────────────────────────

    def _start_poll(self):
        self._poll_tick()

    def _poll_tick(self):
        try:
            if self._playing and not self._paused:
                import pygame
                ch = pygame.mixer.Channel(CH_QUEUE)
                
                # Check for automix crossfade
                if self._auto_advance and not self._crossfade_started:
                    automix = self.cfg.config.get("automix_enabled", False)
                    crossfade_sec = self.cfg.config.get("automix_crossfade_sec", 3)
                    
                    if automix and self._current_dur > 0:
                        elapsed = time.monotonic() - self._play_start
                        remaining = self._current_dur - elapsed
                        
                        # Start crossfade when we're within crossfade_sec of the end
                        if 0 < remaining <= crossfade_sec:
                            nxt = self._current_idx + 1
                            if nxt < len(self._queue):
                                self._crossfade_started = True
                                # Fade out current track
                                fade_ms = int(crossfade_sec * 1000)
                                ch.fadeout(fade_ms)
                                self._update_status(f"↝ Crossfade...")
                
                # Check if track ended
                if not ch.get_busy():
                    self._playing = False
                    if self._auto_advance:
                        nxt = self._current_idx + 1
                        if nxt < len(self._queue):
                            self._play_track(nxt)
                        else:
                            self._update_transport_btn()
                            self._update_status("⏹ End of queue")
                            self._refresh_list()
                    else:
                        self._update_transport_btn()
                        self._update_status("⏹ Track ended")
                        self._refresh_list()
        except Exception as e:
            log.warning("ui_soundboard.py:_poll_tick: %s", e)
            pass
        self._poll_job = self.after(self.POLL_MS, self._poll_tick)

    # ── UI helpers ───────────────────────────────────────────────

    def _update_transport_btn(self):
        if self._playing:
            self._play_pause_btn.configure(text="⏸", fg_color=C["amber"],
                                            hover_color=C["amber_hi"])
        elif self._paused:
            self._play_pause_btn.configure(text="▶", fg_color=C["blue_mid"],
                                            hover_color=C["blue"])
        else:
            self._play_pause_btn.configure(text="▶", fg_color=C["green"],
                                            hover_color=C["green_dim"])

    def _update_status(self, text):
        try: self._status_lbl.configure(text=text)
        except Exception: pass

    # ── List management ──────────────────────────────────────────

    def _move(self, i, direction):
        j = i + direction
        if 0 <= j < len(self._queue):
            self._queue[i], self._queue[j] = self._queue[j], self._queue[i]
            if self._current_idx == i:   self._current_idx = j
            elif self._current_idx == j: self._current_idx = i
            self._refresh_list()

    def _remove(self, i):
        if 0 <= i < len(self._queue):
            if i == self._current_idx:
                self._stop()
                self._current_idx = min(i, len(self._queue) - 2)
            elif i < self._current_idx:
                self._current_idx -= 1
            self._queue.pop(i)
            self._refresh_list()

    def _drag_row_start(self, event, i, row, row_widgets):
        """Highlight selected row immediately on press."""
        self._drag_data["item"] = i
        self._drag_data["y"]    = event.y_root
        self._drag_data["over"] = i
        self._drag_data["line"] = None
        # Highlight the grabbed row
        row.configure(fg_color=C["amber"])

    def _drag_motion_update(self, event, row_widgets):
        """Show insert line between rows; keep grabbed row amber."""
        if self._drag_data["item"] is None:
            return
        drag_i  = self._drag_data["item"]
        target  = self._find_insert_pos(event.y_root, row_widgets)
        if target == self._drag_data.get("over"):
            return
        self._drag_data["over"] = target

        # Reset all row colours (keep amber on dragged, blue on playing)
        for i, rw in enumerate(row_widgets):
            try:
                if i == drag_i:
                    rw.configure(fg_color=C["amber"])
                elif i == self._current_idx and (self._playing or self._paused):
                    rw.configure(fg_color=C["blue"])
                else:
                    rw.configure(fg_color=C["elevated"])
            except Exception as e:
                log.warning("ui_soundboard.py:_drag_motion_update: %s", e)
                pass

        # Move / create the insert line
        line = self._drag_data.get("line")
        # Determine y position for the line
        try:
            frame = self.list_frame
            if target < len(row_widgets):
                ref = row_widgets[target]
                line_y = ref.winfo_y()
            else:
                ref = row_widgets[-1]
                line_y = ref.winfo_y() + ref.winfo_height() + 2
            if line is None:
                import tkinter as _tk
                line = _tk.Frame(frame, bg=C["amber_hi"], height=2)
                self._drag_data["line"] = line
            line.place(x=4, y=line_y, relwidth=1.0, width=-8, height=2)
            line.lift()
        except Exception as e:
            log.warning("ui_soundboard.py:_drag_motion_update: %s", e)
            pass

    def _drag_row_release(self, event, row_widgets):
        """Perform the reorder on mouse release, clean up visuals."""
        # Remove insert line
        line = self._drag_data.get("line")
        if line:
            try: line.place_forget(); line.destroy()
            except Exception: pass
        self._drag_data["line"] = None

        if self._drag_data["item"] is None:
            self._refresh_list()
            return
        drag_i = self._drag_data["item"]
        self._drag_data["item"] = None
        self._drag_data["over"] = None
        target = self._find_insert_pos(event.y_root, row_widgets)
        if target == drag_i or target == drag_i + 1:
            self._refresh_list()
            return
        old_cur = self._current_idx
        item = self._queue.pop(drag_i)
        insert_at = target if target < drag_i else target - 1
        insert_at = max(0, min(insert_at, len(self._queue)))
        self._queue.insert(insert_at, item)
        if old_cur == drag_i:
            self._current_idx = insert_at
        elif drag_i < old_cur <= insert_at:
            self._current_idx = old_cur - 1
        elif insert_at <= old_cur < drag_i:
            self._current_idx = old_cur + 1
        self._refresh_list()

    def _find_insert_pos(self, y_root, row_widgets):
        for i, rw in enumerate(row_widgets):
            try:
                ry = rw.winfo_rooty()
                rh = rw.winfo_height()
                if y_root < ry + rh // 2:
                    return i
            except Exception as e:
                log.warning("ui_soundboard.py:_find_insert_pos: %s", e)
                continue
        return len(self._queue)

    def _refresh_list(self):
        for w in self.list_frame.winfo_children():
            w.destroy()
        if not self._queue:
            ctk.CTkLabel(self.list_frame, text="Queue empty",
                         font=ctk.CTkFont("Segoe UI", 11),
                         text_color=C["text_dim"]).pack(pady=10)
            return
        row_widgets = []
        for i, (ss, idx, label) in enumerate(self._queue):
            is_cur    = (i == self._current_idx)
            row_color = C["blue"] if is_cur and (self._playing or self._paused)                         else C["elevated"]
            row = ctk.CTkFrame(self.list_frame, fg_color=row_color, corner_radius=5)
            row.pack(fill="x", pady=2, padx=2)
            row_widgets.append(row)

            # Drag handle
            drag_lbl = ctk.CTkLabel(row, text="⠿", width=16,
                                     font=ctk.CTkFont("Segoe UI", 12),
                                     text_color=C["text_dim"], cursor="hand2")
            drag_lbl.pack(side="left", padx=(4, 0), pady=5)
            drag_lbl.bind("<ButtonPress-1>",
                          lambda e, ii=i, r=row, rw=row_widgets:
                              self._drag_row_start(e, ii, r, rw))
            drag_lbl.bind("<B1-Motion>",
                          lambda e, rw=row_widgets: self._drag_motion_update(e, rw))
            drag_lbl.bind("<ButtonRelease-1>",
                          lambda e, rw=row_widgets: self._drag_row_release(e, rw))

            idx_text  = "▶" if is_cur and self._playing else                         "⏸" if is_cur and self._paused else str(i + 1)
            idx_color = C["text_hi"] if is_cur else C["text_dim"]
            ctk.CTkLabel(row, text=idx_text, width=18,
                         font=ctk.CTkFont("Courier New", 13, "bold"),
                         text_color=idx_color).pack(side="left", padx=(2,2), pady=5)

            lbl_color  = C["text_hi"] if is_cur else C["text"]
            lbl_widget = ctk.CTkLabel(
                row, text=label[:35],
                font=ctk.CTkFont("Segoe UI", 11, "bold" if is_cur else "normal"),
                text_color=lbl_color, anchor="w", cursor="hand2")
            lbl_widget.pack(side="left", fill="x", expand=True, pady=5)
            lbl_widget.bind("<Button-1>", lambda e, ii=i: self._play_track(ii))

            ctk.CTkButton(row, text="✕", width=22, height=20,
                          corner_radius=3, fg_color="transparent",
                          hover_color=C["red_dim"],
                          font=ctk.CTkFont("Segoe UI", 11),
                          command=lambda ii=i: self._remove(ii)).pack(
                              side="right", padx=3, pady=3)

    def destroy(self):
        if self._poll_job:
            try: self.after_cancel(self._poll_job)
            except Exception: pass
        super().destroy()



# ═══════════════════════════════════════════════════════════════
# SOUNDBOARD FRAME
# ═══════════════════════════════════════════════════════════════

class SoundboardFrame(ctk.CTkFrame):
    """
    Contains:
      - Pinned row at top (amber buttons)
      - Bank tab bar
      - Button grid (fills ALL available space — no dead space)

    Dynamic sizing: buttons use tk grid with weight=1 on all
    rows/cols so they automatically fill the cell as the frame resizes.
    """

    def __init__(self, parent, cfg, audio: AudioManager,
                 session_log=None, app=None):
        super().__init__(parent, fg_color=C["bg"], corner_radius=0)
        self.cfg         = cfg
        self.audio       = audio
        self.app         = app
        self.session_log = session_log

        self._current_bank   = 0
        self._pinned_btns:   list[SoundButton] = []
        self._board_btns:    list[SoundButton] = []
        self._resize_job     = None
        self._last_grid_size = (0, 0)   # (w, h) of grid area

        self._build()
        # Trigger initial fill after layout settles
        self.after(100, self._fit_buttons)

        # Bind to root window Configure for resize
        self.after(200, self._bind_root_resize)

        # MIDI grid LED feedback — cheap no-op if MIDI isn't connected
        self.after(250, self._midi_led_tick)

    def _app(self):
        try:
            return self.winfo_toplevel()._app
        except Exception:
            return None

    @staticmethod
    def _flip_pad_row(n: int) -> int:
        """Convert between an APC Mini MK2 pad note (Akai's own
        convention: note 0 = bottom-left, counting up row by row) and
        the on-screen grid index (index 0 = top-left, standard reading
        order) — a vertical flip within the fixed 8-column grid. The
        transform is its own inverse, so the same function converts
        either direction."""
        row, col = divmod(n, 8)
        return (7 - row) * 8 + col

    def midi_trigger_pad(self, note: int):
        """Called from a MIDI pad press. The grid always mirrors
        whatever bank is currently shown — pad N triggers whatever
        occupies grid position N right now, the same way grid
        controllers like this typically mirror the current view in
        other software (e.g. Ableton's Session View), rather than
        being tied to one fixed bank regardless of what's on screen."""
        try:
            idx = self._flip_pad_row(note)
            if 0 <= idx < len(self._board_btns):
                self._board_btns[idx]._play()
        except Exception as e:
            log.warning("ui_soundboard.py:midi_trigger_pad: %s", e)

    def _midi_led_tick(self):
        try:
            app = self._app()
            midi = getattr(app, "midi", None) if app else None
            mirror_on = (app and app.cfg.config.get(
                "midi_grid_mirror_soundboard", True))
            if midi is not None and midi.connected and mirror_on:
                if not hasattr(self, "_midi_last_pad_state"):
                    self._midi_last_pad_state = {}
                n_btns = len(self._board_btns)
                for i in range(64):
                    if i < n_btns:
                        btn = self._board_btns[i]
                        try:
                            slot = btn._slot()
                        except Exception:
                            slot = {}
                        if not slot.get("file"):
                            # Nothing assigned to this slot — stay off,
                            # same principle as unassigned Track/Scene
                            # buttons not lighting up.
                            color, behavior = "off", "solid100"
                        else:
                            color = slot.get("color", "") or "#3a4046"
                            behavior = ("pulse4" if getattr(btn, "_playing", False)
                                       else "solid50")
                    else:
                        # This bank has fewer than 64 slots (e.g. a
                        # 2-row bank) — this grid position simply
                        # doesn't exist here, so it must be forced off
                        # rather than left however a previous, larger
                        # bank last set it.
                        color, behavior = "off", "solid100"
                    state = (color, behavior)
                    if self._midi_last_pad_state.get(i) != state:
                        midi.set_pad_color(self._flip_pad_row(i), color,
                                           behavior=behavior)
                        self._midi_last_pad_state[i] = state
        except Exception as e:
            log.warning("ui_soundboard.py:_midi_led_tick: %s", e)
        if self.winfo_exists():
            self.after(200, self._midi_led_tick)

    def _bind_root_resize(self):
        try:
            root = self.winfo_toplevel()
            root.bind("<Configure>", self._on_root_resize, add="+")
        except Exception as e:
            log.warning("ui_soundboard.py:_bind_root_resize: %s", e)
            pass

    def _on_root_resize(self, event=None):
        if self._resize_job:
            self.after_cancel(self._resize_job)
        self._resize_job = self.after(120, self._fit_buttons)

    # ── Build structure ───────────────────────────────────────────

    def _build(self):
        # ── Pinned row ────────────────────────────────────────────
        self._pinned_frame = tk.Frame(self, bg=C["bg"], height=52)
        self._pinned_frame.pack(fill="x", padx=2, pady=(2, 0))
        self._pinned_frame.pack_propagate(False)
        self._build_pinned()

        # ── Separator ─────────────────────────────────────────────
        tk.Frame(self, bg=C["border"], height=1).pack(
            fill="x", padx=0)

        # ── Search bar + BOARD volume ─────────────────────────────────
        search_frame = ctk.CTkFrame(self, fg_color=C["bg2"], height=32)
        search_frame.pack(fill="x")
        search_frame.pack_propagate(False)
        
        ctk.CTkLabel(search_frame, text="🔍",
                     font=ctk.CTkFont("Segoe UI", 12),
                     text_color=C["text_dim"]).pack(side="left", padx=(8, 2))
        
        self._search_entry = ctk.CTkEntry(
            search_frame, width=200, height=24,
            placeholder_text="Search sounds across all banks...",
            font=ctk.CTkFont("Segoe UI", 11))
        self._search_entry.pack(side="left", padx=4, pady=4)
        self._search_entry.bind("<KeyRelease>", self._on_search_key)
        
        self._search_clear_btn = ctk.CTkButton(
            search_frame, text="✕", width=24, height=24,
            corner_radius=4, fg_color=C["btn"],
            font=ctk.CTkFont("Segoe UI", 11),
            command=self._clear_search)
        self._search_clear_btn.pack(side="left", padx=2)
        add_tooltip(self._search_clear_btn, "Clear search")
        
        self._search_results_lbl = ctk.CTkLabel(
            search_frame, text="",
            font=ctk.CTkFont("Segoe UI", 10),
            text_color=C["text_dim"])
        self._search_results_lbl.pack(side="left", padx=8)
        
        # BOARD volume quick-fade toggle (the precise VOL fader now
        # lives on the Mixer tab) + Boost/Trim slider (bipolar, 0dB
        # at the middle) — swapped in from the Mixer tab.
        board_frame = ctk.CTkFrame(search_frame, fg_color="transparent")
        board_frame.pack(side="right", padx=(10, 8))
        
        self._board_fading = False
        self._board_fade_direction = "down"
        self._board_fade_job = None
        self._board_fade_btn = ctk.CTkButton(
            board_frame, text="↓", width=24, height=22,
            corner_radius=4, fg_color=C["btn"],
            font=ctk.CTkFont("Segoe UI", 11),
            command=self._toggle_board_fade)
        self._board_fade_btn.pack(side="right", padx=(4, 0))
        add_tooltip(self._board_fade_btn,
                    "Fade soundboard volume down\n"
                    "(click again to cancel/reverse)")

        cur_db = float(self.cfg.config.get("board_gain_db", 0.0))
        self._boost_lbl = ctk.CTkLabel(
            board_frame, text=boost_db_label(cur_db),
            font=ctk.CTkFont("Segoe UI", 10),
            text_color=C["amber"] if cur_db > 0.05 else C["text_dim"],
            width=45)
        self._boost_lbl.pack(side="right", padx=2)

        self._boost_slider = ctk.CTkSlider(
            board_frame, orientation="horizontal",
            from_=0.0, to=1.0, width=100, height=16,
            progress_color=C["amber"],
            button_color=C["amber"],
            button_hover_color=C["amber_hi"],
            command=self._on_boost_slider)
        self._boost_slider.set(boost_db_to_raw(cur_db))
        self._boost_slider.pack(side="right", padx=2)

        ctk.CTkLabel(board_frame, text="BOOST",
                     font=ctk.CTkFont("Segoe UI", 10, "bold"),
                     text_color=C["amber"]).pack(side="right", padx=(0, 4))
        
        self._search_active = False
        self._search_results = []  # List of (bank_idx, slot_idx, label) tuples

        # ── Body: sidebar LEFT | grid RIGHT ───────────────────────
        body = tk.Frame(self, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=0, pady=(0, 2))

        # ── Sidebar — 160px, scrollable bank list ─────────────────
        sidebar_outer = tk.Frame(body, bg=C["bg2"], width=160)
        sidebar_outer.pack(side="left", fill="y")
        sidebar_outer.pack_propagate(False)

        # Nav strip: ← bank name (n/N) →
        nav_strip = tk.Frame(sidebar_outer, bg=C["elevated"], height=28)
        nav_strip.pack(fill="x")
        nav_strip.pack_propagate(False)

        _prev_bank_btn = tk.Button(nav_strip, text="◀", bg=C["elevated"], fg=C["text_dim"],
                  relief="flat", bd=0, width=2,
                  font=("Segoe UI", 11), cursor="hand2",
                  activebackground=C["btn_hover"],
                  command=self._prev_bank)
        _prev_bank_btn.pack(side="left", padx=2)
        add_tooltip(_prev_bank_btn, "Previous bank")

        self._nav_lbl = tk.Label(nav_strip, text="", bg=C["elevated"],
                                  fg=C["text_dim"],
                                  font=("Segoe UI", 9))
        self._nav_lbl.pack(side="left", fill="x", expand=True)

        _next_bank_btn = tk.Button(nav_strip, text="▶", bg=C["elevated"], fg=C["text_dim"],
                  relief="flat", bd=0, width=2,
                  font=("Segoe UI", 11), cursor="hand2",
                  activebackground=C["btn_hover"],
                  command=self._next_bank)
        _next_bank_btn.pack(side="right", padx=2)
        add_tooltip(_next_bank_btn, "Next bank")

        # Utility strip: + Bank | 🔓 Edit
        util_strip = tk.Frame(sidebar_outer, bg=C["bg2"], height=26)
        util_strip.pack(fill="x")
        util_strip.pack_propagate(False)

        tk.Button(util_strip, text="+ Bank",
                  bg=C["btn"], fg=C["text_dim"],
                  activebackground=C["blue_mid"],
                  activeforeground=C["text_hi"],
                  relief="flat", bd=0, padx=6,
                  font=("Segoe UI", 10), cursor="hand2",
                  command=self._add_bank_quick).pack(side="left", fill="y", padx=1)

        locked = self.cfg.config.get("soundboard_locked", False)
        self._lock_btn = tk.Button(
            util_strip,
            text="🔒" if locked else "🔓",
            bg=C["red_dim"] if locked else C["btn"],
            fg=C["text"],
            activebackground=C["btn_hover"],
            relief="flat", bd=0, padx=6,
            font=("Segoe UI", 10), cursor="hand2",
            command=self._toggle_lock)
        self._lock_btn.pack(side="right", fill="y", padx=1)
        add_tooltip(self._lock_btn,
                    "Lock soundboard — prevents accidental changes\n"
                    "during a live show")

        # Scrollable bank list
        sb_canvas = tk.Canvas(sidebar_outer, bg=C["bg2"],
                              highlightthickness=0)
        sb_scroll = tk.Scrollbar(sidebar_outer, orient="vertical",
                                 command=sb_canvas.yview)
        sb_canvas.configure(yscrollcommand=sb_scroll.set)
        sb_scroll.pack(side="right", fill="y")
        sb_canvas.pack(side="left", fill="both", expand=True)

        self._sidebar_list = tk.Frame(sb_canvas, bg=C["bg2"])
        self._sidebar_win  = sb_canvas.create_window(
            (0, 0), window=self._sidebar_list, anchor="nw")

        def _on_list_configure(e):
            sb_canvas.configure(scrollregion=sb_canvas.bbox("all"))
            sb_canvas.itemconfig(self._sidebar_win,
                                 width=sb_canvas.winfo_width())
        self._sidebar_list.bind("<Configure>", _on_list_configure)
        sb_canvas.bind("<Configure>",
                       lambda e: sb_canvas.itemconfig(
                           self._sidebar_win, width=e.width))
        sb_canvas.bind("<MouseWheel>",
                       lambda e: sb_canvas.yview_scroll(
                           -1 if e.delta > 0 else 1, "units"))

        self._sb_canvas = sb_canvas
        self._build_sidebar()

        # Divider
        tk.Frame(body, bg=C["border"], width=1).pack(side="left", fill="y")

        # ── Grid area ─────────────────────────────────────────────
        grid_area = tk.Frame(body, bg=C["bg"])
        grid_area.pack(side="left", fill="both", expand=True)

        # Lock indicator strip
        self._lock_lbl = tk.Label(
            grid_area,
            text="🔒  Board Locked — right-click a button to unlock",
            bg=C["red_dim"], fg=C["text_hi"],
            font=("Segoe UI", 11))

        # The actual grid frame — buttons live here
        self._grid_outer = grid_area
        self._grid_frame = tk.Frame(grid_area, bg=C["bg"])
        self._grid_frame.pack(fill="both", expand=True)
        self._build_bank_grid(self._current_bank)

        # Bank switching via arrow keys is available as the
        # configurable bank_prev/bank_next hotkeys (Settings →
        # Hotkeys) — deliberately not bound here as well. A hardcoded
        # global root-window binding here fired on every Left/Right
        # keypress regardless of what had focus, including while
        # typing in a text box (Notes, etc.), hijacking normal cursor
        # movement to switch soundboard banks instead.

    # ── BOARD volume + fade ──────────────────────────────────────────

    def _toggle_board_fade(self):
        """Fade board volume up/down over time. The precise fader now
        lives on the Mixer tab; this button reads/writes the same
        underlying board_volume value directly."""
        dur = float(self.cfg.config.get("fade_duration", 3.0))
        if self._board_fading:
            self._board_fading = False
            if self._board_fade_job:
                try: self.after_cancel(self._board_fade_job)
                except Exception: pass
                self._board_fade_job = None
            target = 1.0 if self._board_fade_direction == "down" else 0.0
            self._board_fade_direction = "up" if target == 1.0 else "down"
            if dur > 0:
                self._board_fading = True
                label = "↑" if target == 1.0 else "✕"
                color = C["green"] if target == 1.0 else C["red_dim"]
                self._board_fade_btn.configure(text=label, fg_color=color)
                steps = max(20, int(dur * 25))
                step_ms = int(dur * 1000 / steps)
                cur = float(self.cfg.config.get("board_volume", 1.0))
                self._run_board_fade_step(cur, target, steps, step_ms, 0)
            else:
                self._set_board_vol(target)
                self._board_fade_btn.configure(text="↓", fg_color=C["btn"])
        else:
            cur = float(self.cfg.config.get("board_volume", 1.0))
            target = 0.0 if cur > 0.1 else 1.0
            self._board_fade_direction = "down" if target == 0.0 else "up"
            if dur > 0:
                self._board_fading = True
                label = "↑" if target == 1.0 else "↓"
                color = C["green"] if target == 1.0 else C["red_dim"]
                self._board_fade_btn.configure(text=label, fg_color=color)
                steps = max(20, int(dur * 25))
                step_ms = int(dur * 1000 / steps)
                self._run_board_fade_step(cur, target, steps, step_ms, 0)
            else:
                self._set_board_vol(target)

    def _run_board_fade_step(self, start, end, steps, step_ms, i):
        if not self._board_fading:
            return
        val = start + (end - start) * (i / steps)
        self._set_board_vol(val)
        if i < steps:
            self._board_fade_job = self.after(step_ms,
                lambda: self._run_board_fade_step(start, end, steps, step_ms, i + 1))
        else:
            self._board_fading = False
            self._board_fade_btn.configure(text="↓", fg_color=C["btn"])
            self._board_fade_direction = "down"

    def _set_board_vol(self, val):
        val = max(0.0, min(1.0, val))
        self.audio.set_board_volume(val)
        self.cfg.config["board_volume"] = val

    def _on_boost_slider(self, raw):
        db = boost_raw_to_db(float(raw))
        self.audio.set_board_gain_db(db)
        self.cfg.config["board_gain_db"] = db
        self._boost_lbl.configure(
            text=boost_db_label(db),
            text_color=C["amber"] if db > 0.05 else C["text_dim"])

    # ── Pinned row ────────────────────────────────────────────────

    def play_pinned(self, idx: int):
        """Trigger a pinned slot by index — called from hotkeys."""
        if 0 <= idx < len(self._pinned_btns):
            try:
                self._pinned_btns[idx]._play()
            except Exception as e:
                log.warning("ui_soundboard.py:play_pinned: %s", e)

    def play_slot_absolute(self, abs_idx: int):
        """Trigger one exact soundboard slot by its absolute config
        index (0-507), regardless of which bank is currently shown on
        screen. Used by fixed MIDI pad-to-slot mappings (custom/
        non-mirror grid mode) — unlike midi_trigger_pad(), this always
        fires the same assigned sound no matter what's on screen."""
        try:
            slots = self.cfg.config.get("soundboard", [])
            if not (0 <= abs_idx < len(slots)):
                return
            slot = slots[abs_idx]
            path = slot.get("file", "")
            if not path or not os.path.exists(path):
                return

            touch_mode = self.cfg.config.get("touch_play_mode", False)
            if self.audio.is_playing(abs_idx):
                self.audio.stop(abs_idx)
                if not touch_mode:
                    self._refresh_visible_slot(abs_idx)
                    return

            ok = self.audio.prepare(abs_idx, path, slot.get("fx", {}))
            if ok:
                vol = slot.get("volume", 1.0)
                self.audio.play(
                    abs_idx, loop=slot.get("loop", False),
                    overlap=slot.get("overlap", False), volume=vol)
                dur = self.audio.get_sound_duration(path)
                self.audio.notify_play(
                    abs_idx, slot.get("label", ""),
                    "soundboard", path, dur)
                if self.session_log:
                    try:
                        self.session_log.log_sound(
                            slot.get("label", ""), path, dur,
                            from_queue=False)
                    except Exception as e:
                        log.warning(
                            "ui_soundboard.py:play_slot_absolute log: %s", e)
            self._refresh_visible_slot(abs_idx)
        except Exception as e:
            log.warning("ui_soundboard.py:play_slot_absolute: %s", e)

    def _refresh_visible_slot(self, abs_idx: int):
        """If abs_idx happens to be showing in the currently-visible
        bank, refresh that button's play/stop visual so it doesn't
        look stale after a fixed pad mapping triggers it off-screen."""
        try:
            start, count = self.cfg.bank_range(self._current_bank)
            if start <= abs_idx < start + count:
                local = abs_idx - start
                if 0 <= local < len(self._board_btns):
                    self._board_btns[local]._set_playing(
                        self.audio.is_playing(abs_idx))
        except Exception as e:
            log.warning("ui_soundboard.py:_refresh_visible_slot: %s", e)

    def _build_pinned(self):
        for w in self._pinned_frame.winfo_children():
            w.destroy()
        self._pinned_btns.clear()

        count = self.cfg.config.get("pinned_count", 8)
        slots = self.cfg.config.get("pinned_slots", [])

        for i in range(min(count, len(slots))):
            slot  = slots[i]
            color = slot.get("color","") or C["pinned"]
            tc    = slot.get("text_color","") or C["amber_hi"]
            label = slot.get("label", f"Pin {i+1}")
            
            sb = SoundButton(
                self._pinned_frame, self.cfg, self.audio,
                "pinned_slots", i, self.session_log,
                on_update=self._on_slot_update, app=self.app)
            # Override colour for pinned
            sb._btn.configure(bg=color, fg=tc,
                               activebackground=lighten(color, 1.2))
            self._pinned_btns.append(sb)

        self._repack_pinned()

    def _repack_pinned(self):
        count = len(self._pinned_btns)
        if count == 0:
            return
        for i, sb in enumerate(self._pinned_btns):
            sb.place_forget()
            sb.pack_forget()
        self._pinned_frame.update_idletasks()
        w = self._pinned_frame.winfo_width()
        if w < 10:
            self.after(50, self._repack_pinned)
            return
        btn_w = max(40, w // count - 2)
        for i, sb in enumerate(self._pinned_btns):
            sb.place(x=i*(btn_w+2), y=1,
                     width=btn_w, height=48)

    # ── Sound search ─────────────────────────────────────────────

    def _on_search_key(self, event=None):
        """Called on every keypress in search box."""
        query = self._search_entry.get().strip().lower()
        if not query:
            self._clear_search()
            return
        
        self._search_active = True
        self._search_results.clear()
        
        # Slots are in flat "soundboard" list, groups define layout
        slots = self.cfg.config.get("soundboard", [])
        groups = self.cfg.config.get("soundboard_groups", [])
        
        for bank_idx, group in enumerate(groups):
            start, count = self.cfg.bank_range(bank_idx)
            for i in range(count):
                slot_idx = start + i
                if slot_idx >= len(slots):
                    break
                slot = slots[slot_idx]
                label = slot.get("label", "").lower()
                path = slot.get("path", "").lower()
                # Match if query is in label OR in filename part of path
                if label and (query in label or query in path):
                    self._search_results.append((bank_idx, slot_idx, slot.get("label", "")))
        
        count = len(self._search_results)
        if count == 0:
            self._search_results_lbl.configure(text="No matches", text_color=C["red_dim"])
        else:
            self._search_results_lbl.configure(text=f"{count} found", text_color=C["green"])
        
        # Rebuild grid with search results
        self._build_search_grid()

    def _clear_search(self):
        """Clear search and return to normal bank view."""
        self._search_entry.delete(0, "end")
        self._search_active = False
        self._search_results.clear()
        self._search_results_lbl.configure(text="")
        self._build_bank_grid(self._current_bank)

    def _build_search_grid(self):
        """Build grid showing search results from all banks."""
        for w in self._grid_frame.winfo_children():
            w.destroy()
        self._board_btns.clear()

        if not self._search_results:
            lbl = tk.Label(self._grid_frame, text="No matching sounds",
                           bg=C["bg"], fg=C["text_dim"],
                           font=("Segoe UI", 12))
            lbl.place(relx=0.5, rely=0.5, anchor="center")
            return

        # Calculate grid dimensions
        cols = 8
        rows = (len(self._search_results) + cols - 1) // cols

        # weight=1 alone gives equal sizing — no uniform group needed, and
        # no uniform group means nothing bleeds back into the bank view.
        for col in range(cols):
            self._grid_frame.columnconfigure(col, weight=1, uniform="")
        for row in range(rows):
            self._grid_frame.rowconfigure(row, weight=1, uniform="")

        slots = self.cfg.config.get("soundboard", [])
        groups = self.cfg.config.get("soundboard_groups", [])

        for i, (bank_idx, slot_idx, label) in enumerate(self._search_results):
            r, c = divmod(i, cols)
            slot_data = slots[slot_idx] if slot_idx < len(slots) else {}

            sb = SoundButton(
                self._grid_frame,
                cfg=self.cfg,
                audio=self.audio,
                slot_source="soundboard",
                idx=slot_idx,
                session_log=self.session_log,
                on_update=self._on_slot_update,
                app=self.app)
            sb.grid(row=r, column=c, sticky="nsew", padx=1, pady=1)
            self._board_btns.append(sb)

    # ── Bank sidebar ──────────────────────────────────────────────

    def _build_sidebar(self):
        """Rebuild the scrollable bank list in the sidebar."""
        for w in self._sidebar_list.winfo_children():
            w.destroy()

        groups = self.cfg.config.get("soundboard_groups", [])
        hi_color   = self.cfg.config.get(
            "bank_tab_highlight_color", C["blue_mid"])
        # Background shade for the currently-selected bank row.
        # "" = auto (fall back to a neutral shade distinct from the
        # normal row background, e.g. the panel border color).
        hi_bg = self.cfg.config.get("bank_tab_highlight_bg", "") \
            or C["border"]
        row_bg = C["elevated"]  # neutral background for all rows

        for i, g in enumerate(groups):
            is_cur    = (i == self._current_bank)
            stored_fg = g.get("text_color", "") or C["text_dim"]
            # Custom color now only tints the left accent stripe —
            # it no longer fills the whole row.
            stripe_col = g.get("color", "") or hi_color

            row = tk.Frame(
                self._sidebar_list,
                bg=hi_bg if is_cur else row_bg,
                height=34)
            row.pack(fill="x", pady=1, padx=2)
            row.pack_propagate(False)

            # Small square/stripe carrying the bank's custom color
            tk.Frame(row, bg=stripe_col, width=6).pack(side="left", fill="y")

            tk.Label(
                row,
                text=g.get("name", f"Bank {i+1}"),
                bg=hi_bg if is_cur else row_bg,
                fg=C["text_hi"] if is_cur else stored_fg,
                font=("Segoe UI", 10, "bold" if is_cur else "normal"),
                anchor="w", padx=6).pack(
                    side="left", fill="both", expand=True)

            row.bind("<Button-1>",   lambda e, idx=i: self.switch_bank(idx))
            row.bind("<Button-3>",   lambda e, idx=i: self._tab_ctx(e, idx))
            for child in row.winfo_children():
                child.bind("<Button-1>", lambda e, idx=i: self.switch_bank(idx))
                child.bind("<Button-3>", lambda e, idx=i: self._tab_ctx(e, idx))

        # Update nav label
        n = len(groups)
        cur_name = groups[self._current_bank]["name"] if groups else ""
        try:
            self._nav_lbl.configure(
                text=f"{cur_name}  ({self._current_bank + 1}/{n})")
        except Exception:
            pass

        # Scroll active bank into view
        try:
            self._sb_canvas.after(
                50, lambda: self._scroll_sidebar_to(self._current_bank))
        except Exception:
            pass

    def _scroll_sidebar_to(self, idx):
        try:
            groups = self.cfg.config.get("soundboard_groups", [])
            n = max(len(groups), 1)
            frac = idx / n
            self._sb_canvas.yview_moveto(frac)
        except Exception as e:
            log.warning("ui_soundboard.py:_scroll_sidebar_to: %s", e)

    def _prev_bank(self):
        groups = self.cfg.config.get("soundboard_groups", [])
        if not groups:
            return
        self.switch_bank((self._current_bank - 1) % len(groups))

    def _next_bank(self):
        groups = self.cfg.config.get("soundboard_groups", [])
        if not groups:
            return
        self.switch_bank((self._current_bank + 1) % len(groups))

    # ── _build_tabs kept as a no-op alias so any external callers don't crash
    def _build_tabs(self):
        self._build_sidebar()

    def _tab_ctx(self, e, bank_idx):
        from ui_dialogs import ColorPickerDialog
        m = tk.Menu(self, tearoff=0,
                    bg=C["surface"], fg=C["text"],
                    activebackground=C["blue_mid"],
                    font=("Segoe UI", 11))
        m.add_command(label="✏️  Rename Bank",
                      command=lambda: self._rename_bank(bank_idx))
        m.add_separator()
        m.add_command(label="📋  Export Bank",
                      command=lambda: self._export_bank(bank_idx))
        m.add_command(label="📂  Import Bank",
                      command=lambda: self._import_bank(bank_idx))
        m.add_separator()
        m.add_command(
            label="🎨  Customize Tab...",
            command=lambda: self._customize_tab(bank_idx))
        m.add_command(label="↩  Reset Colours",
                      command=lambda: self._reset_tab_colors(bank_idx))
        m.tk_popup(e.x_root, e.y_root)

    def _rename_bank(self, bank_idx):
        groups = self.cfg.config.get("soundboard_groups", [])
        if bank_idx >= len(groups):
            return
        dlg = tk.Toplevel(self)
        dlg.title("Rename Bank")
        dlg.configure(bg=C["bg2"])
        dlg.resizable(False, False)
        dlg.grab_set()
        tk.Label(dlg, text="Bank name:", bg=C["bg2"],
                 fg=C["text"], font=("Segoe UI", 11)
                 ).pack(side="left", padx=(10, 4), pady=10)
        name_e = tk.Entry(dlg, bg=C["surface"], fg=C["text"],
                          insertbackground=C["text"],
                          relief="flat", font=("Segoe UI", 11),
                          width=18)
        name_e.insert(0, groups[bank_idx].get("name", ""))
        name_e.select_range(0, "end")
        name_e.pack(side="left", pady=10)
        def _ok():
            name = name_e.get().strip()
            if name:
                groups[bank_idx]["name"] = name
                self.cfg.save()
                self._build_tabs()
            dlg.destroy()
        tk.Button(dlg, text="OK", bg=C["blue_mid"],
                  fg=C["text_hi"], relief="flat",
                  padx=10, pady=4,
                  font=("Segoe UI", 11, "bold"),
                  command=_ok).pack(side="left", padx=6, pady=10)
        name_e.bind("<Return>", lambda e: _ok())
        name_e.focus_set()

    def _customize_tab(self, bank_idx):
        """Open ButtonSettingsDialog to set tab bg + text color."""
        from ui_dialogs import ButtonSettingsDialog
        groups = self.cfg.config.get("soundboard_groups", [])
        if bank_idx >= len(groups):
            return
        g = groups[bank_idx]
        dlg = ButtonSettingsDialog(
            self.winfo_toplevel(),
            label=g.get("name", ""),
            color=g.get("color", ""),
            text_color=g.get("text_color", ""),
            allow_rename=True)
        self.winfo_toplevel().wait_window(dlg)
        if dlg.result:
            if dlg.result["label"]:
                g["name"]       = dlg.result["label"]
            g["color"]          = dlg.result["color"]
            g["text_color"]     = dlg.result["text_color"]
            self.cfg.save()
            self._build_tabs()

    def _reset_tab_colors(self, bank_idx):
        groups = self.cfg.config.get("soundboard_groups", [])
        if bank_idx < len(groups):
            groups[bank_idx]["color"]      = ""
            groups[bank_idx]["text_color"]  = ""
            self.cfg.save()
            self._build_tabs()

    def _set_bank_color(self, bank_idx, color):
        self.cfg.config["soundboard_groups"][bank_idx]["color"] = color
        self.cfg.save()
        self._build_tabs()

    def _export_bank(self, idx):
        from tkinter import filedialog
        import json
        path = filedialog.asksaveasfilename(
            title="Export Bank",
            defaultextension=".json",
            filetypes=[("JSON","*.json")])
        if path:
            import json
            with open(path, "w") as f:
                json.dump(self.cfg.export_bank(idx), f, indent=2)

    def _import_bank(self, idx):
        import json
        path = filedialog.askopenfilename(
            title="Import Bank",
            filetypes=[("JSON","*.json")])
        if path:
            with open(path) as f:
                self.cfg.import_bank(idx, json.load(f))
            self.cfg.save()
            self._build_bank_grid(self._current_bank)

    def _add_bank_quick(self):
        """Add a new bank on the fly without opening Settings."""
        groups = self.cfg.config.setdefault("soundboard_groups", [])
        n = len(groups) + 1
        # Ask for a name via a quick dialog
        dlg = tk.Toplevel(self)
        dlg.title("Add Bank")
        dlg.configure(bg=C["bg2"])
        dlg.resizable(False, False)
        dlg.grab_set()
        tk.Label(dlg, text="Bank name:", bg=C["bg2"],
                 fg=C["text"], font=("Segoe UI", 11)
                 ).pack(side="left", padx=(10,4), pady=10)
        name_e = tk.Entry(dlg, bg=C["surface"], fg=C["text"],
                          insertbackground=C["text"],
                          relief="flat", font=("Segoe UI", 11),
                          width=18)
        name_e.insert(0, f"Bank {n}")
        name_e.pack(side="left", pady=10)
        name_e.select_range(0, "end")

        def _ok():
            name = name_e.get().strip() or f"Bank {n}"
            groups.append({"name": name, "rows": 2,
                           "cols": 8, "color": ""})
            # Initialise empty slots for this bank
            bank_idx = len(groups) - 1
            key = f"bank_{bank_idx}"
            self.cfg.config.setdefault(
                "soundboard_groups", [])
            self.cfg.save()
            dlg.destroy()
            self._build_tabs()
            self.switch_bank(bank_idx)

        tk.Button(dlg, text="Add", bg=C["blue_mid"],
                  fg=C["text_hi"], relief="flat",
                  padx=10, pady=4,
                  font=("Segoe UI", 11, "bold"),
                  command=_ok
                  ).pack(side="left", padx=6, pady=10)
        name_e.bind("<Return>", lambda e: _ok())
        name_e.focus_set()

    def _toggle_lock(self):
        locked = not self.cfg.config.get("soundboard_locked", False)
        self.cfg.config["soundboard_locked"] = locked
        self.cfg.save()
        self._build_tabs()
        if locked:
            self._lock_lbl.pack(fill="x")
        else:
            self._lock_lbl.pack_forget()

    def switch_bank(self, idx: int):
        self._current_bank = idx
        self._build_tabs()
        self._build_bank_grid(idx)
        self.after(80, self._fit_buttons)

    # ── Button grid ───────────────────────────────────────────────

    def _build_bank_grid(self, bank_idx: int):
        for w in self._grid_frame.winfo_children():
            w.destroy()
        self._board_btns.clear()

        groups = self.cfg.config.get("soundboard_groups", [])
        if not groups or bank_idx >= len(groups):
            return
        g    = groups[bank_idx]
        rows = g.get("rows", 2)
        cols = g.get("cols", 8)
        bank_color = g.get("color","")

        start, count = self.cfg.bank_range(bank_idx)
        slots        = self.cfg.config.get("soundboard", [])

        # Wipe ALL col/row weights so nothing left over from search or a
        # previous bank (different row/col count) causes squishing or
        # extra blank space.  Do this BEFORE re-enabling the bank's own
        # rows/cols so the grid starts from a clean slate.
        _MAX = max(rows, cols, 8) + 4   # a bit beyond what we'll use
        for _c in range(_MAX):
            self._grid_frame.grid_columnconfigure(_c, weight=0, uniform="")
        for _r in range(_MAX):
            self._grid_frame.grid_rowconfigure(_r, weight=0, uniform="")

        # Configure grid weights so cells expand — uniform="" is explicit
        # to ensure any old uniform group is gone.
        for c in range(cols):
            self._grid_frame.grid_columnconfigure(c, weight=1, uniform="")
        for r in range(rows):
            self._grid_frame.grid_rowconfigure(r, weight=1, uniform="")

        for i in range(rows * cols):
            slot_idx = start + i
            # Extend the slot list if needed (handles legacy configs with fewer slots)
            while slot_idx >= len(slots):
                from config import _slot as _mk_slot
                slots.append(_mk_slot(len(slots)))
            if slot_idx >= SOUNDBOARD_MAX_SLOTS:   # reserved channels start above this
                break
            r, c = divmod(i, cols)

            slot = slots[slot_idx]
            # Bank color overrides default neutral
            if bank_color and not slot.get("color"):
                orig_color = slot.get("color","")
                slot = dict(slot)
                slot["color"] = bank_color

            sb = SoundButton(
                self._grid_frame, self.cfg, self.audio,
                "soundboard", slot_idx,
                self.session_log,
                on_update=self._on_slot_update, app=self.app)
            sb.grid(row=r, column=c, sticky="nsew", padx=1, pady=1)
            self._board_btns.append(sb)

    def _fit_buttons(self):
        """
        Called after layout settles — forces grid cells to fill
        their space by recalculating available width/height.
        With weight=1 on all rows/cols this is automatic, but we
        call this to ensure propagation is correct.
        """
        try:
            self._grid_frame.update_idletasks()
            w = self._grid_frame.winfo_width()
            h = self._grid_frame.winfo_height()
            if (w, h) == self._last_grid_size or w < 20 or h < 20:
                return
            self._last_grid_size = (w, h)
            # Re-run pinned layout too since window may have resized
            self._repack_pinned()
        except Exception as e:
            log.debug(f"fit_buttons: {e}")

    def _on_slot_update(self):
        pass

    # ── Public API ────────────────────────────────────────────────

    def full_refresh(self):
        """Rebuild everything — called after Settings save."""
        self._build_pinned()
        self._build_tabs()
        self._build_bank_grid(self._current_bank)
        self.after(80, self._fit_buttons)

    def stop_all(self):
        self.audio.stop_all()
        for sb in self._pinned_btns + self._board_btns:
            sb._set_playing(False)

    # ── DnD routing (called from root handler) ────────────────────

    def route_drop(self, widget, path: str):
        """Root-level DnD router calls this."""
        for sb in self._pinned_btns + self._board_btns:
            if sb._btn is widget or sb is widget:
                sb.handle_drop(path)
                return
        # If drop landed on queue area, forward there
        try:
            w = widget
            while w:
                if w is self.queue:
                    self.queue.add_file(path)
                    return
                w = getattr(w, 'master', None)
        except Exception as e:
            log.warning("ui_soundboard.py:route_drop: %s", e)
            pass
        # Fallback: add to queue
        self.queue.add_file(path)
