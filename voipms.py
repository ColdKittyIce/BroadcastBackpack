"""
voipms.py — IceCat Show Companion
VoipMsClient : flips a DID's Main routing between two destinations
               (e.g. a Calling Queue for live shows, an IVR otherwise)
               via the VoIP.ms REST API's setDIDRouting method.

Routing values must use VoIP.ms's tag:record_id wire format, e.g.:
    "queue:7"             — Calling Queue with ID 7
    "ivr:3"               — IVR with ID 3
    "account:100001_VoIP" — a sub-account
See voipms_live_routing / voipms_offline_routing in Settings > Integrations.

Implementation notes:
- This shells out to the system's curl.exe rather than using the
  `requests` library. VoIP.ms sits behind Cloudflare, and Cloudflare's
  TLS fingerprinting was silently blackholing connections from
  Python's requests/urllib3 on the tested machine (connection
  established, request sent, but no response ever received — a hang,
  not a clean rejection) while curl.exe connected instantly with
  identical credentials. Shelling out to curl sidesteps that without
  requiring any extra Python packages.
- Even curl-via-Python was observed to be intermittently slow/hanging
  (most likely Windows Defender's cloud reputation check on the
  python.exe -> curl.exe process pattern, which has inconsistent
  latency), while curl run directly by hand was always instant. To
  absorb that flakiness without needing to fully resolve the Defender
  behavior, each call retries up to MAX_ATTEMPTS times with a
  generous per-attempt timeout before it's treated as a real failure.
"""

import json
import logging
import shutil
import subprocess
import threading
import time

log = logging.getLogger("icecat.voipms")

API_URL = "https://voip.ms/api/v1/rest.php"


class VoipMsClient:
    """Thin wrapper around VoIP.ms's setDIDRouting API method, via curl."""

    TIMEOUT_S    = 15   # per-attempt timeout, seconds
    MAX_ATTEMPTS = 3
    RETRY_DELAY_S = 2   # pause between attempts, seconds

    def set_routing(self, api_username: str, api_password: str,
                     did: str, routing: str, on_result=None):
        """
        Fire-and-forget: switches `did`'s Main routing to `routing`.

        `on_result`, if given, is called as on_result(success: bool, message: str).
        NOT guaranteed to run on the main thread — caller must marshal
        back via .after() before touching any Tk widgets.
        """
        if not (api_username and api_password and did and routing):
            msg = "VoIP.ms routing skipped — not fully configured in Settings"
            log.warning(msg)
            if on_result:
                on_result(False, msg)
            return
        threading.Thread(
            target=self._send,
            args=(api_username, api_password, did, routing, on_result),
            daemon=True).start()

    def _send(self, api_username, api_password, did, routing, on_result):
        curl = shutil.which("curl") or shutil.which("curl.exe")
        if not curl:
            msg = "VoIP.ms routing update error: curl.exe not found on PATH"
            log.warning(msg)
            if on_result:
                on_result(False, msg)
            return

        last_error = None
        for attempt in range(1, self.MAX_ATTEMPTS + 1):
            try:
                result = subprocess.run(
                    [curl, "-s", "-G", API_URL,
                     "--data-urlencode", f"api_username={api_username}",
                     "--data-urlencode", f"api_password={api_password}",
                     "--data-urlencode", "method=setDIDRouting",
                     "--data-urlencode", f"did={did}",
                     "--data-urlencode", f"routing={routing}"],
                    capture_output=True, text=True,
                    timeout=self.TIMEOUT_S)
            except subprocess.TimeoutExpired:
                last_error = "curl timed out"
                log.warning(
                    f"VoIP.ms routing attempt {attempt}/{self.MAX_ATTEMPTS} "
                    f"— {last_error}")
                time.sleep(self.RETRY_DELAY_S)
                continue
            except Exception as e:
                last_error = str(e)
                log.warning(
                    f"VoIP.ms routing attempt {attempt}/{self.MAX_ATTEMPTS} "
                    f"— error: {last_error}")
                time.sleep(self.RETRY_DELAY_S)
                continue

            if result.returncode != 0:
                last_error = f"curl exited {result.returncode} — {result.stderr.strip()}"
                log.warning(
                    f"VoIP.ms routing attempt {attempt}/{self.MAX_ATTEMPTS} "
                    f"— {last_error}")
                time.sleep(self.RETRY_DELAY_S)
                continue

            try:
                data = json.loads(result.stdout)
            except Exception as e:
                last_error = f"bad response — {e}"
                log.warning(
                    f"VoIP.ms routing attempt {attempt}/{self.MAX_ATTEMPTS} "
                    f"— {last_error}")
                time.sleep(self.RETRY_DELAY_S)
                continue

            if data.get("status") == "success":
                msg = f"Show line routing set to '{routing}'"
                if attempt > 1:
                    msg += f" (succeeded on attempt {attempt})"
                log.info(msg)
                if on_result:
                    on_result(True, msg)
                return
            else:
                last_error = f"VoIP.ms status: {data.get('status')}"
                log.warning(
                    f"VoIP.ms routing attempt {attempt}/{self.MAX_ATTEMPTS} "
                    f"— {last_error}")
                # A clean error response (not a hang) is unlikely to
                # change on retry — e.g. bad credentials, bad routing
                # value — so don't burn the remaining attempts on it.
                break

        msg = f"VoIP.ms routing update failed after retries: {last_error}"
        log.warning(msg)
        if on_result:
            on_result(False, msg)
