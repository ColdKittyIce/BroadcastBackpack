"""
prankcast_api.py — Broadcast Backpack
Talks to Prankcast's public APIs (added Dec 2026):

  • Status API  — GET https://prankcast.com/api/public/v0/user/status?name=<handle>
      Works without a token (data refreshes every 60s); with your API
      token it refreshes every 15s. Returns a list with one object per
      show; `stream_status` is 0 when off air, and the same object
      carries live listener/chatter counts and the broadcast title.

  • Chat API    — GET/POST https://prankcast.com/api/public/v1/chat/messages
      Needs your API token (Prankcast → Settings → Developers → API
      token), sent as "Authorization: Bearer <token>". Reads your own
      live chat only. GET takes `after` (last message id seen) and
      `limit`; the reply has `messages` (oldest first), `cursor` (pass
      back as the next `after`) and `has_more`. Poll every 2–5s; the
      server won't return new results faster than every 2s.

Both pollers run on their own daemon threads and NEVER touch Tkinter.
They hand results to callbacks, which the app wraps in .after(0, ...)
to get back onto the UI thread. Every network call has a timeout and
every failure is caught, so a Prankcast outage can never stall or crash
the show — the worst case is a missed chat line or a grey badge.
"""

import logging
import threading
import time

import requests

log = logging.getLogger("icecat.prankcast")

STATUS_URL = "https://prankcast.com/api/public/v0/user/status"
CHAT_URL   = "https://prankcast.com/api/public/v1/chat/messages"
TIMEOUT    = 8          # seconds per HTTP request
USER_AGENT = "BroadcastBackpack"


def _headers(token: str) -> dict:
    h = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token.strip()}"
    return h


# ═══════════════════════════════════════════════════════════════
# One-shot calls (used by the pollers and the Settings "Test" button)
# ═══════════════════════════════════════════════════════════════

def _parse_ts(v):
    """ISO-8601 string -> aware datetime, or None."""
    from datetime import datetime
    if not v or not isinstance(v, str):
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None


def _row_is_live(row: dict) -> bool:
    """Decide 'live' from several signals. The first test show (Dec 11,
    2026) proved `stream_status` alone isn't reliable on the new
    Prankcast: it read 0 for the whole broadcast even though Prankcast
    recorded it. So any of these counts as live:
      • stream_status is non-zero
      • stream_url_active is set (a live stream URL exists)
      • the latest broadcast has started and has no end time, or its
        end time is earlier than its start (an older end left over)"""
    try:
        if int(row.get("stream_status") or 0) != 0:
            return True
    except (TypeError, ValueError):
        if row.get("stream_status"):
            return True
    if row.get("stream_url_active"):
        return True
    start = _parse_ts(row.get("stream_start_date"))
    end   = _parse_ts(row.get("stream_end_date"))
    if start and (end is None or end < start):
        return True
    return False


_last_status_sig = None


def _log_status_change(row: dict, live: bool):
    """Log the raw live-related fields whenever they change, so a test
    show shows exactly which signal Prankcast flips."""
    global _last_status_sig
    sig = (row.get("stream_status"), row.get("stream_url_active") is not None,
           row.get("stream_start_date"), row.get("stream_end_date"),
           row.get("broadcast_id"), live)
    if sig != _last_status_sig:
        _last_status_sig = sig
        log.info("Prankcast status: live=%s stream_status=%r "
                 "url_active=%s start=%s end=%s broadcast=%s",
                 live, sig[0], sig[1], sig[2], sig[3], sig[4])


def fetch_status(handle: str, token: str = "") -> dict:
    """Returns a small dict:
         {"ok": True, "live": bool, "listeners": int, "chatters": int,
          "title": str, "broadcast_id": int|None, "refresh": str}
       or {"ok": False, "error": "..."}."""
    try:
        r = requests.get(STATUS_URL, params={"name": handle},
                         headers=_headers(token), timeout=TIMEOUT)
        if r.status_code == 401:
            return {"ok": False, "error": "Token rejected (401)"}
        if r.status_code != 200:
            return {"ok": False, "error": f"HTTP {r.status_code}"}
        data = r.json()
        rows = data if isinstance(data, list) else [data]
        # Match the handle (case-insensitive); fall back to the first row.
        row = next((x for x in rows if isinstance(x, dict) and
                    str(x.get("user_name", "")).lower() == handle.lower()),
                   rows[0] if rows else None)
        if not isinstance(row, dict):
            return {"ok": False, "error": "No show found for that username"}
        live = _row_is_live(row)
        _log_status_change(row, live)
        return {
            "ok":           True,
            "live":         live,
            "listeners":    int(row.get("connections_listen") or 0),
            "chatters":     int(row.get("connections_chat") or 0),
            "title":        str(row.get("broadcast_title") or ""),
            "broadcast_id": row.get("broadcast_id"),
            "refresh":      r.headers.get("X-Prankcast-Refresh", ""),
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def fetch_chat(token: str, after=None, limit: int = 50) -> dict:
    """GET one page of chat. Returns
         {"ok": True, "messages": [...], "cursor": int|None,
          "has_more": bool}
       or {"ok": False, "status": int|None, "error": "..."}."""
    if not token:
        return {"ok": False, "status": None, "error": "No API token set"}
    params = {"limit": max(1, min(100, int(limit)))}
    if after is not None:
        params["after"] = after
    try:
        r = requests.get(CHAT_URL, params=params,
                         headers=_headers(token), timeout=TIMEOUT)
        if r.status_code != 200:
            try:
                msg = r.json().get("error", "")
            except Exception:
                msg = ""
            return {"ok": False, "status": r.status_code,
                    "error": msg or f"HTTP {r.status_code}"}
        data = r.json()
        return {"ok":       True,
                "messages": data.get("messages") or [],
                "cursor":   data.get("cursor"),
                "has_more": bool(data.get("has_more"))}
    except Exception as e:
        return {"ok": False, "status": None, "error": str(e)}


def post_chat(token: str, text: str, as_bot: bool = False) -> dict:
    """POST a chat message (as you, or as your chat bot). Not used by the
    app yet — here for the upcoming bot buttons."""
    if not token:
        return {"ok": False, "status": None, "error": "No API token set"}
    body = {"text": text[:2048]}
    if as_bot:
        body["as"] = "bot"
    try:
        r = requests.post(CHAT_URL, json=body,
                          headers=_headers(token), timeout=TIMEOUT)
        if r.status_code == 201:
            return {"ok": True, "id": (r.json() or {}).get("id")}
        try:
            msg = r.json().get("error", "")
        except Exception:
            msg = ""
        return {"ok": False, "status": r.status_code,
                "error": msg or f"HTTP {r.status_code}"}
    except Exception as e:
        return {"ok": False, "status": None, "error": str(e)}


# ═══════════════════════════════════════════════════════════════
# Background pollers
# ═══════════════════════════════════════════════════════════════

class StatusPoller:
    """Polls the status API on a background thread and calls
    on_update(result_dict) after every check (see fetch_status for the
    dict). 20s between checks with a token (Prankcast refreshes every
    15s for token holders), 45s without one (refreshes every 60s)."""

    def __init__(self, get_handle, get_token, on_update):
        self._get_handle = get_handle
        self._get_token  = get_token
        self._on_update  = on_update
        self._stop       = threading.Event()
        self._thread     = None

    def start(self):
        if self._thread and self._thread.is_alive():
            # Still running (or stopping but not yet exited) — clearing
            # the flag keeps the existing thread going instead of
            # leaving it to exit with nothing to replace it.
            self._stop.clear()
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="PrankcastStatus")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def check_now(self):
        """Run one extra check right away (e.g. just after GO LIVE)."""
        threading.Thread(target=self._check_once, daemon=True).start()

    def _check_once(self):
        handle = (self._get_handle() or "").strip()
        if not handle:
            return
        token = (self._get_token() or "").strip()
        res = fetch_status(handle, token)
        try:
            self._on_update(res)
        except Exception as e:
            log.warning("prankcast_api.py:StatusPoller callback: %s", e)

    def _run(self):
        while not self._stop.is_set():
            self._check_once()
            wait = 20 if (self._get_token() or "").strip() else 45
            self._stop.wait(wait)


class ChatPoller:
    """Polls your live chat while running and calls
    on_messages(list_of_message_dicts) with new messages, oldest first.
    on_error(text, fatal) is called on problems; fatal=True means the
    poller stopped itself (bad token) and won't retry.

    By default it starts from "now": the first request only grabs the
    current cursor, so chat from before GO LIVE isn't dumped into the
    session log."""

    POLL_SECONDS = 3

    def __init__(self, get_token, on_messages, on_error=None):
        self._get_token   = get_token
        self._on_messages = on_messages
        self._on_error    = on_error or (lambda text, fatal: None)
        self._stop        = threading.Event()
        self._thread      = None
        self._cursor      = None

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive()
                    and not self._stop.is_set())

    def start(self, from_now: bool = True):
        if self.is_running():
            return
        if self._thread and self._thread.is_alive():
            # A stop was requested but the old thread hasn't exited yet
            # (it may be mid-request). Wait briefly so two pollers never
            # run at once and double-log chat.
            self._thread.join(timeout=TIMEOUT + 1)
        self._stop.clear()
        self._cursor = None
        self._thread = threading.Thread(
            target=self._run, args=(from_now,), daemon=True,
            name="PrankcastChat")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _emit_error(self, text, fatal=False):
        try:
            self._on_error(text, fatal)
        except Exception as e:
            log.warning("prankcast_api.py:ChatPoller error cb: %s", e)

    def _run(self, from_now: bool):
        backoff = self.POLL_SECONDS
        last_err = None
        # Baseline: learn the current cursor without emitting history.
        if from_now:
            while not self._stop.is_set():
                res = fetch_chat(self._get_token(), limit=1)
                if res["ok"]:
                    self._cursor = res["cursor"]
                    break
                if res.get("status") == 401:
                    self._emit_error("Prankcast chat: API token rejected "
                                     "— check Settings → Integrations",
                                     fatal=True)
                    return
                if res["error"] != last_err:
                    self._emit_error(f"Prankcast chat: {res['error']}")
                    last_err = res["error"]
                self._stop.wait(min(30, backoff))
                backoff = min(30, backoff * 2)
        backoff, last_err = self.POLL_SECONDS, None

        while not self._stop.is_set():
            res = fetch_chat(self._get_token(), after=self._cursor)
            if res["ok"]:
                if last_err:
                    log.info("Prankcast chat polling recovered")
                last_err = None
                backoff = self.POLL_SECONDS
                msgs = res["messages"]
                if res["cursor"] is not None:
                    self._cursor = res["cursor"]
                elif msgs:
                    self._cursor = msgs[-1].get("id", self._cursor)
                if msgs:
                    try:
                        self._on_messages(msgs)
                    except Exception as e:
                        log.warning("prankcast_api.py:ChatPoller cb: %s", e)
                if res["has_more"]:
                    continue                      # fetch the rest now
                self._stop.wait(self.POLL_SECONDS)
                continue

            status = res.get("status")
            if status == 401:
                self._emit_error("Prankcast chat: API token rejected — "
                                 "check Settings → Integrations", fatal=True)
                return
            if status == 400 and self._cursor is not None:
                # Bad cursor (e.g. chat was reset) — start fresh from now.
                log.warning("Prankcast chat: bad cursor, resetting")
                self._cursor = None
                base = fetch_chat(self._get_token(), limit=1)
                if base["ok"]:
                    self._cursor = base["cursor"]
                self._stop.wait(self.POLL_SECONDS)
                continue
            if res["error"] != last_err:
                # Report each distinct problem once, not every 3 seconds.
                self._emit_error(f"Prankcast chat: {res['error']}")
                last_err = res["error"]
            self._stop.wait(backoff)
            backoff = min(30, backoff * 2)
