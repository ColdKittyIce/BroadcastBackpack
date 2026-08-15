"""
ui_toast.py — Broadcast Backpack
Toast notification system. Non-intrusive popups at top-right of the window.

Usage:
    from ui_toast import ToastManager
    self.toast = ToastManager(self)        # attach to root window
    self.toast.show("Track loaded", "info")
    self.toast.show("Couldn't open file",   "error")
    self.toast.show("Session log degraded", "warn")
"""

import logging
import tkinter as tk

from config import C

log = logging.getLogger("icecat.toast")


class Toast(tk.Frame):
    """Single toast notification card."""

    LEVELS = {
        "info":  {"bg": "#1f5a8a", "fg": "#ffffff", "icon": "i",  "border": "#3a7fb8"},
        "warn":  {"bg": "#a85d20", "fg": "#ffffff", "icon": "!",  "border": "#d4944a"},
        "error": {"bg": "#a83030", "fg": "#ffffff", "icon": "X",  "border": "#e05050"},
    }

    def __init__(self, parent, msg: str, level: str = "info",
                 on_dismiss=None, action_label: str = None,
                 on_action=None, **kw):
        spec = self.LEVELS.get(level, self.LEVELS["info"])
        super().__init__(parent,
                         bg=spec["bg"],
                         highlightbackground=spec["border"],
                         highlightthickness=1,
                         **kw)
        self.on_dismiss = on_dismiss
        self.on_action  = on_action
        self._spec      = spec

        # Icon
        icon_lbl = tk.Label(
            self, text=spec["icon"],
            bg=spec["bg"], fg=spec["fg"],
            font=("Segoe UI", 13, "bold"),
            width=2)
        icon_lbl.pack(side="left", padx=(8, 2), pady=8)

        # Message
        msg_lbl = tk.Label(
            self, text=msg,
            bg=spec["bg"], fg=spec["fg"],
            font=("Segoe UI", 10),
            wraplength=240 if action_label else 270,
            justify="left", anchor="w")
        msg_lbl.pack(side="left", padx=(4, 4), pady=8, fill="x", expand=True)

        # Close button (always present)
        close_btn = tk.Label(
            self, text="×",
            bg=spec["bg"], fg=spec["fg"],
            font=("Segoe UI", 14, "bold"),
            cursor="hand2", width=2)
        close_btn.pack(side="right", padx=(0, 6), pady=4)
        close_btn.bind("<Button-1>",
                       lambda e: self._handle_dismiss())

        # Optional action button (e.g. "Undo")
        if action_label and on_action:
            action_btn = tk.Label(
                self, text=action_label,
                bg=spec["fg"], fg=spec["bg"],
                font=("Segoe UI", 10, "bold"),
                cursor="hand2",
                padx=10, pady=2)
            action_btn.pack(side="right", padx=(0, 6), pady=6)
            action_btn.bind("<Button-1>", lambda e: self._handle_action())
            action_btn.bind("<Enter>",
                lambda e, w=action_btn: w.configure(
                    bg=spec["border"], fg="#ffffff"))
            action_btn.bind("<Leave>",
                lambda e, w=action_btn: w.configure(
                    bg=spec["fg"], fg=spec["bg"]))

            # Don't dismiss the toast on click anywhere — only the X / action
            for w in (self, icon_lbl, msg_lbl):
                w.bind("<Button-1>", lambda e: None)
        else:
            # Click anywhere on toast to dismiss
            for w in (self, icon_lbl, msg_lbl):
                w.bind("<Button-1>",
                       lambda e: self._handle_dismiss())

    def _handle_dismiss(self):
        if self.on_dismiss:
            self.on_dismiss(self)

    def _handle_action(self):
        try:
            if self.on_action:
                self.on_action()
        except Exception as e:
            log.warning("Toast action: %s", e)
        # Dismiss the toast after the action fires
        if self.on_dismiss:
            self.on_dismiss(self)


class ToastManager:
    """
    Manages a vertical stack of toast notifications at the top-right
    of the parent window.
    """

    MAX_VISIBLE  = 3
    DURATION_MS  = 4500
    SPACING      = 4
    WIDTH        = 340
    TOP_OFFSET   = 110   # below header + tab bar
    RIGHT_OFFSET = 12

    def __init__(self, parent):
        """`parent` should be the root window or main app frame."""
        self.parent  = parent
        self._toasts = []   # list of {"toast": Toast, "timer": after_id}
        self._queue  = []   # backlog when stack is full

    def show(self, msg: str, level: str = "info",
             action_label: str = None, on_action=None):
        """
        Display a toast. Safe to call from background threads — the actual
        UI work is dispatched via after() on the main thread.

        Optional action_label + on_action provides an in-toast button
        (e.g. an "Undo" affordance for destructive actions).
        """
        try:
            self.parent.after(0,
                lambda: self._show_on_ui(msg, level, action_label, on_action))
        except Exception as e:
            log.warning("ToastManager.show schedule: %s", e)

    def _show_on_ui(self, msg: str, level: str,
                    action_label: str = None, on_action=None):
        try:
            if len(self._toasts) >= self.MAX_VISIBLE:
                self._queue.append((msg, level, action_label, on_action))
                return
            t = Toast(self.parent, msg, level,
                      on_dismiss=self._on_user_dismiss,
                      action_label=action_label,
                      on_action=on_action)
            entry = {"toast": t, "timer": None}
            self._toasts.append(entry)
            self._reposition()
            # Action toasts get a longer auto-dismiss window
            duration = (self.DURATION_MS * 2 if action_label
                        else self.DURATION_MS)
            entry["timer"] = self.parent.after(
                duration, lambda tt=t: self._auto_dismiss(tt))
        except Exception as e:
            log.warning("ToastManager._show_on_ui: %s", e)

    def _reposition(self):
        try:
            y = self.TOP_OFFSET
            for entry in self._toasts:
                t = entry["toast"]
                t.place(relx=1.0,
                        x=-self.RIGHT_OFFSET,
                        y=y,
                        anchor="ne",
                        width=self.WIDTH)
                # Lift above other widgets
                try: t.lift()
                except Exception: pass
                t.update_idletasks()
                y += t.winfo_reqheight() + self.SPACING
        except Exception as e:
            log.warning("ToastManager._reposition: %s", e)

    def _remove(self, toast):
        idx = None
        for i, entry in enumerate(self._toasts):
            if entry["toast"] is toast:
                idx = i
                break
        if idx is None:
            return
        entry = self._toasts.pop(idx)
        if entry.get("timer"):
            try: self.parent.after_cancel(entry["timer"])
            except Exception: pass
        try: entry["toast"].destroy()
        except Exception: pass
        self._reposition()
        # Drain queued toasts
        while self._queue and len(self._toasts) < self.MAX_VISIBLE:
            args = self._queue.pop(0)
            self._show_on_ui(*args)

    def _auto_dismiss(self, toast):
        self._remove(toast)

    def _on_user_dismiss(self, toast):
        self._remove(toast)


# ─────────────────────────────────────────────────────────────────
# Helper for use from any widget
# ─────────────────────────────────────────────────────────────────

def notify(widget, msg: str, level: str = "info",
           action_label: str = None, on_action=None):
    """
    Notify from any widget in the tree.
    Looks up the app via widget.winfo_toplevel()._app.
    Safe — if anything goes wrong, just logs and returns.
    Safe to call from any thread (delegates to app.notify which dispatches).

    Optional action_label + on_action adds an in-toast button (e.g. Undo).
    """
    try:
        top = widget.winfo_toplevel()
    except Exception as e:
        log.warning("notify (no toplevel): %s | %s", e, msg)
        return
    try:
        app = getattr(top, "_app", None)
        if app is None:
            log.warning("notify (no _app yet): %s", msg)
            return
        notify_fn = getattr(app, "notify", None)
        if notify_fn is None:
            log.warning("notify (no notify method): %s", msg)
            return
        notify_fn(msg, level, action_label, on_action)
    except Exception as e:
        log.warning("notify helper: %s | original msg: %s", e, msg)
