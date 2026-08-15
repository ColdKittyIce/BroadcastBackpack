"""
ui_panels.py — IceCat Show Companion v1.8
Changes from v1.7.1:
• MenuBarFrame: custom dark menu bar (File, Edit, View, Tools, Help)
• HeaderFrame: gear button & opacity slider removed (moved to menus)
• SessionLogFrame: filename-only log format, autosave on every entry
• NowPlayingFrame: "Finished" log line removed
• VU meter: factors in master volume + performance fade
"""

import os, webbrowser, tkinter as tk, copy, time, logging
import customtkinter as ctk
from tkinter import filedialog, messagebox
from datetime import datetime
from pathlib import Path
import pyperclip

from config import C, PRANKCAST_URL, VERSION, APP_NAME, AUTOSAVE_DIR, SESSION_DIR, lighten, DEFAULT_NOTE_TABS
from ui_dialogs import ColorPickerDialog, WebsiteEditor, load_logo


# ═══════════════════════════════════════════════════════════════
# MENU BAR  — custom dark-themed bar with dropdown menus
# ═══════════════════════════════════════════════════════════════

class MenuBarFrame(ctk.CTkFrame):
    """Custom dark menu bar that matches the app theme."""

    def __init__(self, parent, app):
        super().__init__(parent, fg_color=C["bg2"], height=28, corner_radius=0)
        self.app = app
        self.pack_propagate(False)
        self._active_menu = None
        self._build()

    def _menu_style(self):
        return dict(
            tearoff=0, bg=C["surface"], fg=C["text"],
            activebackground=C["blue_mid"], activeforeground=C["text_hi"],
            font=("Segoe UI", 11), bd=1, relief="flat")

    def _build(self):
        for label, builder in [
            ("File",  self._build_file),
            ("Edit",  self._build_edit),
            ("View",  self._build_view),
            ("Tools", self._build_tools),
            ("Help",  self._build_help),
        ]:
            btn = ctk.CTkButton(
                self, text=label, width=50, height=24,
                corner_radius=3, fg_color="transparent",
                hover_color=C["btn_hover"],
                text_color=C["text_dim"],
                font=ctk.CTkFont("Segoe UI", 11),
                command=lambda b=builder, w=None: b())
            btn.pack(side="left", padx=1, pady=2)
            # Store builder reference so we can call it
            btn._menu_builder = builder

    def _popup(self, menu):
        """Position menu below the menu bar."""
        try:
            self.update_idletasks()
            x = self.winfo_rootx()
            y = self.winfo_rooty() + self.winfo_height()
            menu.tk_popup(x, y)
        except Exception as e:
            log.warning("ui_panels.py:_popup: %s", e)

    def _build_file(self):
        m = tk.Menu(self, **self._menu_style())
        m.add_command(label="💾  Save Notes", command=self._save_notes)
        m.add_separator()
        m.add_command(label="💾  Export Bank", command=self._export_bank)
        m.add_command(label="📂  Import Bank", command=self._import_bank)
        m.add_separator()
        m.add_command(label="📂  Past Sessions", command=self._past_sessions)
        m.add_separator()
        m.add_command(label="✕  Exit", command=self.app._on_close)
        self._popup(m)

    def _build_edit(self):
        m = tk.Menu(self, **self._menu_style())
        m.add_command(label="↩  Undo", command=self._undo)
        m.add_separator()
        locked = self.app.cfg.config.get("soundboard_locked", False)
        m.add_command(
            label="🔓  Unlock Board" if locked else "🔒  Lock Board",
            command=self._toggle_lock)
        m.add_separator()
        m.add_command(label="⚙  Settings", command=self.app.open_settings)
        self._popup(m)

    def _build_view(self):
        m = tk.Menu(self, **self._menu_style())
        m.add_command(label="⛶  Fullscreen Soundboard",
                      command=self._toggle_fullscreen)
        m.add_separator()
        # Opacity submenu
        op_menu = tk.Menu(m, **self._menu_style())
        for val, label in [(1.0, "100%"), (0.9, "90%"), (0.8, "80%"),
                           (0.7, "70%"), (0.6, "60%"), (0.5, "50%")]:
            op_menu.add_command(
                label=label,
                command=lambda v=val: self.app.set_opacity(v))
        m.add_cascade(label="🔲  Opacity", menu=op_menu)
        self._popup(m)

    def _build_tools(self):
        m = tk.Menu(self, **self._menu_style())
        # Quick folders submenu
        folder_menu = tk.Menu(m, **self._menu_style())
        for i, f in enumerate(self.app.cfg.config.get("folders", [])):
            path = f.get("path", "")
            label = f.get("label", f"Folder {i+1}")
            if path:
                folder_menu.add_command(
                    label=f"📁  {label}",
                    command=lambda p=path: os.startfile(p) if os.path.isdir(p) else None)
            else:
                folder_menu.add_command(label=f"     {label} (empty)", state="disabled")
        m.add_cascade(label="📁  Quick Folders", menu=folder_menu)
        m.add_separator()
        m.add_command(label="🌐  Edit Websites",
                      command=self._edit_websites)
        m.add_separator()
        m.add_command(label="📡  Discord Settings",
                      command=self.app.open_settings)
        self._popup(m)

    def _build_help(self):
        m = tk.Menu(self, **self._menu_style())
        m.add_command(label=f"ℹ  {APP_NAME} v{VERSION}")
        m.add_command(label="     The Chill With IceCat", state="disabled")
        m.add_separator()
        m.add_command(label="🌐  Prankcast",
                      command=lambda: webbrowser.open(PRANKCAST_URL))
        m.add_separator()
        m.add_command(label="📂  Open Data Folder",
                      command=self._open_data_dir)
        self._popup(m)

    # ── Menu action callbacks ────────────────────────────────────

    def _save_notes(self):
        if hasattr(self.app, "notes"):
            self.app.notes._manual_save()

    def _export_bank(self):
        if hasattr(self.app, "soundboard"):
            self.app.soundboard._export_bank()

    def _import_bank(self):
        if hasattr(self.app, "soundboard"):
            self.app.soundboard._import_bank()

    def _past_sessions(self):
        if hasattr(self.app, "session_log"):
            self.app.session_log._show_past()

    def _undo(self):
        if hasattr(self.app, "soundboard"):
            self.app.soundboard._undo()

    def _toggle_lock(self):
        if hasattr(self.app, "soundboard"):
            self.app.soundboard._toggle_lock()

    def _toggle_fullscreen(self):
        if hasattr(self.app, "soundboard"):
            self.app.soundboard.toggle_fullscreen()

    def _edit_websites(self):
        if hasattr(self.app, "tools"):
            self.app.tools._edit_web()

    def _open_data_dir(self):
        from config import DATA_DIR
        try:
            os.startfile(str(DATA_DIR))
        except Exception as e:
            log.warning("ui_panels.py:_open_data_dir: %s", e)


# ═══════════════════════════════════════════════════════════════
# VU METER
# ═══════════════════════════════════════════════════════════════

class VUMeter(tk.Canvas):
    """Horizontal VU meter with peak-hold and realistic ballistics."""
    BARS     = 12
    W        = 110
    H        = 14
    PEAK_HOLD_MS  = 800   # how long peak marker stays
    DECAY_STEP    = 0.07  # level drop per 40ms tick when idle
    ATTACK_ALPHA  = 0.55  # how fast level rises (higher = faster)

    def __init__(self, parent, audio):
        super().__init__(parent, width=self.W, height=self.H,
                         bg=C["bg2"], highlightthickness=0)
        self.audio       = audio
        self._rects      = []
        self._peak_rect  = None
        self._peak_pos   = 0
        self._peak_timer = 0   # countdown ticks before peak drops
        self._level      = 0.0
        self._build()
        self._tick()

    def _build(self):
        bw     = self.W // self.BARS - 1
        colors = ([C["green"]] * 7 + [C["amber"]] * 3 + [C["red"]] * 2)
        for i in range(self.BARS):
            x0 = i * (bw + 1)
            r  = self.create_rectangle(x0, 1, x0 + bw, self.H - 1,
                                        fill=C["surface"], outline="")
            self._rects.append((r, colors[i]))
        # Peak marker — a bright 2px wide rectangle
        self._peak_rect = self.create_rectangle(0, 0, 0, 0,
                                                 fill=C["amber"], outline="")

    def _tick(self):
        target = self.audio.get_vu_level()
        bw     = self.W // self.BARS - 1

        # Attack fast, decay slower
        if target > self._level:
            self._level = self._level * (1 - self.ATTACK_ALPHA) + target * self.ATTACK_ALPHA
        else:
            self._level = max(0.0, self._level - self.DECAY_STEP)

        active = int(self._level * self.BARS)

        # Update bars
        for i, (r, col) in enumerate(self._rects):
            self.itemconfig(r, fill=col if i < active else C["surface"])

        # Peak hold
        if active >= self._peak_pos:
            self._peak_pos   = active
            self._peak_timer = int(self.PEAK_HOLD_MS / 40)
        else:
            if self._peak_timer > 0:
                self._peak_timer -= 1
            else:
                self._peak_pos = max(0, self._peak_pos - 1)

        # Draw peak marker
        if self._peak_pos > 0:
            px = (self._peak_pos - 1) * (bw + 1)
            self.coords(self._peak_rect, px, 1, px + bw, self.H - 1)
            peak_col = C["red"] if self._peak_pos >= self.BARS - 1 else C["amber"]
            self.itemconfig(self._peak_rect, fill=peak_col)
        else:
            self.coords(self._peak_rect, 0, 0, 0, 0)

        self.after(40, self._tick)


# ═══════════════════════════════════════════════════════════════
# WEBSITE LISTBOX DROPDOWN  — Windows-style scrollable selector
# ═══════════════════════════════════════════════════════════════

class WebsiteListboxDropdown(ctk.CTkFrame):
    """Replacement for CTkOptionMenu — shows a tk.Listbox popup on click."""

    def __init__(self, parent, cfg, width=200, height=28):
        super().__init__(parent, fg_color="transparent")
        self.cfg       = cfg
        self._width    = width
        self._height   = height
        self._popup    = None
        self._selected = tk.StringVar()
        self._build()
        self.refresh()

    def _build(self):
        self._btn = ctk.CTkButton(
            self, width=self._width, height=self._height,
            anchor="w", corner_radius=6,
            fg_color=C["elevated"], hover_color=C["btn_hover"],
            text_color=C["text"],
            font=ctk.CTkFont("Segoe UI", 11),
            command=self._toggle_popup)
        self._btn.pack(side="left")

    def refresh(self):
        labels = [w["label"] for w in
                  self.cfg.config.get("websites_directories", [])]
        if not labels:
            labels = ["(empty)"]
        current = self._selected.get()
        if current not in labels:
            self._selected.set(labels[0])
        self._btn.configure(text=self._selected.get())
        if self._popup and self._popup.winfo_exists():
            self._close_popup()

    def get(self):
        return self._selected.get()

    def _toggle_popup(self):
        if self._popup and self._popup.winfo_exists():
            self._close_popup()
            return
        self._open_popup()

    def _open_popup(self):
        labels = [w["label"] for w in
                  self.cfg.config.get("websites_directories", [])]
        if not labels:
            return

        # Position the popup directly below the button
        self.update_idletasks()
        x = self._btn.winfo_rootx()
        y = self._btn.winfo_rooty() + self._btn.winfo_height() + 2

        popup = tk.Toplevel(self)
        popup.overrideredirect(True)
        popup.configure(bg=C["elevated"])
        popup.geometry(f"{self._width}x{min(len(labels) * 26 + 4, 200)}+{x}+{y}")
        popup.lift()
        self._popup = popup

        sb = tk.Scrollbar(popup, orient="vertical",
                          bg=C["surface"], troughcolor=C["bg"],
                          width=10)
        lb = tk.Listbox(popup, yscrollcommand=sb.set,
                        bg=C["elevated"], fg=C["text"],
                        selectbackground=C["blue_mid"],
                        selectforeground=C["text_hi"],
                        font=("Segoe UI", 11),
                        bd=0, highlightthickness=0,
                        activestyle="none",
                        relief="flat")
        sb.config(command=lb.yview)
        sb.pack(side="right", fill="y")
        lb.pack(side="left", fill="both", expand=True)

        for lbl in labels:
            lb.insert(tk.END, lbl)

        # Pre-select current
        try:
            cur_idx = labels.index(self._selected.get())
            lb.selection_set(cur_idx)
            lb.see(cur_idx)
        except ValueError:
            pass

        lb.bind("<ButtonRelease-1>", lambda e: self._on_select(lb, popup))
        lb.bind("<Return>",          lambda e: self._on_select(lb, popup))

        # Close on clicking outside
        popup.bind("<FocusOut>", lambda e: self._close_popup())
        popup.focus_set()

    def _on_select(self, lb, popup):
        sel = lb.curselection()
        if sel:
            labels = [w["label"] for w in
                      self.cfg.config.get("websites_directories", [])]
            if sel[0] < len(labels):
                self._selected.set(labels[sel[0]])
                self._btn.configure(text=self._selected.get())
        self._close_popup()

    def _close_popup(self):
        try:
            if self._popup and self._popup.winfo_exists():
                self._popup.destroy()
        except Exception as e:
            log.warning("ui_panels.py:_close_popup: %s", e)
        self._popup = None


# ═══════════════════════════════════════════════════════════════
# HEADER
# ═══════════════════════════════════════════════════════════════

class HeaderFrame(ctk.CTkFrame):
    def __init__(self, parent, app):
        super().__init__(parent, fg_color=C["bg2"],
                         height=78, corner_radius=0)
        self.app = app
        self.pack_propagate(False)
        self._call_start   = None
        self._call_running = False
        self._clock_job    = None
        self._build()
        self._tick_clock()

    def _build(self):
        x = 6

        logo = load_logo((60, 67))
        if logo:
            ctk.CTkLabel(self, image=logo, text="").place(x=x, y=5)
        ctk.CTkLabel(self, text=APP_NAME,
                     font=ctk.CTkFont("Segoe UI", 13, "bold"),
                     text_color=C["text"]).place(x=x + 68, y=8)
        ctk.CTkLabel(self, text=f"The Chill With IceCat  •  v{VERSION}",
                     font=ctk.CTkFont("Segoe UI", 11),
                     text_color=C["text_dim"]).place(x=x + 70, y=30)
        x += 270

        # Gear + Opacity moved to menu bar in v1.8

        ctk.CTkFrame(self, width=1, height=56,
                     fg_color=C["border"]).place(x=x, y=10)
        x += 8

        self.onair_frame = ctk.CTkFrame(self, width=112, height=40,
                                         corner_radius=8, fg_color=C["surface"])
        self.onair_frame.place(x=x, y=18)
        self.onair_lbl = ctk.CTkLabel(
            self.onair_frame, text="● OFF AIR",
            font=ctk.CTkFont("Segoe UI", 12, "bold"),
            text_color=C["text_dim"])
        self.onair_lbl.place(relx=0.5, rely=0.5, anchor="center")
        x += 122

        ctk.CTkLabel(self, text="LIVE",
                     font=ctk.CTkFont("Segoe UI", 11),
                     text_color=C["text_dim"]).place(x=x, y=8)
        self.live_lbl = ctk.CTkLabel(
            self, text="00:00:00",
            font=ctk.CTkFont("Courier New", 20, "bold"),
            text_color=C["text"])
        self.live_lbl.place(x=x - 2, y=20)
        x += 125

        self.golive_btn = ctk.CTkButton(
            self, text="GO LIVE", width=82, height=32,
            corner_radius=6, fg_color=C["blue"],
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self.app.manual_go_live)
        self.golive_btn.place(x=x, y=23)
        x += 92

        ctk.CTkFrame(self, width=1, height=56,
                     fg_color=C["border"]).place(x=x, y=10)
        x += 8

        ctk.CTkLabel(self, text="CALL",
                     font=ctk.CTkFont("Segoe UI", 11),
                     text_color=C["text_dim"]).place(x=x, y=6)
        self.call_lbl = ctk.CTkLabel(
            self, text="00:00",
            font=ctk.CTkFont("Courier New", 17, "bold"),
            text_color=C["text_dim"])
        self.call_lbl.place(x=x, y=20)
        self.call_btn = ctk.CTkButton(
            self, text="📞 Start", width=78, height=22,
            corner_radius=5, fg_color=C["btn"],
            font=ctk.CTkFont("Segoe UI", 11),
            command=self._toggle_call)
        self.call_btn.place(x=x, y=50)
        x += 90

        ctk.CTkFrame(self, width=1, height=56,
                     fg_color=C["border"]).place(x=x, y=10)
        x += 8

        ctk.CTkLabel(self, text="COUNTDOWN",
                     font=ctk.CTkFont("Segoe UI", 11),
                     text_color=C["text_dim"]).place(x=x, y=6)
        self.cd_lbl = ctk.CTkLabel(
            self, text="00:00",
            font=ctk.CTkFont("Courier New", 17, "bold"),
            text_color=C["text"])
        self.cd_lbl.place(x=x, y=18)
        self.cd_entry = ctk.CTkEntry(
            self, width=52, height=22,
            placeholder_text="MM:SS",
            font=ctk.CTkFont("Segoe UI", 11))
        self.cd_entry.place(x=x, y=50)
        ctk.CTkButton(self, text="▶", width=24, height=22,
                      corner_radius=4, fg_color=C["green"],
                      font=ctk.CTkFont("Segoe UI", 11),
                      command=self.app.start_countdown).place(x=x + 55, y=50)
        ctk.CTkButton(self, text="5m", width=26, height=22,
                      corner_radius=4, fg_color=C["btn"],
                      font=ctk.CTkFont("Segoe UI", 11),
                      command=lambda: self.app.quick_countdown(5)).place(x=x + 82, y=50)
        ctk.CTkButton(self, text="10m", width=30, height=22,
                      corner_radius=4, fg_color=C["btn"],
                      font=ctk.CTkFont("Segoe UI", 11),
                      command=lambda: self.app.quick_countdown(10)).place(x=x + 111, y=50)
        x += 152

        ctk.CTkFrame(self, width=1, height=56,
                     fg_color=C["border"]).place(x=x, y=10)
        x += 8

        ctk.CTkLabel(self, text="OUTPUT",
                     font=ctk.CTkFont("Segoe UI", 11),
                     text_color=C["text_dim"]).place(x=x, y=6)
        ctk.CTkLabel(self, text="VOL",
                     font=ctk.CTkFont("Segoe UI", 11),
                     text_color=C["text_dim"]).place(x=x, y=40)
        self.vol_slider = ctk.CTkSlider(
            self, from_=0.0, to=1.0, width=100,
            command=self.app.set_master_volume)
        self.vol_slider.set(1.0)
        self.vol_slider.place(x=x, y=28)
        x += 112

        self.mute_btn = ctk.CTkButton(
            self, text="🔇 MUTE", width=82, height=32,
            corner_radius=6, fg_color=C["btn"],
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self.app.toggle_mute)
        self.mute_btn.place(x=x, y=23)
        x += 92

        self.panic_btn = ctk.CTkButton(
            self, text="🚨 PANIC", width=90, height=38,
            corner_radius=6,
            fg_color=C["panic"], hover_color="#ff0000",
            font=ctk.CTkFont("Segoe UI", 12, "bold"),
            command=self.app.panic)
        self.panic_btn.place(x=x, y=20)

    def _tick_clock(self):
        # Clock moved to NowPlayingFrame — nothing to do here
        pass

    def _toggle_call(self):
        if self._call_running:
            self._call_running = False
            self.call_btn.configure(text="📞 Start", fg_color=C["btn"])
            self.call_lbl.configure(text_color=C["text_dim"])
        else:
            self._call_start   = time.monotonic()
            self._call_running = True
            self.call_btn.configure(text="⏹ End Call", fg_color=C["red_dim"])
            self.call_lbl.configure(text_color=C["green"])
            self._tick_call()

    def _tick_call(self):
        if not self._call_running:
            return
        e = int(time.monotonic() - self._call_start)
        self.call_lbl.configure(text=f"{e//60:02d}:{e%60:02d}")
        self.after(1000, self._tick_call)

    def set_on_air(self, live):
        if live:
            self.onair_lbl.configure(text="● ON AIR",  text_color=C["red"])
            self.onair_frame.configure(fg_color="#350808")
            self.golive_btn.configure(text="END LIVE", fg_color=C["red_dim"])
        else:
            self.onair_lbl.configure(text="● OFF AIR", text_color=C["text_dim"])
            self.onair_frame.configure(fg_color=C["surface"])
            self.golive_btn.configure(text="GO LIVE",  fg_color=C["blue"])

    def update_live(self, hh, mm, ss):
        self.live_lbl.configure(text=f"{hh:02d}:{mm:02d}:{ss:02d}")

    def update_countdown(self, mm, ss, urgent=False):
        self.cd_lbl.configure(
            text=f"{mm:02d}:{ss:02d}",
            text_color=C["red"] if urgent else C["text"])

    def set_mute_state(self, muted):
        if muted:
            self.mute_btn.configure(
                text="🔊 UNMUTE", fg_color=C["amber"],
                text_color=C["bg"])
        else:
            self.mute_btn.configure(
                text="🔇 MUTE", fg_color=C["btn"],
                text_color=C["text"])

    def flash_red(self):
        self._flash(6)

    def _flash(self, n):
        if n <= 0:
            self.configure(fg_color=C["bg2"])
            return
        self.configure(fg_color="#350000" if n % 2 else C["bg2"])
        self.after(300, lambda: self._flash(n - 1))


# ═══════════════════════════════════════════════════════════════
# TOOLS FRAME  — Quick Folders + Websites listbox dropdown
# ═══════════════════════════════════════════════════════════════

class ToolsFrame(ctk.CTkFrame):
    def __init__(self, parent, cfg):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=8)
        self.cfg = cfg
        self._build()

    def _build(self):
        ctk.CTkLabel(self, text="📁  QUICK FOLDERS",
                     font=ctk.CTkFont("Segoe UI", 11, "bold"),
                     text_color=C["text"]).grid(
                         row=0, column=0, columnspan=3,
                         sticky="w", padx=10, pady=(8, 4))
        self.f_btns = []
        for i in range(6):
            b = ctk.CTkButton(
                self,
                text=self.cfg.config["folders"][i]["label"],
                height=28, corner_radius=6,
                fg_color=C["btn"], hover_color=C["btn_hover"],
                font=ctk.CTkFont("Segoe UI", 11),
                command=lambda idx=i: self._open_folder(idx))
            b.grid(row=1 + i // 3, column=i % 3, padx=4, pady=2, sticky="ew")
            b.bind("<Button-3>", lambda e, idx=i: self._folder_ctx(e, idx))
            self.f_btns.append(b)

        ctk.CTkFrame(self, height=1, fg_color=C["border"]).grid(
            row=3, column=0, columnspan=3, sticky="ew", padx=6, pady=(8, 4))

        ctk.CTkLabel(self, text="🌐  WEBSITES",
                     font=ctk.CTkFont("Segoe UI", 11, "bold"),
                     text_color=C["text"]).grid(
                         row=4, column=0, columnspan=3,
                         sticky="w", padx=10, pady=(2, 4))

        web_row = ctk.CTkFrame(self, fg_color="transparent")
        web_row.grid(row=5, column=0, columnspan=3,
                     sticky="ew", padx=6, pady=(0, 8))

        self._dropdown = WebsiteListboxDropdown(web_row, self.cfg, width=200, height=28)
        self._dropdown.pack(side="left", padx=(0, 2))

        ctk.CTkButton(web_row, text="Go", width=36, height=28,
                      fg_color=C["blue_mid"],
                      font=ctk.CTkFont("Segoe UI", 11, "bold"),
                      command=self._launch).pack(side="left", padx=2)
        ctk.CTkButton(web_row, text="✏", width=28, height=28,
                      fg_color=C["btn"],
                      font=ctk.CTkFont("Segoe UI", 11),
                      command=self._edit_web).pack(side="left", padx=1)

        for c in range(3):
            self.grid_columnconfigure(c, weight=1)

    def _launch(self):
        label = self._dropdown.get()
        pref  = self.cfg.config.get("browser_preference", "")
        for site in self.cfg.config.get("websites_directories", []):
            if site["label"] == label:
                if pref:
                    import subprocess
                    try:
                        subprocess.Popen([pref, site["url"]])
                        return
                    except Exception as e:
                        log.warning("ui_panels.py:_launch: %s", e)
                webbrowser.open(site["url"])
                return

    def _edit_web(self):
        WebsiteEditor(self, self.cfg, "websites_directories",
                      "Edit Websites",
                      on_close=self._rebuild_web)

    def _rebuild_web(self):
        self._dropdown.refresh()

    def _open_folder(self, idx):
        path = self.cfg.config["folders"][idx]["path"]
        if not path:
            messagebox.showinfo("Empty", "Right-click to assign a folder.")
            return
        if os.path.isdir(path):
            os.startfile(path)
        else:
            messagebox.showerror("Not Found", f"Folder not found:\n{path}")

    def _folder_ctx(self, e, idx):
        m = tk.Menu(self, tearoff=0, bg=C["surface"], fg=C["text"],
                    activebackground=C["blue"], font=("Segoe UI", 11))
        m.add_command(label="📂  Assign Folder",
                      command=lambda: self._assign_folder(idx))
        m.add_command(label="🏷  Rename",
                      command=lambda: self._rename_folder(idx))
        m.add_command(label="🗑  Clear",
                      command=lambda: self._clear_folder(idx))
        m.tk_popup(e.x_root, e.y_root)

    def _assign_folder(self, idx):
        path = filedialog.askdirectory(title="Select Folder")
        if path:
            name = Path(path).name or path
            self.cfg.config["folders"][idx] = {"label": name[:14], "path": path}
            self.f_btns[idx].configure(text=name[:14])
            self.cfg.save()

    def _rename_folder(self, idx):
        d = ctk.CTkInputDialog(text="New label:", title="Rename")
        n = d.get_input()
        if n:
            self.cfg.config["folders"][idx]["label"] = n[:14]
            self.f_btns[idx].configure(text=n[:14])
            self.cfg.save()

    def _clear_folder(self, idx):
        self.cfg.config["folders"][idx] = {"label": f"Folder {idx+1}", "path": ""}
        self.f_btns[idx].configure(text=f"Folder {idx+1}")
        self.cfg.save()


# ═══════════════════════════════════════════════════════════════
# NOTES  — Tab names customisable; Pre-Show removed;
#           Stamp/Gold log only, no text insertion
# ═══════════════════════════════════════════════════════════════

class NotesFrame(ctk.CTkFrame):
    def __init__(self, parent, cfg, get_elapsed, get_is_live, session_log):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=8)
        self.cfg         = cfg
        self.get_elapsed = get_elapsed
        self.get_is_live = get_is_live
        self.session_log = session_log
        self.gold_count  = 0
        self._build()
        self._schedule_autosave()

    def _get_stamp(self):
        if self.get_is_live():
            return self.get_elapsed()
        return datetime.now().strftime(
            self.cfg.config.get("timestamp_format", "%H:%M:%S"))

    def _build(self):
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=6, pady=(5, 2))

        ctk.CTkLabel(hdr, text="📝  NOTES",
                     font=ctk.CTkFont("Segoe UI", 12, "bold"),
                     text_color=C["text"]).pack(side="left")

        BTN_H    = 26
        BTN_FONT = ctk.CTkFont("Segoe UI", 11)

        for txt, cmd, gold in [
            ("🗑 Clear", self._clear,        False),
            ("💾 Save",  self._manual_save,  False),
            ("⏱ Stamp", self._stamp,         False),
            ("⭐ Gold",  self._gold_moment,   True),
        ]:
            ctk.CTkButton(
                hdr, text=txt, height=BTN_H,
                corner_radius=5,
                fg_color=C["gold"] if gold else C["btn"],
                hover_color=C["amber_hi"] if gold else C["btn_hover"],
                text_color=C["bg"] if gold else C["text"],
                font=BTN_FONT,
                command=cmd
            ).pack(side="right", padx=2)

        self.gold_lbl = ctk.CTkLabel(hdr, text="",
                                      font=ctk.CTkFont("Segoe UI", 11),
                                      text_color=C["gold"])
        self.gold_lbl.pack(side="right", padx=4)

        self.tabs = ctk.CTkTabview(
            self, fg_color=C["surface"],
            segmented_button_fg_color=C["elevated"],
            segmented_button_selected_color=C["blue_mid"])
        self.tabs.pack(fill="both", expand=True, padx=4, pady=(0, 4))

        self.tbs = {}
        tab_names = self.cfg.config.get("note_tabs", DEFAULT_NOTE_TABS)
        for name in tab_names:
            self.tabs.add(name)
            tb = ctk.CTkTextbox(
                self.tabs.tab(name),
                fg_color=C["bg"], text_color=C["text"],
                font=ctk.CTkFont("Consolas", 12))
            tb.pack(fill="both", expand=True)
            self.tbs[name] = tb

    def _active(self):
        return self.tbs.get(self.tabs.get())

    def _stamp(self):
        """Log a timestamp to session log ONLY — no text insertion."""
        ts = self._get_stamp()
        if self.session_log:
            self.session_log.log_stamp(ts)

    def _gold_moment(self):
        """Log gold moment to session log ONLY — no text insertion."""
        self.gold_count += 1
        ts = self._get_stamp()
        self.gold_lbl.configure(text=f"⭐×{self.gold_count}")
        if self.session_log:
            self.session_log.log_gold(ts)

    def _manual_save(self):
        active = self._active()
        if not active:
            return
        content = active.get("1.0", tk.END)
        tab     = self.tabs.get().replace(" ", "_").replace("/", "-")
        ts      = datetime.now().strftime("%Y%m%d_%H%M%S")
        path    = filedialog.asksaveasfilename(
            initialfile=f"{tab}_{ts}.txt",
            defaultextension=".txt",
            filetypes=[("Text", "*.txt"), ("All", "*.*")])
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            messagebox.showinfo("Saved", f"Notes saved:\n{path}")

    def _clear(self):
        if messagebox.askyesno("Clear", f"Clear '{self.tabs.get()}'?"):
            active = self._active()
            if active:
                active.delete("1.0", tk.END)

    def _schedule_autosave(self):
        self._do_autosave()

    def _do_autosave(self):
        interval_ms = self.cfg.config.get("autosave_interval", 5) * 60 * 1000
        try:
            self._write_backup()
        except Exception as e:
            log.warning("ui_panels.py:_do_autosave: %s", e)
        self.after(interval_ms, self._do_autosave)

    def _write_backup(self):
        mode = self.cfg.config.get("autosave_mode", "keep_last_3")
        ts   = datetime.now().strftime("%Y%m%d_%H%M%S")
        for name, tb in self.tbs.items():
            text = tb.get("1.0", tk.END).strip()
            if not text:
                continue
            safe = name.replace(" ", "_").replace("/", "-")
            p    = AUTOSAVE_DIR / f"{safe}_{ts}.txt"
            with open(p, "w", encoding="utf-8") as f:
                f.write(text)
            if mode == "overwrite":
                for old in sorted(AUTOSAVE_DIR.glob(f"{safe}_*.txt"),
                                   reverse=True)[1:]:
                    try:
                        old.unlink()
                    except Exception as e:
                        log.warning("ui_panels.py:_write_backup: %s", e)
            elif mode == "keep_last_3":
                for old in sorted(AUTOSAVE_DIR.glob(f"{safe}_*.txt"),
                                   reverse=True)[3:]:
                    try:
                        old.unlink()
                    except Exception as e:
                        log.warning("ui_panels.py:_write_backup: %s", e)

    def get_all(self):
        return {n: tb.get("1.0", tk.END).strip()
                for n, tb in self.tbs.items()}


# ═══════════════════════════════════════════════════════════════
# BITS BOARD
# ═══════════════════════════════════════════════════════════════

class BitsBoardFrame(ctk.CTkFrame):
    def __init__(self, parent, cfg):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=8)
        self.cfg = cfg
        self.idx = 0
        self._build()
        self._load()

    def _build(self):
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=8, pady=(6, 2))
        ctk.CTkLabel(hdr, text="📌  BITS BOARD",
                     font=ctk.CTkFont("Segoe UI", 12, "bold"),
                     text_color=C["text"]).pack(side="left")
        for txt, cmd in [("↺ Reset All", self._reset_all),
                          ("🗑", self._del),
                          ("+ New", self._new),
                          ("🎲", self._random)]:
            ctk.CTkButton(hdr, text=txt, height=24, corner_radius=5,
                          fg_color=C["btn"],
                          font=ctk.CTkFont("Segoe UI", 11),
                          command=cmd).pack(side="right", padx=2)

        nav = ctk.CTkFrame(self, fg_color="transparent")
        nav.pack(fill="x", padx=8, pady=2)
        ctk.CTkButton(nav, text="◀", width=28, height=26,
                      corner_radius=5, fg_color=C["btn"],
                      command=self._prev).pack(side="left")
        self.title_e = ctk.CTkEntry(nav, width=170, height=26,
                                     font=ctk.CTkFont("Segoe UI", 11))
        self.title_e.pack(side="left", padx=3)
        ctk.CTkButton(nav, text="▶", width=28, height=26,
                      corner_radius=5, fg_color=C["btn"],
                      command=self._next).pack(side="left")
        self.count_lbl = ctk.CTkLabel(nav, text="1/1",
                                       font=ctk.CTkFont("Segoe UI", 11),
                                       text_color=C["text_dim"])
        self.count_lbl.pack(side="left", padx=6)

        ctrl = ctk.CTkFrame(nav, fg_color="transparent")
        ctrl.pack(side="right")
        self.done_var = ctk.BooleanVar()
        self.done_cb = ctk.CTkCheckBox(
            ctrl, text="✓ Done", variable=self.done_var,
            font=ctk.CTkFont("Segoe UI", 11),
            fg_color=C["green"],
            command=self._toggle_done)
        self.done_cb.pack(side="left", padx=4)
        ctk.CTkButton(ctrl, text="💾", width=28, height=26,
                      corner_radius=5, fg_color=C["blue"],
                      command=self._save).pack(side="left")

        self.content = ctk.CTkTextbox(
            self, height=72, fg_color=C["bg"],
            text_color=C["text"],
            font=ctk.CTkFont("Consolas", 11))
        self.content.pack(fill="both", expand=True, padx=4, pady=(0, 4))

    def _load(self):
        bits = self.cfg.config.get("bits") or \
               [{"title": "Bit 1", "content": "", "done": False}]
        self.idx = max(0, min(self.idx, len(bits) - 1))
        bit  = bits[self.idx]
        done = bit.get("done", False)
        self.title_e.delete(0, tk.END)
        self.title_e.insert(0, bit.get("title", ""))
        self.content.delete("1.0", tk.END)
        self.content.insert("1.0", bit.get("content", ""))
        self.done_var.set(done)
        self.count_lbl.configure(text=f"{self.idx + 1}/{len(bits)}")
        if done:
            self.title_e.configure(text_color=C["text_dim"])
            self.content.configure(text_color=C["text_dim"])
        else:
            self.title_e.configure(text_color=C["text"])
            self.content.configure(text_color=C["text"])

    def _save(self):
        bits = self.cfg.config.get("bits", [])
        if bits:
            bits[self.idx] = {
                "title":   self.title_e.get(),
                "content": self.content.get("1.0", tk.END).rstrip(),
                "done":    self.done_var.get(),
            }
            self.cfg.save()

    def _toggle_done(self):
        self._save()
        self._load()

    def _reset_all(self):
        if messagebox.askyesno("Reset", "Clear all done marks?"):
            for bit in self.cfg.config.get("bits", []):
                bit["done"] = False
            self.cfg.save()
            self._load()

    def _new(self):
        self._save()
        bits = self.cfg.config.setdefault("bits", [])
        bits.append({"title": f"Bit {len(bits)+1}", "content": "", "done": False})
        self.idx = len(bits) - 1
        self.cfg.save()
        self._load()

    def _del(self):
        bits = self.cfg.config.get("bits", [])
        if len(bits) <= 1:
            messagebox.showinfo("Can't Delete", "Need at least one bit.")
            return
        if messagebox.askyesno("Delete", f"Delete '{bits[self.idx]['title']}'?"):
            bits.pop(self.idx)
            self.idx = max(0, self.idx - 1)
            self.cfg.save()
            self._load()

    def _prev(self):
        self._save()
        bits = self.cfg.config.get("bits", [])
        self.idx = (self.idx - 1) % len(bits)
        self._load()

    def _next(self):
        self._save()
        bits = self.cfg.config.get("bits", [])
        self.idx = (self.idx + 1) % len(bits)
        self._load()

    def _random(self):
        import random
        self._save()
        bits = self.cfg.config.get("bits", [])
        if bits:
            self.idx = random.randint(0, len(bits) - 1)
            self._load()


# ═══════════════════════════════════════════════════════════════
# SESSION LOG
# ═══════════════════════════════════════════════════════════════

class SessionLogFrame(ctk.CTkFrame):
    def __init__(self, parent, cfg, notes_fn, get_gold, get_elapsed):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=8)
        self.cfg          = cfg
        self.notes_fn     = notes_fn
        self.get_gold     = get_gold
        self.get_elapsed  = get_elapsed
        self._sounds_played = 0
        self._gold_count    = 0
        self._ts_count      = 0
        self._log_lines     = []
        self._build()
        self._schedule_log_autosave()

    def _build(self):
        self.stats_lbl = ctk.CTkLabel(
            self, text="▶ 0 sounds  ⭐ 0  ⏱ 0 timestamps",
            font=ctk.CTkFont("Segoe UI", 11),
            text_color=C["text_dim"])
        self.stats_lbl.pack(fill="x", padx=8, pady=(4, 0))

        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=8, pady=(2, 2))
        ctk.CTkLabel(hdr, text="📋  SESSION LOG",
                     font=ctk.CTkFont("Segoe UI", 12, "bold"),
                     text_color=C["text"]).pack(side="left")

        for txt, cmd, w in [
            ("📂 Past",  self._show_past,   70),
            ("📝 Post",  self._build_post,  70),
            ("Clear",    self._clear,       55),
        ]:
            ctk.CTkButton(hdr, text=txt, width=w, height=24,
                          corner_radius=5, fg_color=C["btn"],
                          font=ctk.CTkFont("Segoe UI", 11),
                          command=cmd).pack(side="right", padx=2)

        self.box = ctk.CTkTextbox(
            self, fg_color=C["bg"],
            text_color=C["text_dim"],
            font=ctk.CTkFont("Consolas", 11),
            state="disabled")
        self.box.pack(fill="both", expand=True, padx=4, pady=(0, 2))

        entry_row = ctk.CTkFrame(self, fg_color="transparent")
        entry_row.pack(fill="x", padx=4, pady=(0, 4))
        self._note_entry = ctk.CTkEntry(
            entry_row, height=26,
            placeholder_text="Quick note → Enter to log…",
            font=ctk.CTkFont("Segoe UI", 11))
        self._note_entry.pack(side="left", fill="x", expand=True, padx=(0, 3))
        self._note_entry.bind("<Return>", self._add_manual_note)
        ctk.CTkButton(entry_row, text="Log", width=44, height=26,
                      corner_radius=5, fg_color=C["btn"],
                      font=ctk.CTkFont("Segoe UI", 11),
                      command=self._add_manual_note).pack(side="right")

    def _write(self, line):
        self.box.configure(state="normal")
        self.box.insert(tk.END, line + "\n")
        self.box.see(tk.END)
        self.box.configure(state="disabled")
        self._log_lines.append(line)
        # Autosave on every entry
        try:
            self._write_log_backup()
        except Exception as e:
            log.warning("ui_panels.py:_write: %s", e)

    # ── Logged events ────────────────────────────────────────────

    def log_go_live(self):
        dt = datetime.now().strftime("%A %B %d %Y, %I:%M:%S %p")
        self._write(f"📅 GO LIVE — {dt}")
        self._update_stats()

    def log_end_live(self, duration):
        dt = datetime.now().strftime("%A %B %d %Y, %I:%M:%S %p")
        self._write(f"📅 END LIVE — {dt} — Duration: {duration}")
        self._update_stats()

    def on_sound_played(self, label, path, duration_secs=0.0, from_queue=False):
        """
        Log an audio play event.
        - from_queue=True : always logged regardless of duration (intentional queue play)
        - from_queue=False: only logged if duration >= log_audio_min_secs (configurable, default 30s)
        Log format: [timestamp] ▶ filename [source]
        """
        threshold = self.cfg.config.get("log_audio_min_secs", 30)
        if not from_queue and duration_secs < threshold:
            self._sounds_played += 1
            self._update_stats()
            return

        self._sounds_played += 1
        elapsed = self.get_elapsed() if self.get_elapsed else "--:--:--"
        fname   = Path(path).name if path else label
        src     = "Queue" if from_queue else "Board"
        self._write(f"[{elapsed}] ▶ {fname} [{src}]")
        self._update_stats()

    def log_gold(self, elapsed):
        self._gold_count += 1
        self._write(f"[{elapsed}] ⭐ GOLD MOMENT #{self._gold_count}")
        self._update_stats()

    def log_stamp(self, elapsed):
        self._ts_count += 1
        self._write(f"[{elapsed}] ⏱ STAMP #{self._ts_count}")
        self._update_stats()

    def append(self, msg, tag="info"):
        icons = {"info": "ℹ", "live": "🔴", "stop": "⏹",
                 "warn": "⚠", "event": "●"}
        self._write(f"{icons.get(tag,'●')} {msg}")

    def _add_manual_note(self, *_):
        text = self._note_entry.get().strip()
        if text:
            elapsed = self.get_elapsed() if self.get_elapsed else "--:--:--"
            self._write(f"[{elapsed}] 📝 {text}")
            self._note_entry.delete(0, tk.END)

    def _update_stats(self):
        gold = self.get_gold() if self.get_gold else 0
        self.stats_lbl.configure(
            text=f"▶ {self._sounds_played} sounds  "
                 f"⭐ {gold}  ⏱ {self._ts_count} timestamps")

    def get_all(self):
        return "\n".join(self._log_lines)

    def _clear(self):
        self.box.configure(state="normal")
        self.box.delete("1.0", tk.END)
        self.box.configure(state="disabled")
        self._log_lines.clear()
        self._sounds_played = 0
        self._ts_count      = 0
        self._gold_count    = 0
        self._update_stats()

    def _schedule_log_autosave(self):
        self._do_log_autosave()

    def _do_log_autosave(self):
        interval_ms = self.cfg.config.get("log_autosave_interval", 120) * 1000
        try:
            if self._log_lines:
                self._write_log_backup()
        except Exception as e:
            log.warning("ui_panels.py:_do_log_autosave: %s", e)
        self.after(interval_ms, self._do_log_autosave)

    def _write_log_backup(self):
        ts   = datetime.now().strftime("%Y%m%d")
        path = SESSION_DIR / f"session_live_{ts}.txt"
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(self._log_lines))

    def _show_past(self):
        files = sorted(SESSION_DIR.glob("*.txt"), reverse=True)
        if not files:
            messagebox.showinfo("Past Sessions", "No session files found yet.")
            return

        win = ctk.CTkToplevel(self)
        win.title("📂  Past Sessions")
        win.geometry("780x560")
        win.configure(fg_color=C["bg2"])
        win.grab_set()

        ctk.CTkLabel(win, text="📂  Past Sessions",
                     font=ctk.CTkFont("Segoe UI", 13, "bold"),
                     text_color=C["text"]).pack(pady=(12, 4))

        body = ctk.CTkFrame(win, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=8, pady=4)

        list_f  = ctk.CTkScrollableFrame(body, fg_color=C["surface"], width=220)
        list_f.pack(side="left", fill="y", padx=(0, 6))
        viewer  = ctk.CTkTextbox(body, fg_color=C["bg"],
                                  text_color=C["text"],
                                  font=ctk.CTkFont("Consolas", 11),
                                  state="disabled")
        viewer.pack(side="left", fill="both", expand=True)

        def load_file(path):
            viewer.configure(state="normal")
            viewer.delete("1.0", tk.END)
            try:
                viewer.insert("1.0", path.read_text(encoding="utf-8"))
            except Exception as e:
                viewer.insert("1.0", f"Error reading file:\n{e}")
            viewer.configure(state="disabled")

        for fp in files:
            ctk.CTkButton(list_f, text=fp.stem[:28],
                          height=28, corner_radius=4,
                          fg_color=C["btn"],
                          font=ctk.CTkFont("Segoe UI", 11),
                          anchor="w",
                          command=lambda p=fp: load_file(p)).pack(
                              fill="x", pady=2, padx=4)

        ctk.CTkButton(win, text="Close", width=80,
                      fg_color=C["btn"],
                      font=ctk.CTkFont("Segoe UI", 11),
                      command=win.destroy).pack(pady=8)

        if files:
            load_file(files[0])

    def _build_post(self):
        from ui_dialogs import DescriptionBuilder
        top  = self.winfo_toplevel()
        dur  = top.get_duration() if hasattr(top, "get_duration") else "00:00:00"
        gold = self.get_gold() if self.get_gold else 0
        DescriptionBuilder(self, self.get_all(),
                           self.notes_fn() if self.notes_fn else {}, dur, gold)


# ═══════════════════════════════════════════════════════════════
# QUICK COPY SNIPPETS
# ═══════════════════════════════════════════════════════════════

class SnippetsFrame(ctk.CTkFrame):
    def __init__(self, parent, cfg):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=8)
        self.cfg = cfg
        self._build()

    def _build(self):
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=8, pady=(6, 2))
        ctk.CTkLabel(hdr, text="📎  QUICK COPY",
                     font=ctk.CTkFont("Segoe UI", 12, "bold"),
                     text_color=C["text"]).pack(side="left")
        ctk.CTkButton(hdr, text="+ Add", width=52, height=24,
                      corner_radius=5, fg_color=C["btn"],
                      font=ctk.CTkFont("Segoe UI", 11),
                      command=self._add).pack(side="right")
        self.scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.scroll.pack(fill="both", expand=True, padx=4, pady=(0, 4))
        self._populate()

    def _populate(self):
        for w in self.scroll.winfo_children():
            w.destroy()
        for i, s in enumerate(self.cfg.config.get("snippets", [])):
            row = ctk.CTkFrame(self.scroll, fg_color="transparent")
            row.pack(fill="x", pady=1)
            ctk.CTkButton(row, text=s["label"], width=118, height=26,
                          corner_radius=5,
                          fg_color=C["btn"], hover_color=C["btn_hover"],
                          font=ctk.CTkFont("Segoe UI", 11),
                          command=lambda t=s["text"]: pyperclip.copy(t)
                          ).pack(side="left", padx=2)
            ctk.CTkButton(row, text="✏", width=24, height=26,
                          corner_radius=5, fg_color=C["btn"],
                          font=ctk.CTkFont("Segoe UI", 11),
                          command=lambda idx=i: self._edit(idx)
                          ).pack(side="left", padx=1)
            ctk.CTkButton(row, text="🗑", width=24, height=26,
                          corner_radius=5, fg_color=C["btn"],
                          font=ctk.CTkFont("Segoe UI", 11),
                          command=lambda idx=i: self._delete(idx)
                          ).pack(side="left", padx=1)

    def _add(self):     self._editor(None)
    def _edit(self, i): self._editor(i)

    def _editor(self, idx):
        w = ctk.CTkToplevel(self)
        w.title("Snippet"); w.geometry("360x190")
        w.configure(fg_color=C["bg2"]); w.grab_set()
        ctk.CTkLabel(w, text="Label:",
                     font=ctk.CTkFont("Segoe UI", 12)).pack(pady=(14, 0))
        le = ctk.CTkEntry(w, width=310, font=ctk.CTkFont("Segoe UI", 12))
        le.pack(pady=4)
        ctk.CTkLabel(w, text="Text:",
                     font=ctk.CTkFont("Segoe UI", 12)).pack()
        te = ctk.CTkEntry(w, width=310, font=ctk.CTkFont("Segoe UI", 12))
        te.pack(pady=4)
        if idx is not None:
            s = self.cfg.config["snippets"][idx]
            le.insert(0, s["label"])
            te.insert(0, s["text"])

        def save():
            l, t = le.get().strip(), te.get().strip()
            if l and t:
                sn = {"label": l, "text": t}
                if idx is not None:
                    self.cfg.config["snippets"][idx] = sn
                else:
                    self.cfg.config["snippets"].append(sn)
                self.cfg.save()
                self._populate()
                w.destroy()

        ctk.CTkButton(w, text="Save", fg_color=C["blue_mid"],
                      font=ctk.CTkFont("Segoe UI", 12),
                      command=save).pack(pady=8)

    def _delete(self, idx):
        if messagebox.askyesno("Delete", "Remove this snippet?"):
            self.cfg.config["snippets"].pop(idx)
            self.cfg.save()
            self._populate()


# ═══════════════════════════════════════════════════════════════
# NOW PLAYING  — enhanced visuals: pulsing glow, marquee scroll,
#               colour-shifting progress bar, queue audio supported
# ═══════════════════════════════════════════════════════════════

class NowPlayingFrame(ctk.CTkFrame):
    POLL_MS    = 250
    MARQUEE_MS = 130   # scroll speed
    GLOW_MS    = 700   # glow pulse speed

    def __init__(self, parent, audio, get_log):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=8,
                         width=300, border_width=1,
                         border_color=C["border"])
        self.audio    = audio
        self._get_log = get_log
        self.pack_propagate(False)

        self._active_ch    = None
        self._active_info  = None
        self._poll_job     = None
        self._marquee_full = ""
        self._marquee_off  = 0
        self._marquee_job  = None
        self._glow_job     = None
        self._is_playing   = False

        self._build()
        self._poll()

    def _build(self):
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=8, pady=(6, 2))
        ctk.CTkLabel(hdr, text="🎵  NOW PLAYING",
                     font=ctk.CTkFont("Segoe UI", 11, "bold"),
                     text_color=C["text"]).pack(side="left")

        # Live clock — replaces header clock
        self._clock_lbl = ctk.CTkLabel(
            hdr, text="--:--:-- --",
            font=ctk.CTkFont("Courier New", 13, "bold"),
            text_color=C["text_dim"])
        self._clock_lbl.pack(side="right")
        self._clock_job = None
        self._tick_clock()

        # Track label — bold, larger
        self.track_lbl = ctk.CTkLabel(
            self,
            text="— Nothing playing —",
            font=ctk.CTkFont("Segoe UI", 14, "bold"),
            text_color=C["text_dim"],
            anchor="w")
        self.track_lbl.pack(fill="x", padx=10, pady=(0, 1))

        meta_row = ctk.CTkFrame(self, fg_color="transparent")
        meta_row.pack(fill="x", padx=10, pady=(0, 3))
        self.file_lbl = ctk.CTkLabel(
            meta_row, text="",
            font=ctk.CTkFont("Segoe UI", 11),
            text_color=C["text_dim"], anchor="w")
        self.file_lbl.pack(side="left", fill="x", expand=True)
        self.bank_lbl = ctk.CTkLabel(
            meta_row, text="",
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            text_color=C["blue_light"], anchor="e")
        self.bank_lbl.pack(side="right")

        prog_row = ctk.CTkFrame(self, fg_color="transparent")
        prog_row.pack(fill="x", padx=8, pady=(0, 6))

        self.elapsed_lbl = ctk.CTkLabel(
            prog_row, text="", width=38,
            font=ctk.CTkFont("Consolas", 11),
            text_color=C["text"], anchor="e")
        self.elapsed_lbl.pack(side="left", padx=(0, 4))

        self.progress = ctk.CTkProgressBar(
            prog_row, height=10, corner_radius=4,
            progress_color=C["blue_mid"],
            fg_color=C["surface"])
        self.progress.pack(side="left", fill="x", expand=True)
        self.progress.set(0)

        self.remain_lbl = ctk.CTkLabel(
            prog_row, text="", width=42,
            font=ctk.CTkFont("Consolas", 11),
            text_color=C["text_dim"], anchor="w")
        self.remain_lbl.pack(side="right", padx=(4, 0))

    def _tick_clock(self):
        try:
            self._clock_lbl.configure(
                text=datetime.now().strftime("%I:%M:%S %p"))
        except Exception as e:
            log.warning("ui_panels.py:_tick_clock: %s", e)
            return
        self._clock_job = self.after(1000, self._tick_clock)

    # ── Pulsing glow ─────────────────────────────────────────────

    def _start_glow(self):
        if self._glow_job:
            self.after_cancel(self._glow_job)
        self._glow(True)

    def _glow(self, bright):
        if not self._is_playing:
            try:
                self.configure(border_color=C["border"], border_width=1)
            except Exception as e:
                log.warning("ui_panels.py:_glow: %s", e)
                pass
            self._glow_job = None
            return
        try:
            self.configure(
                border_color=C["blue_mid"] if bright else C["border"],
                border_width=2 if bright else 1)
        except Exception as e:
            log.warning("ui_panels.py:_glow: %s", e)
            return
        self._glow_job = self.after(self.GLOW_MS, lambda: self._glow(not bright))

    def _stop_glow(self):
        if self._glow_job:
            self.after_cancel(self._glow_job)
            self._glow_job = None
        try:
            self.configure(border_color=C["border"], border_width=1)
        except Exception as e:
            log.warning("ui_panels.py:_stop_glow: %s", e)
            pass

    # ── Marquee scroll ───────────────────────────────────────────

    def _start_marquee(self, text):
        if self._marquee_job:
            self.after_cancel(self._marquee_job)
            self._marquee_job = None
        self._marquee_full = text
        self._marquee_off  = 0
        if len(text) > 22:
            self._scroll_marquee()
        else:
            try:
                self.track_lbl.configure(text=text)
            except Exception as e:
                log.warning("ui_panels.py:_start_marquee: %s", e)
                pass

    def _scroll_marquee(self):
        if not self._is_playing or not self._marquee_full:
            return
        padded  = self._marquee_full + "   "
        doubled = padded * 2
        segment = doubled[self._marquee_off: self._marquee_off + 24]
        try:
            self.track_lbl.configure(text=segment)
        except Exception as e:
            log.warning("ui_panels.py:_scroll_marquee: %s", e)
            return
        self._marquee_off = (self._marquee_off + 1) % len(padded)
        self._marquee_job = self.after(self.MARQUEE_MS, self._scroll_marquee)

    def _stop_marquee(self):
        if self._marquee_job:
            self.after_cancel(self._marquee_job)
            self._marquee_job = None
        self._marquee_full = ""
        self._marquee_off  = 0

    # ── Polling loop ─────────────────────────────────────────────

    def _poll(self):
        try:
            info = self.audio.get_now_playing()
            if info is not None:
                ch_idx, data = info
                newly_started = (self._active_ch != ch_idx or
                                 self._active_info != data)
                self._active_ch   = ch_idx
                self._active_info = data

                if not self._is_playing or newly_started:
                    self._is_playing = True
                    self._start_glow()
                    self._start_marquee(data.get("label", "Unknown"))

                elapsed_s = time.monotonic() - data["start_monotonic"]
                dur_s     = data.get("duration_secs", 0.0)

                # File name + bank
                fname = Path(data.get("path", "")).name
                self.file_lbl.configure(
                    text=(fname[:32] + "…") if len(fname) > 32 else fname)
                self.bank_lbl.configure(text=f"[{data.get('bank','?')}]")

                # Elapsed
                e_m, e_s = int(elapsed_s // 60), int(elapsed_s % 60)
                self.elapsed_lbl.configure(
                    text=f"{e_m}:{e_s:02d}",
                    text_color=C["text"])

                # Progress bar + remaining
                if dur_s > 0:
                    frac  = min(1.0, elapsed_s / dur_s)
                    rem_s = max(0.0, dur_s - elapsed_s)
                    r_m, r_s = int(rem_s // 60), int(rem_s % 60)
                    self.progress.set(frac)
                    if rem_s < 5:
                        self.progress.configure(progress_color=C["red"])
                    elif rem_s < 15:
                        self.progress.configure(progress_color=C["amber"])
                    else:
                        self.progress.configure(progress_color=C["blue_mid"])
                    self.remain_lbl.configure(text=f"-{r_m}:{r_s:02d}")
                else:
                    self.progress.set(0)
                    self.progress.configure(progress_color=C["blue_mid"])
                    self.remain_lbl.configure(text="")

            else:
                if self._active_ch is not None and self._active_info is not None:
                    self._active_ch   = None
                    self._active_info = None

                if self._is_playing:
                    self._is_playing = False
                    self._stop_glow()
                    self._stop_marquee()

                self.track_lbl.configure(
                    text="— Nothing playing —",
                    text_color=C["text_dim"])
                self.file_lbl.configure(text="")
                self.bank_lbl.configure(text="")
                self.elapsed_lbl.configure(text="")
                self.remain_lbl.configure(text="")
                self.progress.set(0)
                self.progress.configure(progress_color=C["blue_mid"])

        except Exception as e:
            logging.getLogger("icecat.ui").warning(f"NowPlaying poll error: {e}")

        self._poll_job = self.after(self.POLL_MS, self._poll)

    def destroy(self):
        for job in [self._poll_job, self._marquee_job, self._glow_job,
                    getattr(self, "_clock_job", None)]:
            if job:
                try:
                    self.after_cancel(job)
                except Exception as e:
                    log.warning("ui_panels.py:destroy: %s", e)
                    pass
        super().destroy()
