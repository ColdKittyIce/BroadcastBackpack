"""
loudness.py — Background loudness analysis for auto-leveling.

Measures each audio file's integrated loudness (LUFS, ITU-R BS.1770 —
the same standard behind Spotify/YouTube/podcast normalization, and
what Mixxx/Station Playlist Studio use for their auto-leveling), then
computes a gain multiplier to bring it to a target level. Analysis
runs on a background thread so it never blocks the UI; results are
cached by file path in config so the same file is never re-analyzed.
"""

import logging
import threading
import queue as _queue

log = logging.getLogger("icecat.loudness")

try:
    import numpy as np
    import pyloudnorm as pyln
    from pedalboard.io import AudioFile
    HAS_LOUDNESS = True
except ImportError:
    HAS_LOUDNESS = False

DEFAULT_TARGET_LUFS = -16.0   # broadcast/podcast-typical target
MAX_GAIN_DB         = 12.0    # safety clamp — never boost a near-silent
                              # or badly-encoded file into a hot mess
MIN_GAIN_DB         = -12.0


def analyze_file(path: str, target_lufs: float = DEFAULT_TARGET_LUFS):
    """Returns (measured_lufs, gain_db, gain_mult) or None on failure.
    Safe to call from any thread — does no UI/config work itself."""
    if not HAS_LOUDNESS:
        return None
    try:
        with AudioFile(path) as f:
            data = f.read(f.frames)
            sr   = f.samplerate
        # pyloudnorm wants shape (samples, channels)
        if data.ndim == 2:
            data = data.T
        meter = pyln.Meter(sr)
        measured = meter.integrated_loudness(data)
        if measured == float("-inf"):
            # Digital silence — don't try to "fix" it, leave it alone.
            return (measured, 0.0, 1.0)
        gain_db = target_lufs - measured
        gain_db = max(MIN_GAIN_DB, min(MAX_GAIN_DB, gain_db))
        gain_mult = 10 ** (gain_db / 20.0)
        return (float(measured), float(gain_db), float(gain_mult))
    except Exception as e:
        log.warning("loudness.py:analyze_file(%s): %s", path, e)
        return None


class LoudnessAnalyzer:
    """Owns a single background worker thread that processes an analysis
    queue, writing results into cfg.config['loudness_cache'] as they
    finish. One instance shared app-wide."""

    def __init__(self, cfg):
        self.cfg = cfg
        self._q = _queue.Queue()
        self._seen = set()  # paths already queued/cached this session
        self._thread = None
        self._running = False
        if HAS_LOUDNESS:
            self._start()

    def _start(self):
        self._running = True
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def _worker(self):
        while self._running:
            try:
                path = self._q.get(timeout=1.0)
            except _queue.Empty:
                continue
            try:
                self._analyze_one(path)
            except Exception as e:
                log.warning("LoudnessAnalyzer worker(%s): %s", path, e)
            finally:
                self._q.task_done()

    def _analyze_one(self, path):
        cache = self.cfg.config.setdefault("loudness_cache", {})
        if path in cache:
            return
        target = self.cfg.config.get("loudness_target_lufs", DEFAULT_TARGET_LUFS)
        result = analyze_file(path, target)
        if result is None:
            return
        measured, gain_db, gain_mult = result
        cache[path] = {"lufs": measured, "gain_db": gain_db, "gain_mult": gain_mult}
        try:
            self.cfg.save()
        except Exception as e:
            log.warning("LoudnessAnalyzer save: %s", e)
        log.info("Loudness analyzed: '%s' -> %.1f LUFS, gain %.1f dB",
                 path, measured, gain_db)

    def enqueue(self, path: str):
        """Queue a file for background analysis if not already cached
        or in flight this session. Safe to call repeatedly/redundantly."""
        if not HAS_LOUDNESS or not path:
            return
        cache = self.cfg.config.get("loudness_cache", {})
        if path in cache or path in self._seen:
            return
        self._seen.add(path)
        self._q.put(path)

    def gain_for(self, path: str) -> float:
        """The gain multiplier to apply for this file right now, or 1.0
        if not analyzed yet / auto-leveling is off / analysis failed."""
        if not self.cfg.config.get("auto_loudness_enabled", True):
            return 1.0
        cache = self.cfg.config.get("loudness_cache", {})
        entry = cache.get(path)
        if not entry:
            return 1.0
        return float(entry.get("gain_mult", 1.0))

    def pending_count(self) -> int:
        return self._q.qsize()

    def stop(self):
        self._running = False
