"""
bpm.py — Lightweight background BPM (tempo) detection.

Estimates each track's BPM using a simple onset-energy autocorrelation
method (numpy/scipy only — no heavyweight audio-analysis library).
Not lab-grade precise, but good enough for DJ-style tempo matching and
beat-count loop lengths, with manual ½x/2x correction as a safety net
for the classic octave-error failure mode. Runs on a background thread
and caches results by file path, same pattern as loudness.py.
"""

import logging
import threading
import queue as _queue

log = logging.getLogger("icecat.bpm")

try:
    import numpy as np
    from pedalboard.io import AudioFile
    HAS_BPM = True
except ImportError:
    HAS_BPM = False

MIN_BPM = 60.0
MAX_BPM = 180.0


def estimate_bpm(path: str):
    """Returns an estimated BPM (float) or None on failure/silence."""
    if not HAS_BPM:
        return None
    try:
        with AudioFile(path) as f:
            # Analyzing the whole file is unnecessary and slow for long
            # tracks — 60s from a bit past the start is plenty and
            # skips likely-silent intros.
            sr = f.samplerate
            skip = int(sr * 5)
            take = int(sr * 60)
            f.seek(min(skip, max(0, f.frames - 1)))
            audio = f.read(min(take, f.frames))
        if audio.ndim == 2:
            mono = audio.mean(axis=0)
        else:
            mono = audio
        if mono.size < sr * 2:
            return None

        # Short-time energy envelope (~50ms windows, ~10ms hop) then
        # half-wave-rectified onset flux — a simple, cheap onset
        # detector that works well enough for steady dance/pop tempos.
        win = max(1, int(sr * 0.05))
        hop = max(1, int(sr * 0.01))
        n_frames = max(1, (len(mono) - win) // hop)
        energy = np.empty(n_frames, dtype=np.float64)
        for i in range(n_frames):
            s = i * hop
            chunk = mono[s:s + win]
            energy[i] = np.sqrt(np.mean(chunk.astype(np.float64) ** 2))
        flux = np.diff(energy)
        flux[flux < 0] = 0.0
        if flux.std() < 1e-9:
            return None  # near-silent / no discernible onsets
        flux = flux - flux.mean()

        # Autocorrelate the onset envelope and look for the strongest
        # peak within the plausible BPM range.
        frame_rate = sr / hop  # onset-envelope frames per second
        min_lag = int(frame_rate * 60.0 / MAX_BPM)
        max_lag = int(frame_rate * 60.0 / MIN_BPM)
        max_lag = min(max_lag, len(flux) - 1)
        if max_lag <= min_lag:
            return None

        autocorr = np.correlate(flux, flux, mode="full")[len(flux) - 1:]
        window = autocorr[min_lag:max_lag]
        if window.size == 0:
            return None
        best_lag = min_lag + int(np.argmax(window))
        if best_lag <= 0:
            return None

        # Octave-error check: the single most common failure mode for
        # a simple autocorrelation detector like this is locking onto
        # exactly half or double the real tempo. Compare the top
        # candidate against its double/half, weighted toward the most
        # common tempo range for dance/pop content (90-140) — a
        # comparably strong correlation there usually IS the real beat.
        TYPICAL_MIN, TYPICAL_MAX = 90.0, 140.0
        candidates = [best_lag]
        if best_lag * 2 < len(autocorr):
            candidates.append(best_lag * 2)
        if best_lag // 2 >= min_lag:
            candidates.append(best_lag // 2)

        best_score, chosen_lag = -1.0, best_lag
        for lag in candidates:
            cand_bpm = 60.0 * frame_rate / lag
            folded = cand_bpm
            while folded < MIN_BPM: folded *= 2
            while folded > MAX_BPM: folded /= 2
            typical_bonus = 1.15 if TYPICAL_MIN <= folded <= TYPICAL_MAX else 1.0
            score = autocorr[lag] * typical_bonus
            if score > best_score:
                best_score, chosen_lag = score, lag

        bpm = 60.0 * frame_rate / chosen_lag

        # Fold into a "DJ-friendly" range (a final safety net — the
        # octave check above should already have picked the right one).
        while bpm < MIN_BPM:
            bpm *= 2
        while bpm > MAX_BPM:
            bpm /= 2
        return round(float(bpm), 1)
    except Exception as e:
        log.warning("bpm.py:estimate_bpm(%s): %s", path, e)
        return None


class BPMAnalyzer:
    """Background worker + cache, same shape as loudness.LoudnessAnalyzer."""

    def __init__(self, cfg):
        self.cfg = cfg
        self._q = _queue.Queue()
        self._seen = set()
        self._running = False
        if HAS_BPM:
            self._running = True
            threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        while self._running:
            try:
                path = self._q.get(timeout=1.0)
            except _queue.Empty:
                continue
            try:
                cache = self.cfg.config.setdefault("bpm_cache", {})
                if path not in cache:
                    bpm = estimate_bpm(path)
                    if bpm is not None:
                        cache[path] = bpm
                        try:
                            self.cfg.save()
                        except Exception as e:
                            log.warning("BPMAnalyzer save: %s", e)
                        log.info("BPM analyzed: '%s' -> %.1f", path, bpm)
            except Exception as e:
                log.warning("BPMAnalyzer worker(%s): %s", path, e)
            finally:
                self._q.task_done()

    def enqueue(self, path: str):
        if not HAS_BPM or not path:
            return
        cache = self.cfg.config.get("bpm_cache", {})
        if path in cache or path in self._seen:
            return
        self._seen.add(path)
        self._q.put(path)

    def bpm_for(self, path: str):
        return self.cfg.config.get("bpm_cache", {}).get(path)
