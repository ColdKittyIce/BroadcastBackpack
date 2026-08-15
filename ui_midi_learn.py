"""
ui_midi_learn.py — Generic "click a control to MIDI-learn it" support.

Any existing button or slider can opt into this with one call to
attach_midi_learn(). While the app's global MIDI Learn Mode is OFF,
attached widgets behave exactly as before — zero behavior change.
While Learn Mode is ON, right-clicking an attached widget opens a small
popup to Learn a MIDI note/CC and (for note-type/pad controls) pick an
LED color by name or by raw number.

Mappings are stored in the same config["midi_mappings"] dict already
used by the Settings → MIDI tab, keyed by the same action_id strings
used throughout main.py/midi.py — so a control wired up here shows up
in Settings exactly like any other mappable action, and vice versa.
"""

import logging
import customtkinter as ctk
from tkinter import messagebox

from config import C, lighten

log = logging.getLogger("icecat.midi_learn")

try:
    from midi import PAD_COLOR, BLINK_SPEED_ORDER, HAS_MIDI
except ImportError:
    PAD_COLOR, BLINK_SPEED_ORDER, HAS_MIDI = {}, ["solid"], False


def attach_midi_learn(widget, app, control_id: str, label: str,
                       kind: str = "note", has_led: bool = True,
                       button_type: str = "push"):
    """Right-click `widget` to open the Button Configuration dialog for
    `control_id`, but only while app.midi_learn_mode is True. Safe to
    call on any widget that doesn't already use right-click for
    something else.

    kind: "note" for buttons/pads, "cc" for continuous sliders/faders.
    has_led: whether this control has an LED at all (irrelevant for
             faders, since they have no LED).
    button_type: "push" gets a simplified 2-state view (Initial +
                 Activated only); "toggle"/"hold"/"sound" get the full
                 3-state view (+ Deactivated); "cc" gets no LED section
                 at all. Same dialog throughout, just more/less shown.
    """
    if widget is None or app is None:
        return

    def _on_right_click(e):
        if not getattr(app, "midi_learn_mode", False):
            return
        open_button_config_dialog(widget, app, control_id, label,
                                  kind=kind, button_type=button_type,
                                  has_led=has_led and kind == "note")

    try:
        widget.bind("<Button-3>", _on_right_click, add="+")
    except Exception as e:
        log.warning("ui_midi_learn.py:attach_midi_learn(%s): %s", control_id, e)

    # Register this widget so a physical MIDI press can briefly flash
    # it for on-screen feedback, matching the "Active/HELD" LED color.
    if app is not None:
        registry = getattr(app, "midi_flash_widgets", None)
        if registry is None:
            registry = {}
            app.midi_flash_widgets = registry
        registry[control_id] = widget


def flash_widget(widget, color=None, duration_ms=150):
    """Brief visual flash for on-screen feedback when a MIDI-bound
    control is physically pressed. Works with both customtkinter
    widgets (fg_color) and plain tk widgets (bg); silently does
    nothing if neither option exists."""
    if widget is None:
        return
    try:
        if not widget.winfo_exists():
            return
        flash_color = color or C["amber"]
        try:
            orig = widget.cget("fg_color")
            widget.configure(fg_color=flash_color)
            widget.after(duration_ms,
                        lambda: widget.configure(fg_color=orig)
                        if widget.winfo_exists() else None)
            return
        except Exception:
            pass
        orig = widget.cget("bg")
        widget.configure(bg=flash_color)
        widget.after(duration_ms,
                    lambda: widget.configure(bg=orig)
                    if widget.winfo_exists() else None)
    except Exception as e:
        log.warning("ui_midi_learn.py:flash_widget: %s", e)


def _reregister(app):
    try:
        if hasattr(app, "register_midi"):
            app.register_midi()
    except Exception as e:
        log.warning("ui_midi_learn.py:_reregister: %s", e)


_BUTTON_TYPE_LABELS = {
    "push":   "Push (one-shot trigger)",
    "toggle": "2 Position (Toggle ON/OFF)",
    "hold":   "Hold (active only while pressed)",
    "sound":  "Sound (auto-blinks while its audio plays)",
    "cc":     "Fader / Slider (continuous)",
}

# Hand-written ON/OFF descriptions for specific controls where the
# generic per-type description wouldn't be clear enough on its own.
_CONTROL_DESCRIPTIONS = {
    "mute_mic":      ("Mic is muted", "Mic is unmuted"),
    "pause_all":     ("All audio is paused", "Audio resumes"),
    "auto_dj":       ("Auto DJ is engaged", "Auto DJ is disengaged"),
    "recorder_loop": ("Recorder will loop playback", "Loop disabled"),
    "record_toggle": ("Recording starts", "Recording stops and saves"),
    "ptt_duck":      ("Mic is ducking other audio (held)", "Ducking stops (released)"),
    "cough":         ("Mic is muted (held)", "Mic unmutes (released)"),
    "lock_duck":     ("Ducking is locked on", "Ducking unlocked"),
}
for _fx in ("chipmunk", "deep", "reverb", "echo", "lofi", "reverse"):
    _CONTROL_DESCRIPTIONS[f"recorder_fx_{_fx}"] = (
        f"{_fx.capitalize()} effect applied", f"{_fx.capitalize()} effect removed")


def _behavior_description(control_id, button_type):
    if control_id in _CONTROL_DESCRIPTIONS:
        return _CONTROL_DESCRIPTIONS[control_id]
    if button_type == "sound":
        return ("Plays. LED blinks for as long as it's actually playing.",
                "Finished playing — LED returns to idle color.")
    if button_type == "hold":
        return ("Active while physically held down.",
                "Deactivates immediately on release.")
    if button_type == "cc":
        return ("Value increases toward the fader's far end.",
                "Value decreases toward the fader's near end.")
    return ("Pressed / toggled on.", "Toggled off.")


def _hex_preview(note, color, behavior):
    """Raw MIDI bytes preview, Voicemeeter-macro style (e.g. '90 24 4B') —
    secondary/optional readout, not an editable field."""
    try:
        from midi import PAD_BEHAVIOR, PAD_COLOR
        if note is None:
            return "—"
        channel = PAD_BEHAVIOR.get(behavior, 6)
        status = 0x90 | (channel & 0x0F)
        if color is None:
            velocity = 0
        elif isinstance(color, str):
            velocity = PAD_COLOR.get(color, 0)
        else:
            velocity = int(color)
        return f"{status:02X} {note:02X} {velocity:02X}"
    except Exception:
        return "—"


def _make_hotkey_capture(parent, initial_value):
    """A small entry + capture button matching the Settings -> Hotkeys
    tab's key-combo format exactly (Ctrl+Shift+F1 style), so a shortcut
    set here is fully interchangeable with one set there."""
    row = ctk.CTkFrame(parent, fg_color="transparent")
    var = ctk.StringVar(value=initial_value or "")
    entry = ctk.CTkEntry(row, textvariable=var, width=140, height=26,
                         placeholder_text="none",
                         font=ctk.CTkFont("Segoe UI", 10))
    entry.pack(side="left", padx=(0, 6))
    state = {"capturing": False}

    def _on_key(e):
        if not state["capturing"]:
            return
        mods = []
        if e.state & 0x4: mods.append("Ctrl")
        if e.state & 0x1: mods.append("Shift")
        if e.state & 0x20000: mods.append("Alt")
        key = e.keysym
        if key in ("Control_L", "Control_R", "Shift_L", "Shift_R",
                  "Alt_L", "Alt_R", "Meta_L", "Meta_R"):
            return "break"
        combo = "+".join(mods + [key]) if mods else key
        var.set(combo)
        state["capturing"] = False
        cap_btn.configure(text="Capture", fg_color=C["btn"])
        return "break"

    def _start_capture():
        state["capturing"] = True
        cap_btn.configure(text="Press a key...", fg_color=C["amber"])
        entry.focus_set()

    entry.bind("<Key>", _on_key)
    cap_btn = ctk.CTkButton(row, text="Capture", width=90, height=26,
                            fg_color=C["btn"], hover_color=C["btn_hover"],
                            font=ctk.CTkFont("Segoe UI", 10),
                            command=_start_capture)
    cap_btn.pack(side="left", padx=(0, 6))
    ctk.CTkButton(row, text="Clear", width=50, height=26,
                 fg_color=C["btn"], hover_color=C["red_dim"],
                 font=ctk.CTkFont("Segoe UI", 10),
                 command=lambda: var.set("")).pack(side="left")
    return row, var


def _open_behavior_chart(parent):
    """Small reference window showing what each Bright/Blink # (0-15)
    actually does, straight from PAD_BEHAVIOR."""
    rows = [
        (0, "Solid", "10% brightness (dimmest)"),
        (1, "Solid", "25% brightness"),
        (2, "Solid", "50% brightness"),
        (3, "Solid", "65% brightness"),
        (4, "Solid", "75% brightness"),
        (5, "Solid", "90% brightness"),
        (6, "Solid", "100% brightness (full, no blink)"),
        (7, "Pulse", "1/16-note rate"),
        (8, "Pulse", "1/8-note rate"),
        (9, "Pulse", "1/4-note rate"),
        (10, "Pulse", "1/2-note rate"),
        (11, "Blink", "1/24-note rate (fastest)"),
        (12, "Blink", "1/16-note rate"),
        (13, "Blink", "1/8-note rate"),
        (14, "Blink", "1/4-note rate"),
        (15, "Blink", "1/2-note rate (slowest)"),
    ]
    win = ctk.CTkToplevel(parent)
    win.title("Bright/Blink # Reference Chart")
    win.geometry("360x480")
    win.transient(parent.winfo_toplevel())
    win.configure(fg_color=C["bg"])

    ctk.CTkLabel(win, text="Bright/Blink # Reference (0-15)",
                font=ctk.CTkFont("Segoe UI", 12, "bold"),
                text_color=C["amber"]).pack(pady=(10, 2))
    ctk.CTkLabel(win, text="Synced to the app's MIDI clock — a smaller\n"
                          "number within Pulse/Blink means a faster rate.",
                font=ctk.CTkFont("Segoe UI", 9), text_color=C["text_dim"],
                justify="center").pack(pady=(0, 8))

    body = ctk.CTkScrollableFrame(win, fg_color="transparent")
    body.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    _kind_color = {"Solid": C["text_dim"], "Pulse": C["blue_mid"],
                  "Blink": C["amber"]}
    for num, kind, desc in rows:
        row = ctk.CTkFrame(body, fg_color=C["surface"], corner_radius=4)
        row.pack(fill="x", pady=2)
        ctk.CTkLabel(row, text=str(num), width=28,
                    font=ctk.CTkFont("Courier New", 11, "bold"),
                    text_color=C["text_hi"]).pack(side="left", padx=(8, 4), pady=4)
        ctk.CTkLabel(row, text=kind, width=50,
                    font=ctk.CTkFont("Segoe UI", 10, "bold"),
                    text_color=_kind_color.get(kind, C["text"])
                    ).pack(side="left", padx=(0, 6))
        ctk.CTkLabel(row, text=desc, font=ctk.CTkFont("Segoe UI", 10),
                    text_color=C["text"], anchor="w").pack(
                        side="left", fill="x", expand=True, padx=(0, 8))


def _open_color_chart(parent):
    """Small reference window showing all 128 color numbers as actual
    swatches, so you can look one up while typing a Color # by hand."""
    try:
        from midi import PAD_PALETTE_HEX
    except ImportError:
        return
    win = ctk.CTkToplevel(parent)
    win.title("Color # Reference Chart")
    win.geometry("420x460")
    win.transient(parent.winfo_toplevel())
    win.configure(fg_color=C["bg"])

    ctk.CTkLabel(win, text="Color # Reference (0-127)",
                font=ctk.CTkFont("Segoe UI", 12, "bold"),
                text_color=C["amber"]).pack(pady=(10, 6))

    grid = ctk.CTkScrollableFrame(win, fg_color="transparent")
    grid.pack(fill="both", expand=True, padx=10, pady=(0, 10))
    cols = 8
    for i in range(128):
        hexval = PAD_PALETTE_HEX.get(i, "000000")
        r, g, b = int(hexval[0:2], 16), int(hexval[2:4], 16), int(hexval[4:6], 16)
        lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255
        text_color = "#000000" if lum > 0.55 else "#ffffff"
        cell = ctk.CTkLabel(
            grid, text=str(i), width=42, height=32,
            fg_color=f"#{hexval}", text_color=text_color,
            font=ctk.CTkFont("Segoe UI", 10, "bold"), corner_radius=4)
        cell.grid(row=i // cols, column=i % cols, padx=2, pady=2)


def open_button_config_dialog(parent_widget, app, control_id: str, label: str,
                              kind: str = "note", button_type: str = "toggle",
                              has_led: bool = True):
    """Fuller per-button setup dialog for non-push controls (toggle,
    hold, sound, cc) — name, type, plain-English behavior, colors,
    MIDI Learn + hex preview, and a shortcut field, all in one window.
    Inspired by Voicemeeter's own macro-button configuration layout."""
    if not HAS_MIDI:
        return
    if app is None:
        messagebox.showwarning("MIDI", "MIDI isn't available.")
        return

    mappings = app.cfg.config.setdefault("midi_mappings", {})
    existing = mappings.get(control_id, {})
    hotkeys = app.cfg.config.setdefault("hotkeys", {})

    dlg = ctk.CTkToplevel(parent_widget)
    dlg.title(f"Button Configuration — {label}")
    dlg.geometry("460x620" if has_led else "440x360")
    dlg.minsize(420, 320)
    dlg.resizable(True, True)
    dlg.transient(parent_widget.winfo_toplevel())
    dlg.configure(fg_color=C["bg"])
    dlg.grab_set()

    # Reserve the footer's space from the bottom FIRST, before the
    # scrollable body claims the rest — otherwise a tall body (3 LED
    # states + shortcut) can squeeze Save/Reset/Cancel to near-zero
    # height in a fixed-size window, making them effectively vanish.
    footer = ctk.CTkFrame(dlg, fg_color="transparent")
    footer.pack(side="bottom", fill="x", pady=(6, 10))

    body = ctk.CTkScrollableFrame(dlg, fg_color="transparent")
    body.pack(side="top", fill="both", expand=True, padx=4, pady=(4, 0))

    def _section(text):
        ctk.CTkLabel(body, text=text, font=ctk.CTkFont("Segoe UI", 10, "bold"),
                    text_color=C["text_dim"]).pack(
                        anchor="w", padx=16, pady=(10, 2))

    ctk.CTkLabel(body, text=f"🎛  {label}",
                font=ctk.CTkFont("Segoe UI", 13, "bold"),
                text_color=C["amber"]).pack(pady=(14, 0))
    ctk.CTkLabel(body, text=_BUTTON_TYPE_LABELS.get(button_type, button_type),
                font=ctk.CTkFont("Segoe UI", 10),
                text_color=C["text_dim"]).pack(pady=(0, 6))

    _section("WHAT HAPPENS")
    on_desc, off_desc = _behavior_description(control_id, button_type)
    ctk.CTkLabel(body, text=f"ON / Engaged:  {on_desc}",
                font=ctk.CTkFont("Segoe UI", 10), text_color=C["text"],
                wraplength=380, justify="left").pack(anchor="w", padx=16)
    ctk.CTkLabel(body, text=f"OFF / Idle:  {off_desc}",
                font=ctk.CTkFont("Segoe UI", 10), text_color=C["text"],
                wraplength=380, justify="left").pack(anchor="w", padx=16, pady=(0, 4))

    _section("MIDI")
    note_row = ctk.CTkFrame(body, fg_color="transparent")
    note_row.pack(fill="x", padx=16)
    cur_number = existing.get("number")
    kind_word = "Pad/Button" if kind == "note" else "Fader"
    note_lbl = ctk.CTkLabel(
        note_row, text=(f"{kind_word} {cur_number}" if cur_number is not None
                        else "Not set"),
        width=110, font=ctk.CTkFont("Courier New", 11),
        text_color=C["green"] if cur_number is not None else C["text_dim"])
    note_lbl.pack(side="left", padx=(0, 8))
    learn_btn = ctk.CTkButton(
        note_row, text="Learn", width=70, height=26,
        fg_color=C["blue_mid"], hover_color=lighten(C["blue_mid"], 1.2),
        font=ctk.CTkFont("Segoe UI", 10, "bold"))
    learn_btn.pack(side="left")

    state = {"number": cur_number}

    def _start_learn():
        midi = getattr(app, "midi", None)
        if midi is None or not midi.connected:
            messagebox.showwarning(
                "MIDI", "Connect a MIDI input first in Settings → MIDI.")
            return
        note_lbl.configure(text="Move/press it...", text_color=C["amber"])

        def _on_learned(learned_kind, number):
            def _apply():
                expected = "note" if kind == "note" else "cc"
                if learned_kind != expected:
                    note_lbl.configure(text="Not set", text_color=C["text_dim"])
                    messagebox.showwarning(
                        "MIDI Learn", "Wrong control type — try again.")
                    return
                state["number"] = number
                note_lbl.configure(text=f"{kind_word} {number}",
                                   text_color=C["green"])
                _refresh_hex()
            dlg.after(0, _apply)
        midi.start_learn(_on_learned)

    learn_btn.configure(command=_start_learn)

    hex_lbl = None
    _num_vars = {}  # state -> (channel_var, color_var)

    if has_led:
        _states = (["initial", "activated"] if button_type == "push"
                   else ["initial", "activated", "deactivated"])
        _state_labels = {"initial": "Initial", "activated": "Activated",
                         "deactivated": "Deactivated"}
        _defaults = {"initial": (2, 0), "activated": (6, 21),
                    "deactivated": (2, 0)}

        _section("LED — BRIGHT/BLINK # (0-15)  +  COLOR # (0-127)")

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
            ch_entry = ctk.CTkEntry(row, textvariable=ch_var, width=40, height=24,
                                    font=ctk.CTkFont("Segoe UI", 10))
            ch_entry.pack(side="left", padx=(0, 8))
            ctk.CTkLabel(row, text="Color:",
                        font=ctk.CTkFont("Segoe UI", 9),
                        text_color=C["text_dim"]).pack(side="left", padx=(0, 2))
            col_entry = ctk.CTkEntry(row, textvariable=col_var, width=40, height=24,
                                     font=ctk.CTkFont("Segoe UI", 10))
            col_entry.pack(side="left")
            ch_entry.bind("<FocusOut>", lambda e: _refresh_hex())
            col_entry.bind("<FocusOut>", lambda e: _refresh_hex())
            _num_vars[state_key] = (ch_var, col_var)

        for _s in _states:
            _num_row(_s)

        if button_type == "sound":
            ctk.CTkLabel(
                body, text="Sound-type: Activated always blinks while playing, "
                          "regardless of the Bright/Blink # here (it just sets "
                          "the color) — that part is automatic.",
                font=ctk.CTkFont("Segoe UI", 9), text_color=C["text_dim"],
                wraplength=380, justify="left").pack(padx=16, anchor="w", pady=(2, 0))

        chart_row = ctk.CTkFrame(body, fg_color="transparent")
        chart_row.pack(pady=(6, 0))
        ctk.CTkButton(
            chart_row, text="📈  Bright/Blink # Chart", width=170, height=26,
            fg_color=C["btn"], hover_color=C["btn_hover"],
            font=ctk.CTkFont("Segoe UI", 10),
            command=lambda: _open_behavior_chart(dlg)
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            chart_row, text="📊  Color # Chart", width=140, height=26,
            fg_color=C["btn"], hover_color=C["btn_hover"],
            font=ctk.CTkFont("Segoe UI", 10),
            command=lambda: _open_color_chart(dlg)
        ).pack(side="left")

        hex_row = ctk.CTkFrame(body, fg_color="transparent")
        hex_row.pack(pady=(8, 0))
        ctk.CTkLabel(hex_row, text="Raw MIDI (Activated, info only):", width=190,
                    font=ctk.CTkFont("Segoe UI", 9),
                    text_color=C["text_dim"]).pack(side="left")
        hex_lbl = ctk.CTkLabel(hex_row, text="—",
                               font=ctk.CTkFont("Courier New", 10),
                               text_color=C["text_dim"])
        hex_lbl.pack(side="left", padx=(4, 0))

        def _int_or(var, fallback):
            try:
                return int(var.get().strip())
            except (ValueError, AttributeError):
                return fallback

        def _refresh_hex():
            if hex_lbl is None:
                return
            ch_var, col_var = _num_vars.get("activated", (None, None))
            ch = _int_or(ch_var, 6) if ch_var else 6
            col = _int_or(col_var, 21) if col_var else 21
            hex_lbl.configure(text=_hex_preview(state["number"], col, ch))
        _refresh_hex()
    else:
        def _refresh_hex():
            pass

    _section("SHORTCUT")
    hk_row, hk_var = _make_hotkey_capture(body, hotkeys.get(control_id, ""))
    hk_row.pack(padx=16, anchor="w", pady=(0, 12))

    def _resolve_color(nv, numv, fallback):
        raw = (numv.get() if numv else "").strip()
        if raw:
            try: return max(0, min(127, int(raw)))
            except ValueError: pass
        return nv.get() if nv else fallback

    def _save():
        if state["number"] is None and not hk_var.get():
            messagebox.showwarning(
                "MIDI", "Learn a control or set a shortcut before saving.")
            return
        if state["number"] is not None:
            entry = {"type": kind, "number": state["number"]}
            if has_led:
                for _s, (ch_var, col_var) in _num_vars.items():
                    entry[f"{_s}_channel"] = max(0, min(15, _int_or(ch_var, 6)))
                    entry[f"{_s}_color"]   = max(0, min(127, _int_or(col_var, 21)))
            mappings[control_id] = entry
        if hk_var.get():
            hotkeys[control_id] = hk_var.get()
        else:
            hotkeys.pop(control_id, None)
        app.cfg.save()
        _reregister(app)
        if hasattr(app, "register_hotkeys"):
            try:
                app.register_hotkeys()
            except Exception as e:
                log.warning("ui_midi_learn.py:_save register_hotkeys: %s", e)
        dlg.destroy()

    def _clear():
        mappings.pop(control_id, None)
        hotkeys.pop(control_id, None)
        app.cfg.save()
        _reregister(app)
        if hasattr(app, "register_hotkeys"):
            try:
                app.register_hotkeys()
            except Exception as e:
                log.warning("ui_midi_learn.py:_clear register_hotkeys: %s", e)
        dlg.destroy()

    ctk.CTkButton(footer, text="Save", width=80, height=28,
                 fg_color=C["green"], hover_color=lighten(C["green"], 1.15),
                 font=ctk.CTkFont("Segoe UI", 11, "bold"),
                 command=_save).pack(side="left", padx=(16, 6))
    ctk.CTkButton(footer, text="Reset", width=90, height=28,
                 fg_color=C["btn"], hover_color=C["red_dim"],
                 font=ctk.CTkFont("Segoe UI", 11),
                 command=_clear).pack(side="left", padx=6)
    ctk.CTkButton(footer, text="Cancel", width=70, height=28,
                 fg_color=C["btn"], hover_color=C["btn_hover"],
                 font=ctk.CTkFont("Segoe UI", 11),
                 command=dlg.destroy).pack(side="left", padx=6)

    dlg.focus_set()
