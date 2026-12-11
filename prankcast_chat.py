"""
prankcast_chat.py — Broadcast Backpack
Shows the live Prankcast chat page using pywebview (Windows' built-in
WebView2/Edge engine under the hood) — no Prankcast API needed, since
it's just rendering their own chat page the same way a browser would.

Two window managers are provided:
  ChatWindowManager        — a small always-on-top pinned window.
  DockedChatWindowManager  — a borderless, off-screen window meant to
                              be grafted into a Tkinter frame by
                              chat_dock.ChatDock (used for the sidebar
                              Chat tab).

Both run in their own OS process rather than a thread. pywebview's GUI
loop is required to own the main thread of whatever process it runs
in, which conflicts with Tkinter already owning the main thread here —
a separate process sidesteps that entirely, and as a bonus means a
crash or hang in the web view can't take down the main app. They're
independent managers so the pinned window and the docked tab can be
open at the same time without interfering with each other.
"""

import logging
import multiprocessing

from config import DATA_DIR

log = logging.getLogger("icecat.chat")

WINDOW_TITLE      = "Prankcast Chat"
DOCK_WINDOW_TITLE = "__IceCatChatDock__"   # internal only, never shown
DEFAULT_WIDTH  = 420
DEFAULT_HEIGHT = 700

# Separate storage folders for the pinned window vs. the docked tab.
# They're separate OS processes and can be open at the same time —
# Chromium-based engines (WebView2) lock their user-data folder while
# running, so two processes sharing one folder would collide if both
# were open simultaneously. Each remembers its own login once you've
# signed in there once; you may need to sign in separately the first
# time for each (pinned vs. docked), but from then on both persist
# across restarts.
PINNED_STORAGE_DIR = DATA_DIR / "chat_webview_data" / "pinned"
DOCKED_STORAGE_DIR = DATA_DIR / "chat_webview_data" / "docked"


# ── Keep the chat page silent ───────────────────────────────────
# Prankcast's Dec 2026 redesign redirects /<user>/chat to the full
# /<user>/live page, which puts a player above the chat and starts it
# playing on its own (offline lo-fi, or your own stream once live).
# The web view plays through the Windows default device, which in a
# Voicemeeter setup can be routed to the stream bus — so the show
# could hear itself, a few seconds late. So this script, injected
# into every page the chat window loads:
#   • <audio> (audio-only shows / radio): muted AND paused.
#   • <video> (video shows): muted but left PLAYING, and started if
#     it isn't, so you can watch your stream in the panel with no
#     sound — the picture runs, the audio can never leak.
# It also catches players the site adds later (it swaps pages without
# a full reload), re-mutes anything that gets unmuted, and installs
# only once per page. The chat itself is untouched.
_SILENCE_JS = r"""
(function () {
  if (window.__bbSilenced) return;
  window.__bbSilenced = true;
  function hush(m) {
    try {
      m.muted = true; m.volume = 0;
      if (m.tagName === 'VIDEO') {
        // Muted video is allowed to autoplay — keep the picture going.
        if (m.paused && (m.currentSrc || m.srcObject)) {
          var p = m.play(); if (p && p.catch) p.catch(function () {});
        }
      } else {
        m.autoplay = false;
        if (!m.paused) m.pause();
      }
    } catch (e) {}
  }
  function sweep() {
    document.querySelectorAll('audio,video').forEach(hush);
  }
  // 'play' and 'volumechange' don't bubble, but can be caught on the
  // way down. volumechange catches someone (or the site) unmuting.
  ['play', 'volumechange', 'loadeddata'].forEach(function (ev) {
    document.addEventListener(ev, function (e) {
      var t = e.target;
      if (t && (t.tagName === 'AUDIO' || t.tagName === 'VIDEO')) {
        if (ev === 'volumechange' && t.muted && t.volume === 0) return;
        hush(t);
      }
    }, true);
  });
  new MutationObserver(sweep).observe(document.documentElement,
                                      {childList: true, subtree: true});
  setInterval(sweep, 2000);
  sweep();
})();
"""


def _attach_silencer(window):
    """Run _SILENCE_JS every time the window finishes loading a page.
    Called inside the child process, before webview.start()."""
    def _on_loaded():
        try:
            window.evaluate_js(_SILENCE_JS)
        except Exception as e:
            log.warning("prankcast_chat.py:_attach_silencer: %s", e)
    try:
        window.events.loaded += _on_loaded
    except Exception as e:
        log.warning("prankcast_chat.py:_attach_silencer (hook): %s", e)


def dependencies_ok() -> bool:
    try:
        import webview  # noqa: F401
        return True
    except ImportError:
        return False


def _run_chat_window(url: str, title: str, width: int, height: int):
    """Entry point for the pinned (always-on-top, user-movable) chat
    window. Runs INSIDE the child process; blocks until closed."""
    try:
        import webview
        PINNED_STORAGE_DIR.mkdir(parents=True, exist_ok=True)
        win = webview.create_window(
            title, url,
            width=width, height=height,
            on_top=True,
            easy_drag=True,
        )
        _attach_silencer(win)
        webview.start(private_mode=False,
                      storage_path=str(PINNED_STORAGE_DIR))
    except Exception as e:
        log.warning("prankcast_chat.py:_run_chat_window: %s", e)


def _run_docked_chat_window(url: str, width: int, height: int):
    """Entry point for the docked chat window. Spawned frameless and
    parked off-screen — chat_dock.ChatDock finds it by its fixed
    title and grafts it into a Tkinter frame shortly after this
    starts. Runs INSIDE the child process; blocks until closed."""
    try:
        import webview
        DOCKED_STORAGE_DIR.mkdir(parents=True, exist_ok=True)
        win = webview.create_window(
            DOCK_WINDOW_TITLE, url,
            width=width, height=height,
            x=-3000, y=-3000,   # off-screen until docked, to avoid a
                                # visible flash of a floating window
            frameless=True,
            on_top=False,
            easy_drag=False,
        )
        _attach_silencer(win)
        webview.start(private_mode=False,
                      storage_path=str(DOCKED_STORAGE_DIR))
    except Exception as e:
        log.warning("prankcast_chat.py:_run_docked_chat_window: %s", e)


class ChatWindowManager:
    """Owns the lifecycle of the (at most one) pinned chat window
    subprocess."""

    def __init__(self):
        self._proc = None

    def is_open(self) -> bool:
        return self._proc is not None and self._proc.is_alive()

    def open(self, url: str, title: str = WINDOW_TITLE,
             width: int = DEFAULT_WIDTH, height: int = DEFAULT_HEIGHT) -> bool:
        """Returns True if a new window was spawned, False if one was
        already open (nothing to do — we don't force-focus another
        process's window)."""
        if self.is_open():
            return False
        self._proc = multiprocessing.Process(
            target=_run_chat_window, args=(url, title, width, height),
            daemon=True)
        self._proc.start()
        return True

    def close(self):
        if self._proc is not None:
            try:
                if self._proc.is_alive():
                    self._proc.terminate()
                    self._proc.join(timeout=2)
            except Exception as e:
                log.warning("prankcast_chat.py:close: %s", e)
            self._proc = None


class DockedChatWindowManager:
    """Owns the lifecycle of the (at most one) docked chat window
    subprocess — a separate window/process from the pinned one, so
    both can be open simultaneously without conflicting."""

    def __init__(self):
        self._proc = None

    def is_open(self) -> bool:
        return self._proc is not None and self._proc.is_alive()

    def open(self, url: str, width: int = DEFAULT_WIDTH,
              height: int = DEFAULT_HEIGHT) -> bool:
        if self.is_open():
            return False
        self._proc = multiprocessing.Process(
            target=_run_docked_chat_window, args=(url, width, height),
            daemon=True)
        self._proc.start()
        return True

    def close(self):
        if self._proc is not None:
            try:
                if self._proc.is_alive():
                    self._proc.terminate()
                    self._proc.join(timeout=2)
            except Exception as e:
                log.warning("prankcast_chat.py:close (docked): %s", e)
            self._proc = None

