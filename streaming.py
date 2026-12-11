"""
streaming.py — IceCat Show Companion (Experimental)
Icecast/Shoutcast streaming engine.

Captures audio from a sounddevice input (Voicemeeter virtual output),
encodes to MP3 via lameenc, and pushes to Icecast via HTTP.
Supports both PUT (Icecast 2.4+) and SOURCE (legacy) methods.
Includes auto-reconnect on unexpected dropout.

Optional deps: pip install sounddevice lameenc
"""

import threading, logging, socket, base64, time
from enum import Enum

log = logging.getLogger("icecat.stream")

try:
    import sounddevice as sd
    HAS_SD = True
except ImportError:
    HAS_SD = False

try:
    import lameenc
    HAS_LAME = True
except ImportError:
    HAS_LAME = False


class StreamState(Enum):
    IDLE        = "idle"
    CONNECTING  = "connecting"
    LIVE        = "live"
    RECONNECTING = "reconnecting"
    ERROR       = "error"
    STOPPING    = "stopping"


class StreamEngine:
    CHUNK_FRAMES     = 2048
    RECONNECT_DELAY  = 5      # seconds between reconnect attempts

    def __init__(self, cfg: dict):
        self._cfg          = cfg
        self._state        = StreamState.IDLE
        self._thread       = None
        self._stop_evt     = threading.Event()
        self._cb           = None
        self._sock         = None
        self._encoder      = None
        self._bytes_sent   = 0
        self._connect_time = None
        self._use_chunked  = True
        self._reconnect_count = 0
        self._user_stopped = False   # True when user explicitly stopped

    # ── Public API ────────────────────────────────────────────────

    def set_status_callback(self, fn):
        self._cb = fn

    def start(self):
        if self._state in (StreamState.LIVE, StreamState.CONNECTING,
                           StreamState.RECONNECTING):
            return
        if not HAS_SD:
            self._set_state(StreamState.ERROR,
                "sounddevice not installed — run: pip install sounddevice lameenc")
            return
        if not HAS_LAME:
            self._set_state(StreamState.ERROR,
                "lameenc not installed — run: pip install sounddevice lameenc")
            return
        self._stop_evt.clear()
        self._user_stopped    = False
        self._bytes_sent      = 0
        self._connect_time    = None
        self._reconnect_count = 0
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="icecat-stream")
        self._thread.start()

    def stop(self):
        if self._state == StreamState.IDLE:
            return
        self._user_stopped = True
        self._set_state(StreamState.STOPPING, "Stopping stream…")
        self._stop_evt.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=6)
        self._close_socket()
        self._set_state(StreamState.IDLE, "Stream stopped")

    def update_config(self, cfg: dict):
        """Update credentials without restarting."""
        self._cfg = cfg

    @property
    def state(self):
        return self._state

    @property
    def bytes_sent(self):
        return self._bytes_sent

    @property
    def uptime_seconds(self):
        if self._connect_time and self._state == StreamState.LIVE:
            return time.monotonic() - self._connect_time
        return 0.0

    @property
    def reconnect_count(self):
        return self._reconnect_count

    @staticmethod
    def list_input_devices():
        if not HAS_SD:
            return []
        try:
            return [(i, d["name"])
                    for i, d in enumerate(sd.query_devices())
                    if d["max_input_channels"] > 0]
        except Exception as e:
            log.warning("streaming.py:list_input_devices: %s", e)
            return []

    @staticmethod
    def dependencies_ok():
        return HAS_SD and HAS_LAME

    # ── Internal ─────────────────────────────────────────────────

    def _set_state(self, state: StreamState, msg: str = ""):
        self._state = state
        log.info(f"Stream → {state.value}  {msg}")
        if self._cb:
            try:
                self._cb(state, msg)
            except Exception as e:
                log.warning("streaming.py:_set_state: %s", e)
                pass

    def _run(self):
        cfg = self._cfg
        max_attempts = int(cfg.get("stream_reconnect_attempts", 5))
        auto_reconnect = cfg.get("stream_auto_reconnect", True)

        while not self._stop_evt.is_set():
            success = self._stream_session()
            if self._stop_evt.is_set() or self._user_stopped:
                break
            if not auto_reconnect:
                break
            self._reconnect_count += 1
            if max_attempts > 0 and self._reconnect_count > max_attempts:
                self._set_state(StreamState.ERROR,
                    f"Stream failed after {max_attempts} reconnect attempts")
                break
            self._set_state(StreamState.RECONNECTING,
                f"Reconnecting in {self.RECONNECT_DELAY}s "
                f"(attempt {self._reconnect_count}/{max_attempts})…")
            self._stop_evt.wait(self.RECONNECT_DELAY)

        if not self._user_stopped:
            self._close_socket()
            if self._state not in (StreamState.ERROR, StreamState.STOPPING):
                self._set_state(StreamState.IDLE, "Stream ended")

    def _stream_session(self) -> bool:
        """Attempt one streaming session. Returns True if ended cleanly."""
        cfg        = self._cfg
        host       = cfg.get("stream_host",       "broadcast.dialtribe.com")
        port       = int(cfg.get("stream_port",   80))
        mount      = cfg.get("stream_mount",      "/live")
        user       = cfg.get("stream_user",       "source")
        password   = cfg.get("stream_password",   "")
        bitrate    = int(cfg.get("stream_bitrate",    128))
        samplerate = int(cfg.get("stream_samplerate", 44100))
        device     = cfg.get("stream_audio_device", None)
        if device in ("default", ""):
            device = None
        show_name  = cfg.get("show_name", "Live Show") or "Live Show"
        show_name  = show_name.replace("\r", " ").replace("\n", " ").strip() \
                     or "Live Show"

        self._set_state(StreamState.CONNECTING,
                        f"Connecting to {host}:{port}{mount}…")

        # ── Build encoder ─────────────────────────────────────────
        try:
            enc = lameenc.Encoder()
            enc.set_bit_rate(bitrate)
            enc.set_in_sample_rate(samplerate)
            enc.set_channels(2)
            enc.set_quality(2)
            self._encoder = enc
        except Exception as e:
            self._set_state(StreamState.ERROR, f"Encoder init failed: {e}")
            return False

        # ── Connect + handshake ───────────────────────────────────
        # The Prankcast/Dialtribe server was changed (Nov 2026) and now
        # rejects the old bare "SOURCE ... HTTP/1.0" request (400) and
        # stalls on chunked PUT. Root cause: the new server requires a Host header.
        # Tested 2026-11-26: SOURCE+Host -> 200 OK (tried first),
        # PUT+Expect:100-continue -> 100, chunked PUT -> no reply.
        # Success = the STATUS CODE on the first line is 200 or 100 —
        # never just "200"/"OK" appearing anywhere in the reply.
        creds    = base64.b64encode(f"{user}:{password}".encode()).decode()
        host_hdr = host if port == 80 else f"{host}:{port}"
        ua       = "BroadcastBackpack (libshout-compatible)"
        ice_hdrs = (
            f"Content-Type: audio/mpeg\r\n"
            f"ice-public: 0\r\n"
            f"ice-name: {show_name}\r\n"
            f"ice-genre: Talk/Entertainment\r\n"
            f"ice-audio-info: bitrate={bitrate};"
            f"samplerate={samplerate};channels=2\r\n"
        )
        # (label, request, use_chunked)
        attempts = [
            ("SOURCE", f"SOURCE {mount} HTTP/1.0\r\n"
                       f"Host: {host_hdr}\r\n"
                       f"User-Agent: {ua}\r\n"
                       f"Authorization: Basic {creds}\r\n"
                       f"{ice_hdrs}\r\n", False),
            ("PUT", f"PUT {mount} HTTP/1.1\r\n"
                    f"Host: {host_hdr}\r\n"
                    f"User-Agent: {ua}\r\n"
                    f"Authorization: Basic {creds}\r\n"
                    f"{ice_hdrs}"
                    f"Expect: 100-continue\r\n\r\n", False),
            ("SOURCE/1.1", f"SOURCE {mount} HTTP/1.1\r\n"
                           f"Host: {host_hdr}\r\n"
                           f"User-Agent: {ua}\r\n"
                           f"Authorization: Basic {creds}\r\n"
                           f"{ice_hdrs}\r\n", False),
            ("PUT-chunked", f"PUT {mount} HTTP/1.1\r\n"
                            f"Host: {host_hdr}\r\n"
                            f"User-Agent: {ua}\r\n"
                            f"Authorization: Basic {creds}\r\n"
                            f"{ice_hdrs}"
                            f"Transfer-Encoding: chunked\r\n\r\n", True),
        ]

        sock = None
        connected = False
        method_used = "PUT"
        use_chunked = False
        last_response = ""

        for label, req, chunked in attempts:
            if self._stop_evt.is_set():
                return False
            try:
                sock = socket.create_connection((host, port), timeout=15)
            except Exception as e:
                self._set_state(StreamState.ERROR,
                                f"Cannot connect to {host}:{port} — {e}")
                return False

            try:
                sock.settimeout(5)   # short per-style wait; 4 styles < 20s failsafe
                sock.sendall(req.encode())

                response = b""
                try:
                    while b"\r\n" not in response:
                        chunk = sock.recv(4096)
                        if not chunk:
                            break
                        response += chunk
                        if len(response) > 8192:
                            break
                except socket.timeout:
                    pass

                last_response = response.decode(errors="replace")
                first_line = last_response.split("\r\n")[0].strip()
                log.info(f"[{label}] response: "
                         f"{first_line or '(no reply within 5s)'}")

                parts = first_line.split()
                status = parts[1] if len(parts) >= 2 else ""
                if status in ("200", "100"):
                    sock.settimeout(15)
                    connected   = True
                    method_used = label
                    use_chunked = chunked
                    break
            except Exception as e:
                log.info(f"[{label}] handshake error: {e}")

            try:
                sock.close()
            except Exception as e:
                log.warning("streaming.py:_stream_session: %s", e)
            sock = None

        if not connected:
            first_line = (last_response.split("\r\n")[0].strip()
                          if last_response else "") or "No response"
            self._set_state(StreamState.ERROR,
                            f"Server rejected: {first_line}")
            return False

        self._sock         = sock
        self._connect_time = time.monotonic()
        self._use_chunked  = use_chunked
        self._set_state(StreamState.LIVE,
                        f"● LIVE → {host}:{port}{mount} "
                        f"@ {bitrate}kbps [{method_used}]")

        # ── Audio capture loop ────────────────────────────────────
        clean_exit = False
        try:
            import numpy as np
            with sd.InputStream(device=device,
                                channels=2,
                                samplerate=samplerate,
                                dtype="float32",
                                blocksize=self.CHUNK_FRAMES) as stream:
                while not self._stop_evt.is_set():
                    audio_data, overflowed = stream.read(self.CHUNK_FRAMES)
                    if overflowed:
                        log.warning("Audio buffer overflow")
                    pcm      = (audio_data * 32767).astype("int16")
                    mp3_data = self._encoder.encode(pcm.tobytes())
                    if mp3_data:
                        self._send_audio(sock, mp3_data)

                final = self._encoder.flush()
                if final:
                    self._send_audio(sock, final)
                if self._use_chunked:
                    try:
                        sock.sendall(b"0\r\n\r\n")
                    except Exception as e:
                        log.warning("streaming.py:_stream_session: %s", e)
                        pass
                clean_exit = True

        except Exception as e:
            if not self._stop_evt.is_set():
                log.warning(f"Stream audio error: {e}")

        self._close_socket()
        return clean_exit

    def _send_audio(self, sock, data: bytes):
        if self._use_chunked:
            chunk = f"{len(data):X}\r\n".encode() + data + b"\r\n"
            sock.sendall(chunk)
        else:
            sock.sendall(data)
        self._bytes_sent += len(data)

    def _close_socket(self):
        if self._sock:
            try:
                self._sock.close()
            except Exception as e:
                log.warning("streaming.py:_close_socket: %s", e)
                pass
            self._sock = None
