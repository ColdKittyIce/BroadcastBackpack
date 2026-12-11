"""
backup_recorder.py — Broadcast Backpack
Continuously records the same master-mix audio that goes out to the
live stream, to rotating local MP3 files — a safety net in case the
actual Icecast connection goes down mid-show.

Deliberately fully independent from StreamEngine — its own audio
capture (a second sd.InputStream reading the same configured device),
its own MP3 encoder, its own thread. Starting/stopping this has no
effect on the live stream and vice versa, and critically, it keeps
recording locally even when the internet or Icecast server is
completely unreachable — not just during the brief reconnect blips
StreamEngine's own auto-reconnect already covers.

Most virtual audio devices (VB-Cable, Voicemeeter outputs) support
multiple simultaneous readers in Windows' shared audio mode, so a
second InputStream on the same device alongside the live stream's own
should work — but this hasn't been verified against every possible
audio driver, so it's worth an eye the first time it's used live.
"""

import logging
import threading
import time
from datetime import datetime
from pathlib import Path

from config import get_show_data_dir

log = logging.getLogger("icecat.backup")

try:
    import sounddevice as sd
    HAS_SOUNDDEVICE = True
except ImportError:
    HAS_SOUNDDEVICE = False

try:
    import lameenc
    HAS_LAMEENC = True
except ImportError:
    HAS_LAMEENC = False

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    HAS_NUMPY = False

CHUNK_FRAMES = 2048


def dependencies_ok() -> bool:
    return HAS_SOUNDDEVICE and HAS_LAMEENC and HAS_NUMPY


class BackupRecorder:
    """Owns the lifecycle of the backup-recording thread."""

    def __init__(self, cfg_config: dict, out_dir: Path):
        self._cfg = cfg_config
        self._default_out_dir = out_dir   # fallback if no custom folder set
        self._thread = None
        self._stop_evt = threading.Event()
        self._current_file = None
        self._is_running = False
        # Guards the check-and-set in start()/stop() so a rapid
        # double-trigger (e.g. End Live fired by both a hotkey and a MIDI
        # button, or double-tapped) can't spawn two threads or interleave
        # a start and stop against the _is_running flag.
        self._state_lock = threading.Lock()

    def is_running(self) -> bool:
        return self._is_running

    def current_file(self):
        return self._current_file

    def start(self):
        with self._state_lock:
            if self._is_running:
                return
            if not dependencies_ok():
                log.warning(
                    "backup_recorder.py: sounddevice/lameenc/numpy not all "
                    "available — can't start backup recording")
                return
            self._stop_evt.clear()
            self._is_running = True
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        log.info("BackupRecorder: started")

    def stop(self):
        # Flip state and grab the thread handle under the lock, then join
        # OUTSIDE it — holding the lock across a multi-second join would
        # block is_running()/start() callers for that whole time.
        with self._state_lock:
            if not self._is_running:
                return
            self._is_running = False
            self._stop_evt.set()
            thread = self._thread
        if thread is not None:
            thread.join(timeout=5)
        log.info("BackupRecorder: stopped")

    def _run(self):
        chunk_minutes = max(5, int(
            self._cfg.get("backup_recording_chunk_minutes", 90)))
        samplerate = int(self._cfg.get("stream_samplerate", 44100))
        device = self._cfg.get("stream_audio_device", None)
        if device in ("default", ""):
            device = None
        bitrate = int(self._cfg.get("stream_bitrate", 128))

        # Computed fresh each time recording starts, so a custom Show
        # Data Folder set in Settings (Streaming tab) takes effect on
        # the next recording without needing a restart — falls back to
        # the normal app data folder if no custom one is set.
        custom = (self._cfg or {}).get("show_data_folder", "")
        if custom:
            self._out_dir = get_show_data_dir(self._cfg) / "backup_recordings"
        else:
            self._out_dir = self._default_out_dir
        self._out_dir.mkdir(parents=True, exist_ok=True)

        encoder = [None]
        fh = [None]
        chunk_start = [0.0]

        def _close_chunk():
            if fh[0] is not None:
                try:
                    final = encoder[0].flush()
                    if final:
                        fh[0].write(final)
                except Exception as e:
                    log.warning("BackupRecorder: flush error: %s", e)
                try:
                    fh[0].close()
                except Exception:
                    pass
                fh[0] = None

        def _new_chunk():
            _close_chunk()
            enc = lameenc.Encoder()
            enc.set_bit_rate(bitrate)
            enc.set_in_sample_rate(samplerate)
            enc.set_channels(2)
            enc.set_quality(2)
            encoder[0] = enc
            fname = f"backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp3"
            path = self._out_dir / fname
            fh[0] = open(path, "wb")
            self._current_file = path
            chunk_start[0] = time.monotonic()
            log.info("BackupRecorder: new chunk %s", fname)

        try:
            _new_chunk()
            with sd.InputStream(device=device, channels=2,
                                samplerate=samplerate, dtype="float32",
                                blocksize=CHUNK_FRAMES) as stream:
                while not self._stop_evt.is_set():
                    try:
                        audio_data, overflowed = stream.read(CHUNK_FRAMES)
                        if overflowed:
                            log.warning("BackupRecorder: buffer overflow")
                    except Exception as e:
                        # Transient read hiccup — don't give up, this is
                        # a safety net and should keep trying.
                        log.warning("BackupRecorder: read error: %s", e)
                        time.sleep(0.5)
                        continue

                    pcm = (audio_data * 32767).astype("int16")
                    try:
                        mp3_data = encoder[0].encode(pcm.tobytes())
                        if mp3_data:
                            fh[0].write(mp3_data)
                    except Exception as e:
                        log.warning("BackupRecorder: encode error: %s", e)

                    if time.monotonic() - chunk_start[0] >= chunk_minutes * 60:
                        _new_chunk()
        except Exception as e:
            log.warning("BackupRecorder: fatal error, stopping: %s", e)
        finally:
            _close_chunk()
            self._is_running = False
