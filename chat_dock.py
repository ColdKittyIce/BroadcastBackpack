"""
chat_dock.py — Broadcast Backpack
Windows-only helper that reparents the docked Prankcast chat
subprocess's window into a Tkinter frame, using the Win32 SetParent
API — a well-established technique for grafting a foreign process's
window into your own UI without a native embedding library.

This is not true child-widget embedding (the chat is still its own
OS window/process under the hood), but it's visually indistinguishable
once docked, and it avoids taking on a much heavier dependency
(pythonnet + WebView2 native bindings) and restructuring the app's
whole threading model just for one panel.

Requires nothing beyond the standard library (ctypes) — every Win32
call used here lives in user32.dll and is reachable directly through
ctypes, so no extra dependency (like pywin32) is needed. On non-Windows
platforms dependencies_ok() returns False and the caller should fall
back gracefully (e.g. offer the pinned window instead).
"""

import ctypes
import logging
import sys
import tkinter as tk

log = logging.getLogger("icecat.chat")

HAS_WIN32 = sys.platform == "win32"

GWL_STYLE         = -16
WS_CHILD          = 0x40000000
WS_POPUP          = 0x80000000
WS_CAPTION        = 0x00C00000
WS_THICKFRAME     = 0x00040000
SWP_FRAMECHANGED  = 0x0020
SWP_NOZORDER      = 0x0004
SWP_NOACTIVATE    = 0x0010
SW_SHOW           = 5
SW_HIDE           = 0
SWP_SHOWWINDOW    = 0x0040
RDW_INVALIDATE    = 0x0001
RDW_ERASE         = 0x0004
RDW_ALLCHILDREN   = 0x0080
RDW_UPDATENOW     = 0x0100

# After docking, the chat gets "kicked" (re-fitted, hidden/shown and
# repainted) at these delays in ms. See _kick() for why.
_KICK_DELAYS_MS = (0, 150, 500, 1200, 2500)


def dependencies_ok() -> bool:
    return HAS_WIN32


class ChatDock:
    """Docks a single chat subprocess window into a Tkinter frame."""

    def __init__(self, frame: tk.Widget, window_title: str,
                 on_docked=None):
        self.frame = frame
        self.window_title = window_title
        self._hwnd = None
        self._docked = False
        self._poll_job = None
        self._visible = True
        # What the Chat tab wants right now. Tracked even before docking
        # finishes, so switching tabs while chat is still loading can't
        # leave the chat drawn over another tab once it docks.
        self._want_visible = True
        self._on_docked = on_docked   # called once, after a successful dock

    def start_docking(self, timeout_ms: int = 10000, interval_ms: int = 200):
        """Begin polling for the chat subprocess's window to appear,
        then dock it. Window creation happens asynchronously in the
        child process, so this polls rather than assuming it's
        immediately available. Safe to call once the subprocess has
        been started."""
        if not HAS_WIN32:
            log.warning("chat_dock.py: pywin32 not installed, can't dock")
            return
        self._elapsed  = 0
        self._interval = interval_ms
        self._timeout  = timeout_ms
        self._poll_for_window()

    def _poll_for_window(self):
        hwnd = ctypes.windll.user32.FindWindowW(None, self.window_title)
        if hwnd:
            self._dock(hwnd)
            return
        self._elapsed += self._interval
        if self._elapsed >= self._timeout:
            log.warning("chat_dock.py: timed out waiting for chat window")
            return
        try:
            self._poll_job = self.frame.after(
                self._interval, self._poll_for_window)
        except Exception as e:
            log.warning("chat_dock.py:_poll_for_window: %s", e)

    def _dock(self, hwnd):
        try:
            self._hwnd = hwnd
            parent_hwnd = self.frame.winfo_id()

            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_STYLE)
            style &= ~(WS_POPUP | WS_CAPTION | WS_THICKFRAME)
            style |= WS_CHILD
            ctypes.windll.user32.SetWindowLongW(hwnd, GWL_STYLE, style)

            ctypes.windll.user32.SetParent(hwnd, parent_hwnd)
            ctypes.windll.user32.SetWindowPos(
                hwnd, 0, 0, 0,
                max(1, self.frame.winfo_width()),
                max(1, self.frame.winfo_height()),
                SWP_FRAMECHANGED | SWP_NOZORDER | SWP_NOACTIVATE)

            self._docked = True
            self.frame.bind("<Configure>", self._on_resize, add="+")
            self._resync()
            if not self._want_visible:
                self._visible = True          # force the hide through
                self.set_visible(False)
            else:
                self._schedule_kicks()
            if self._on_docked:
                try: self._on_docked()
                except Exception as e:
                    log.warning("chat_dock.py:_dock on_docked callback: %s", e)
        except Exception as e:
            log.warning("chat_dock.py:_dock: %s", e)

    def _schedule_kicks(self):
        for delay in _KICK_DELAYS_MS:
            try:
                self.frame.after(delay, self._kick)
            except Exception as e:
                log.warning("chat_dock.py:_schedule_kicks: %s", e)

    def _kick(self):
        """Make the docked chat actually draw. Two things used to leave
        the panel black on the first click of the Chat tab (switching
        tabs away and back fixed it, because that hid and re-showed it):
          1. Docking could happen before the tab had finished laying
             out, so the chat was fitted to a ~1-pixel frame.
          2. The chat's browser engine (WebView2) doesn't repaint after
             being moved into another window, and only re-reads its
             size on a real size change.
        So: re-fit to the panel's current size, nudge the size by one
        pixel and back (a guaranteed resize event), then hide/show and
        force a full repaint — the same thing a tab switch did."""
        if not self._docked or not self._hwnd or not self._want_visible:
            return
        try:
            user32 = ctypes.windll.user32
            w = max(1, self.frame.winfo_width())
            h = max(1, self.frame.winfo_height())
            user32.MoveWindow(self._hwnd, 0, 0, max(1, w - 1), h, True)
            user32.MoveWindow(self._hwnd, 0, 0, w, h, True)
            user32.ShowWindow(self._hwnd, SW_HIDE)
            user32.ShowWindow(self._hwnd, SW_SHOW)
            user32.RedrawWindow(self._hwnd, None, None,
                                RDW_INVALIDATE | RDW_ERASE |
                                RDW_ALLCHILDREN | RDW_UPDATENOW)
            self._visible = True
        except Exception as e:
            log.warning("chat_dock.py:_kick: %s", e)

    def _on_resize(self, event=None):
        self._resync()

    def _resync(self):
        if not self._docked or not self._hwnd:
            return
        try:
            w = max(1, self.frame.winfo_width())
            h = max(1, self.frame.winfo_height())
            ctypes.windll.user32.MoveWindow(self._hwnd, 0, 0, w, h, True)
        except Exception as e:
            log.warning("chat_dock.py:_resync: %s", e)

    def set_visible(self, visible: bool):
        """Show/hide the docked window — used when switching sidebar
        tabs, since a reparented native window doesn't automatically
        hide when its Tkinter host frame is unmapped."""
        self._want_visible = visible
        if not self._docked or not self._hwnd or self._visible == visible:
            return
        self._visible = visible
        try:
            ctypes.windll.user32.ShowWindow(
                self._hwnd, SW_SHOW if visible else SW_HIDE)
        except Exception as e:
            log.warning("chat_dock.py:set_visible: %s", e)
        if visible:
            # The panel may have changed size while hidden.
            try:
                self.frame.after(50, self._kick)
            except Exception as e:
                log.warning("chat_dock.py:set_visible kick: %s", e)

    def stop(self):
        if self._poll_job is not None:
            try:
                self.frame.after_cancel(self._poll_job)
            except Exception:
                pass
            self._poll_job = None
        self._docked = False
        self._hwnd = None
