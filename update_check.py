"""
update_check.py — Broadcast Backpack
Asks GitHub once, in the background, whether a newer release exists.

One small HTTPS request to the GitHub releases API a few seconds after
launch. Nothing is downloaded or installed; if a newer version is out,
the app just shows a toast with a link to the download page. Offline,
rate-limited or any other error -> silently does nothing.
Turn it off with "check_for_updates": false (Settings -> About).
"""

import logging
import re
import threading

log = logging.getLogger("icecat.update")

REPO          = "ColdKittyIce/BroadcastBackpack"
LATEST_API    = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"


def _parse(v: str):
    """'v6.3.1' / '6.3.1' -> (6, 3, 1). Non-numeric bits are ignored."""
    nums = re.findall(r"\d+", v or "")
    return tuple(int(n) for n in nums[:3]) + (0,) * (3 - len(nums[:3]))


def is_newer(latest: str, current: str) -> bool:
    try:
        return _parse(latest) > _parse(current)
    except Exception:
        return False


def fetch_latest(timeout: float = 6.0) -> dict:
    """Return {'ok': bool, 'version': str, 'url': str}."""
    try:
        import requests
        r = requests.get(LATEST_API, timeout=timeout,
                         headers={"Accept": "application/vnd.github+json",
                                  "User-Agent": "BroadcastBackpack"})
        if r.status_code != 200:
            return {"ok": False, "version": "", "url": RELEASES_PAGE}
        j = r.json()
        return {"ok": True,
                "version": str(j.get("tag_name", "")).strip(),
                "url": j.get("html_url") or RELEASES_PAGE}
    except Exception as e:
        log.info("Update check skipped: %s", e)
        return {"ok": False, "version": "", "url": RELEASES_PAGE}


def check_async(current_version: str, on_newer):
    """Run the check on a daemon thread. Calls on_newer(version, url)
    from that thread only when a newer release exists — the callback
    must hop to the UI thread itself (e.g. via widget.after)."""
    def _work():
        res = fetch_latest()
        if res["ok"] and is_newer(res["version"], current_version):
            log.info("Update available: %s (running %s)",
                     res["version"], current_version)
            try:
                on_newer(res["version"], res["url"])
            except Exception as e:
                log.warning("update_check callback: %s", e)
        elif res["ok"]:
            log.info("Up to date (%s)", current_version)
    threading.Thread(target=_work, daemon=True, name="update-check").start()
