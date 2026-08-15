"""
ui_tooltip.py — Broadcast Backpack
Lightweight hover tooltip for icon-only buttons.

Usage:
    from ui_tooltip import add_tooltip
    add_tooltip(some_button, "Clear the log")

Works on any tkinter or customtkinter widget. Shows a small popup near
the widget after a short hover delay, and hides it on mouse-leave,
click, or if the widget disappears while it's showing. Uses add="+"
on all bindings so it never clobbers a widget's existing hover-color
or click handlers.
"""

import tkinter as tk

_BG = "#ffffe0"
_FG = "#1f2937"


def add_tooltip(widget, text: str, delay_ms: int = 400):
    """Attach a hover tooltip to `widget`. Returns a hide() callable in
    case the caller wants to force-dismiss it (e.g. right before the
    widget is destroyed)."""
    state = {"tip": None, "after_id": None}

    def _show():
        state["after_id"] = None
        if state["tip"] is not None:
            return
        try:
            if not widget.winfo_exists():
                return
            tip = tk.Toplevel(widget)
            tip.overrideredirect(True)
            tip.attributes("-topmost", True)
            tk.Label(
                tip, text=text,
                bg=_BG, fg=_FG,
                font=("Segoe UI", 10),
                relief="solid", bd=1,
                padx=6, pady=3,
                justify="left", wraplength=260,
            ).pack()
            x = widget.winfo_rootx() + 4
            y = widget.winfo_rooty() + widget.winfo_height() + 4
            tip.geometry(f"+{x}+{y}")
            state["tip"] = tip
        except Exception:
            pass

    def _cancel_schedule():
        if state["after_id"] is not None:
            try:
                widget.after_cancel(state["after_id"])
            except Exception:
                pass
            state["after_id"] = None

    def _schedule(event=None):
        _cancel_schedule()
        try:
            state["after_id"] = widget.after(delay_ms, _show)
        except Exception:
            pass

    def _hide(event=None):
        _cancel_schedule()
        if state["tip"] is not None:
            try:
                state["tip"].destroy()
            except Exception:
                pass
            state["tip"] = None

    try:
        widget.bind("<Enter>", _schedule, add="+")
        widget.bind("<Leave>", _hide, add="+")
        widget.bind("<Button-1>", _hide, add="+")
    except Exception:
        pass

    return _hide
