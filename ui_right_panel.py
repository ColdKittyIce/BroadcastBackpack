"""
ui_right_panel.py — IceCat Show Companion v4.1.0
RightPanel      : fixed-width right column
ToolsSection    : Quick Folders + Website launcher
NotesSection    : two-tab notepad with autosave
SessionLogSection: timestamped session log
"""

import os, re, time, webbrowser, tkinter as tk, logging
import customtkinter as ctk
from tkinter import filedialog, messagebox
from datetime import datetime
from pathlib import Path

from config import C, SESSION_DIR, get_show_data_dir, lighten
from ui_toast import notify as _notify
from ui_midi_learn import attach_midi_learn
from ui_tooltip import add_tooltip
from prankcast_chat import DOCK_WINDOW_TITLE
import chat_dock

log = logging.getLogger("icecat.panel")


# ═══════════════════════════════════════════════════════════════
# SECTION HEADER  — shared styled label
# ═══════════════════════════════════════════════════════════════

def _section_hdr(parent, icon: str, title: str):
    # Outer frame — slightly lighter top edge for depth
    outer = tk.Frame(parent, bg=C.get("shine", C["border"]), height=27)
    outer.pack(fill="x")
    outer.pack_propagate(False)
    # Inner body sits 1px below giving a top-edge shine
    f = tk.Frame(outer, bg=C["elevated"])
    f.pack(fill="both", expand=True, pady=(1, 0))
    tk.Label(f, text=f"  {icon}  {title.upper()}",
             bg=C["elevated"], fg=C["text"],
             font=("Segoe UI", 11, "bold"),
             padx=4, pady=4).pack(side="left")
    return f


# ═══════════════════════════════════════════════════════════════
# TOOLS SECTION
# ═══════════════════════════════════════════════════════════════

class ToolsSection(ctk.CTkFrame):
    def __init__(self, parent, cfg):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=0)
        self.cfg = cfg
        _section_hdr(self, "📁", "Quick Folders + Sites")
        self._build()

    def _build(self):
        # 6 folder buttons in 2 rows of 3
        folders_f = ctk.CTkFrame(self, fg_color="transparent")
        folders_f.pack(fill="x", padx=4, pady=(4, 2))

        self._fbtns = []
        for i in range(6):
            d = self.cfg.config["folders"][i] if i < len(
                self.cfg.config["folders"]) else {}
            label = d.get("label", f"Folder {i+1}")
            color = d.get("color","") or C["btn"]
            tc    = d.get("text_color","") or C["text"]
            b = ctk.CTkButton(
                folders_f, text=label, height=26,
                corner_radius=5,
                fg_color=color, hover_color=lighten(color, 1.2),
                text_color=tc,
                font=ctk.CTkFont("Segoe UI", 11),
                command=lambda idx=i: self._open(idx))
            b.grid(row=i//3, column=i%3,
                   padx=2, pady=1, sticky="ew")
            b.bind("<Button-3>", lambda e, idx=i: self._ctx(e, idx))
            self._fbtns.append(b)
        for c in range(3):
            folders_f.grid_columnconfigure(c, weight=1)

        # Website launcher
        web_f = ctk.CTkFrame(self, fg_color="transparent")
        web_f.pack(fill="x", padx=4, pady=(2, 6))

        # Listbox with scrollbar instead of dropdown
        list_frame = tk.Frame(web_f, bg=C["surface"], highlightthickness=1,
                              highlightbackground=C["border"])
        list_frame.pack(side="left", padx=(0, 4))
        
        self._site_scroll = tk.Scrollbar(list_frame, width=12)
        self._site_scroll.pack(side="right", fill="y")
        
        self._site_list = tk.Listbox(
            list_frame, height=4, width=18,
            bg=C["surface"], fg=C["text"],
            selectbackground=C["blue_mid"],
            selectforeground=C["text_hi"],
            font=("Segoe UI", 10),
            bd=0, highlightthickness=0,
            yscrollcommand=self._site_scroll.set,
            exportselection=False)
        self._site_list.pack(side="left", fill="both")
        self._site_scroll.config(command=self._site_list.yview)
        self._site_list.bind("<Double-1>", lambda e: self._launch())
        
        ctk.CTkButton(
            web_f, text="Go", width=32, height=26,
            fg_color=C["blue_mid"],
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._launch
        ).pack(side="left", padx=(0, 2))
        _site_add_btn = ctk.CTkButton(
            web_f, text="+", width=26, height=26,
            corner_radius=5,
            fg_color=C["btn"],
            font=ctk.CTkFont("Segoe UI", 12, "bold"),
            command=self._add_site
        )
        _site_add_btn.pack(side="left", padx=(0, 2))
        add_tooltip(_site_add_btn, "Add a website")
        _site_import_btn = ctk.CTkButton(
            web_f, text="📥", width=26, height=26,
            corner_radius=5,
            fg_color=C["btn"],
            font=ctk.CTkFont("Segoe UI", 11),
            command=self._import_sites
        )
        _site_import_btn.pack(side="left", padx=(0, 2))
        add_tooltip(_site_import_btn, "Import a list of websites")
        _site_del_btn = ctk.CTkButton(
            web_f, text="🗑", width=26, height=26,
            corner_radius=5,
            fg_color=C["btn"],
            font=ctk.CTkFont("Segoe UI", 11),
            command=self._del_site
        )
        _site_del_btn.pack(side="left")
        add_tooltip(_site_del_btn, "Remove selected website")
        
        # Prankcast Chat launcher
        ctk.CTkButton(
            web_f, text="📺 Chat", width=70, height=26,
            corner_radius=5,
            fg_color=C["amber"],
            hover_color=lighten(C["amber"], 1.2),
            text_color=C["bg"],
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._open_prankcast_chat
        ).pack(side="right")
        
        self._refresh_sites()

    def _open(self, idx):
        folders = self.cfg.config.get("folders", [])
        if idx >= len(folders):
            return
        path = folders[idx].get("path", "")
        if not path:
            messagebox.showinfo("Empty",
                                "Right-click to assign a folder.")
            return
        if os.path.isdir(path):
            os.startfile(path)
        else:
            messagebox.showerror("Not Found",
                                 f"Folder not found:\n{path}")

    def _launch(self):
        sel = self._site_list.curselection()
        if not sel:
            return
        idx = sel[0]
        sites = self.cfg.config.get("websites", [])
        if idx < len(sites):
            webbrowser.open(sites[idx]["url"])

    def _ctx(self, e, idx):
        m = tk.Menu(self, tearoff=0,
                    bg=C["surface"], fg=C["text"],
                    activebackground=C["blue_mid"],
                    font=("Segoe UI", 11))
        m.add_command(label="📂  Assign Folder",
                      command=lambda: self._assign(idx))
        m.add_command(label="🎨  Customize Button...",
                      command=lambda: self._customize(idx))
        m.add_command(label="🗑  Clear",
                      command=lambda: self._clear(idx))
        m.tk_popup(e.x_root, e.y_root)

    def _assign(self, idx):
        path = filedialog.askdirectory(title="Select Folder")
        if path:
            folders = self.cfg.config.setdefault("folders", [])
            while len(folders) <= idx:
                folders.append({"label":f"Folder {len(folders)+1}",
                                "path":"","color":"","text_color":""})
            label = Path(path).name[:12] or f"F{idx+1}"
            folders[idx]["path"]  = path
            folders[idx]["label"] = label
            self.cfg.save()
            self._fbtns[idx].configure(text=label)

    def _customize(self, idx):
        from ui_dialogs import ButtonSettingsDialog
        folders = self.cfg.config.get("folders", [])
        d = folders[idx] if idx < len(folders) else {}
        dlg = ButtonSettingsDialog(
            self.winfo_toplevel(),
            label=d.get("label",""),
            color=d.get("color",""),
            text_color=d.get("text_color",""),
            allow_rename=True)
        self.winfo_toplevel().wait_window(dlg)
        if dlg.result:
            while len(self.cfg.config["folders"]) <= idx:
                self.cfg.config["folders"].append(
                    {"label":f"Folder {idx+1}","path":"",
                     "color":"","text_color":""})
            self.cfg.config["folders"][idx].update({
                "label":      dlg.result["label"] or d.get("label",""),
                "color":      dlg.result["color"],
                "text_color": dlg.result["text_color"],
            })
            self.cfg.save()
            self._fbtns[idx].configure(
                text=self.cfg.config["folders"][idx]["label"],
                fg_color=dlg.result["color"] or C["btn"],
                text_color=dlg.result["text_color"] or C["text"])

    def _clear(self, idx):
        if idx < len(self.cfg.config.get("folders",[])):
            self.cfg.config["folders"][idx]["path"] = ""
            self.cfg.save()

    def refresh(self):
        folders = self.cfg.config.get("folders", [])
        for i, b in enumerate(self._fbtns):
            d = folders[i] if i < len(folders) else {}
            b.configure(text=d.get("label", f"Folder {i+1}"),
                        fg_color=d.get("color","") or C["btn"],
                        text_color=d.get("text_color","") or C["text"])
        self._refresh_sites()

    def _refresh_sites(self):
        sites  = self.cfg.config.get("websites", [])
        self._site_list.delete(0, "end")
        for s in sites:
            self._site_list.insert("end", s["label"])
        if sites:
            self._site_list.selection_set(0)

    def _add_site(self):
        """Quick-add a website via a simple two-field dialog."""
        dlg = tk.Toplevel(self)
        dlg.title("Add Website")
        dlg.configure(bg=C["bg2"])
        dlg.resizable(False, False)
        dlg.grab_set()
        pad = dict(padx=10, pady=4)
        tk.Label(dlg, text="Label:", bg=C["bg2"],
                 fg=C["text"], font=("Segoe UI", 11)).grid(
                     row=0, column=0, sticky="e", **pad)
        lbl_e = tk.Entry(dlg, bg=C["surface"], fg=C["text"],
                         insertbackground=C["text"],
                         relief="flat", font=("Segoe UI", 11))
        lbl_e.grid(row=0, column=1, sticky="ew", **pad)
        tk.Label(dlg, text="URL:", bg=C["bg2"],
                 fg=C["text"], font=("Segoe UI", 11)).grid(
                     row=1, column=0, sticky="e", **pad)
        url_e = tk.Entry(dlg, width=32, bg=C["surface"],
                         fg=C["text"], insertbackground=C["text"],
                         relief="flat", font=("Segoe UI", 11))
        url_e.grid(row=1, column=1, sticky="ew", **pad)
        url_e.insert(0, "https://")

        def _ok():
            lbl = lbl_e.get().strip()
            url = url_e.get().strip()
            if not lbl or not url:
                return
            self.cfg.config.setdefault("websites", []).append(
                {"label": lbl, "url": url})
            self.cfg.save()
            self._refresh_sites()
            # Select the newly added item (last in list)
            count = self._site_list.size()
            if count > 0:
                self._site_list.selection_clear(0, "end")
                self._site_list.selection_set(count - 1)
                self._site_list.see(count - 1)
            dlg.destroy()

        btn_f = tk.Frame(dlg, bg=C["bg2"])
        btn_f.grid(row=2, column=0, columnspan=2, pady=6)
        tk.Button(btn_f, text="Add", bg=C["blue_mid"],
                  fg=C["text_hi"], relief="flat",
                  padx=14, pady=4,
                  font=("Segoe UI", 11, "bold"),
                  command=_ok).pack(side="left", padx=4)
        tk.Button(btn_f, text="Cancel", bg=C["btn"],
                  fg=C["text"], relief="flat",
                  padx=10, pady=4,
                  font=("Segoe UI", 11),
                  command=dlg.destroy).pack(side="left", padx=4)
        url_e.bind("<Return>", lambda e: _ok())
        lbl_e.focus_set()

    def _del_site(self):
        """Delete the currently selected website."""
        sel = self._site_list.curselection()
        if not sel:
            return
        idx = sel[0]
        sites = self.cfg.config.get("websites", [])
        if idx >= len(sites):
            return
        label = sites[idx]["label"]
        from tkinter import messagebox
        if messagebox.askyesno("Remove Site",
                               f"Remove '{label}'?"):
            del sites[idx]
            self.cfg.config["websites"] = sites
            self.cfg.save()
            self._refresh_sites()

    def _import_sites(self):
        """Import websites from a text file. Format: label|url per line."""
        path = filedialog.askopenfilename(
            title="Import Websites",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except Exception as e:
            messagebox.showerror("Import Failed", f"Could not read file:\n{e}")
            return

        sites = self.cfg.config.setdefault("websites", [])
        existing = {s["label"] for s in sites}
        added = 0
        skipped = 0

        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue  # skip empty lines and comments

            if "|" in line:
                # Format: label|url
                parts = line.split("|", 1)
                label = parts[0].strip()
                url   = parts[1].strip()
            else:
                # Just a URL — generate label from domain
                url = line
                try:
                    from urllib.parse import urlparse
                    parsed = urlparse(url)
                    label = parsed.netloc.replace("www.", "")[:20]
                except Exception as e:
                    log.warning("ui_right_panel.py:_import_sites: %s", e)
                    label = url[:20]

            if not url:
                continue

            # Add https:// if missing
            if not url.startswith(("http://", "https://")):
                url = "https://" + url

            # Skip duplicates
            if label in existing:
                skipped += 1
                continue

            sites.append({"label": label, "url": url})
            existing.add(label)
            added += 1

        self.cfg.save()
        self._refresh_sites()
        messagebox.showinfo(
            "Import Complete",
            f"Added {added} site(s)." +
            (f"\nSkipped {skipped} duplicate(s)." if skipped else ""))

    def _open_prankcast_chat(self):
        """Open Prankcast chat in a pinned window (own process, via
        pywebview) instead of a regular browser tab. Falls back to the
        browser if pywebview isn't installed."""
        username = (self.cfg.config.get("prankcast_username", "") or "").strip()
        url = (f"https://prankcast.com/{username}/chat" if username
               else "https://prankcast.com")

        from prankcast_chat import dependencies_ok
        if not dependencies_ok():
            messagebox.showwarning(
                "Pywebview Not Installed",
                "The pinned chat window needs the 'pywebview' package.\n\n"
                "Run:  pip install pywebview\n\n"
                "Opening in your browser instead for now.")
            webbrowser.open(url)
            return

        try:
            app = self.winfo_toplevel()
            opened = app.chat_window.open(url)
            if not opened:
                _notify(self, "Chat window is already open", "info")
        except Exception as e:
            log.warning("ui_right_panel.py:_open_prankcast_chat: %s", e)
            webbrowser.open(url)


# ═══════════════════════════════════════════════════════════════
# NOTES SECTION
# ═══════════════════════════════════════════════════════════════

class NotesSection(ctk.CTkFrame):
    def __init__(self, parent, cfg, get_elapsed=None,
                 get_is_live=None, session_log=None):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=0)
        self.cfg         = cfg
        self.get_elapsed = get_elapsed or (lambda: "")
        self.get_is_live = get_is_live or (lambda: False)
        self.session_log = session_log
        self._boxes:  dict = {}
        self._tabs:   list = []
        self._cur_tab = 0
        self._autosave_job = None
        _section_hdr(self, "📝", "Notes")
        self._build()
        self._schedule_autosave()

    def _build(self):
        tab_names = self.cfg.config.get(
            "note_tabs", ["Show Notes", "Premises & Ideas"])

        # Tab buttons
        tab_bar = tk.Frame(self, bg=C["bg2"])
        tab_bar.pack(fill="x")
        self._tab_btns = []
        for i, name in enumerate(tab_names):
            b = tk.Button(
                tab_bar, text=name,
                bg=C["blue_mid"] if i == 0 else C["btn"],
                fg=C["text_hi"] if i == 0 else C["text_dim"],
                activebackground=C["blue_mid"],
                relief="flat", bd=0, padx=10,
                font=("Segoe UI", 11,
                       "bold" if i == 0 else "normal"),
                cursor="hand2",
                command=lambda idx=i: self._switch(idx))
            b.pack(side="left", fill="y", padx=1)
            self._tab_btns.append(b)

        # Clear + Save buttons on the right of the tab bar
        tk.Button(
            tab_bar, text="💾 Save",
            bg=C["btn"], fg=C["text_dim"],
            activebackground=C["btn_hover"],
            relief="flat", bd=0, padx=8,
            font=("Segoe UI", 11), cursor="hand2",
            command=self._save_and_export
        ).pack(side="right", padx=2, pady=1)

        tk.Button(
            tab_bar, text="🗑 Clear",
            bg=C["btn"], fg=C["text_dim"],
            activebackground=C["btn_hover"],
            relief="flat", bd=0, padx=8,
            font=("Segoe UI", 11), cursor="hand2",
            command=self._clear_current
        ).pack(side="right", padx=2, pady=1)

        # Text boxes (stacked, only current visible)
        self._box_frame = tk.Frame(self, bg=C["bg2"])
        self._box_frame.pack(fill="both", expand=True)

        content = self.cfg.config.get("notes_content", {})
        for i, name in enumerate(tab_names):
            box = tk.Text(
                self._box_frame,
                bg=C["surface"], fg=C["text"],
                insertbackground=C["amber"],
                selectbackground=C["blue_mid"],
                font=("Segoe UI", 11),
                relief="flat", bd=0,
                wrap="word", padx=6, pady=6)
            saved = content.get(name, "")
            if saved:
                box.insert("1.0", saved)
            self._boxes[name] = box
            self._tabs.append(name)

        # Show first tab
        self._switch(0)

    def _switch(self, idx: int):
        self._save_current()
        self._cur_tab = idx
        for name, box in self._boxes.items():
            box.pack_forget()
        tab_name = self._tabs[idx] if idx < len(self._tabs) else ""
        if tab_name in self._boxes:
            self._boxes[tab_name].pack(
                fill="both", expand=True)
        for i, b in enumerate(self._tab_btns):
            active = (i == idx)
            b.configure(
                bg=C["blue_mid"] if active else C["btn"],
                fg=C["text_hi"] if active else C["text_dim"],
                font=("Segoe UI", 11,
                       "bold" if active else "normal"))

    def _clear_current(self):
        """Clear the currently visible notes tab."""
        from tkinter import messagebox
        if self._cur_tab < len(self._tabs):
            name = self._tabs[self._cur_tab]
            if messagebox.askyesno("Clear Notes",
                                   f"Clear '{name}'?"):
                box = self._boxes.get(name)
                if box:
                    box.delete("1.0", "end")
                self.cfg.config.setdefault(
                    "notes_content", {})[name] = ""
                self.cfg.save()

    def _save_current(self):
        if self._cur_tab < len(self._tabs):
            name = self._tabs[self._cur_tab]
            if name in self._boxes:
                content = self._boxes[name].get("1.0", "end-1c")
                self.cfg.config.setdefault(
                    "notes_content", {})[name] = content

    def _insert_timestamp(self):
        fmt   = self.cfg.config.get("timestamp_format", "%H:%M:%S")
        ts    = datetime.now().strftime(fmt)
        elap  = self.get_elapsed()
        entry = f"\n[{ts}]" + (f" +{elap}" if elap else "") + " "
        if self._cur_tab < len(self._tabs):
            name = self._tabs[self._cur_tab]
            box  = self._boxes.get(name)
            if box:
                box.insert("end", entry)
                box.see("end")

    def _insert_gold(self):
        fmt   = self.cfg.config.get("timestamp_format", "%H:%M:%S")
        ts    = datetime.now().strftime(fmt)
        elap  = self.get_elapsed()
        entry = f"\n⭐ GOLD [{ts}]" + (f" +{elap}" if elap else "") + " "
        if self._cur_tab < len(self._tabs):
            name = self._tabs[self._cur_tab]
            box  = self._boxes.get(name)
            if box:
                box.insert("end", entry)
                box.see("end")
        if self.session_log:
            try:
                self.session_log.log_event("⭐ Gold Moment")
            except Exception as e:
                log.warning("ui_right_panel.py:_insert_gold: %s", e)

    def save_all(self):
        """Save all tabs to config silently (no dialog)."""
        self._save_current()
        self.cfg.save()

    def _save_and_export(self):
        """Called by the Save button — saves config then prompts for .txt export."""
        self._save_current()
        self.cfg.save()
        self._export_to_file()

    def _export_to_file(self):
        """Export current tab's notes to a timestamped .txt file."""
        from tkinter import filedialog
        from datetime import datetime as _dt
        from pathlib import Path
        if self._cur_tab >= len(self._tabs):
            return
        name    = self._tabs[self._cur_tab]
        content = self.cfg.config.get(
            "notes_content", {}).get(name, "")
        if not content.strip():
            from tkinter import messagebox
            messagebox.showinfo("Nothing to Save",
                               "This notes tab is empty.")
            return
        ts       = _dt.now().strftime("%Y-%m-%d_%H%M")
        default  = f"notes_{name.replace(' ','_')}_{ts}.txt"
        path = filedialog.asksaveasfilename(
            title="Save Notes As",
            defaultextension=".txt",
            initialfile=default,
            filetypes=[("Text file", "*.txt"),
                       ("All files", "*.*")])
        if path:
            try:
                Path(path).write_text(content, encoding="utf-8")
            except Exception as e:
                from tkinter import messagebox
                messagebox.showerror("Save Failed", str(e))

    def get_all(self) -> dict:
        self._save_current()
        return self.cfg.config.get("notes_content", {})

    def populate_show_template(self):
        """Auto-populate Show Notes tab with template when GO LIVE is pressed."""
        try:
            if not self.cfg.config.get("show_notes_template_enabled", True):
                return
            
            # Get Show Notes tab (first tab by default)
            tab_names = self.cfg.config.get("note_tabs", ["Show Notes", "Premises & Ideas"])
            if not tab_names or not self._tabs:
                return
            show_notes_tab = self._tabs[0]  # Use actual first tab
            box = self._boxes.get(show_notes_tab)
            if not box:
                return
            
            # Check if already has substantial content (more than just whitespace)
            current = box.get("1.0", "end").strip()
            if len(current) > 10:  # Skip if has real content
                return
            
            # Clear any whitespace
            box.delete("1.0", "end")
            
            # Build template
            from datetime import datetime
            ep_num = self.cfg.config.get("episode_number", 1)
            date_str = datetime.now().strftime("%B %d, %Y")
            show_name = self.cfg.config.get("show_name", "My Show")
            
            template = f"""═══════════════════════════════════════
{show_name} — Episode {ep_num}
{date_str}
═══════════════════════════════════════

SEGMENTS:
• 

CALLERS:
• 

HIGHLIGHTS:
• 

NOTES:

"""
            box.insert("1.0", template)
            box.mark_set("insert", "9.2")  # Position cursor after first bullet
            
            # Switch to Show Notes tab
            if self._cur_tab != 0:
                self._switch(0)
        except Exception as e:
            log.warning("populate_show_template: %s", e)

    def _schedule_autosave(self):
        interval = max(30, self.cfg.config.get(
            "autosave_interval", 5)) * 60 * 1000
        self._autosave_job = self.after(interval, self._autosave)

    def _autosave(self):
        self.save_all()
        self._schedule_autosave()


# ═══════════════════════════════════════════════════════════════
# SESSION LOG SECTION
# ═══════════════════════════════════════════════════════════════

class SessionLogSection(ctk.CTkFrame):
    def __init__(self, parent, cfg,
                 notes_fn=None, get_elapsed=None,
                 get_is_live=None):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=0)
        self.cfg         = cfg
        self.notes_fn    = notes_fn or (lambda: {})
        self.get_elapsed = get_elapsed or (lambda: "")
        self.get_is_live = get_is_live or (lambda: False)
        self._paused     = False
        self._entries:   list = []
        self._log_path   = None
        self._call_start_btn = None   # set in _build
        self._call_end_btn   = None
        _section_hdr(self, "📋", "Session Log")
        self._build()
        self._schedule_autosave()

    def _build(self):
        # Action bar — compact icon buttons
        bar = tk.Frame(self, bg=C["bg2"])
        bar.pack(fill="x")

        self._pause_btn = tk.Button(
            bar, text="⏸",
            bg=C["btn"], fg=C["text_dim"],
            activebackground=C["btn_hover"],
            relief="flat", bd=0, padx=6,
            font=("Segoe UI", 12), cursor="hand2",
            command=self._toggle_pause)
        self._pause_btn.pack(side="left", padx=2, pady=2)
        add_tooltip(self._pause_btn, "Pause / resume auto-scroll")

        _copy_btn = tk.Button(bar, text="📋",
                  bg=C["btn"], fg=C["text_dim"],
                  activebackground=C["btn_hover"],
                  relief="flat", bd=0, padx=6,
                  font=("Segoe UI", 12), cursor="hand2",
                  command=self._copy_summary)
        _copy_btn.pack(side="left", padx=2, pady=2)
        add_tooltip(_copy_btn, "Copy full log to clipboard")

        _export_btn = tk.Button(bar, text="💾",
                  bg=C["btn"], fg=C["text_dim"],
                  activebackground=C["btn_hover"],
                  relief="flat", bd=0, padx=6,
                  font=("Segoe UI", 12), cursor="hand2",
                  command=self._export)
        _export_btn.pack(side="left", padx=2, pady=2)
        add_tooltip(_export_btn, "Export log to a .txt file")

        _prankcast_btn = tk.Button(bar, text="📺",
                  bg=C["btn"], fg=C["text_dim"],
                  activebackground=C["btn_hover"],
                  relief="flat", bd=0, padx=6,
                  font=("Segoe UI", 12), cursor="hand2",
                  command=self._export_prankcast)
        _prankcast_btn.pack(side="left", padx=2, pady=2)
        add_tooltip(_prankcast_btn,
                    "Copy Prankcast /t timestamp commands to clipboard")

        _clear_btn = tk.Button(bar, text="🗑",
                  bg=C["btn"], fg=C["text_dim"],
                  activebackground=C["btn_hover"],
                  relief="flat", bd=0, padx=6,
                  font=("Segoe UI", 12), cursor="hand2",
                  command=self._clear_log)
        _clear_btn.pack(side="left", padx=2, pady=2)
        add_tooltip(_clear_btn, "Clear the log (asks to confirm)")

        # Streaming Mode — masks phone numbers in the on-screen log only.
        # The underlying entries/exports/backups always keep the real number.
        self._mask_btn = tk.Button(
            bar,
            text=self._mask_icon(),
            bg=C["btn"],
            fg=(C["amber"] if self.cfg.config.get("stream_mask_numbers")
                else C["text_dim"]),
            activebackground=C["btn_hover"],
            relief="flat", bd=0, padx=6,
            font=("Segoe UI", 12), cursor="hand2",
            command=self._toggle_mask)
        self._mask_btn.pack(side="left", padx=2, pady=2)
        add_tooltip(self._mask_btn,
                    "Toggle Streaming Mode — masks caller numbers on\n"
                    "screen only (saved log always keeps the real number)")

        # ── Call buttons ──────────────────────────────────────────
        call_row = tk.Frame(self, bg=C["bg2"])
        call_row.pack(fill="x", padx=2, pady=(0, 2))

        self._call_start_btn = tk.Button(
            call_row,
            text="📞 Start Call",
            bg=C["green_dim"], fg=C["text_hi"],
            activebackground=C["green"],
            activeforeground=C["bg"],
            relief="flat", bd=0,
            padx=10, pady=4,
            font=("Segoe UI", 11, "bold"),
            cursor="hand2",
            command=self._do_start_call)
        self._call_start_btn.pack(
            side="left", fill="x", expand=True, padx=(0, 2))

        self._call_end_btn = tk.Button(
            call_row,
            text="⏹ End Call",
            bg=C["btn"], fg=C["text_dim"],
            activebackground=C["red_dim"],
            activeforeground=C["text_hi"],
            relief="flat", bd=0,
            padx=10, pady=4,
            font=("Segoe UI", 11, "bold"),
            cursor="hand2",
            state="disabled",
            command=self._do_end_call)
        self._call_end_btn.pack(
            side="left", fill="x", expand=True)

        # ── Timestamp entry row ────────────────────────────────────
        self._PLACEHOLDER = "note (optional)..."
        ts_row = tk.Frame(self, bg=C["bg2"])
        ts_row.pack(fill="x", padx=2, pady=(0, 2))

        # Log text
        log_outer = tk.Frame(self, bg=C["surface"])
        log_outer.pack(fill="both", expand=True, padx=2, pady=(0, 2))

        sb = tk.Scrollbar(log_outer, bg=C["surface"],
                          troughcolor=C["bg"], width=10)
        self._log = tk.Text(
            log_outer,
            bg=C["surface"], fg=C["text_dim"],
            insertbackground=C["text"],
            font=("Consolas", 8),
            relief="flat", bd=0,
            wrap="word", state="disabled",
            yscrollcommand=sb.set)
        sb.config(command=self._log.yview)
        sb.pack(side="right", fill="y")
        self._log.pack(side="left", fill="both", expand=True,
                       padx=4, pady=4)

        # Tags
        self._log.tag_config("ts",    foreground=C["text_dim"])
        self._log.tag_config("label", foreground=C["text"])
        self._log.tag_config("event", foreground=C["amber"])
        self._log.tag_config("live",  foreground=C["green"])
        self._log.tag_config("gold",  foreground=C["gold"])
        self._log.tag_config("music", foreground=C["blue_hi"])
        self._log.tag_config("stamp", foreground=C["amber_hi"])
        self._log.tag_config("chat",  foreground=C["blue_light"])
        self._log.tag_config("chatname", foreground=C["blue_hi"])

        # ts_row contents:

        self._stamp_var = tk.StringVar()
        self._stamp_entry = tk.Entry(
            ts_row,
            textvariable=self._stamp_var,
            bg=C["surface"],
            fg=C["text_dim"],
            insertbackground=C["text"],
            relief="flat", bd=0,
            font=("Segoe UI", 11))
        self._stamp_entry.pack(side="left", fill="x", expand=True,
                               padx=(0, 4), ipady=4, ipadx=4)
        self._stamp_entry.bind("<Return>", lambda e: self._do_stamp())
        self._stamp_var.set(self._PLACEHOLDER)

        def _on_focus_in(e):
            if self._stamp_var.get() == self._PLACEHOLDER:
                self._stamp_var.set("")
                self._stamp_entry.configure(fg=C["text"])

        def _on_focus_out(e):
            if not self._stamp_var.get().strip():
                self._stamp_var.set(self._PLACEHOLDER)
                self._stamp_entry.configure(fg=C["text_dim"])

        self._stamp_entry.bind("<FocusIn>",  _on_focus_in)
        self._stamp_entry.bind("<FocusOut>", _on_focus_out)

        tk.Button(
            ts_row,
            text="📌 Timestamp",
            bg=C["btn"],
            fg=C["amber_hi"],
            activebackground=C["btn_hover"],
            activeforeground=C["text_hi"],
            relief="flat", bd=0,
            padx=10, pady=4,
            font=("Segoe UI", 11, "bold"),
            cursor="hand2",
            command=self._do_stamp,
        ).pack(side="right")

    def _do_stamp(self):
        raw  = self._stamp_var.get().strip()
        note = "" if raw == self._PLACEHOLDER else raw
        ts   = self._ts()
        e = {"ts": ts, "type": "stamp", "text": note}
        self._entries.append(e)
        self._write(self._entry_to_parts(e))
        self._stamp_var.set("")
        self._stamp_entry.configure(fg=C["text"])
        self._stamp_entry.focus_set()

    # ── Call logging ──────────────────────────────────────────────

    def _do_start_call(self):
        ts = self._ts()
        e = {"ts": ts, "type": "event", "text": "📞 Call started"}
        self._entries.append(e)
        self._write(self._entry_to_parts(e))
        self._call_start_btn.configure(
            state="disabled", bg=C["btn"], fg=C["text_dim"])
        self._call_end_btn.configure(
            state="normal", bg=C["red_dim"], fg=C["text_hi"])
        # Tell header to start the badge timer
        try:
            self.winfo_toplevel().header.start_call_from_log()
        except Exception as e2:
            log.warning("ui_right_panel.py:_do_start_call: %s", e2)

    def _do_end_call(self):
        elapsed = 0
        try:
            elapsed = self.winfo_toplevel().header.end_call_from_log()
        except Exception as e2:
            log.warning("ui_right_panel.py:_do_end_call: %s", e2)
        mm, ss = elapsed // 60, elapsed % 60
        dur = f"{mm:02d}:{ss:02d}"
        ts  = self._ts()
        txt = f"📞 Call ended — duration {dur}"
        e = {"ts": ts, "type": "event", "text": txt}
        self._entries.append(e)
        self._write(self._entry_to_parts(e))
        self._call_start_btn.configure(
            state="normal", bg=C["green_dim"], fg=C["text_hi"])
        self._call_end_btn.configure(
            state="disabled", bg=C["btn"], fg=C["text_dim"])

    def _write(self, parts: list):
        """parts = list of (text, tag) tuples."""
        self._log.configure(state="normal")
        for text, tag in parts:
            self._log.insert("end", text, tag)
        self._log.insert("end", "\n")
        if not self._paused:
            self._log.see("end")
        self._log.configure(state="disabled")

    def _ts(self) -> str:
        """Always returns date + time. If live, appends elapsed."""
        from datetime import datetime as _dt
        wall = _dt.now().strftime("%b %d %H:%M:%S")
        if self.get_is_live():
            elap = self.get_elapsed()
            return f"{wall}  [{elap}]"
        return wall

    def _clear_log(self):
        from tkinter import messagebox
        if messagebox.askyesno("Clear Log", "Clear the session log?"):
            self._log.configure(state="normal")
            self._log.delete("1.0", "end")
            self._log.configure(state="disabled")
            self._entries.clear()
            # Reset paused state so the log is live again after clearing
            self._paused = False
            self._pause_btn.configure(
                text="⏸", fg=C["text_dim"])

    def log_event(self, text: str):
        ts = self._ts()
        e = {"ts": ts, "type": "event", "text": text}
        self._entries.append(e)
        self._write(self._entry_to_parts(e))

    def log_live_start(self):
        ts = self._ts()
        e = {"ts": ts, "type": "live_start"}
        self._entries.append(e)
        self._write(self._entry_to_parts(e))

    def log_live_end(self, duration: str):
        ts = self._ts()
        e = {"ts": ts, "type": "live_end", "duration": duration}
        self._entries.append(e)
        self._write(self._entry_to_parts(e))

    def log_sound(self, label: str, path: str,
                  duration: float, from_queue: bool = False):
        """Log every audio play — soundboard and queue."""
        ts      = self._ts()
        dur_str = (f"{int(duration//60)}:{int(duration%60):02d}"
                   if duration > 0 else "--:--")
        src_tag = "Queue" if from_queue else "Board"
        e = {"ts": ts, "type": "sound", "label": label,
             "duration": dur_str, "source": src_tag}
        self._entries.append(e)
        self._write(self._entry_to_parts(e))

    def log_chat(self, name: str, text: str, kind: str = "message",
                 reply_to: str = "", whisper: bool = False,
                 image: bool = False):
        """One live Prankcast chat message (from the chat API).
        Shown in the log and kept in the saved/autosaved session text,
        but deliberately NOT in entries_as_lines(), so a busy chat
        doesn't flood the Audition/Audacity marker export."""
        ts = self._ts()
        e = {"ts": ts, "type": "chat", "name": name, "text": text,
             "kind": kind, "reply_to": reply_to,
             "whisper": whisper, "image": image}
        self._entries.append(e)
        self._write(self._entry_to_parts(e))

    @staticmethod
    def _chat_line(e: dict) -> tuple:
        """(name_part, text_part) for a chat entry."""
        icon = "🤖" if e.get("kind") == "bot" else (
               "🤫" if e.get("whisper") else "💬")
        name = f"{icon} {e.get('name','')}"
        if e.get("reply_to"):
            name += f" → {e['reply_to']}"
        text = e.get("text", "") or ""
        if e.get("image"):
            text = (text + " [image]").strip()
        return name, text

    def log_countdown_start(self, mm: int, ss: int):
        ts = self._ts()
        e = {"ts": ts, "type": "countdown_start", "mm": mm, "ss": ss}
        self._entries.append(e)
        self._write(self._entry_to_parts(e))

    def log_countdown_end(self):
        ts = self._ts()
        e = {"ts": ts, "type": "countdown_end"}
        self._entries.append(e)
        self._write(self._entry_to_parts(e))

    # ── Streaming Mode — number masking ─────────────────────────────
    #
    # Masks the caller ID portion of call-related lines in the on-screen
    # log ONLY. self._entries (used for Copy Summary, Export, marker
    # export, and the autosave/backup files) always keeps the real
    # number — masking is purely a redraw of what's drawn into the
    # tk.Text widget.

    _CALL_LINE_RE = re.compile(r'^(📞 Call (?:started|ended))((?: — .+)?)$')

    def _mask_icon(self) -> str:
        return "🙈" if self.cfg.config.get("stream_mask_numbers") else "🙉"

    def _mask_call_text(self, text: str) -> str:
        """Replace the caller-ID segment of a call line with a full mask,
        leaving any 'duration ...' segment untouched. Non-call lines are
        returned unchanged."""
        m = self._CALL_LINE_RE.match(text)
        if not m:
            return text
        prefix, rest = m.groups()
        if not rest:
            return text
        # rest starts with " — "; segments were joined with " — " by the
        # caller (network.py), so split back into pieces on that exact
        # delimiter — the first piece is always empty (from the leading
        # " — ").
        pieces = rest.split(" — ")[1:]
        masked_pieces = [
            p if p.strip().lower().startswith("duration") else "••••••••••"
            for p in pieces
        ]
        return prefix + "".join(f" — {p}" for p in masked_pieces)

    def _entry_to_parts(self, e: dict) -> list:
        """Build (text, tag) parts for a stored entry, applying number
        masking if Streaming Mode is on. Used for both live writes and
        full log refreshes."""
        t  = e.get("type", "")
        ts = e.get("ts", "")
        mask = self.cfg.config.get("stream_mask_numbers", False)

        if t == "live_start":
            return [(f"[{ts}] ", "ts"), ("🔴 WENT LIVE", "live")]
        if t == "live_end":
            return [(f"[{ts}] ", "ts"),
                    (f"⏹ ENDED LIVE  ({e.get('duration','')})", "live")]
        if t == "sound":
            dur_str = e.get("duration", "--:--")
            src_tag = e.get("source", "Board")
            return [(f"[{ts}] ", "ts"),
                    (f"▶ {e.get('label','')}", "label"),
                    (f"  ({dur_str}) [{src_tag}]", "ts")]
        if t == "stamp":
            note = e.get("text", "")
            text = f"📌 {note}" if note else "📌"
            return [(f"[{ts}] ", "ts"), (text, "stamp")]
        if t == "countdown_start":
            mm, ss = e.get("mm", 0), e.get("ss", 0)
            return [(f"[{ts}] ", "ts"),
                    (f"⏱ Countdown started: {mm:02d}:{ss:02d}", "event")]
        if t == "countdown_end":
            return [(f"[{ts}] ", "ts"), ("⏱ Countdown finished", "event")]
        if t == "chat":
            name, text = self._chat_line(e)
            return [(f"[{ts}] ", "ts"), (f"{name}: ", "chatname"),
                    (text, "chat")]
        # "event" — covers manual/MicroSIP call lines, panic, stream status, etc.
        text = e.get("text", "")
        if mask:
            text = self._mask_call_text(text)
        return [(f"[{ts}] ", "ts"), (text, "event")]

    def _refresh_log_display(self):
        """Re-render every stored entry into the log widget, honoring the
        current Streaming Mode mask setting. Underlying entries are never
        modified — this only redraws the on-screen text."""
        was_paused = self._paused
        self._log.configure(state="normal")
        self._log.delete("1.0", "end")
        self._log.configure(state="disabled")
        self._paused = True  # avoid scroll-jank while re-writing
        for e in self._entries:
            self._write(self._entry_to_parts(e))
        self._paused = was_paused
        if not self._paused:
            self._log.see("end")

    def _toggle_mask(self):
        new_val = not self.cfg.config.get("stream_mask_numbers", False)
        self.cfg.config["stream_mask_numbers"] = new_val
        self.cfg.save()
        self._mask_btn.configure(
            text=self._mask_icon(),
            fg=C["amber"] if new_val else C["text_dim"])
        self._refresh_log_display()

    def _toggle_pause(self):
        self._paused = not self._paused
        self._pause_btn.configure(
            text="▶" if self._paused else "⏸",
            fg=C["amber"] if self._paused else C["text_dim"])
        if not self._paused:
            self._log.see("end")

    def _copy_summary(self):
        try:
            import pyperclip
            pyperclip.copy(self._build_summary())
        except Exception as e:
            log.warning("ui_right_panel.py:_copy_summary: %s", e)
            self.clipboard_clear()
            self.clipboard_append(self._build_summary())

    def _build_summary(self) -> str:
        lines = []
        for e in self._entries:
            if e["type"] == "live_start":
                lines.append(f"[{e['ts']}] Went live")
            elif e["type"] == "live_end":
                lines.append(
                    f"[{e['ts']}] Ended ({e.get('duration','')})")
            elif e["type"] == "sound":
                lines.append(
                    f"[{e['ts']}] ▶ {e.get('label','')} "
                    f"({e.get('duration','')})")
            elif e["type"] == "event":
                lines.append(f"[{e['ts']}] {e.get('text','')}")
            elif e["type"] == "stamp":
                note = e.get("text", "")
                lines.append(f"[{e['ts']}] 📌 {note}" if note
                             else f"[{e['ts']}] 📌")
            elif e["type"] == "chat":
                name, text = self._chat_line(e)
                lines.append(f"[{e['ts']}] {name}: {text}")
        return "\n".join(lines)

    def get_summary_text(self) -> str:
        return self._build_summary()

    def entries_as_lines(self) -> list:
        """Return log entries as a list of formatted strings for marker export."""
        lines = []
        for e in self._entries:
            t = e.get("type", "")
            ts = e.get("ts", "")
            if t == "live_start":
                lines.append(f"[{ts}] 🔴 WENT LIVE")
            elif t == "live_end":
                lines.append(f"[{ts}] ⏹ ENDED LIVE ({e.get('duration','')})")
            elif t == "sound":
                dur = e.get("duration", "--:--")
                src = e.get("source", "Board")
                lines.append(f"[{ts}] ▶ {e.get('label','')}  ({dur}) [{src}]")
            elif t in ("event", "stamp"):
                lines.append(f"[{ts}] {e.get('text','')}")
        return lines

    def _export(self):
        from tkinter import filedialog
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        session_dir = get_show_data_dir(self.cfg.config) / "sessions"
        try:
            session_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            log.warning("ui_right_panel.py:_export session_dir mkdir: %s", e)
        path = filedialog.asksaveasfilename(
            title="Export Session Log",
            initialfile=f"session_{ts}.txt",
            defaultextension=".txt",
            filetypes=[("Text","*.txt")],
            initialdir=str(session_dir))
        if path:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(self._build_summary())
            except Exception as e:
                import tkinter.messagebox as mb
                mb.showerror("Export Failed", str(e))

    def _export_prankcast(self):
        """Export timestamps in Prankcast /t format for chat replay sync."""
        import tkinter.messagebox as mb
        
        # Build Prankcast timestamp commands
        lines = []
        lines.append("# Prankcast Timestamp Commands")
        lines.append("# Paste these into Prankcast chat during replay")
        lines.append("# Format: /t HH:MM:SS -tag Optional notes")
        lines.append("")
        
        for e in self._entries:
            ts = e.get("timestamp", "")
            t = e.get("type", "")
            
            # Convert timestamp to HH:MM:SS format
            # Expected input: "HH:MM:SS" or "MM:SS" 
            if ts:
                parts = ts.split(":")
                if len(parts) == 2:
                    ts_formatted = f"00:{parts[0]:>02}:{parts[1]:>02}"
                elif len(parts) == 3:
                    ts_formatted = f"{parts[0]:>02}:{parts[1]:>02}:{parts[2]:>02}"
                else:
                    ts_formatted = ts
            else:
                continue
            
            # Create Prankcast /t command based on entry type
            if t == "sound":
                label = e.get("label", "Sound")
                lines.append(f"/t {ts_formatted} -sound {label}")
            elif t == "call_start":
                name = e.get("caller_name", "")
                if name:
                    lines.append(f"/t {ts_formatted} -call Call started: {name}")
                else:
                    lines.append(f"/t {ts_formatted} -call Call started")
            elif t == "call_end":
                dur = e.get("duration", "")
                lines.append(f"/t {ts_formatted} -call Call ended ({dur})")
            elif t == "countdown_end":
                lines.append(f"/t {ts_formatted} -timer Countdown finished")
            elif t in ("event", "stamp"):
                text = e.get("text", "")
                # Clean text for Prankcast command
                text = text.replace("\n", " ").strip()
                if text.startswith("📌"):
                    lines.append(f"/t {ts_formatted} -lap {text[2:].strip()}")
                elif text.startswith("▶"):
                    lines.append(f"/t {ts_formatted} -play {text[2:].strip()}")
                else:
                    lines.append(f"/t {ts_formatted} {text}")
        
        if len(lines) <= 4:
            mb.showinfo("No Timestamps", "No log entries to export.")
            return
        
        # Copy to clipboard
        content = "\n".join(lines)
        self.clipboard_clear()
        self.clipboard_append(content)
        
        mb.showinfo(
            "Prankcast Export",
            f"Copied {len(lines) - 4} timestamp commands to clipboard!\n\n"
            "Paste into Prankcast chat during replay to sync timestamps."
        )

    def _schedule_autosave(self):
        interval = max(60, self.cfg.config.get(
            "log_autosave_interval", 120)) * 1000
        self.after(interval, self._autosave)

    def _autosave(self):
        try:
            session_dir = get_show_data_dir(self.cfg.config) / "sessions"
            session_dir.mkdir(parents=True, exist_ok=True)
            ts   = datetime.now().strftime("%Y%m%d")
            path = session_dir / f"session_{ts}.txt"
            with open(path, "w", encoding="utf-8") as f:
                f.write(self._build_summary())
        except Exception as e:
            log.warning(f"Session autosave: {e}")
            # Don't spam the user — only warn on the first failure of a run.
            if not getattr(self, "_autosave_warned", False):
                self._autosave_warned = True
                _notify(self,
                        f"Session log autosave failing: {e}",
                        "error")
        else:
            # Reset warning flag on success
            self._autosave_warned = False
        self._schedule_autosave()


# ═══════════════════════════════════════════════════════════════
# BITS BOARD SECTION
# ═══════════════════════════════════════════════════════════════

class BitsBoardSection(ctk.CTkFrame):
    """
    Scrollable list of prank premises / show bit ideas.
    Each entry has: timestamp, text, done checkbox.
    Saved to config.json (live) and bits.txt (safe keeping).
    """

    def __init__(self, parent, cfg):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=0)
        self.cfg       = cfg
        self._rows     = []   # list of dicts: {frame, text_w, done_var, idx}
        self._bits_path = (
            Path(self.cfg.config.get(
                "session_folder",
                str(get_show_data_dir(self.cfg.config) / "sessions")))
            .parent / "bits.txt"
        )
        _section_hdr(self, "📌", "Bits Board")
        self._build()
        self._populate()

    def _build(self):
        # ── Toolbar — compact icon buttons ──────────────────────────
        bar = tk.Frame(self, bg=C["bg2"])
        bar.pack(fill="x", padx=4, pady=(2, 0))

        tk.Button(bar, text="+ Add",
                  bg=C["blue_mid"], fg=C["text_hi"],
                  activebackground=C["blue_light"],
                  relief="flat", bd=0, padx=6, pady=3,
                  font=("Segoe UI", 11, "bold"), cursor="hand2",
                  command=self._add_new
                  ).pack(side="left", padx=(0, 3))

        _bits_open_btn = tk.Button(bar, text="📄",
                  bg=C["btn"], fg=C["text_dim"],
                  activebackground=C["btn_hover"],
                  relief="flat", bd=0, padx=6, pady=3,
                  font=("Segoe UI", 12), cursor="hand2",
                  command=self._open_file)
        _bits_open_btn.pack(side="right")
        add_tooltip(_bits_open_btn, "Open bits.txt in a text editor")

        _bits_reset_btn = tk.Button(bar, text="↺",
                  bg=C["btn"], fg=C["text_dim"],
                  activebackground=C["btn_hover"],
                  relief="flat", bd=0, padx=6, pady=3,
                  font=("Segoe UI", 12), cursor="hand2",
                  command=self._reset_all)
        _bits_reset_btn.pack(side="right", padx=(0, 3))
        add_tooltip(_bits_reset_btn, "Clear all Done marks")

        # ── Scrollable list ───────────────────────────────────────
        self._scroll = ctk.CTkScrollableFrame(
            self, fg_color=C["bg"], height=160, corner_radius=0)
        self._scroll.pack(fill="both", expand=True,
                          padx=2, pady=(4, 2))

        # ── Add premise entry ─────────────────────────────────────
        entry_f = tk.Frame(self, bg=C["bg2"])
        entry_f.pack(fill="x", padx=4, pady=(0, 4))

        self._entry_var = tk.StringVar()
        self._entry = tk.Entry(
            entry_f,
            textvariable=self._entry_var,
            bg=C["surface"], fg=C["text"],
            insertbackground=C["text"],
            relief="flat", bd=0,
            font=("Segoe UI", 11))
        self._entry.pack(side="left", fill="x", expand=True,
                         ipady=4, ipadx=4, padx=(0, 4))
        self._entry.bind("<Return>", lambda e: self._add_new())
        self._entry.insert(0, "Type a premise or idea…")
        self._entry.configure(fg=C["text_dim"])
        self._entry.bind("<FocusIn>",  self._entry_focus_in)
        self._entry.bind("<FocusOut>", self._entry_focus_out)

        tk.Button(entry_f, text="Add",
                  bg=C["blue_mid"], fg=C["text_hi"],
                  activebackground=C["blue_light"],
                  relief="flat", bd=0, padx=10, pady=4,
                  font=("Segoe UI", 11, "bold"), cursor="hand2",
                  command=self._add_new
                  ).pack(side="left")

    def _entry_focus_in(self, e):
        if self._entry_var.get() == "Type a premise or idea…":
            self._entry_var.set("")
            self._entry.configure(fg=C["text"])

    def _entry_focus_out(self, e):
        if not self._entry_var.get().strip():
            self._entry_var.set("Type a premise or idea…")
            self._entry.configure(fg=C["text_dim"])

    # ── Data ──────────────────────────────────────────────────────

    def _bits(self) -> list:
        return self.cfg.config.setdefault("bits", [])

    def _populate(self):
        """Rebuild the scrollable list from config."""
        for w in self._scroll.winfo_children():
            w.destroy()
        self._rows.clear()

        for i, bit in enumerate(self._bits()):
            self._make_row(i, bit)

    def _make_row(self, i: int, bit: dict):
        done = bit.get("done", False)
        ts   = bit.get("ts", "")
        text = bit.get("title", "")

        row = ctk.CTkFrame(
            self._scroll,
            fg_color=C["elevated"] if done else C["surface"],
            corner_radius=4)
        row.pack(fill="x", pady=2, padx=2)

        # Done checkbox
        done_var = ctk.BooleanVar(value=done)
        ctk.CTkCheckBox(
            row, text="", variable=done_var, width=20,
            fg_color=C["green"], hover_color=C["green_dim"],
            checkmark_color=C["bg"],
            command=lambda idx=i, v=done_var: self._toggle_done(idx, v)
        ).pack(side="left", padx=(6, 2), pady=4)

        # Timestamp + text
        text_f = ctk.CTkFrame(row, fg_color="transparent")
        text_f.pack(side="left", fill="x", expand=True, padx=(0, 4))

        if ts:
            ctk.CTkLabel(text_f, text=ts,
                         font=ctk.CTkFont("Segoe UI", 11),
                         text_color=C["text_dim"],
                         anchor="w").pack(anchor="w")

        text_col = C["text_dim"] if done else C["text"]
        lbl = ctk.CTkLabel(
            text_f, text=text,
            font=ctk.CTkFont("Segoe UI", 11),
            text_color=text_col,
            anchor="w", wraplength=200, justify="left")
        lbl.pack(anchor="w")

        # Delete button
        _bit_del_btn = tk.Button(row, text="✕",
                  bg=C["elevated"] if done else C["surface"],
                  fg=C["text_dim"],
                  activebackground=C["btn_hover"],
                  relief="flat", bd=0, padx=4,
                  font=("Segoe UI", 11), cursor="hand2",
                  command=lambda idx=i: self._delete(idx))
        _bit_del_btn.pack(side="right", padx=4)
        add_tooltip(_bit_del_btn, "Delete this bit")

        self._rows.append({
            "frame": row, "done_var": done_var, "idx": i})

    # ── Actions ───────────────────────────────────────────────────

    def _add_new(self):
        text = self._entry_var.get().strip()
        if not text or text == "Type a premise or idea…":
            self._entry.focus_set()
            return
        ts  = datetime.now().strftime("%Y-%m-%d %H:%M")
        bit = {"title": text, "content": "", "done": False, "ts": ts}
        self._bits().append(bit)
        self.cfg.save()
        self._entry_var.set("")
        self._entry.configure(fg=C["text_dim"])
        self._populate()
        self._write_txt()
        # Scroll to bottom
        try:
            self._scroll._parent_canvas.yview_moveto(1.0)
        except Exception as e:
            log.warning("ui_right_panel.py:_add_new: %s", e)
            pass

    def _toggle_done(self, idx: int, var: ctk.BooleanVar):
        bits = self._bits()
        if idx < len(bits):
            bits[idx]["done"] = var.get()
            self.cfg.save()
            self._populate()
            self._write_txt()

    def _delete(self, idx: int):
        from tkinter import messagebox
        bits = self._bits()
        if idx >= len(bits):
            return
        name = bits[idx].get("title", f"Bit {idx+1}")
        if messagebox.askyesno("Delete",
                               f'Delete "{name[:40]}"?'):
            bits.pop(idx)
            self.cfg.save()
            self._populate()
            self._write_txt()

    def _reset_all(self):
        from tkinter import messagebox
        if messagebox.askyesno("Reset Done",
                               "Clear all Done marks?"):
            for bit in self._bits():
                bit["done"] = False
            self.cfg.save()
            self._populate()
            self._write_txt()

    def _open_file(self):
        import os
        self._write_txt()   # ensure file is current
        try:
            os.startfile(str(self._bits_path))
        except Exception as e:
            log.warning("ui_right_panel.py:_open_file: %s", e)
            from tkinter import messagebox
            messagebox.showinfo("Bits File",
                                f"Saved to:\n{self._bits_path}")

    # ── Text file ────────────────────────────────────────────────

    def _write_txt(self):
        """Write all premises to bits.txt for safe keeping."""
        try:
            self._bits_path.parent.mkdir(parents=True, exist_ok=True)
            lines = ["Broadcast Backpack — Bits Board",
                     f"Last updated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                     "=" * 50, ""]
            for bit in self._bits():
                done  = bit.get("done", False)
                ts    = bit.get("ts", "")
                title = bit.get("title", "")
                status = "[DONE] " if done else "[ ]    "
                lines.append(f"{status}{title}")
                if ts:
                    lines.append(f"       Added: {ts}")
                lines.append("")
            self._bits_path.write_text(
                "\n".join(lines), encoding="utf-8")
        except Exception as e:
            log.warning(f"Bits file write failed: {e}")



# ═══════════════════════════════════════════════════════════════
# QUICK COPY SNIPPETS
# ═══════════════════════════════════════════════════════════════

class SnippetsSection(ctk.CTkFrame):
    def __init__(self, parent, cfg):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=0)
        self.cfg = cfg
        self._build()

    def _build(self):
        _section_hdr(self, "📎", "Quick Copy")
        hdr2 = tk.Frame(self, bg=C["bg2"])
        hdr2.pack(fill="x", padx=4, pady=(0, 2))
        tk.Button(hdr2, text="+ Add",
                  bg=C["btn"], fg=C["text_dim"],
                  activebackground=C["btn_hover"],
                  relief="flat", bd=0, padx=8,
                  font=("Segoe UI", 11), cursor="hand2",
                  command=self._add).pack(side="right", padx=2, pady=1)

        self._scroll = ctk.CTkScrollableFrame(self, fg_color="transparent",
                                               height=90)
        self._scroll.pack(fill="x", padx=2, pady=(0, 4))
        self._populate()

    def _populate(self):
        for w in self._scroll.winfo_children():
            w.destroy()
        for i, s in enumerate(self.cfg.config.get("snippets", [])):
            row = tk.Frame(self._scroll, bg=C["bg2"])
            row.pack(fill="x", pady=1)
            _snip_btn = tk.Button(row, text=s["label"], anchor="w",
                      bg=C["btn"], fg=C["text"],
                      activebackground=C["btn_hover"],
                      relief="flat", bd=0, padx=8, pady=3,
                      font=("Segoe UI", 11), cursor="hand2",
                      command=lambda t=s["text"]: self._copy(t))
            _snip_btn.pack(side="left", fill="x", expand=True, padx=(0,2))
            add_tooltip(_snip_btn, "Click to copy to clipboard")
            _snip_edit_btn = tk.Button(row, text="✏", width=3,
                      bg=C["btn"], fg=C["text_dim"],
                      activebackground=C["btn_hover"],
                      relief="flat", bd=0,
                      font=("Segoe UI", 11), cursor="hand2",
                      command=lambda idx=i: self._edit(idx))
            _snip_edit_btn.pack(side="left", padx=1)
            add_tooltip(_snip_edit_btn, "Edit this snippet")
            _snip_del_btn = tk.Button(row, text="🗑", width=3,
                      bg=C["btn"], fg=C["text_dim"],
                      activebackground=C["btn_hover"],
                      relief="flat", bd=0,
                      font=("Segoe UI", 11), cursor="hand2",
                      command=lambda idx=i: self._delete(idx))
            _snip_del_btn.pack(side="left", padx=1)
            add_tooltip(_snip_del_btn, "Delete this snippet")

    def _copy(self, text: str):
        try:
            import pyperclip
            pyperclip.copy(text)
        except Exception as e:
            log.warning("ui_right_panel.py:_copy: %s", e)
            self.clipboard_clear()
            self.clipboard_append(text)

    def _add(self): self._editor(None)
    def _edit(self, i): self._editor(i)

    def _editor(self, idx):
        import customtkinter as _ctk
        w = _ctk.CTkToplevel(self)
        w.title("Quick Copy Snippet")
        w.geometry("360x200")
        w.configure(fg_color=C["bg2"])
        w.grab_set()
        _ctk.CTkLabel(w, text="Label:", font=_ctk.CTkFont("Segoe UI", 12)).pack(pady=(14,0))
        le = _ctk.CTkEntry(w, width=310, font=_ctk.CTkFont("Segoe UI", 12))
        le.pack(pady=4)
        _ctk.CTkLabel(w, text="Text:", font=_ctk.CTkFont("Segoe UI", 12)).pack()
        te = _ctk.CTkEntry(w, width=310, font=_ctk.CTkFont("Segoe UI", 12))
        te.pack(pady=4)
        if idx is not None:
            s = self.cfg.config["snippets"][idx]
            le.insert(0, s["label"]); te.insert(0, s["text"])
        def save():
            l, t = le.get().strip(), te.get().strip()
            if l and t:
                sn = {"label": l, "text": t}
                if idx is not None:
                    self.cfg.config["snippets"][idx] = sn
                else:
                    self.cfg.config.setdefault("snippets", []).append(sn)
                self.cfg.save(); self._populate(); w.destroy()
        _ctk.CTkButton(w, text="Save", fg_color=C["blue_mid"],
                       font=_ctk.CTkFont("Segoe UI", 12),
                       command=save).pack(pady=8)

    def _delete(self, idx):
        from tkinter import messagebox
        if messagebox.askyesno("Delete", "Remove this snippet?"):
            self.cfg.config.get("snippets", []).pop(idx)
            self.cfg.save(); self._populate()



# ═══════════════════════════════════════════════════════════════
# PRE-SHOW CHECKLIST SECTION
# ═══════════════════════════════════════════════════════════════

class PreShowChecklistSection(ctk.CTkFrame):
    """Configurable go-live readiness checklist."""

    def __init__(self, parent, cfg, on_ready_change=None):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=0)
        self.cfg             = cfg
        self.on_ready_change = on_ready_change
        self._vars           = []
        _section_hdr(self, "✅", "Pre-Show Checklist")
        self._build()

    def _build(self):
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=8, pady=(4, 2))
        ctk.CTkButton(hdr, text="Reset All", width=72, height=22,
                      corner_radius=4, fg_color=C["btn"],
                      font=ctk.CTkFont("Segoe UI", 11),
                      command=self._reset_all).pack(side="right")
        ctk.CTkButton(hdr, text="Edit", width=44, height=22,
                      corner_radius=4, fg_color=C["btn"],
                      font=ctk.CTkFont("Segoe UI", 11),
                      command=self._edit).pack(side="right", padx=(0, 3))

        self._items_frame = ctk.CTkScrollableFrame(
            self, fg_color="transparent", height=220)
        self._items_frame.pack(fill="x", padx=6, pady=(0, 4))

        self._status_lbl = ctk.CTkLabel(
            self, text="",
            font=ctk.CTkFont("Segoe UI", 11),
            text_color=C["text_dim"])
        self._status_lbl.pack(pady=(0, 6))

        self._refresh_items()

    def _refresh_items(self):
        for w in self._items_frame.winfo_children():
            w.destroy()
        self._vars = []
        for i, item in enumerate(self.cfg.config.get("checklist", [])):
            var = ctk.BooleanVar(value=item.get("done", False))
            var.trace_add("write",
                          lambda *_, idx=i, v=var: self._on_check(idx, v))
            row = ctk.CTkFrame(self._items_frame, fg_color="transparent")
            row.pack(fill="x", pady=2)
            ctk.CTkCheckBox(
                row,
                text=item.get("label", f"Item {i+1}"),
                variable=var,
                font=ctk.CTkFont("Segoe UI", 11),
                fg_color=C["green"],
                hover_color=C["green_dim"],
                checkmark_color=C["bg"],
                text_color=C["text"]).pack(side="left", padx=8)
            self._vars.append(var)
        self._update_status()

    def _on_check(self, idx, var):
        items = self.cfg.config.get("checklist", [])
        if idx < len(items):
            items[idx]["done"] = var.get()
        self._update_status()
        if self.on_ready_change:
            self.on_ready_change(self.all_done())

    def _update_status(self):
        total = len(self._vars)
        done  = sum(1 for v in self._vars if v.get())
        if total == 0:
            self._status_lbl.configure(text="")
            return
        if done == total:
            self._status_lbl.configure(
                text="✅  All clear — ready to go live!",
                text_color=C["green"])
        else:
            self._status_lbl.configure(
                text=f"{done} / {total} complete",
                text_color=C["amber"])

    def all_done(self) -> bool:
        return all(v.get() for v in self._vars)

    def _reset_all(self):
        for v in self._vars:
            v.set(False)
        for item in self.cfg.config.get("checklist", []):
            item["done"] = False

    def _edit(self):
        _ChecklistEditDialog(self, self.cfg,
                             on_save=self._refresh_items)


class _ChecklistEditDialog(ctk.CTkToplevel):
    def __init__(self, parent, cfg, on_save=None):
        super().__init__(parent)
        self.cfg     = cfg
        self.on_save = on_save
        self.title("✅  Edit Checklist")
        self.geometry("360x440")
        self.configure(fg_color=C["bg2"])
        self.grab_set()
        self._entries = []
        self._build()

    def _build(self):
        ctk.CTkLabel(self, text="Pre-Show Checklist Items",
                     font=ctk.CTkFont("Segoe UI", 12, "bold"),
                     text_color=C["amber"]).pack(pady=(12, 6))
        self._frame = ctk.CTkScrollableFrame(self, fg_color=C["surface"])
        self._frame.pack(fill="both", expand=True, padx=12, pady=4)
        for item in self.cfg.config.get("checklist", []):
            self._add_row(item.get("label", ""))
        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.pack(pady=8)
        ctk.CTkButton(btn_row, text="+ Add", width=80, height=28,
                      fg_color=C["btn"],
                      font=ctk.CTkFont("Segoe UI", 11),
                      command=lambda: self._add_row("")).pack(
            side="left", padx=4)
        ctk.CTkButton(btn_row, text="💾 Save", width=80, height=28,
                      fg_color=C["blue_mid"],
                      font=ctk.CTkFont("Segoe UI", 11, "bold"),
                      command=self._save).pack(side="left", padx=4)
        ctk.CTkButton(btn_row, text="Cancel", width=70, height=28,
                      fg_color=C["surface"],
                      font=ctk.CTkFont("Segoe UI", 11),
                      command=self.destroy).pack(side="left", padx=4)

    def _add_row(self, text=""):
        row = ctk.CTkFrame(self._frame, fg_color="transparent")
        row.pack(fill="x", pady=2)
        e = ctk.CTkEntry(row, width=260,
                         font=ctk.CTkFont("Segoe UI", 11))
        e.insert(0, text)
        e.pack(side="left", padx=4)
        _cl_del_btn = ctk.CTkButton(row, text="✕", width=26, height=26,
                      fg_color=C["red_dim"],
                      font=ctk.CTkFont("Segoe UI", 11),
                      command=lambda r=row: r.destroy())
        _cl_del_btn.pack(side="left")
        add_tooltip(_cl_del_btn, "Remove this checklist item")
        self._entries.append(e)

    def _save(self):
        items = []
        for e in self._entries:
            try:
                val = e.get().strip()
                if val:
                    items.append({"label": val, "done": False})
            except Exception as e:
                log.warning("ui_right_panel.py:_save: %s", e)
                pass  # entry was destroyed via ✕ button
        self.cfg.config["checklist"] = items
        self.cfg.save()
        if self.on_save:
            self.on_save()
        self.destroy()


# ═══════════════════════════════════════════════════════════════
# RIGHT PANEL  — tabbed: ✅ Pre-Show | 📋 Show
# ═══════════════════════════════════════════════════════════════

class MixerSection(ctk.CTkFrame):
    """4-channel mixer: MIC / BOARD / QUEUE / BCAST"""

    STRIP_W = 72
    VU_H    = 160
    VU_W    = 18
    BARS    = 20

    def __init__(self, parent, cfg, audio, mic, app=None):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=0)
        self.cfg   = cfg
        self.audio = audio
        self.mic   = mic
        self.app   = app
        self._mic_proc = getattr(app, "mic_processor", None) if app else None
        self._strips = {}
        self._build()
        self._tick()

    def _build(self):
        import math as _math
        self._math = _math

        hdr = tk.Frame(self, bg=C["elevated"], height=22)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        tk.Label(hdr, text="🎚  MIXER", bg=C["elevated"],
                 fg=C["text_dim"],
                 font=("Segoe UI", 9, "bold")).pack(
                     side="left", padx=8, pady=3)

        learn_row = ctk.CTkFrame(self, fg_color="transparent")
        learn_row.pack(fill="x", padx=8, pady=(6, 0))
        on = bool(getattr(self.app, "midi_learn_mode", False)) if self.app else False
        self.midi_learn_btn = ctk.CTkButton(
            learn_row,
            text="🎹 MIDI Learn: ON" if on else "🎹 MIDI Learn: OFF",
            height=26, corner_radius=5,
            fg_color=C["amber"] if on else C["btn"],
            text_color=C["bg"] if on else C["text"],
            hover_color=C["btn_hover"],
            font=ctk.CTkFont("Segoe UI", 10, "bold"),
            command=self._on_toggle_midi_learn)
        self.midi_learn_btn.pack(fill="x")

        strips_row = tk.Frame(self, bg=C["bg2"])
        strips_row.pack(fill="both", expand=True, padx=8, pady=(6, 4))

        self._make_strip(strips_row, "MIC",   "Mic")
        self._make_strip(strips_row, "QUEUE", "Queue")
        self._make_strip(strips_row, "BOARD", "Board")
        self._make_strip(strips_row, "BCAST", "Broadcast")

        dev_row = ctk.CTkFrame(self, fg_color="transparent")
        dev_row.pack(fill="x", padx=8, pady=(0, 6))
        ctk.CTkLabel(dev_row, text="Broadcast device:",
                     font=ctk.CTkFont("Segoe UI", 10),
                     text_color=C["text_dim"]).pack(side="left", padx=(0, 4))

        devices = ["— select device —"]
        try:
            for _idx, name in self.audio.get_input_devices():
                if name != "Default (System)" and name not in devices:
                    devices.append(name)
        except Exception as e:
            log.warning("MixerSection bcast device list: %s", e)

        NO_DEVICE = "— select device —"
        saved = self.cfg.config.get("mixer_broadcast_device", "")
        display = (saved if saved and saved not in
                   ("Default (System)", "", NO_DEVICE)
                   and saved in devices else NO_DEVICE)

        self._bcast_dev_var = tk.StringVar(value=display)
        ctk.CTkOptionMenu(
            dev_row, values=devices,
            variable=self._bcast_dev_var,
            width=160, height=22,
            font=ctk.CTkFont("Segoe UI", 10),
            dropdown_font=ctk.CTkFont("Segoe UI", 10),
            fg_color=C["btn"], button_color=C["btn"],
            button_hover_color=C["btn_hover"],
            dropdown_fg_color=C["surface"],
            dropdown_hover_color=C["elevated"],
            command=self._on_bcast_device_change
        ).pack(side="left")

        if display != NO_DEVICE:
            try:
                self.audio.start_broadcast_vu_monitor(display)
            except Exception as e:
                log.warning("MixerSection._build bcast: %s", e)

        self._build_mic_processing_panel()

    def _build_mic_processing_panel(self):
        """Compressor presets, on/off, output device, and a live
        gain-reduction meter for the real-time mic processing chain."""
        panel = ctk.CTkFrame(self, fg_color=C["surface"], corner_radius=6)
        panel.pack(fill="x", padx=8, pady=(0, 8))

        hdr = tk.Frame(panel, bg=C["surface"])
        hdr.pack(fill="x", padx=8, pady=(6, 2))
        tk.Label(hdr, text="🎙 MIC PROCESSING", bg=C["surface"],
                 fg=C["text_dim"],
                 font=("Segoe UI", 9, "bold")).pack(side="left")

        mp_cfg  = self.cfg.config.get("mic_processing", {})
        enabled = bool(mp_cfg.get("enabled", False))
        self._proc_enabled_var = tk.BooleanVar(value=enabled)
        ctk.CTkSwitch(hdr, text="On", variable=self._proc_enabled_var,
                      width=36, font=ctk.CTkFont("Segoe UI", 9),
                      command=self._on_toggle_processing
                      ).pack(side="right")

        # ── Preset buttons ──────────────────────────────────────────
        preset_row = ctk.CTkFrame(panel, fg_color="transparent")
        preset_row.pack(fill="x", padx=8, pady=(2, 4))
        cur_preset = mp_cfg.get("preset", "broadcast")
        self._preset_btns = {}
        for key in ("gentle", "broadcast", "aggressive"):
            b = ctk.CTkButton(
                preset_row, text=key.capitalize(), width=74, height=24,
                corner_radius=5,
                fg_color=C["blue_mid"] if key == cur_preset else C["btn"],
                text_color=(C["text_hi"] if key == cur_preset
                           else C["text_dim"]),
                hover_color=C["blue"],
                font=ctk.CTkFont("Segoe UI", 10),
                command=lambda k=key: self._on_preset_click(k))
            b.pack(side="left", padx=(0, 4))
            self._preset_btns[key] = b

        self._custom_lbl = ctk.CTkLabel(
            preset_row, text="(Custom)" if cur_preset == "custom" else "",
            font=ctk.CTkFont("Segoe UI", 10, slant="italic"),
            text_color=C["amber"])
        self._custom_lbl.pack(side="left", padx=(4, 0))

        ctk.CTkButton(
            preset_row, text="⚙ Advanced...", width=90, height=24,
            corner_radius=5, fg_color=C["btn"], hover_color=C["btn_hover"],
            font=ctk.CTkFont("Segoe UI", 10),
            command=self._open_advanced_mic_dialog
        ).pack(side="right")

        # ── Output device — now configured in Settings → Audio,
        #    alongside the other 3 device roles, so it's not split
        #    across two different tabs. This just shows where it's
        #    currently pointed and links straight there.
        dev_row2 = ctk.CTkFrame(panel, fg_color="transparent")
        dev_row2.pack(fill="x", padx=8, pady=(0, 4))
        saved_out = mp_cfg.get("output_device", "")
        self._proc_out_status_lbl = ctk.CTkLabel(
            dev_row2, text=f"Output: {saved_out or '(not set)'}",
            font=ctk.CTkFont("Segoe UI", 9),
            text_color=C["text_dim"] if saved_out else C["amber_hi"])
        self._proc_out_status_lbl.pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            dev_row2, text="⚙ Change in Settings → Audio",
            width=170, height=20, corner_radius=4,
            fg_color="transparent", hover_color=C["btn_hover"],
            font=ctk.CTkFont("Segoe UI", 9),
            command=lambda: self.app.open_settings(tab="Audio")
                     if self.app else None
        ).pack(side="left")

        # ── Quick Test + A/B compare ────────────────────────────────
        # Quick Test starts a TEMPORARY session straight to your normal
        # speakers/headphones — no virtual cable, no Voicemeeter, no
        # config changes at all — so you can dial in the gate/
        # compressor by ear alone. A/B lets you flip between raw and
        # processed while listening, so you actually hear what each
        # setting does instead of guessing.
        test_row = ctk.CTkFrame(panel, fg_color="transparent")
        test_row.pack(fill="x", padx=8, pady=(2, 4))
        self._quick_test_active = False
        self._quick_test_btn = ctk.CTkButton(
            test_row, text="🎧 Quick Test (my speakers)",
            width=170, height=24, corner_radius=5,
            fg_color=C["blue_mid"], hover_color=lighten(C["blue_mid"], 1.2),
            font=ctk.CTkFont("Segoe UI", 10, "bold"),
            command=self._toggle_quick_test)
        self._quick_test_btn.pack(side="left", padx=(0, 8))

        self._ab_var = tk.BooleanVar(value=False)
        self._ab_switch = ctk.CTkSwitch(
            test_row, text="Hear RAW (unprocessed)",
            variable=self._ab_var, command=self._on_ab_toggle,
            font=ctk.CTkFont("Segoe UI", 9), state="disabled")
        self._ab_switch.pack(side="left")

        # ── Gain-reduction meter ─────────────────────────────────────
        gr_row = ctk.CTkFrame(panel, fg_color="transparent")
        gr_row.pack(fill="x", padx=8, pady=(2, 6))
        tk.Label(gr_row, text="GR", bg=C["surface"], fg=C["text_dim"],
                 font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 4))
        self._gr_canvas = tk.Canvas(gr_row, width=150, height=12,
                                    bg=C["bg"], highlightthickness=0)
        self._gr_canvas.pack(side="left", fill="x", expand=True)
        self._gr_bar = self._gr_canvas.create_rectangle(
            0, 0, 0, 12, fill=C["amber_hi"], outline="")
        self._gr_lbl = tk.Label(gr_row, text="0.0 dB", bg=C["surface"],
                                fg=C["text_dim"], font=("Courier New", 9),
                                width=7, anchor="e")
        self._gr_lbl.pack(side="left", padx=(4, 0))

        self._proc_status_lbl = tk.Label(
            panel, text="", bg=C["surface"], fg=C["text_dim"],
            font=("Segoe UI", 8), anchor="w", justify="left",
            wraplength=260)
        self._proc_status_lbl.pack(fill="x", padx=8, pady=(0, 6))
        self._refresh_proc_status()

    def _on_toggle_midi_learn(self):
        if self.app is None or not hasattr(self.app, "toggle_midi_learn_mode"):
            return
        self.app.toggle_midi_learn_mode()
        self.set_midi_learn_indicator(getattr(self.app, "midi_learn_mode", False))

    def set_midi_learn_indicator(self, on: bool):
        try:
            self.midi_learn_btn.configure(
                text="🎹 MIDI Learn: ON" if on else "🎹 MIDI Learn: OFF",
                fg_color=C["amber"] if on else C["btn"],
                text_color=C["bg"] if on else C["text"])
        except Exception as e:
            log.warning("ui_right_panel.py:set_midi_learn_indicator: %s", e)

    def _toggle_quick_test(self):
        if self._mic_proc is None:
            return
        if not self._quick_test_active:
            # Safety: if processing is already running, it might be
            # feeding a live broadcast right now — starting Quick Test
            # would redirect it to speakers, silencing wherever it's
            # currently going. Confirm first instead of doing that
            # silently.
            if self._mic_proc.is_running:
                is_live = bool(self.app and getattr(self.app, "_live", False))
                proceed = messagebox.askyesno(
                    "Quick Test",
                    ("You're currently LIVE, and " if is_live else "") +
                    "Mic processing is already running. Quick Test will "
                    "temporarily redirect it to your speakers, silencing "
                    "it from wherever it's currently going, until you "
                    "stop the test. Continue?")
                if not proceed:
                    return
            self._pre_test_enabled = self.cfg.config.get(
                "mic_processing", {}).get("enabled", False)
            input_dev = self.cfg.config.get(
                "mic_input_device", "Default (System)")
            default_out = self._mic_proc.get_default_output_name()
            if not default_out:
                _notify(self, "Couldn't find your default speakers/"
                              "headphones.", "error")
                return
            ok = self._mic_proc.start(input_dev, default_out)
            if not ok:
                _notify(self, f"Quick Test failed: "
                              f"{self._mic_proc.last_error}", "error")
                return
            self._quick_test_active = True
            self._quick_test_btn.configure(text="⏹ Stop Quick Test",
                                           fg_color=C["red_dim"])
            self._ab_switch.configure(state="normal")
            self._ab_var.set(False)
            self._mic_proc.set_bypass(False)
        else:
            self._mic_proc.stop()
            self._quick_test_active = False
            self._quick_test_btn.configure(
                text="🎧 Quick Test (my speakers)", fg_color=C["blue_mid"])
            self._ab_switch.configure(state="disabled")
            self._ab_var.set(False)
            # Restore whatever was actually configured to run, if
            # anything — Quick Test shouldn't leave real processing off
            # just because you tried the test.
            if getattr(self, "_pre_test_enabled", False) and self.app is not None:
                self.app.set_mic_processing_enabled(True)
        self._refresh_proc_status()

    def _on_ab_toggle(self):
        if self._mic_proc is not None:
            self._mic_proc.set_bypass(bool(self._ab_var.get()))

    def _on_toggle_processing(self):
        enabled = bool(self._proc_enabled_var.get())
        if self.app is not None:
            self.app.set_mic_processing_enabled(enabled)
        else:
            mp_cfg = self.cfg.config.setdefault("mic_processing", {})
            mp_cfg["enabled"] = enabled
            self.cfg.save()
        self._refresh_proc_status()

    def _open_advanced_mic_dialog(self):
        if self._mic_proc is None:
            _notify(self, "Mic processing engine not available.", "error")
            return
        mp = self._mic_proc

        dlg = ctk.CTkToplevel(self)
        dlg.title("Advanced Mic Processing")
        dlg.geometry("440x640")
        dlg.minsize(400, 320)
        dlg.resizable(True, True)
        dlg.transient(self.winfo_toplevel())
        dlg.configure(fg_color=C["bg"])
        dlg.grab_set()

        # Reserve the footer first — same fix as the Settings window
        # and Button Configuration dialog needed earlier: a tall
        # scrollable body packed first can squeeze the button row to
        # nothing in a fixed-size window.
        footer = ctk.CTkFrame(dlg, fg_color="transparent")
        footer.pack(side="bottom", fill="x", pady=(6, 10))

        body = ctk.CTkScrollableFrame(dlg, fg_color="transparent")
        body.pack(side="top", fill="both", expand=True, padx=4, pady=(4, 0))

        ctk.CTkLabel(body, text="🎛  Advanced Mic Processing",
                    font=ctk.CTkFont("Segoe UI", 13, "bold"),
                    text_color=C["amber"]).pack(pady=(10, 2))
        ctk.CTkLabel(
            body, text="Full manual control over each stage. Moving any "
                       "slider switches to Custom automatically, starting "
                       "from whatever preset was active.",
            font=ctk.CTkFont("Segoe UI", 10), text_color=C["text_dim"],
            wraplength=380, justify="center").pack(pady=(0, 8))

        # Preset row (same buttons/behavior as the Mixer tab, mirrored
        # here for convenience)
        preset_row = ctk.CTkFrame(body, fg_color="transparent")
        preset_row.pack(pady=(0, 10))
        dlg_preset_btns = {}

        def _dlg_preset_click(key):
            self._on_preset_click(key)
            _refresh_all_sliders()

        for key in ("gentle", "broadcast", "aggressive"):
            b = ctk.CTkButton(
                preset_row, text=key.capitalize(), width=90, height=26,
                corner_radius=5,
                fg_color=C["blue_mid"] if key == mp.get_preset() else C["btn"],
                text_color=(C["text_hi"] if key == mp.get_preset()
                           else C["text_dim"]),
                hover_color=C["blue"], font=ctk.CTkFont("Segoe UI", 10),
                command=lambda k=key: _dlg_preset_click(k))
            b.pack(side="left", padx=3)
            dlg_preset_btns[key] = b

        slider_vars = {}

        def _make_param_row(parent, key, label, lo, hi, unit):
            row = ctk.CTkFrame(parent, fg_color="transparent")
            row.pack(fill="x", padx=16, pady=3)
            ctk.CTkLabel(row, text=label, width=80,
                        font=ctk.CTkFont("Segoe UI", 10),
                        text_color=C["text_dim"], anchor="w").pack(side="left")
            val_lbl = ctk.CTkLabel(
                row, text="", width=70, font=ctk.CTkFont("Courier New", 10),
                text_color=C["text_hi"])
            slider = ctk.CTkSlider(
                row, from_=lo, to=hi,
                command=lambda v, k=key, vl=val_lbl, u=unit:
                    _on_slide(k, v, vl, u))
            slider.pack(side="left", fill="x", expand=True, padx=6)
            val_lbl.pack(side="left")
            slider_vars[key] = (slider, val_lbl, unit)

        def _fmt(v, unit):
            if unit == "x":
                return f"{v:.1f}x"
            if unit == "dB":
                return f"{v:+.1f}dB"
            return f"{v:.1f}{unit}"

        def _on_slide(key, v, val_lbl, unit):
            val_lbl.configure(text=_fmt(v, unit))
            mp.set_param(key, v)
            if mp.get_preset() == "custom":
                for k, b in dlg_preset_btns.items():
                    b.configure(fg_color=C["btn"], text_color=C["text_dim"])
                if hasattr(self, "_preset_btns"):
                    for k, b in self._preset_btns.items():
                        b.configure(fg_color=C["btn"], text_color=C["text_dim"])
                if hasattr(self, "_custom_lbl"):
                    self._custom_lbl.configure(text="(Custom)")

        def _refresh_all_sliders():
            for key, (slider, val_lbl, unit) in slider_vars.items():
                v = mp.get_param(key)
                slider.set(v)
                val_lbl.configure(text=_fmt(v, unit))
            for k, b in dlg_preset_btns.items():
                active = (k == mp.get_preset())
                b.configure(fg_color=C["blue_mid"] if active else C["btn"],
                           text_color=C["text_hi"] if active else C["text_dim"])

        sections = {}
        for key, label, lo, hi, unit, section in mp.PARAM_SPECS:
            if section not in sections:
                ctk.CTkLabel(
                    body, text=section, font=ctk.CTkFont("Segoe UI", 10, "bold"),
                    text_color=C["green"]).pack(anchor="w", padx=12, pady=(10, 2))
                sections[section] = True
            _make_param_row(body, key, label, lo, hi, unit)

        _refresh_all_sliders()

        def _close():
            mp.save_custom_params()
            dlg.destroy()

        ctk.CTkButton(
            footer, text="Done", width=100, height=28,
            fg_color=C["green"], hover_color=lighten(C["green"], 1.15),
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=_close).pack()

        dlg.protocol("WM_DELETE_WINDOW", _close)
        dlg.focus_set()

    def _on_preset_click(self, key):
        mp_cfg = self.cfg.config.setdefault("mic_processing", {})
        mp_cfg["preset"] = key
        self.cfg.save()
        for k, b in self._preset_btns.items():
            b.configure(
                fg_color=C["blue_mid"] if k == key else C["btn"],
                text_color=C["text_hi"] if k == key else C["text_dim"])
        if hasattr(self, "_custom_lbl"):
            self._custom_lbl.configure(text="")
        if self._mic_proc is not None:
            self._mic_proc.set_preset(key)

    def _on_proc_output_change(self, choice):
        NO_DEV = "— select device —"
        mp_cfg = self.cfg.config.setdefault("mic_processing", {})
        mp_cfg["output_device"] = "" if choice == NO_DEV else choice
        self.cfg.save()
        # If processing is already running, restart it with the new
        # output device rather than leaving it pointed at the old one.
        if (self.app is not None and self._mic_proc is not None
                and self._mic_proc.is_running):
            self.app.set_mic_processing_enabled(True)
        self._refresh_proc_status()

    def _refresh_proc_status(self):
        mp = self._mic_proc
        if hasattr(self, "_proc_out_status_lbl"):
            saved_out = self.cfg.config.get("mic_processing", {}).get(
                "output_device", "")
            self._proc_out_status_lbl.configure(
                text=f"Output: {saved_out or '(not set)'}",
                text_color=C["text_dim"] if saved_out else C["amber_hi"])
        if not hasattr(self, "_proc_status_lbl"):
            return
        if mp is None:
            self._proc_status_lbl.configure(
                text="Mic processing engine not available.")
            return
        if getattr(self, "_quick_test_active", False) and mp.is_running:
            self._proc_status_lbl.configure(
                text="🎧 Quick Test running — feeding your speakers.")
        elif not self.cfg.config.get("mic_processing", {}).get("enabled", False):
            self._proc_status_lbl.configure(
                text="Off — raw mic signal is unaffected.")
        elif mp.is_running:
            self._proc_status_lbl.configure(
                text="Running — feeding the selected output device.")
        elif mp.last_error:
            self._proc_status_lbl.configure(text=f"⚠ {mp.last_error}")
        else:
            self._proc_status_lbl.configure(text="Starting…")

    def _make_strip(self, parent, key, label):
        col = tk.Frame(parent, bg=C["bg2"])
        col.pack(side="left", fill="y", padx=(0, 6))
        tk.Label(col, text=label, bg=C["bg2"], fg=C["text_dim"],
                 font=("Segoe UI", 8, "bold"),
                 wraplength=self.STRIP_W).pack(anchor="center")
        canvas = tk.Canvas(col, width=self.VU_W, height=self.VU_H,
                           bg=C["bg"], highlightthickness=0)
        canvas.pack(pady=(2, 4))
        bh = self.VU_H // self.BARS - 1
        colours = ([C["red"]] * 2 + [C["amber_hi"]] * 3
                   + [C["green"]] * (self.BARS - 5))
        rects = []
        for i in range(self.BARS):
            y0 = i * (bh + 1)
            r  = canvas.create_rectangle(1, y0, self.VU_W-1, y0+bh,
                                         fill=C["surface"], outline="")
            rects.append((r, colours[i]))
        peak_rect = canvas.create_rectangle(0, 0, 0, 0,
                                            fill=C["amber_hi"], outline="")
        db_lbl = tk.Label(col, text="–∞", bg=C["bg2"], fg=C["text_dim"],
                          font=("Courier New", 9), width=6, anchor="center")
        db_lbl.pack()
        self._strips[key] = {
            "canvas": canvas, "rects": rects,
            "peak_rect": peak_rect, "db_lbl": db_lbl,
            "peak": 0, "ptimer": 0, "level": 0.0,
        }
        self._make_controls(col, key)

    SLIDER_LEN = 90   # vertical slider length (was width when horizontal)
    SLIDER_W   = 16   # vertical slider thickness

    def _make_controls(self, parent, key):
        S9 = ("Segoe UI", 9)
        if key == "MIC":
            tk.Label(parent, text="GAIN", bg=C["bg2"],
                     fg=C["text_dim"], font=S9).pack()
            var = ctk.DoubleVar(value=self.mic.get_gain())
            lbl = tk.Label(parent, text=f"{self.mic.get_gain()*100:.0f}%",
                           bg=C["bg2"], fg=C["text_dim"], font=S9,
                           width=5, anchor="center")
            lbl.pack()
            # Kept in sync with external changes (e.g. a MIDI fader
            # mapped to Mic Gain) via the periodic check in _tick().
            self._gain_var = var
            self._gain_lbl = lbl
            ctk.CTkSlider(parent, from_=0.0, to=1.0, variable=var,
                          orientation="vertical",
                          width=self.SLIDER_W, height=self.SLIDER_LEN,
                          command=lambda v: (self.mic.set_gain(float(v)),
                                            lbl.configure(
                                                text=f"{float(v)*100:.0f}%"))
                          ).pack(pady=(2, 4))
        elif key == "BOARD":
            tk.Label(parent, text="VOL", bg=C["bg2"],
                     fg=C["text_dim"], font=S9).pack()
            cur = float(self.cfg.config.get("board_volume", 1.0))
            var = ctk.DoubleVar(value=cur)
            lbl = tk.Label(parent, text=f"{int(cur*100)}%",
                           bg=C["bg2"], fg=C["text_dim"], font=S9,
                           width=5, anchor="center")
            lbl.pack()
            # Kept in sync with the quick fade-toggle button on the
            # Soundboard tab (which also drives board_volume) via the
            # periodic check in _tick().
            self._board_vol_var = var
            self._board_vol_lbl = lbl
            ctk.CTkSlider(parent, from_=0.0, to=1.0, variable=var,
                          orientation="vertical",
                          width=self.SLIDER_W, height=self.SLIDER_LEN,
                          command=lambda v: self._set_board_volume(
                              float(v), lbl)).pack(pady=(2, 4))
        elif key == "QUEUE":
            tk.Label(parent, text="VOL", bg=C["bg2"],
                     fg=C["text_dim"], font=S9).pack()
            cur = float(self.cfg.config.get("queue_volume", 1.0))
            var = ctk.DoubleVar(value=cur)
            lbl = tk.Label(parent, text=f"{int(cur*100)}%",
                           bg=C["bg2"], fg=C["text_dim"], font=S9,
                           width=5, anchor="center")
            lbl.pack()
            # Kept in sync with external changes (e.g. a MIDI fader
            # mapped to Queue Volume) via the periodic check in _tick().
            self._queue_vol_var = var
            self._queue_vol_lbl = lbl
            ctk.CTkSlider(parent, from_=0.0, to=1.0, variable=var,
                          orientation="vertical",
                          width=self.SLIDER_W, height=self.SLIDER_LEN,
                          command=lambda v: self._set_queue_vol(
                              float(v), lbl)).pack(pady=(2, 4))
        elif key == "BCAST":
            tk.Label(parent, text="READ\nONLY", bg=C["bg2"],
                     fg=C["text_dim"], font=S9, justify="center").pack()

    def _debounced_cfg_save(self):
        """Coalesce rapid config writes (e.g. slider drags) into a single
        disk save ~400ms after the last change, instead of a synchronous
        JSON dump on every mouse-move tick."""
        existing = getattr(self, "_cfg_save_after_id", None)
        if existing is not None:
            try:
                self.after_cancel(existing)
            except Exception:
                pass
        self._cfg_save_after_id = self.after(400, self.cfg.save)

    def _set_board_volume(self, v, lbl):
        try:
            self.audio.set_board_volume(v)
            self.cfg.config["board_volume"] = v
            self._debounced_cfg_save()
            lbl.configure(text=f"{int(v*100)}%")
        except Exception as e:
            log.warning("MixerSection._set_board_volume: %s", e)

    def _set_queue_vol(self, v, lbl):
        try:
            self.audio.set_queue_volume(v)
            self.cfg.config["queue_volume"] = v
            self._debounced_cfg_save()
            lbl.configure(text=f"{int(v*100)}%")
        except Exception as e:
            log.warning("MixerSection._set_queue_vol: %s", e)

    def _on_bcast_device_change(self, choice):
        NO_DEVICE = "— select device —"
        try:
            if choice != NO_DEVICE:
                self.cfg.config["mixer_broadcast_device"] = choice
                self.cfg.save()
                self.audio.start_broadcast_vu_monitor(choice)
            else:
                self.audio._stop_broadcast_vu_monitor()
        except Exception as e:
            log.warning("MixerSection._on_bcast_device_change: %s", e)

    def _get_level(self, key):
        try:
            if key == "MIC":   return self.mic.get_level()
            if key == "BOARD": return self.audio.get_soundboard_vu_level()
            if key == "QUEUE": return self.audio.get_queue_vu_level()
            if key == "BCAST": return self.audio.get_broadcast_vu_level()
        except Exception as e:
            log.warning("MixerSection._get_level %s: %s", key, e)
        return 0.0

    def _tick(self):
        PEAK_HOLD = 8
        bh = self.VU_H // self.BARS - 1
        for key, s in self._strips.items():
            try:
                target = self._get_level(key)
                if target > s["level"]:
                    s["level"] = s["level"] * 0.05 + target * 0.95
                else:
                    s["level"] = max(0.0, s["level"] - 0.12)
                active = int(s["level"] * self.BARS)
                canvas = s["canvas"]
                for i, (r, col) in enumerate(s["rects"]):
                    canvas.itemconfig(
                        r, fill=col if (self.BARS - i) <= active
                        else C["surface"])
                if active >= s["peak"]:
                    s["peak"]   = active
                    s["ptimer"] = PEAK_HOLD
                else:
                    s["ptimer"] = max(0, s["ptimer"] - 1)
                    if s["ptimer"] == 0:
                        s["peak"] = max(0, s["peak"] - 1)
                if s["peak"] > 0:
                    row = self.BARS - s["peak"]
                    py  = row * (bh + 1)
                    canvas.coords(s["peak_rect"], 1, py, self.VU_W-1, py+bh)
                    canvas.itemconfig(
                        s["peak_rect"],
                        fill=C["red"] if s["peak"] >= self.BARS-1
                        else C["amber_hi"])
                else:
                    canvas.coords(s["peak_rect"], 0, 0, 0, 0)
                lvl = s["level"]
                db_str = ("–∞" if lvl < 0.001 else
                          f"{20*self._math.log10(max(lvl,1e-6)):+.1f}")
                s["db_lbl"].configure(text=db_str)
            except Exception as e:
                log.warning("MixerSection._tick %s: %s", key, e)

        # Keep the BOARD/VOL fader in sync with board_volume even when
        # it's changed elsewhere (the quick fade-toggle button on the
        # Soundboard tab also drives this same value).
        try:
            if hasattr(self, "_board_vol_var"):
                cfg_vol = float(self.cfg.config.get("board_volume", 1.0))
                if abs(self._board_vol_var.get() - cfg_vol) > 0.005:
                    self._board_vol_var.set(cfg_vol)
                    self._board_vol_lbl.configure(text=f"{int(cfg_vol*100)}%")
        except Exception as e:
            log.warning("MixerSection._tick board_vol sync: %s", e)

        # Same idea for GAIN (e.g. a MIDI fader mapped to Mic Gain).
        try:
            if hasattr(self, "_gain_var"):
                cur_gain = float(self.mic.get_gain())
                if abs(self._gain_var.get() - cur_gain) > 0.005:
                    self._gain_var.set(cur_gain)
                    self._gain_lbl.configure(text=f"{cur_gain*100:.0f}%")
        except Exception as e:
            log.warning("MixerSection._tick gain sync: %s", e)

        # Same idea for QUEUE VOL (e.g. a MIDI fader mapped to it).
        try:
            if hasattr(self, "_queue_vol_var"):
                cfg_qvol = float(self.cfg.config.get("queue_volume", 1.0))
                if abs(self._queue_vol_var.get() - cfg_qvol) > 0.005:
                    self._queue_vol_var.set(cfg_qvol)
                    self._queue_vol_lbl.configure(text=f"{int(cfg_qvol*100)}%")
        except Exception as e:
            log.warning("MixerSection._tick queue_vol sync: %s", e)

        # Mic processing gain-reduction meter
        try:
            if self._mic_proc is not None and hasattr(self, "_gr_canvas"):
                gr = self._mic_proc.get_gain_reduction_db()
                gr = max(0.0, min(18.0, gr))
                cw = max(1, self._gr_canvas.winfo_width())
                w  = int(cw * (gr / 18.0))
                self._gr_canvas.coords(self._gr_bar, 0, 0, w, 12)
                self._gr_lbl.configure(text=f"-{gr:4.1f} dB")
                # Status label wasn't otherwise refreshed after the
                # initial build — e.g. autostart finishing 2s after
                # launch never updated a "Starting…" label to
                # "Running" until you manually toggled it. Refresh
                # roughly every 400ms (every 10th tick) instead.
                self._proc_tick_count = getattr(self, "_proc_tick_count", 0) + 1
                if self._proc_tick_count % 10 == 0:
                    self._refresh_proc_status()
                # Catch a stream that stopped/errored after being
                # enabled (e.g. device unplugged mid-show).
                if (self.cfg.config.get("mic_processing", {}).get("enabled")
                        and not self._mic_proc.is_running
                        and self._mic_proc.last_error):
                    self._proc_status_lbl.configure(
                        text=f"⚠ {self._mic_proc.last_error}")
        except Exception as e:
            log.warning("MixerSection._tick mic proc: %s", e)

        if self.winfo_exists():
            self.after(40, self._tick)


class BitsTabSection(ctk.CTkFrame):
    """Bits Board + Countdown + Stopwatch"""

    def __init__(self, parent, cfg, app):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=0)
        self.cfg = cfg
        self.app = app
        self._build()

    def _build(self):
        self.bits_board = BitsBoardSection(self, self.cfg)
        self.bits_board.pack(fill="x")

        tk.Frame(self, bg=C["border"], height=1).pack(fill="x", pady=(4, 0))

        hdr = tk.Frame(self, bg=C["elevated"], height=22)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        tk.Label(hdr, text="⏱  Timers", bg=C["elevated"],
                 fg=C["text_dim"],
                 font=("Segoe UI", 9, "bold")).pack(
                     side="left", padx=8, pady=3)

        timers_f = ctk.CTkFrame(self, fg_color="transparent")
        timers_f.pack(fill="x", padx=8, pady=6)

        S9   = ctk.CTkFont("Segoe UI", 9)
        CBTN = dict(height=22, corner_radius=4,
                    font=ctk.CTkFont("Segoe UI", 9))

        # COUNTDOWN
        cd_col = ctk.CTkFrame(timers_f, fg_color=C["surface"],
                              corner_radius=6)
        cd_col.pack(side="left", fill="both", expand=True, padx=(0, 4))
        ctk.CTkLabel(cd_col, text="COUNTDOWN", font=S9,
                     text_color=C["text_dim"]).pack(pady=(6, 0))
        self.cd_lbl = ctk.CTkLabel(
            cd_col, text="00:00",
            font=ctk.CTkFont("Courier New", 18, "bold"),
            text_color=C["text"])
        self.cd_lbl.pack()
        cd_er = ctk.CTkFrame(cd_col, fg_color="transparent")
        cd_er.pack(pady=(2, 0))
        self.cd_entry = ctk.CTkEntry(
            cd_er, width=52, height=22,
            placeholder_text="MM:SS",
            font=ctk.CTkFont("Segoe UI", 10))
        self.cd_entry.pack(side="left", padx=(0, 2))
        cd_br = ctk.CTkFrame(cd_col, fg_color="transparent")
        cd_br.pack(pady=(2, 6))
        _cd_start = ctk.CTkButton(cd_br, text="▶", width=28, fg_color=C["green"],
                      command=self.app.start_countdown,
                      **CBTN)
        _cd_start.pack(side="left", padx=1)
        add_tooltip(_cd_start, "Start countdown (uses the MM:SS field)")
        _cd_stop = ctk.CTkButton(cd_br, text="⏹", width=28, fg_color=C["btn"],
                      command=self.app.stop_countdown,
                      **CBTN)
        _cd_stop.pack(side="left", padx=1)
        add_tooltip(_cd_stop, "Stop and reset countdown")
        _cd_5m = ctk.CTkButton(cd_br, text="5m", width=28, fg_color=C["btn"],
                      command=lambda: self.app.quick_countdown(5),
                      **CBTN)
        _cd_5m.pack(side="left", padx=1)
        add_tooltip(_cd_5m, "Quick-start a 5 minute countdown")
        _cd_10m = ctk.CTkButton(cd_br, text="10m", width=32, fg_color=C["btn"],
                      command=lambda: self.app.quick_countdown(10),
                      **CBTN)
        _cd_10m.pack(side="left", padx=1)
        add_tooltip(_cd_10m, "Quick-start a 10 minute countdown")

        # STOPWATCH
        sw_col = ctk.CTkFrame(timers_f, fg_color=C["surface"],
                              corner_radius=6)
        sw_col.pack(side="left", fill="both", expand=True, padx=(4, 0))
        ctk.CTkLabel(sw_col, text="STOPWATCH", font=S9,
                     text_color=C["text_dim"]).pack(pady=(6, 0))
        self.sw_lbl = ctk.CTkLabel(
            sw_col, text="00:00",
            font=ctk.CTkFont("Courier New", 18, "bold"),
            text_color=C["text"])
        self.sw_lbl.pack()
        sw_br = ctk.CTkFrame(sw_col, fg_color="transparent")
        sw_br.pack(pady=(6, 6))
        _sw_start = ctk.CTkButton(sw_br, text="▶", width=28, fg_color=C["green"],
                      command=self.app.start_stopwatch,
                      **CBTN)
        _sw_start.pack(side="left", padx=1)
        add_tooltip(_sw_start, "Start stopwatch")
        _sw_pause = ctk.CTkButton(sw_br, text="⏸", width=28, fg_color=C["btn"],
                      command=self.app.pause_stopwatch,
                      **CBTN)
        _sw_pause.pack(side="left", padx=1)
        add_tooltip(_sw_pause, "Pause stopwatch")
        _sw_reset = ctk.CTkButton(sw_br, text="⏹", width=28, fg_color=C["btn"],
                      command=self.app.reset_stopwatch,
                      **CBTN)
        _sw_reset.pack(side="left", padx=1)
        add_tooltip(_sw_reset, "Reset stopwatch to 00:00")
        _sw_lap = ctk.CTkButton(sw_br, text="📌", width=28, fg_color=C["amber"],
                      command=self.app.lap_stopwatch,
                      **CBTN)
        _sw_lap.pack(side="left", padx=1)
        add_tooltip(_sw_lap, "Log a lap timestamp")


class ChatTabSection(ctk.CTkFrame):
    """Docks the live Prankcast chat into this tab using the same
    pywebview subprocess approach as the pinned chat window, but
    grafted into this frame via chat_dock.ChatDock (Windows only)
    instead of floating as its own window.

    Activation is lazy — the subprocess only spawns the first time
    this tab is actually selected, so opening the app doesn't pay the
    pywebview startup cost if this tab is never opened."""

    def __init__(self, parent, cfg, app=None):
        super().__init__(parent, fg_color=C["bg2"])
        self.cfg = cfg
        self.app = app
        self._dock = None
        self._started = False
        self._host = None
        self._loading_lbl = None
        self._build()

    def _build(self):
        username = (self.cfg.config.get("prankcast_username", "") or "").strip()
        self._url = f"https://prankcast.com/{username}/chat"
        if not username:
            self._show_fallback(
                "Set your Prankcast username in\n"
                "Settings → Show, then restart the app\n"
                "to dock your live chat here.")
            return

        if not chat_dock.dependencies_ok():
            self._show_fallback(
                "Docked chat is Windows-only.\n\n"
                "Use the 📺 Chat button in the Show tab for the "
                "pinned window instead.")
            return

        from prankcast_chat import dependencies_ok as _pywebview_ok
        if not _pywebview_ok():
            self._show_fallback(
                "Docked chat needs the 'pywebview' package.\n\n"
                "Run:  pip install pywebview\n\n"
                "then restart the app.")
            return

        # Host frame the chat window gets reparented into
        self._host = tk.Frame(self, bg="black")
        self._host.pack(fill="both", expand=True)

        self._loading_lbl = ctk.CTkLabel(
            self._host, text="Loading chat…",
            text_color=C["text_dim"], font=ctk.CTkFont("Segoe UI", 11))
        self._loading_lbl.place(relx=0.5, rely=0.5, anchor="center")

    def _show_fallback(self, msg):
        ctk.CTkLabel(self, text=msg, text_color=C["text_dim"],
                     font=ctk.CTkFont("Segoe UI", 11),
                     justify="left", wraplength=280
                     ).pack(padx=16, pady=16, anchor="w")

    def activate(self):
        """Called the first time the Chat tab is actually selected."""
        if self._started or self.app is None or self._host is None:
            return
        self._started = True
        try:
            self.app.chat_window_docked.open(self._url)
        except Exception as e:
            log.warning("ui_right_panel.py:ChatTabSection.activate: %s", e)
            return
        self._dock = chat_dock.ChatDock(self._host, DOCK_WINDOW_TITLE,
                                        on_docked=self._hide_loading_label)
        self._dock.start_docking()
        # Fallback only — if docking hasn't actually succeeded by the
        # time ChatDock's own poll gives up (10s default), let the
        # person know instead of leaving a "Loading chat…" label that
        # quietly lied. Previously this fired blindly after a fixed 3s
        # regardless of whether docking had actually finished — if the
        # subprocess took longer than that to start (a cold pywebview
        # launch easily can), the label vanished before anything was
        # grafted in, leaving a blank panel that only "fixed itself"
        # once switching tabs forced a redraw of the dock that had
        # actually succeeded moments later in the background.
        self.after(11000, self._loading_timeout_check)

    def _loading_timeout_check(self):
        if self._dock is not None and getattr(self._dock, "_docked", False):
            return  # already succeeded — on_docked already handled it
        try:
            if self._loading_lbl is not None and self._loading_lbl.winfo_exists():
                self._loading_lbl.configure(
                    text="Still loading… this is taking longer than "
                         "expected.\nTry switching tabs and back, or "
                         "reopening the app.")
        except Exception:
            pass

    def _hide_loading_label(self):
        try:
            if self._loading_lbl is not None and self._loading_lbl.winfo_exists():
                self._loading_lbl.place_forget()
        except Exception:
            pass

    def set_visible(self, visible: bool):
        if self._dock is not None:
            self._dock.set_visible(visible)


class RightPanel(ctk.CTkFrame):
    """
    Fixed-width right column with five tabs:
      ✅ Pre-Show  — checklist
      📋 Show      — Tools + Session Log
      📌 Bits      — Bits Board + Countdown + Stopwatch
      🎚 Mixer     — 4-channel VU + controls
      💬 Chat      — docked live Prankcast chat
    """

    WIDTH = 340

    def __init__(self, parent, cfg, audio,
                 mic=None, app=None,
                 get_elapsed=None, get_is_live=None):
        super().__init__(parent, fg_color=C["bg2"],
                         corner_radius=0, width=self.WIDTH)
        self.cfg         = cfg
        self.audio       = audio
        self.mic         = mic
        self.app         = app
        self.get_elapsed = get_elapsed or (lambda: "")
        self.get_is_live = get_is_live or (lambda: False)
        self.pack_propagate(False)
        self._build()

    def _build(self):
        tabs = ctk.CTkTabview(
            self,
            fg_color=C["bg2"],
            segmented_button_fg_color=C["surface"],
            segmented_button_selected_color=C["blue_mid"],
            segmented_button_selected_hover_color=C["blue_light"],
            segmented_button_unselected_color=C["surface"],
            segmented_button_unselected_hover_color=C["elevated"],
            text_color=C["text_dim"],
            text_color_disabled=C["text_dim"],
            corner_radius=0,
            command=self._on_tab_change)
        tabs.pack(fill="both", expand=True)
        self._tabs = tabs

        tabs.add("✅ Pre-Show")
        tabs.add("📋 Show")
        tabs.add("📌 Bits")
        tabs.add("🎚 Mixer")
        tabs.add("💬 Chat")

        # ── Pre-Show ──────────────────────────────────────────────
        pre_tab = tabs.tab("✅ Pre-Show")
        self.checklist = PreShowChecklistSection(pre_tab, self.cfg)
        self.checklist.pack(fill="both", expand=True)

        # ── Show — Tools + Session Log ────────────────────────────
        show_tab = tabs.tab("📋 Show")
        self.tools = ToolsSection(show_tab, self.cfg)
        self.tools.pack(fill="x")
        tk.Frame(show_tab, bg=C["border"], height=1).pack(fill="x")
        self.session_log = SessionLogSection(
            show_tab, self.cfg,
            get_elapsed=self.get_elapsed,
            get_is_live=self.get_is_live)
        self.session_log.pack(fill="both", expand=True)

        # ── Bits — Bits Board + Timers ────────────────────────────
        bits_tab = tabs.tab("📌 Bits")
        if self.app is not None:
            self.bits_section = BitsTabSection(bits_tab, self.cfg, self.app)
            self.bits_section.pack(fill="both", expand=True)
            self.cd_lbl   = self.bits_section.cd_lbl
            self.sw_lbl   = self.bits_section.sw_lbl
        else:
            self.bits_board = BitsBoardSection(bits_tab, self.cfg)
            self.bits_board.pack(fill="both", expand=True)

        # ── Mixer ─────────────────────────────────────────────────
        mixer_tab = tabs.tab("🎚 Mixer")
        if self.mic is not None:
            self.mixer = MixerSection(mixer_tab, self.cfg,
                                      self.audio, self.mic, app=self.app)
            self.mixer.pack(fill="both", expand=True)

        # ── Chat — docked Prankcast chat ──────────────────────────
        chat_tab = tabs.tab("💬 Chat")
        self.chat_tab_section = ChatTabSection(chat_tab, self.cfg,
                                                app=self.app)
        self.chat_tab_section.pack(fill="both", expand=True)

    def _on_tab_change(self):
        try:
            current = self._tabs.get()
        except Exception:
            return
        if not hasattr(self, "chat_tab_section"):
            return
        if current == "💬 Chat":
            self.chat_tab_section.activate()
            self.chat_tab_section.set_visible(True)
        else:
            self.chat_tab_section.set_visible(False)

    def refresh_theme(self):
        try:
            self.configure(fg_color=C["bg2"])
        except Exception as e:
            log.warning("ui_right_panel.py:refresh_theme: %s", e)



