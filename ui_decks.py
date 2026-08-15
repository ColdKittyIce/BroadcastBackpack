"""
ui_decks.py — Broadcast Backpack
MixerView      : Full-width mixer tab — two decks side by side + shared playlist
DeckWidget     : One deck (A or B) — independent playhead into a SharedPlaylist
SharedPlaylist : Single track list shared between both decks
CrossfaderBar  : Horizontal A ←→ B crossfader with equal-power curve + auto-fade
DualDeckPanel  : Kept for import compat (not used in main UI)

Deck A → pygame channel CH_QUEUE  (510)
Deck B → pygame channel CH_DECK_B (511)
"""

import os, json, time, logging, threading, tkinter as tk
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

from config import C, lighten, QUEUE_STATE_FILE
from audio  import AudioManager, CH_QUEUE, CH_DECK_B
from ui_midi_learn import attach_midi_learn
from ui_toast import notify as _notify
from ui_tooltip import add_tooltip

log = logging.getLogger("icecat.decks")

try:
    from pedalboard import (Pedalboard, Gain, LowpassFilter, HighpassFilter)
    from pedalboard.io import AudioFile
    import numpy as np
    import pygame
    HAS_PEDALBOARD = True
except ImportError:
    HAS_PEDALBOARD = False
    import pygame
    import numpy as np


# ─────────────────────────────────────────────────────────────────
# SharedPlaylist
# ─────────────────────────────────────────────────────────────────

class SharedPlaylist:
    """
    One track list shared between Deck A and Deck B.
    Decks each hold their own _cur_idx cursor into this list.
    Subscribers (decks + the playlist panel) are notified on every change.
    """

    def __init__(self):
        self._tracks: list[dict] = []   # {"path": str, "label": str}
        self._subscribers: list  = []   # callables → called with no args on change

    # ── Subscription ─────────────────────────────────────────────

    def subscribe(self, cb):
        if cb not in self._subscribers:
            self._subscribers.append(cb)

    def unsubscribe(self, cb):
        self._subscribers = [s for s in self._subscribers if s is not cb]

    def _notify(self):
        for cb in list(self._subscribers):
            try: cb()
            except Exception as e:
                log.warning("SharedPlaylist._notify: %s", e)

    # ── Data access ───────────────────────────────────────────────

    def __len__(self):
        return len(self._tracks)

    def __getitem__(self, idx):
        return self._tracks[idx]

    def tracks(self):
        return list(self._tracks)

    # ── Mutations (all notify) ────────────────────────────────────

    def add_file(self, path: str):
        path = path.strip().strip("{}")
        if path and os.path.exists(path) and \
                Path(path).suffix.lower() in {".mp3", ".wav", ".ogg", ".flac"}:
            self._tracks.append({"path": path,
                                  "label": Path(path).stem[:50]})
            self._notify()
            return True
        return False

    def remove(self, idx: int):
        if 0 <= idx < len(self._tracks):
            self._tracks.pop(idx)
            self._notify()

    def move(self, from_idx: int, to_idx: int):
        """Move track at from_idx to to_idx (insert-before semantics)."""
        if from_idx < 0 or from_idx >= len(self._tracks):
            return
        item = self._tracks.pop(from_idx)
        ins  = max(0, min(to_idx if to_idx < from_idx else to_idx - 1,
                          len(self._tracks)))
        self._tracks.insert(ins, item)
        self._notify()

    def mark_played(self, idx: int):
        """Mark track as played, move to bottom of list. Returns new index."""
        if idx < 0 or idx >= len(self._tracks):
            return idx
        self._tracks[idx]["played"] = True
        # Move to bottom
        item = self._tracks.pop(idx)
        self._tracks.append(item)
        self._notify()
        # New index is last position
        return len(self._tracks) - 1

    def move_to_top(self, idx: int):
        """Move track at idx to position 0 and clear its played flag."""
        if idx <= 0 or idx >= len(self._tracks):
            return
        item = self._tracks.pop(idx)
        item["played"] = False
        self._tracks.insert(0, item)
        self._notify()

    def clear(self):
        self._tracks.clear()
        self._notify()


# ─────────────────────────────────────────────────────────────────
# Shared playlist panel (lives in MixerView, full width)
# ─────────────────────────────────────────────────────────────────

class SharedPlaylistPanel(ctk.CTkFrame):
    """
    Full-width playlist panel shared between both decks.
    Shows track list with drag-to-reorder.
    Each row has a 'Load A' and 'Load B' button so you can cue
    the same track to either deck independently.
    """

    def __init__(self, parent, playlist: SharedPlaylist,
                 deck_a, deck_b, on_toggle_auto_dj=None,
                 on_drag_start=None, on_drag_end=None, **kw):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=6, **kw)
        self.pl     = playlist
        self.deck_a = deck_a
        self.deck_b = deck_b
        self._on_toggle_auto_dj = on_toggle_auto_dj
        self._on_drag_start = on_drag_start
        self._on_drag_end   = on_drag_end
        self._drag      = {"item": None, "over": None, "line": None}
        self._deck_drag = {}
        self._selected_idx = -1
        self._udrag        = {"idx": None}
        self._select_job   = None
        self._pending_select_idx = None
        self._build()
        self.pl.subscribe(self._refresh)
        # Root-level drag handlers — guarded so they only act during an
        # active drag. This guarantees motion/release fire regardless of
        # which widget the cursor passes over (CTkScrollableFrame swallows
        # per-widget <B1-Motion> events). Bound on the tk root since
        # CustomTkinter blocks bind_all on its own widgets.
        root = self.winfo_toplevel()
        try:
            root.bind_all("<B1-Motion>",       self._on_global_motion,  add="+")
            root.bind_all("<ButtonRelease-1>", self._on_global_release, add="+")
        except Exception as e:
            log.warning("SharedPlaylistPanel global bind: %s", e)

    def _on_global_motion(self, event):
        if self._udrag.get("idx") is not None:
            self._drag_move(event)

    def _on_global_release(self, event):
        if self._on_drag_end:
            try:
                self._on_drag_end()
            except Exception as e:
                log.warning("SharedPlaylistPanel on_drag_end: %s", e)
        if self._udrag.get("idx") is not None:
            self._drag_drop(event)

    def _build(self):
        # Header
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=6, pady=(4, 2))

        ctk.CTkLabel(hdr, text="🎶  SHARED PLAYLIST",
                     font=ctk.CTkFont("Segoe UI", 11, "bold"),
                     text_color=C["text_dim"]).pack(side="left")

        self.auto_dj_btn = ctk.CTkButton(
            hdr, text="🤖 Auto DJ: OFF", width=130, height=22,
            corner_radius=4, fg_color=C["btn"],
            font=ctk.CTkFont("Segoe UI", 10, "bold"),
            command=self._on_toggle_auto_dj)
        self.auto_dj_btn.pack(side="left", padx=(10, 0))
        add_tooltip(self.auto_dj_btn,
                    "When on, automatically cues and plays the next\n"
                    "unplayed track when a deck goes idle")

        ctk.CTkButton(hdr, text="Reset Played", width=88, height=22,
                      corner_radius=4, fg_color=C["btn"],
                      font=ctk.CTkFont("Segoe UI", 10),
                      command=self._reset_played).pack(side="right", padx=2)

        ctk.CTkButton(hdr, text="Clear All", width=66, height=22,
                      corner_radius=4, fg_color=C["btn"],
                      font=ctk.CTkFont("Segoe UI", 10),
                      command=self._clear).pack(side="right", padx=(4, 0))

        ctk.CTkButton(hdr, text="📂 Browse & Add", width=120, height=22,
                      corner_radius=4, fg_color=C["blue_mid"],
                      font=ctk.CTkFont("Segoe UI", 10, "bold"),
                      command=self._browse).pack(side="right", padx=4)

        # Usage hint — surfaces the drag-to-deck and double-click gestures
        hint = ctk.CTkLabel(
            self,
            text="💡 Drag a track onto Deck A or B to load it  ·  "
                 "Double-click to auto-route  ·  Drag within list to reorder",
            font=ctk.CTkFont(family="Segoe UI", size=9, slant="italic"),
            text_color=C["text_dim"],
            anchor="w")
        hint.pack(fill="x", padx=10, pady=(0, 2))

        # Scrollable track list
        self._list = ctk.CTkScrollableFrame(
            self, fg_color="transparent", height=110)
        self._list.pack(fill="both", expand=True, padx=4, pady=(0, 4))

        self._refresh()

    def _refresh(self):
        inner = (self._list._scrollable_frame
                 if hasattr(self._list, '_scrollable_frame')
                 else self._list)
        for w in inner.winfo_children():
            w.destroy()

        tracks = self.pl.tracks()
        if not tracks:
            tk.Label(inner,
                     text="Drop audio files here or click Browse & Add",
                     font=("Segoe UI", 10),
                     fg=C["text_dim"], bg=C["bg2"]).pack(pady=8)
            return

        row_widgets = []
        a_idx = getattr(self.deck_a, "_cur_idx", -1)
        b_idx = getattr(self.deck_b, "_cur_idx", -1)
        inner = (self._list._scrollable_frame
                 if hasattr(self._list, '_scrollable_frame')
                 else self._list)

        for i, item in enumerate(tracks):
            played   = item.get("played", False)
            on_a     = (i == a_idx) and (self.deck_a._playing or self.deck_a._paused)
            on_b     = (i == b_idx) and (self.deck_b._playing or self.deck_b._paused)
            selected = (i == self._selected_idx)

            if on_a and on_b:
                row_color = C["green_dim"]
            elif on_a:
                row_color = C["blue_mid"]
            elif on_b:
                row_color = C["amber"]
            elif selected:
                row_color = C["pinned"]
            elif played:
                row_color = C["bg"]
            else:
                row_color = C["elevated"]

            row = tk.Frame(inner, bg=row_color, cursor="hand2")
            row.pack(fill="x", pady=1, padx=2, ipady=2)
            row_widgets.append(row)

            # Index / deck indicators
            ind = ""
            if on_a: ind += "A"
            if on_b: ind += "B"
            if not ind:
                ind = "✓" if played else str(i + 1)
            tk.Label(row, text=ind, width=3,
                     font=("Courier New", 10, "bold"),
                     fg=C["text_hi"] if (on_a or on_b) else C["text_dim"],
                     bg=row_color).pack(side="left", padx=(6, 2))

            # Track label
            lbl = tk.Label(
                row, text=item["label"][:40],
                font=("Segoe UI", 10, "bold" if selected else "normal"),
                fg=C["text_hi"] if (on_a or on_b or selected)
                   else C["text_dim"] if played
                   else C["text"],
                bg=row_color, anchor="w", cursor="hand2")
            lbl.pack(side="left", fill="x", expand=True)

            # Remove button (plain tk to stay in same event model)
            rm = tk.Label(row, text="✕", width=2,
                          font=("Segoe UI", 10),
                          fg=C["text_dim"], bg=row_color,
                          cursor="hand2")
            rm.pack(side="right", padx=4)
            rm.bind("<Button-1>", lambda e, ii=i: (self._remove(ii), "break"))
            rm.bind("<Enter>", lambda e, w=rm: w.configure(fg=C["red"]))
            rm.bind("<Leave>", lambda e, w=rm, c=C["text_dim"]:
                        w.configure(fg=c))
            add_tooltip(rm, "Remove from playlist")

            # Press starts drag (motion/release handled via bind_all).
            # Double-click routes a smart load.
            for w in (row, lbl):
                w.bind("<ButtonPress-1>",
                       lambda e, ii=i, rw=row_widgets:
                           self._drag_press(e, ii, rw))
                w.bind("<Double-Button-1>",
                       lambda e, ii=i: self._smart_load(ii))

    # ── Drag row → deck ──────────────────────────────────────────

    def _smart_load(self, idx: int):
        """
        Double-click routing:
        - Both playing OR both loaded (neither playing): move to top of queue
        - Exactly one playing: load to the other deck
        - Neither playing: load to whichever deck is empty (prefer A if both)
        """
        self._cancel_pending_select()

        a_empty   = (self.deck_a._cur_idx < 0)
        b_empty   = (self.deck_b._cur_idx < 0)
        a_playing = self.deck_a._playing
        b_playing = self.deck_b._playing

        # Both playing OR both loaded-but-idle → move to top, don't disturb decks
        if (a_playing and b_playing) or \
           (not a_empty and not b_empty and not a_playing and not b_playing):
            if idx == 0:
                return
            # Adjust deck cursors for the move
            for deck in (self.deck_a, self.deck_b):
                old = deck._cur_idx
                if old == idx:
                    deck._cur_idx = 0
                elif 0 <= old < idx:
                    deck._cur_idx = old + 1
            if 0 <= self._selected_idx < idx:
                self._selected_idx += 1
            elif self._selected_idx == idx:
                self._selected_idx = 0
            self.pl.move_to_top(idx)
            return

        # Exactly one deck playing — load to the other
        if a_playing:
            self.deck_b._load_track(idx)
            return
        if b_playing:
            self.deck_a._load_track(idx)
            return

        # Neither playing — load to whichever deck is empty (prefer A)
        if a_empty:
            self.deck_a._load_track(idx)
        else:
            self.deck_b._load_track(idx)

    def _select(self, idx: int):
        """Highlight a row without loading it."""
        self._selected_idx = idx
        self._refresh()

    def _browse(self):
        paths = filedialog.askopenfilenames(
            title="Add files to playlist",
            filetypes=[("Audio files", "*.mp3 *.wav *.ogg *.flac"),
                       ("All files", "*.*")])
        for p in paths:
            self.pl.add_file(p)

    def _reset_played(self):
        """Clear the played flag on all tracks (with confirmation)."""
        from tkinter import messagebox
        played_count = sum(1 for t in self.pl.tracks()
                           if t.get("played", False))
        if played_count == 0:
            _notify(self, "No played tracks to reset", "info")
            return
        ok = messagebox.askyesno(
            "Reset Played",
            f"Reset played flag on {played_count} track"
            f"{'s' if played_count != 1 else ''}?\n\n"
            "They'll move back to their original positions in the list.",
            parent=self.winfo_toplevel())
        if not ok:
            return
        for t in self.pl.tracks():
            t["played"] = False
        self.pl._notify()
        _notify(self,
                f"Reset {played_count} played track"
                f"{'s' if played_count != 1 else ''}",
                "info")

    def _clear(self):
        """Clear ENTIRE playlist (with confirmation — destructive)."""
        from tkinter import messagebox
        count = len(self.pl)
        if count == 0:
            return
        ok = messagebox.askyesno(
            "Clear Playlist",
            f"Remove all {count} track{'s' if count != 1 else ''} "
            f"from the playlist?\n\nThis cannot be undone.",
            parent=self.winfo_toplevel(),
            icon="warning")
        if not ok:
            return
        self._selected_idx = -1
        self.deck_a._stop()
        self.deck_b._stop()
        self.pl.clear()
        _notify(self,
                f"Cleared {count} track{'s' if count != 1 else ''} "
                f"from playlist", "info")

    def _remove(self, idx: int):
        """Remove single track — recoverable via Undo toast."""
        if idx < 0 or idx >= len(self.pl):
            return
        # Snapshot for undo
        removed_item = dict(self.pl.tracks()[idx])
        removed_idx  = idx
        # Snapshot deck cursors for restoration
        deck_a_cur = self.deck_a._cur_idx
        deck_b_cur = self.deck_b._cur_idx
        # Snapshot selection
        old_sel = self._selected_idx

        if idx == self._selected_idx:
            self._selected_idx = -1
        elif idx < self._selected_idx:
            self._selected_idx -= 1
        for deck in (self.deck_a, self.deck_b):
            if deck._cur_idx == idx:
                deck._stop()
                deck._cur_idx = -1
            elif deck._cur_idx > idx:
                deck._cur_idx -= 1
        self.pl.remove(idx)

        # Show Undo toast
        def _undo():
            # Restore track at its original index
            self.pl._tracks.insert(removed_idx, removed_item)
            # Restore deck cursors
            self.deck_a._cur_idx = deck_a_cur
            self.deck_b._cur_idx = deck_b_cur
            self._selected_idx = old_sel
            self.pl._notify()
            _notify(self,
                    f"Restored \"{removed_item['label']}\"", "info")

        _notify(self,
                f"Removed \"{removed_item['label']}\"",
                "info",
                action_label="Undo",
                on_action=_undo)

    # ── Drag system ───────────────────────────────────────────────

    DRAG_THRESHOLD     = 5
    SELECT_REFRESH_MS  = 280   # > tkinter double-click window

    def _drag_press(self, event, idx: int, row_widgets: list):
        # Track index immediately but DEFER the destructive refresh — if a
        # double-click or drag is in progress, the second event needs the
        # original widget to still exist.
        self._selected_idx = idx
        self._pending_select_idx = idx
        if getattr(self, "_select_job", None):
            try: self.after_cancel(self._select_job)
            except Exception: pass
        self._select_job = self.after(
            self.SELECT_REFRESH_MS, self._deferred_select_refresh)

        # Prefetch (background-decode) this track's audio the moment the
        # mouse goes down — well before any actual load/drop completes,
        # so the eventual load-to-deck step can reuse the already-decoded
        # Sound instead of decoding fresh (that decode step is what can
        # cause a brief audible glitch on whatever's already playing).
        # Harmless if the user doesn't end up loading it — just unused.
        try:
            if 0 <= idx < len(self.pl):
                self.deck_a.audio.prefetch(self.pl[idx]["path"])
        except Exception as e:
            log.warning("ui_decks.py:_drag_press prefetch: %s", e)

        self._udrag = {
            "idx":         idx,
            "start_x":     event.x_root,
            "start_y":     event.y_root,
            "active":      False,
            "tooltip":     None,
            "line":        None,
            "row_widgets": row_widgets,
        }

        # Disable volume/crossfader sliders for the duration of this
        # drag. The row-drag mechanism doesn't hold an exclusive Tk
        # pointer grab (see the bind_all note above), so if the cursor
        # passes over a slider while still holding the button down from
        # this row press, that slider's OWN independent drag handling
        # can otherwise fire too — moving it unintentionally.
        if self._on_drag_start:
            try:
                self._on_drag_start()
            except Exception as e:
                log.warning("SharedPlaylistPanel on_drag_start: %s", e)

    def _deferred_select_refresh(self):
        """Called after the double-click window — safe to refresh now."""
        self._select_job = None
        if self._pending_select_idx is not None:
            self._pending_select_idx = None
            self._refresh()

    def _cancel_pending_select(self):
        """Cancel the deferred select refresh (called when drag activates
        or double-click fires)."""
        if getattr(self, "_select_job", None):
            try: self.after_cancel(self._select_job)
            except Exception: pass
            self._select_job = None
        self._pending_select_idx = None

    def _drag_move(self, event):
        ud = self._udrag
        if ud.get("idx") is None:
            return

        dx = abs(event.x_root - ud["start_x"])
        dy = abs(event.y_root - ud["start_y"])
        if not ud["active"] and (dx + dy) < self.DRAG_THRESHOLD:
            return

        ud["active"] = True
        # Drag activated — cancel any deferred select-refresh so the
        # row_widgets references stay alive for the duration of the drag.
        self._cancel_pending_select()

        # Create tooltip on first activation
        if ud.get("tooltip") is None:
            idx = ud["idx"]
            tip = tk.Toplevel(self.winfo_toplevel())
            tip.overrideredirect(True)
            tip.attributes("-topmost", True)
            tip.configure(bg=C["blue_mid"])
            tk.Label(tip,
                     text=f"  {self.pl[idx]['label'][:32]}  ",
                     bg=C["blue_mid"], fg=C["text_hi"],
                     font=("Segoe UI", 10, "bold"), pady=4).pack()
            ud["tooltip"] = tip

        # Move tooltip — offset well away from cursor so it never
        # sits under the pointer (which would break hit-testing).
        tip = ud.get("tooltip")
        if tip:
            try:
                tip.geometry(f"+{event.x_root + 18}+{event.y_root + 18}")
            except Exception:
                pass

        # Insertion line — wrapped independently so a failure here
        # never freezes the tooltip movement above.
        self._update_drop_line(event.y_root, ud)

    def _update_drop_line(self, y_root: int, ud: dict):
        row_widgets = ud.get("row_widgets", [])
        sf = self._list
        try:
            sf_top    = sf.winfo_rooty()
            sf_bottom = sf_top + sf.winfo_height()
        except Exception:
            return

        line = ud.get("line")

        # Hide line when cursor leaves the list area
        if not (sf_top <= y_root <= sf_bottom):
            if line:
                try: line.place_forget()
                except Exception: pass
            return

        target = self._find_drop_global(y_root, row_widgets)
        inner  = (sf._scrollable_frame
                  if hasattr(sf, '_scrollable_frame') else sf)

        # Compute y inside the inner frame using global coords
        try:
            inner_top = inner.winfo_rooty()
            if target < len(row_widgets):
                ly = row_widgets[target].winfo_rooty() - inner_top
            else:
                rw = row_widgets[-1]
                ly = rw.winfo_rooty() - inner_top + rw.winfo_height() + 1
        except Exception:
            return

        if line is None:
            line = tk.Frame(inner, bg=C["blue_mid"], height=3)
            ud["line"] = line
        try:
            line.place(x=4, y=int(ly), relwidth=1.0, width=-8, height=3)
            line.lift()
        except Exception:
            pass

    def _drag_drop(self, event, row_widgets=None):
        ud = self._udrag
        if ud.get("idx") is None:
            return
        if row_widgets is None:
            row_widgets = ud.get("row_widgets", [])
        self._udrag = {"idx": None}

        tip  = ud.get("tooltip")
        line = ud.get("line")
        # Destroy tooltip FIRST — it's a topmost window and would
        # otherwise sit under the cursor at the drop point.
        if tip:
            try: tip.destroy()
            except Exception: pass
        if line:
            try: line.place_forget(); line.destroy()
            except Exception: pass
        try: self.update_idletasks()
        except Exception: pass

        if not ud.get("active") or ud.get("idx") is None:
            return  # plain click — already handled by _select

        drag_i = ud["idx"]
        x_root = self.winfo_pointerx()
        y_root = self.winfo_pointery()

        # Geometry-based hit test: is the drop point inside a deck rect?
        target_deck = self._deck_at(x_root, y_root)
        if target_deck is not None:
            if not target_deck._playing:
                target_deck._load_track(drag_i)
            else:
                log.info("Drop blocked — Deck %s is playing",
                         target_deck.label)
            return

        # Not over a deck — reorder within playlist
        target = self._find_drop_global(y_root, row_widgets)
        if target in (drag_i, drag_i + 1):
            return
        ins = max(0, min(target if target < drag_i else target - 1,
                         len(self.pl) - 1))
        for deck in (self.deck_a, self.deck_b):
            old = deck._cur_idx
            if old == drag_i:
                deck._cur_idx = ins
            elif drag_i < old <= ins:
                deck._cur_idx = old - 1
            elif ins <= old < drag_i:
                deck._cur_idx = old + 1
        if self._selected_idx == drag_i:
            self._selected_idx = ins
        self.pl.move(drag_i, target)

    def _deck_at(self, x_root: int, y_root: int):
        """Return the DeckWidget whose screen rectangle contains the point."""
        for deck in (self.deck_a, self.deck_b):
            try:
                dx = deck.winfo_rootx()
                dy = deck.winfo_rooty()
                dw = deck.winfo_width()
                dh = deck.winfo_height()
                if dx <= x_root <= dx + dw and dy <= y_root <= dy + dh:
                    return deck
            except Exception:
                pass
        return None

    def _find_drop_global(self, y_root: int, row_widgets: list) -> int:
        """Find insert position using global screen coordinates."""
        for i, rw in enumerate(row_widgets):
            try:
                mid = rw.winfo_rooty() + rw.winfo_height() // 2
                if y_root < mid:
                    return i
            except Exception:
                pass
        return len(self.pl)

    def notify_deck_change(self):
        """Call when a deck changes its playing position so indicators update."""
        self._refresh()

    def destroy(self):
        self.pl.unsubscribe(self._refresh)
        super().destroy()


# ─────────────────────────────────────────────────────────────────
# Horizontal VU bar
# ─────────────────────────────────────────────────────────────────

class HorizVU(tk.Canvas):
    BARS      = 20
    BAR_W     = 6
    BAR_H     = 8
    GAP       = 2
    PEAK_HOLD = 1200

    def __init__(self, parent, audio: AudioManager, deck: str, **kw):
        w = self.BARS * (self.BAR_W + self.GAP)
        super().__init__(parent, width=w, height=self.BAR_H,
                         bg=C["surface"], highlightthickness=0, **kw)
        self.audio  = audio
        self.deck   = deck
        self._level = 0.0
        self._peak  = 0
        self._ptick = 0
        self._rects = []
        self._peak_rect = None
        self._build()
        self._tick()

    def _build(self):
        colors = [C["green"]] * 12 + [C["amber"]] * 5 + [C["red"]] * 3
        for i in range(self.BARS):
            x0 = i * (self.BAR_W + self.GAP)
            x1 = x0 + self.BAR_W
            r  = self.create_rectangle(x0, 0, x1, self.BAR_H,
                                       fill=C["surface"], outline="")
            self._rects.append((r, colors[i], x0, x1))
        self._peak_rect = self.create_rectangle(0, 0, 0, 0,
                                                fill=C["amber"], outline="")

    def _tick(self):
        lvl    = self.audio.get_deck_vu(self.deck)
        active = int(lvl * self.BARS)
        for i, (r, col, x0, x1) in enumerate(self._rects):
            self.itemconfig(r, fill=col if i < active else C["surface"])
        if active >= self._peak:
            self._peak  = active
            self._ptick = int(self.PEAK_HOLD / 40)
        else:
            if self._ptick > 0:
                self._ptick -= 1
            else:
                self._peak = max(0, self._peak - 1)
        if 0 < self._peak <= self.BARS:
            _, _, x0, x1 = self._rects[self._peak - 1]
            pk = C["red"] if self._peak >= self.BARS - 1 else C["amber"]
            self.coords(self._peak_rect, x0, 0, x1, self.BAR_H)
            self.itemconfig(self._peak_rect, fill=pk)
        else:
            self.coords(self._peak_rect, 0, 0, 0, 0)
        self.after(40, self._tick)


# ─────────────────────────────────────────────────────────────────
# EQ knob
# ─────────────────────────────────────────────────────────────────

class WaveformView(tk.Canvas):
    """Lightweight waveform overview: a precomputed amplitude envelope
    (fixed number of bars regardless of track length) with a moving
    playhead line. Not frequency-colored like Mixxx's (that needs a
    much heavier per-band analysis) — just amplitude, which is cheap
    to compute once and cheap to redraw."""

    HEIGHT = 46

    def __init__(self, parent, color=None, **kw):
        super().__init__(parent, height=self.HEIGHT,
                         bg=C["bg2"], highlightthickness=0, **kw)
        self._color    = color or C["blue_mid"]
        self._peaks    = None   # np.ndarray of 0-1 values, or None
        self._position = 0.0    # 0.0-1.0 fraction through the track
        self._bar_ids  = []
        self._playhead_id = None
        self.bind("<Configure>", lambda e: self._redraw_bars())

    def clear(self):
        self._peaks = None
        self._position = 0.0
        self.delete("all")
        self._bar_ids = []
        self._playhead_id = None
        w = max(1, self.winfo_width())
        h = self.HEIGHT
        self.create_line(0, h // 2, w, h // 2, fill=C["border"], width=1)

    def set_data(self, peaks):
        self._peaks = peaks
        self._redraw_bars()

    def set_position(self, fraction: float):
        self._position = max(0.0, min(1.0, fraction))
        if self._playhead_id is not None:
            w = max(1, self.winfo_width())
            x = self._position * w
            self.coords(self._playhead_id, x, 0, x, self.HEIGHT)

    def _redraw_bars(self):
        self.delete("all")
        self._bar_ids = []
        w = max(1, self.winfo_width())
        h = self.HEIGHT
        mid = h // 2
        if self._peaks is None or len(self._peaks) == 0:
            self.create_line(0, mid, w, mid, fill=C["border"], width=1)
            self._playhead_id = None
            return
        n = len(self._peaks)
        bar_w = max(1.0, w / n)
        for i, v in enumerate(self._peaks):
            x = i * bar_w
            bar_h = max(1, v * (h / 2 - 2))
            self.create_line(x, mid - bar_h, x, mid + bar_h,
                             fill=self._color, width=max(1, bar_w * 0.8))
        x = self._position * w
        self._playhead_id = self.create_line(
            x, 0, x, h, fill=C["text_hi"], width=2)


_waveform_cache = {}  # path -> np.ndarray of peaks (session-only, not persisted)


def _compute_waveform_peaks(path: str, n_points: int = 300):
    """Downsample the file to a fixed number of peak-amplitude bars,
    regardless of track length. Cheap: reads once, takes max(abs(...))
    per chunk — no FFT, no per-band analysis."""
    if path in _waveform_cache:
        return _waveform_cache[path]
    if not HAS_PEDALBOARD:
        return None
    try:
        with AudioFile(path) as f:
            audio = f.read(f.frames)
        mono = audio.mean(axis=0) if audio.ndim == 2 else audio
        if mono.size == 0:
            return None
        chunk = max(1, len(mono) // n_points)
        n = len(mono) // chunk
        trimmed = mono[:n * chunk].reshape(n, chunk)
        peaks = np.abs(trimmed).max(axis=1)
        peak_max = peaks.max()
        if peak_max > 1e-6:
            peaks = peaks / peak_max
        _waveform_cache[path] = peaks
        if len(_waveform_cache) > 40:
            _waveform_cache.pop(next(iter(_waveform_cache)))
        return peaks
    except Exception as e:
        log.warning("ui_decks.py:_compute_waveform_peaks(%s): %s", path, e)
        return None


class SeekBar(tk.Canvas):
    """
    Horizontal track seek bar.
    - Shows played progress as a filled bar
    - Draggable handle, click anywhere to jump
    - Works whether the deck is playing or paused
    """

    HEIGHT      = 18
    BAR_HEIGHT  = 6
    HANDLE_SIZE = 14

    def __init__(self, parent, on_seek=None, color=None, **kw):
        super().__init__(parent, height=self.HEIGHT,
                         bg=C["bg2"], highlightthickness=0, **kw)
        self._on_seek  = on_seek      # callback(seconds) on release
        self._color    = color or C["blue_mid"]
        self._duration = 0.0
        self._position = 0.0
        self._dragging = False
        self._drag_pos = 0.0
        self._enabled  = False

        self.bind("<Configure>",       lambda e: self._redraw())
        self.bind("<ButtonPress-1>",   self._press)
        self.bind("<B1-Motion>",       self._motion)
        self.bind("<ButtonRelease-1>", self._release)

    def set_position(self, pos: float, duration: float):
        """Called by deck poll to update visual position."""
        self._duration = max(0.0, duration)
        if not self._dragging:
            self._position = max(0.0, pos)
        self._enabled = self._duration > 0
        self._redraw()

    def reset(self):
        """Clear the seek bar (no track)."""
        self._duration = 0.0
        self._position = 0.0
        self._dragging = False
        self._enabled  = False
        self._redraw()

    def _x_to_seconds(self, x: int) -> float:
        w = max(1, self.winfo_width())
        frac = max(0.0, min(1.0, x / w))
        return frac * self._duration

    def _press(self, event):
        if not self._enabled:
            return
        self._dragging = True
        self._drag_pos = self._x_to_seconds(event.x)
        self._redraw()

    def _motion(self, event):
        if not self._dragging:
            return
        self._drag_pos = self._x_to_seconds(event.x)
        self._redraw()

    def _release(self, event):
        if not self._dragging:
            return
        target = self._drag_pos
        self._dragging = False
        self._position = target
        self._redraw()
        if self._on_seek:
            self._on_seek(target)

    def _redraw(self):
        self.delete("all")
        w = self.winfo_width()
        if w <= 1:
            return

        cy      = self.HEIGHT // 2
        bar_top = cy - self.BAR_HEIGHT // 2
        bar_bot = cy + self.BAR_HEIGHT // 2

        # Background track
        bg = C["surface"] if self._enabled else C["bg"]
        self.create_rectangle(0, bar_top, w, bar_bot,
                              fill=bg, outline=C["border"])

        if not self._enabled:
            return

        pos  = self._drag_pos if self._dragging else self._position
        frac = max(0.0, min(1.0, pos / self._duration))
        fill_w = int(w * frac)

        # Filled portion
        if fill_w > 0:
            self.create_rectangle(0, bar_top, fill_w, bar_bot,
                                  fill=self._color, outline="")

        # Handle
        hx = max(self.HANDLE_SIZE // 2,
                 min(w - self.HANDLE_SIZE // 2, fill_w))
        handle_fill = (lighten(self._color, 1.4) if self._dragging
                       else self._color)
        self.create_oval(hx - self.HANDLE_SIZE // 2,
                         cy - self.HANDLE_SIZE // 2,
                         hx + self.HANDLE_SIZE // 2,
                         cy + self.HANDLE_SIZE // 2,
                         fill=handle_fill,
                         outline=C["text_hi"], width=1)


# ─────────────────────────────────────────────────────────────────
# DeckWidget  — one deck, shared playlist
# ─────────────────────────────────────────────────────────────────

class DeckWidget(ctk.CTkFrame):
    """
    One deck. Reads tracks from a SharedPlaylist.
    Owns its own cursor (_cur_idx), playback state, and seek/fader.
    """

    POLL_MS        = 200
    SMART_PREV_SEC = 3

    def __init__(self, parent, label: str, ch_idx: int,
                 audio: AudioManager, cfg,
                 playlist: SharedPlaylist,
                 on_deck_change=None,
                 session_log=None,
                 color: str = None, **kw):
        super().__init__(parent, fg_color=C["surface"],
                         corner_radius=8, **kw)
        self.label          = label
        self.ch             = ch_idx
        self.audio          = audio
        self.cfg            = cfg
        self.pl             = playlist
        self._on_deck_change = on_deck_change  # notify playlist panel
        self.session_log    = session_log
        self._accent        = color or (C["blue_mid"] if label == "A"
                                        else C["amber"])

        self._cur_idx    = -1
        self._playing    = False
        self._paused     = False
        self._play_start = 0.0
        self._paused_pos = 0.0     # frozen elapsed seconds while paused
        self._cur_dur    = 0.0
        self._poll_job   = None
        self._load_gen   = 0       # increments on each new async load
        self._loading    = False   # True while the latest async load is in flight

        self._xfader_vol = 1.0
        self._fader_vol  = 1.0

        self._build()
        self._poll()

    # ─── Build ───────────────────────────────────────────────────

    def _build(self):
        # Header
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=6, pady=(6, 2))

        ctk.CTkLabel(hdr, text=f"DECK {self.label}",
                     font=ctk.CTkFont("Segoe UI", 14, "bold"),
                     text_color=self._accent).pack(side="left")

        # Track info
        info = ctk.CTkFrame(self, fg_color=C["bg2"], corner_radius=4)
        info.pack(fill="x", padx=6, pady=(0, 3))

        self._track_lbl = ctk.CTkLabel(
            info, text="No track loaded",
            font=ctk.CTkFont("Segoe UI", 11),
            text_color=C["text_dim"], anchor="w")
        self._track_lbl.pack(side="left", padx=6, pady=4,
                             fill="x", expand=True)

        _clear_track_btn = ctk.CTkButton(
            info, text="✕", width=22, height=20, corner_radius=3,
            fg_color="transparent", hover_color=C["red_dim"],
            font=ctk.CTkFont("Segoe UI", 11),
            command=self._clear_track
        )
        _clear_track_btn.pack(side="right", padx=(4, 0))
        add_tooltip(_clear_track_btn, "Clear loaded track from this deck")

        self._time_lbl = ctk.CTkLabel(
            info, text="--:-- / --:--",
            font=ctk.CTkFont("Courier New", 11),
            text_color=C["text_dim"], width=110)
        self._time_lbl.pack(side="right", padx=6)

        # VU
        vu_row = ctk.CTkFrame(self, fg_color="transparent")
        vu_row.pack(fill="x", padx=6, pady=(0, 4))
        self._vu = HorizVU(vu_row, self.audio, self.label)
        self._vu.pack(fill="x", expand=True)

        # Waveform overview
        self._waveform = WaveformView(self, color=self._accent)
        self._waveform.pack(fill="x", padx=6, pady=(0, 4))

        # Body: transport | EQ | fader
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=6, pady=(0, 6))

        # Transport (top of body)
        tp = ctk.CTkFrame(body, fg_color=C["bg2"], corner_radius=5)
        tp.pack(fill="x", pady=(0, 6))

        btn_kw = dict(height=32, corner_radius=4,
                      font=ctk.CTkFont("Segoe UI", 14),
                      fg_color="transparent",
                      hover_color=C["btn_hover"])
        self._prev_btn = ctk.CTkButton(tp, text="⏮", width=34,
                      command=self._prev, **btn_kw)
        self._prev_btn.pack(side="left", padx=2, pady=3)
        add_tooltip(self._prev_btn,
                    "Previous track (or restart current if >3s in)")
        self._play_btn = ctk.CTkButton(
            tp, text="▶", width=42, command=self._play_pause,
            height=32, corner_radius=4,
            font=ctk.CTkFont("Segoe UI", 16, "bold"),
            fg_color=C["green"], hover_color=lighten(C["green"], 0.8))
        self._play_btn.pack(side="left", padx=2, pady=3)
        add_tooltip(self._play_btn, "Play / Pause this deck")
        self._stop_btn = ctk.CTkButton(tp, text="⏹", width=34,
                      command=self._stop, **btn_kw)
        self._stop_btn.pack(side="left", padx=2, pady=3)
        add_tooltip(self._stop_btn, "Stop this deck")
        self._next_btn = ctk.CTkButton(tp, text="⏭", width=34,
                      command=self._next, **btn_kw)
        self._next_btn.pack(side="left", padx=2, pady=3)
        add_tooltip(self._next_btn, "Next track")

        # Seek bar
        seek_row = ctk.CTkFrame(body, fg_color=C["bg2"], corner_radius=5)
        seek_row.pack(fill="x", pady=(0, 4))

        ctk.CTkLabel(seek_row, text="SEEK",
                     font=ctk.CTkFont("Segoe UI", 9, "bold"),
                     text_color=C["text_dim"],
                     width=40).pack(side="left", padx=(6, 4), pady=4)

        self._seek = SeekBar(seek_row, on_seek=self._seek_to,
                             color=self._accent)
        self._seek.pack(side="left", fill="x", expand=True,
                        padx=(0, 8), pady=6)

        # Fader
        fader_row = ctk.CTkFrame(body, fg_color="transparent")
        fader_row.pack(fill="x")

        ctk.CTkLabel(fader_row, text="VOL",
                     font=ctk.CTkFont("Segoe UI", 9, "bold"),
                     text_color=C["text_dim"], width=30).pack(side="left", padx=4)

        self._vol_lbl = ctk.CTkLabel(fader_row, text="100%",
                                     font=ctk.CTkFont("Segoe UI", 9),
                                     text_color=C["text_dim"], width=36)
        self._vol_lbl.pack(side="left")

        self._fader = ctk.CTkSlider(
            fader_row, from_=0.0, to=1.0, orientation="horizontal",
            progress_color=self._accent,
            button_color=self._accent,
            button_hover_color=lighten(self._accent, 1.2),
            command=self._on_fader)
        self._fader.set(1.0)
        self._fader.pack(side="left", fill="x", expand=True, padx=6)

    # ─── Fader ───────────────────────────────────────────────────

    def _on_fader(self, v):
        self._fader_vol = float(v)
        self._vol_lbl.configure(text=f"{int(self._fader_vol * 100)}%")
        self._apply_vol()

    def _apply_vol(self):
        eff = max(0.0, min(1.0, self._fader_vol * self._xfader_vol))
        if self.ch == CH_QUEUE:
            self.audio.set_queue_volume(eff)
        else:
            self.audio.set_deck_b_volume(eff)

    def set_xfader_vol(self, v: float):
        self._xfader_vol = max(0.0, min(1.0, v))
        self._apply_vol()

    def _load_waveform(self, path):
        self._waveform.clear()
        gen = self._load_gen

        def _worker(p=path, g=gen):
            peaks = _compute_waveform_peaks(p)
            if peaks is None:
                return
            def _apply():
                if self._load_gen == g:  # still the current track
                    self._waveform.set_data(peaks)
            try:
                self.after(0, _apply)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _clear_track(self):
        """Stop and unload whatever's on this deck, resetting it to the
        empty state — doesn't touch the playlist itself."""
        try:
            pygame.mixer.Channel(self.ch).stop()
        except Exception:
            pass
        self._load_gen += 1  # invalidate any in-flight async load
        self._loading    = False
        self._playing    = False
        self._paused     = False
        self._cur_idx    = -1
        self._cur_dur    = 0.0
        self._track_lbl.configure(text="No track loaded",
                                  text_color=C["text_dim"])
        self._time_lbl.configure(text="--:-- / --:--")
        try: self._seek.reset()
        except Exception: pass
        self._update_play_btn()
        if hasattr(self, "_waveform"):
            self._waveform.clear()
        self._notify_change()

    # ─── Seek ────────────────────────────────────────────────────

    def _seek_to(self, target_sec: float):
        """User dragged/clicked the seek bar — jump audio to target_sec."""
        if self._cur_idx < 0 or self._cur_idx >= len(self.pl):
            return
        if self._cur_dur <= 0:
            return

        target_sec = max(0.0, min(self._cur_dur - 0.05, float(target_sec)))
        path        = self.pl[self._cur_idx]["path"]
        was_playing = self._playing
        was_paused  = self._paused

        ok = self._prepare_track(path, start_sec=target_sec)
        if not ok:
            return

        try: pygame.mixer.Channel(self.ch).stop()
        except Exception: pass

        if was_playing:
            self.audio.play(self.ch)
            self._playing = True
            self._paused  = False
        else:
            # Cued or paused — prime the sliced sound and leave it paused so
            # the ▶ button resumes from the new seek point.
            self.audio.play(self.ch)
            try: pygame.mixer.Channel(self.ch).pause()
            except Exception: pass
            self._playing = False
            self._paused  = True

        # Position is now `target_sec` regardless of state
        self._play_start = time.monotonic() - target_sec
        # If we end in a paused state, freeze the new position so the
        # seek bar doesn't drift forward.
        if self._paused:
            self._paused_pos = target_sec
        self._update_play_btn()
        self._notify_change()

    def _prepare_track(self, path: str, start_sec: float = 0.0) -> bool:
        """
        Load the track for playback. If start_sec > 0, slice the audio
        at that sample offset so playback begins from that position.
        Falls back to the basic audio.prepare cache when no seek is
        needed.
        """
        if start_sec <= 0:
            return self.audio.prepare(self.ch, path, {})

        # Seeking requires sample-level slicing — needs numpy + pedalboard.io
        if not HAS_PEDALBOARD or not os.path.exists(path):
            return self.audio.prepare(self.ch, path, {})

        try:
            with AudioFile(path) as f:
                data = f.read(f.frames)
                sr   = f.samplerate

            if data.ndim == 1:
                data = np.stack([data, data])
            elif data.shape[0] == 1:
                data = np.vstack([data, data])

            skip = int(start_sec * sr)
            if skip >= data.shape[1]:
                return False
            data = data[:, skip:]

            arr = (data.T * 32767).astype(np.int16)
            if arr.ndim == 1:
                arr = np.column_stack([arr, arr])

            snd = pygame.sndarray.make_sound(np.ascontiguousarray(arr))
            self.audio.sounds[self.ch]     = snd
            self.audio.raw_sounds[self.ch] = path
            return True
        except Exception as e:
            log.warning("DeckWidget._prepare_track: %s", e)
            return self.audio.prepare(self.ch, path, {})

    # ─── Transport ───────────────────────────────────────────────

    def _play_pause(self):
        ch = pygame.mixer.Channel(self.ch)
        if self._paused:
            # Resume — re-anchor _play_start so elapsed math continues from
            # the frozen pause position rather than jumping forward.
            self._play_start = time.monotonic() - self._paused_pos
            ch.unpause()
            self._paused  = False
            self._playing = True
            self._update_play_btn()
            try: self.audio.notify_resume(self.ch)
            except Exception: pass
            return
        if self._playing and ch.get_busy():
            # Freeze the current elapsed position so the seek bar stops moving
            self._paused_pos = time.monotonic() - self._play_start
            ch.pause()
            self._paused  = True
            self._playing = False
            self._update_play_btn()
            try: self.audio.notify_pause(self.ch)
            except Exception: pass
            return
        # Start playing whatever is cued (or first track)
        if self._cur_idx < 0 and len(self.pl) > 0:
            self._cur_idx = 0
        if 0 <= self._cur_idx < len(self.pl):
            self._load_track(self._cur_idx, autoplay=True)

    def _stop(self):
        try: pygame.mixer.Channel(self.ch).stop()
        except Exception: pass
        # Supersede any in-flight async load
        self._load_gen += 1
        self._loading    = False
        self._playing    = False
        self._paused     = False
        self._play_start = 0.0
        try: self._seek.reset()
        except Exception: pass
        self._update_play_btn()
        self._notify_change()

    def _next(self):
        if len(self.pl) == 0:
            return
        nxt = self._cur_idx + 1
        if nxt < len(self.pl):
            self._load_track(nxt, autoplay=self._playing)

    def _prev(self):
        if len(self.pl) == 0:
            return
        elapsed = time.monotonic() - self._play_start \
                  if (self._playing or self._paused) else 0
        if elapsed > self.SMART_PREV_SEC or self._cur_idx <= 0:
            if 0 <= self._cur_idx < len(self.pl):
                self._load_track(self._cur_idx, autoplay=self._playing)
        else:
            self._load_track(self._cur_idx - 1, autoplay=self._playing)

    def _play_track(self, idx: int):
        """Load and immediately play track at idx."""
        self._load_track(idx, autoplay=True)

    def _load_track(self, idx: int, autoplay: bool = False):
        """
        Cue track at idx. If autoplay=True, start playing immediately (sync
        load — needed for immediate playback). If autoplay=False, load the
        Sound on a background thread so the OTHER deck's playback doesn't
        glitch during the brief decode/allocation step on the main thread.
        """
        if idx < 0 or idx >= len(self.pl):
            return

        self._cur_idx = idx
        item = self.pl[idx]
        path = item["path"]

        if autoplay:
            # Synchronous load+play
            try: pygame.mixer.Channel(self.ch).stop()
            except Exception: pass
            self._playing = False
            self._paused  = False

            # Supersede any in-flight async load — bump gen so stale workers'
            # _finish_async_load callbacks are dropped.
            self._load_gen += 1
            self._loading  = False

            ok = self._prepare_track(path)
            if not ok:
                log.warning("DeckWidget: could not prepare %s", path)
                _notify(self,
                        f"Deck {self.label}: couldn't load \"{item['label']}\"",
                        "error")
                return

            dur = self.audio.get_sound_duration(path)
            self._cur_dur = dur

            self._track_lbl.configure(
                text=item["label"][:40],
                text_color=C["text_hi"])
            self._load_waveform(path)

            self.audio.play(self.ch)
            self._playing    = True
            self._paused     = False
            self._play_start = time.monotonic()
            self.audio.notify_play(self.ch, item["label"],
                                   f"Deck {self.label}", path, dur)
            if self.session_log:
                try:
                    self.session_log.log_sound(
                        item["label"], path, dur, from_queue=True)
                except Exception as e:
                    log.warning("DeckWidget._load_track session_log: %s", e)
                    _notify(self,
                            "Session log entry failed for this track",
                            "warn")
            try: self._seek.set_position(0.0, dur)
            except Exception: pass

            self._update_play_btn()
            self._notify_change()
            return

        # ── Async cue path ─────────────────────────────────────────
        # Update UI immediately with what we know (track name + duration
        # via fast metadata read). Heavy Sound decoding goes on a thread.
        dur = self.audio.get_sound_duration(path)
        self._cur_dur = dur

        self._track_lbl.configure(
            text=item["label"][:40],
            text_color=C["text_hi"])
        self._load_waveform(path)

        # Mark loading state, bump gen so old workers can detect they're stale
        self._load_gen += 1
        my_gen = self._load_gen
        self._loading = True

        def _fmt(s):
            return f"{int(s//60)}:{int(s%60):02d}"
        # Loading indicator in the time display
        self._time_lbl.configure(
            text=f"Loading…  0:00 / {_fmt(dur)}" if dur
                 else "Loading…  0:00 / --:--",
            text_color=C["amber"])
        self._play_start = time.monotonic()
        try: self._seek.set_position(0.0, dur)
        except Exception: pass

        self._update_play_btn()
        self._notify_change()

        # Background sound decode — does not block UI or audio thread.
        def _worker(p=path, lbl=item["label"], gen=my_gen):
            ok = False
            err = None
            try:
                ok = self._prepare_track(p)
            except Exception as e:
                err = e
                log.warning("DeckWidget._load_track async: %s", e)
            # Marshal back to UI thread for state cleanup + any user-facing
            # notification. Only the LATEST gen gets to touch UI state.
            try:
                self.after(0,
                    lambda: self._finish_async_load(gen, ok, err, lbl, dur))
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_async_load(self, gen: int, ok: bool, err,
                           lbl: str, dur: float):
        """Called on the UI thread after async _prepare_track completes."""
        # Stale completions (a newer load already superseded this one) are
        # harmless to the audio dict but should not touch UI state.
        if gen != self._load_gen:
            return
        self._loading = False
        if ok:
            # Clear the loading indicator, show normal cued state
            def _fmt(s):
                return f"{int(s//60)}:{int(s%60):02d}"
            self._time_lbl.configure(
                text=f"0:00 / {_fmt(dur)}" if dur else "0:00 / --:--",
                text_color=C["text_dim"])
        else:
            # Load failed — surface to user
            self._time_lbl.configure(
                text="Load failed", text_color=C["red"])
            msg = (f"Deck {self.label}: couldn't load \"{lbl}\""
                   + (f" — {err}" if err else ""))
            _notify(self, msg, "error")
        self._update_play_btn()

    def _update_play_btn(self):
        if self._loading:
            # Dim — track isn't ready yet (user CAN still click; play_pause
            # will fall back to a sync load which is fast since the file is
            # likely already in OS cache from the in-flight async load).
            self._play_btn.configure(text="⟳", fg_color=C["text_dim"],
                                     hover_color=C["text_dim"])
            return
        if self._playing:
            self._play_btn.configure(text="⏸", fg_color=C["amber"],
                                     hover_color=lighten(C["amber"], 0.8))
        elif self._paused:
            self._play_btn.configure(text="▶", fg_color=C["blue_mid"],
                                     hover_color=lighten(C["blue_mid"], 1.2))
        else:
            self._play_btn.configure(text="▶", fg_color=C["green"],
                                     hover_color=lighten(C["green"], 0.8))

    def _notify_change(self):
        if self._on_deck_change:
            try: self._on_deck_change()
            except Exception: pass

    def _next_unplayed(self) -> int:
        """Return index of first unplayed track, or -1 if all played."""
        for i, t in enumerate(self.pl.tracks()):
            if not t.get("played", False):
                return i
        return -1

    # ─── Poll ────────────────────────────────────────────────────

    def _poll(self):
        try:
            if self._playing and not self._paused:
                ch = pygame.mixer.Channel(self.ch)
                if not ch.get_busy():
                    finished_idx = self._cur_idx
                    self._playing = False
                    self._update_play_btn()
                    self._track_lbl.configure(text_color=C["text_dim"])
                    try: self._seek.reset()
                    except Exception: pass
                    # Mark played and move to bottom
                    new_idx = self.pl.mark_played(finished_idx)
                    self._cur_idx = new_idx
                    # Auto DJ (the single alternating toggle in the
                    # playlist panel) picks up progression from here —
                    # see MixerView._on_deck_change().
                    self._notify_change()
                else:
                    elapsed = time.monotonic() - self._play_start
                    dur_s   = self._cur_dur

                    def _fmt(s):
                        return f"{int(s//60)}:{int(s%60):02d}"

                    tc = C["amber"] if dur_s and (dur_s - elapsed) < 10 \
                         else C["text"]
                    self._time_lbl.configure(
                        text=f"{_fmt(elapsed)} / {_fmt(dur_s)}"
                             if dur_s else f"{_fmt(elapsed)} / --:--",
                        text_color=tc)
                    try: self._seek.set_position(elapsed, dur_s)
                    except Exception: pass
                    try:
                        if dur_s > 0:
                            self._waveform.set_position(elapsed / dur_s)
                    except Exception: pass
            elif self._paused:
                # Frozen position — don't let wall-clock drift advance the bar
                try: self._seek.set_position(self._paused_pos, self._cur_dur)
                except Exception: pass
                try:
                    if self._cur_dur > 0:
                        self._waveform.set_position(self._paused_pos / self._cur_dur)
                except Exception: pass
        except Exception as e:
            log.warning("DeckWidget._poll: %s", e)
        self._poll_job = self.after(self.POLL_MS, self._poll)

    def destroy(self):
        if self._poll_job:
            try: self.after_cancel(self._poll_job)
            except Exception: pass
        super().destroy()


# ─────────────────────────────────────────────────────────────────
# Crossfader
# ─────────────────────────────────────────────────────────────────

class CrossfaderBar(ctk.CTkFrame):
    AUTO_XFADE_SECS = 5.0
    STEP_MS         = 40

    def __init__(self, parent, deck_a, deck_b, **kw):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=6, **kw)
        self._deck_a   = deck_a
        self._deck_b   = deck_b
        self._fading   = False
        self._fade_job = None
        self._build()

    def _build(self):
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=8, pady=6)

        ctk.CTkLabel(row, text="A",
                     font=ctk.CTkFont("Segoe UI", 14, "bold"),
                     text_color=C["blue_mid"], width=20).pack(side="left")

        self._slider = ctk.CTkSlider(
            row, from_=0.0, to=1.0, orientation="horizontal",
            progress_color=C["amber"],
            button_color=C["text"],
            button_hover_color=C["text_dim"],
            command=self._on_slide)
        self._slider.set(0.5)
        self._slider.pack(side="left", fill="x", expand=True, padx=8)
        add_tooltip(self._slider, "Crossfade between Deck A and Deck B")

        ctk.CTkLabel(row, text="B",
                     font=ctk.CTkFont("Segoe UI", 14, "bold"),
                     text_color=C["amber"], width=20).pack(side="left")

        _xfade_reset_btn = ctk.CTkButton(row, text="⊙", width=30, height=28,
                      corner_radius=4, fg_color=C["btn"],
                      font=ctk.CTkFont("Segoe UI", 13),
                      hover_color=C["btn_hover"],
                      command=self._reset)
        _xfade_reset_btn.pack(side="right", padx=(8, 0))
        add_tooltip(_xfade_reset_btn, "Reset crossfader to center")

        self._auto_btn = ctk.CTkButton(
            row, text=f"Auto ↔ {int(self.AUTO_XFADE_SECS)}s",
            width=100, height=28, corner_radius=4,
            fg_color=C["btn"],
            font=ctk.CTkFont("Segoe UI", 10, "bold"),
            command=self._toggle_auto)
        self._auto_btn.pack(side="right", padx=4)
        add_tooltip(self._auto_btn,
                    f"Auto-crossfade over {int(self.AUTO_XFADE_SECS)}s "
                    "when the leading deck nears its end")

    def _on_slide(self, v: float):
        import math
        v     = float(v)
        a_vol = math.cos(v * math.pi / 2.0)
        b_vol = math.sin(v * math.pi / 2.0)
        if self._deck_a:
            self._deck_a.set_xfader_vol(a_vol)
        if self._deck_b:
            self._deck_b.set_xfader_vol(b_vol)

    def _reset(self):
        if self._fading:
            self._cancel_auto()
        self._slider.set(0.5)
        self._on_slide(0.5)

    def _toggle_auto(self):
        if self._fading:
            self._cancel_auto()
        else:
            cur = float(self._slider.get())
            self._fade_target = 0.0 if cur >= 0.5 else 1.0
            self._fade_start  = cur
            self._fade_t0     = time.monotonic()
            self._fading      = True
            self._auto_btn.configure(text="⏹ Cancel",
                                     fg_color=C["amber"],
                                     text_color=C["bg"])
            self._fade_step()

    def _fade_step(self):
        if not self._fading:
            return
        frac = min(1.0, (time.monotonic() - self._fade_t0) / self.AUTO_XFADE_SECS)
        val  = self._fade_start + (self._fade_target - self._fade_start) * frac
        self._slider.set(val)
        self._on_slide(val)
        if frac < 1.0:
            self._fade_job = self._slider.after(self.STEP_MS, self._fade_step)
        else:
            self._fading = False
            self._auto_btn.configure(
                text=f"Auto ↔ {int(self.AUTO_XFADE_SECS)}s",
                fg_color=C["btn"], text_color=C["text"])

    def _cancel_auto(self):
        self._fading = False
        if self._fade_job:
            try: self._slider.after_cancel(self._fade_job)
            except Exception: pass
            self._fade_job = None
        self._auto_btn.configure(
            text=f"Auto ↔ {int(self.AUTO_XFADE_SECS)}s",
            fg_color=C["btn"], text_color=C["text"])


# ─────────────────────────────────────────────────────────────────
# MixerView — full-width mixer tab
# ─────────────────────────────────────────────────────────────────

class MixerView(ctk.CTkFrame):
    """
    Layout (top to bottom):
      ┌─────────────────────────────────────────┐
      │  DECK A          │  DECK B              │
      │  transport/EQ    │  transport/EQ        │
      ├─────────────────────────────────────────┤
      │         CROSSFADER  A ←───────→ B       │
      ├─────────────────────────────────────────┤
      │     SHARED PLAYLIST (full width)        │
      └─────────────────────────────────────────┘
    """

    def __init__(self, parent, cfg, audio: AudioManager,
                 session_log=None, app=None, **kw):
        super().__init__(parent, fg_color=C["bg"], corner_radius=0, **kw)
        self.cfg          = cfg
        self.audio        = audio
        self.app          = app
        self._session_log = session_log

        self.playlist = SharedPlaylist()
        self._auto_dj = False
        self._auto_dj_active_key = None
        self._load_queue_state()
        self._build()
        self._schedule_queue_autosave()

    # ── Queue persistence ────────────────────────────────────────
    #
    # Saves just the ordered list of file paths/labels in the shared
    # playlist — no playback position, no played/unplayed state — to
    # a small JSON file separate from config.json, on the same cadence
    # as the session log autosave. Restored on next launch (or after a
    # crash) by re-adding each path through add_file(), which already
    # validates the file still exists.

    def _load_queue_state(self):
        try:
            if QUEUE_STATE_FILE.exists():
                with open(QUEUE_STATE_FILE, encoding="utf-8") as f:
                    data = json.load(f)
                for t in data.get("tracks", []):
                    path = t.get("path", "")
                    if path:
                        self.playlist.add_file(path)
        except Exception as e:
            log.warning("ui_decks.py:_load_queue_state: %s", e)

    def _save_queue_state(self):
        try:
            data = {"tracks": [{"path": t["path"], "label": t.get("label", "")}
                                for t in self.playlist.tracks()]}
            QUEUE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(QUEUE_STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            log.warning("ui_decks.py:_save_queue_state: %s", e)

    def _schedule_queue_autosave(self):
        interval_ms = max(30, self.cfg.config.get(
            "log_autosave_interval", 120)) * 1000
        self.after(interval_ms, self._queue_autosave_tick)

    def _queue_autosave_tick(self):
        self._save_queue_state()
        self._schedule_queue_autosave()

    def _build(self):
        # ── Top: two decks side by side ───────────────────────────
        decks_row = ctk.CTkFrame(self, fg_color="transparent")
        decks_row.pack(fill="both", expand=True, padx=6, pady=(6, 0))

        self.deck_a = DeckWidget(
            decks_row, label="A", ch_idx=CH_QUEUE,
            audio=self.audio, cfg=self.cfg,
            playlist=self.playlist,
            on_deck_change=self._on_deck_change,
            session_log=self._session_log,
            color=C["blue_mid"])
        self.deck_a.pack(side="left", fill="both", expand=True, padx=(0, 3))

        tk.Frame(decks_row, bg=C["border"], width=2).pack(
            side="left", fill="y", pady=6)

        self.deck_b = DeckWidget(
            decks_row, label="B", ch_idx=CH_DECK_B,
            audio=self.audio, cfg=self.cfg,
            playlist=self.playlist,
            on_deck_change=self._on_deck_change,
            session_log=self._session_log,
            color=C["amber"])
        self.deck_b.pack(side="left", fill="both", expand=True, padx=(3, 0))

        # ── Crossfader row ─────────────────────────────────────────
        xf_row = ctk.CTkFrame(self, fg_color=C["bg2"], corner_radius=6)
        xf_row.pack(fill="x", padx=6, pady=4)

        self.crossfader = CrossfaderBar(xf_row, self.deck_a, self.deck_b)
        self.crossfader.pack(side="left", fill="x", expand=True)
        self.crossfader._on_slide(0.5)

        # ── Shared playlist panel (Auto DJ toggle lives in its header) ──
        self._pl_panel = SharedPlaylistPanel(
            self, self.playlist, self.deck_a, self.deck_b,
            on_toggle_auto_dj=self._toggle_auto_dj,
            on_drag_start=self._disable_sliders_for_drag,
            on_drag_end=self._enable_sliders_after_drag)
        self._pl_panel.pack(fill="x", padx=6, pady=(0, 6))

        # ── MIDI learn wiring (right-click while Learn Mode is ON) ──
        # Reuses the same action_ids the static MIDI system already
        # knows about (deck_a_play, queue_volume, crossfader, etc.) so
        # a mapping made here shows up in Settings → MIDI too, and
        # vice versa.
        attach_midi_learn(self.deck_a._prev_btn, self.app,
                          "deck_a_prev", "Deck A Previous Track",
                          button_type="push")
        attach_midi_learn(self.deck_a._play_btn, self.app,
                          "deck_a_play", "Deck A Play/Pause",
                          button_type="sound")
        attach_midi_learn(self.deck_a._stop_btn, self.app,
                          "deck_a_stop", "Deck A Stop",
                          button_type="push")
        attach_midi_learn(self.deck_a._next_btn, self.app,
                          "deck_a_next", "Deck A Next Track",
                          button_type="push")
        attach_midi_learn(self.deck_a._fader, self.app,
                          "queue_volume", "Deck A Volume", kind="cc",
                          button_type="cc")

        attach_midi_learn(self.deck_b._prev_btn, self.app,
                          "deck_b_prev", "Deck B Previous Track",
                          button_type="push")
        attach_midi_learn(self.deck_b._play_btn, self.app,
                          "deck_b_play", "Deck B Play/Pause",
                          button_type="sound")
        attach_midi_learn(self.deck_b._stop_btn, self.app,
                          "deck_b_stop", "Deck B Stop",
                          button_type="push")
        attach_midi_learn(self.deck_b._next_btn, self.app,
                          "deck_b_next", "Deck B Next Track",
                          button_type="push")
        attach_midi_learn(self.deck_b._fader, self.app,
                          "deck_b_volume", "Deck B Volume", kind="cc",
                          button_type="cc")

        attach_midi_learn(self.crossfader._slider, self.app,
                          "crossfader", "Crossfader (A/B)", kind="cc",
                          button_type="cc")
        attach_midi_learn(self._pl_panel.auto_dj_btn, self.app,
                          "auto_dj", "Auto DJ Toggle",
                          button_type="toggle")

    def _disable_sliders_for_drag(self):
        """Called while a playlist row-drag starts. The row-drag
        mechanism has no exclusive Tk pointer grab, so the cursor
        passing over a slider mid-drag could otherwise trigger that
        slider's own independent drag handling too. Disabling them for
        the duration of the drag prevents that."""
        for w in (self.deck_a._fader, self.deck_b._fader,
                 self.crossfader._slider):
            try:
                w.configure(state="disabled")
            except Exception as e:
                log.warning("MixerView._disable_sliders_for_drag: %s", e)

    def _enable_sliders_after_drag(self):
        for w in (self.deck_a._fader, self.deck_b._fader,
                 self.crossfader._slider):
            try:
                w.configure(state="normal")
            except Exception as e:
                log.warning("MixerView._enable_sliders_after_drag: %s", e)

    def _toggle_auto_dj(self):
        self._auto_dj = not self._auto_dj
        if self._auto_dj:
            self._pl_panel.auto_dj_btn.configure(
                text="🤖 Auto DJ: ON",
                fg_color=C["green"], text_color=C["bg"])
            # Evaluate the current deck state right away instead of
            # waiting for some future play/pause/finish event — without
            # this, turning Auto DJ on while a deck is already playing
            # never cues the idle deck, and if that track finishes
            # before anything else happens, _auto_dj_active_key was
            # never set, so nothing ever starts on the other deck.
            self._on_deck_change()
        else:
            self._pl_panel.auto_dj_btn.configure(
                text="🤖 Auto DJ: OFF",
                fg_color=C["btn"], text_color=C["text"])

    def _on_deck_change(self):
        """Called by either deck when its state changes. Drives Auto DJ:
        alternates playback between Deck A and Deck B automatically,
        rather than just pre-cueing the next track and waiting for a
        manual play."""
        try: self._pl_panel.notify_deck_change()
        except Exception: pass

        if not self._auto_dj:
            self._auto_dj_active_key = None
            return

        a_active = self.deck_a._playing or self.deck_a._paused
        b_active = self.deck_b._playing or self.deck_b._paused
        prev_active_key = getattr(self, "_auto_dj_active_key", None)

        if a_active and b_active:
            # Both playing (e.g. a manual overlap/crossfade) — hands off.
            self._auto_dj_active_key = "both"
            return

        if not a_active and not b_active:
            # Neither deck is active. If one WAS active a moment ago,
            # it just finished — auto-start whatever's cued on the
            # other (idle) deck instead of leaving it sitting there.
            if prev_active_key in ("A", "B"):
                idle_deck = self.deck_b if prev_active_key == "A" else self.deck_a
                if 0 <= idle_deck._cur_idx < len(idle_deck.pl):
                    idle_deck._play_pause()
            self._auto_dj_active_key = None
            return

        # Exactly one deck active — remember which, and make sure the
        # idle deck has the next unplayed track cued and ready to go.
        if a_active:
            active_key, idle = "A", self.deck_b
        else:
            active_key, idle = "B", self.deck_a
        self._auto_dj_active_key = active_key

        nxt = idle._next_unplayed()
        if nxt >= 0 and idle._cur_idx != nxt:
            idle._load_track(nxt, autoplay=False)

    # ── Public API ────────────────────────────────────────────────

    @property
    def session_log(self):
        return self._session_log

    @session_log.setter
    def session_log(self, val):
        self._session_log = val
        try: self.deck_a.session_log = val
        except Exception: pass
        try: self.deck_b.session_log = val
        except Exception: pass

    def add_file(self, path: str, deck: str = "A"):
        """Add to the shared playlist (deck arg kept for API compat)."""
        if not self.playlist.add_file(path):
            from pathlib import Path
            _notify(self, f"Couldn't add file: {Path(path).name}", "warn")
        else:
            self._enqueue_loudness(path)

    def _enqueue_loudness(self, path):
        try:
            analyzer = getattr(self.audio, "loudness_analyzer", None)
            if analyzer is not None:
                analyzer.enqueue(path)
        except Exception as e:
            log.warning("ui_decks.py:_enqueue_loudness: %s", e)

    def handle_drop_files(self, paths, deck: str = "A"):
        rejected = []
        for p in paths:
            if not self.playlist.add_file(p):
                from pathlib import Path
                rejected.append(Path(p).name)
            else:
                self._enqueue_loudness(p)
        if rejected:
            if len(rejected) == 1:
                _notify(self, f"Couldn't add file: {rejected[0]}", "warn")
            else:
                _notify(self,
                        f"Couldn't add {len(rejected)} files "
                        f"(unsupported format or missing)",
                        "warn")

    def add(self, slot_source, idx, label, deck: str = "A"):
        try:
            slot = self.cfg.config[slot_source][idx]
            path = slot.get("file", "")
            if path:
                if not self.playlist.add_file(path):
                    _notify(self, f"Couldn't add: {label}", "warn")
        except Exception as e:
            log.warning("MixerView.add: %s", e)
            _notify(self, f"Couldn't add slot to playlist: {e}", "error")

    def clear(self, deck: str = "both"):
        self.deck_a._stop()
        self.deck_b._stop()
        self.playlist.clear()


# ─────────────────────────────────────────────────────────────────
# DualDeckPanel — kept for import compatibility, not used in main UI
# ─────────────────────────────────────────────────────────────────

class DualDeckPanel(ctk.CTkFrame):
    """Stub — MixerView is now the canonical mixer widget."""

    def __init__(self, parent, cfg, audio, session_log=None, **kw):
        super().__init__(parent, fg_color=C["bg2"], corner_radius=0, **kw)
        self.cfg  = cfg
        self.audio = audio
        self._session_log = session_log

    def add_file(self, path: str, deck: str = "A"): pass
    def handle_drop_files(self, paths, deck: str = "A"): pass
    def add(self, *a, **kw): pass
    def clear(self, deck: str = "both"): pass
