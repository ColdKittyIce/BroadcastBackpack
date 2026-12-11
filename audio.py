"""
audio.py — IceCat Show Companion v4.1.0
AudioManager  : pygame-based playback, FX, VU metering
RecorderManager: sounddevice loopback capture, WAV/MP3 export
"""

import os, threading, time, wave, logging, gc
from math import gcd
import numpy as np
import pygame
from pathlib import Path
from datetime import datetime

log = logging.getLogger("icecat.audio")


def _safe_rms(block) -> float:
    """RMS level of an audio block for the level meters. Some drivers
    occasionally hand back a corrupt buffer with absurd/NaN/inf values,
    which overflowed the old `np.mean(data ** 2)` (numpy RuntimeWarning)
    and spiked the meter to 100%. A block like that isn't real audio, so
    it's discarded (reads as 0) instead of measured. Normal blocks are
    clamped to -1..1 and measured in float64 so nothing can overflow."""
    d = np.asarray(block, dtype=np.float64)
    if d.size == 0:
        return 0.0
    if not np.all(np.isfinite(d)) or np.max(np.abs(d)) > 10.0:
        return 0.0          # corrupt driver buffer — ignore it
    np.clip(d, -1.0, 1.0, out=d)
    return float(np.sqrt(np.mean(d * d)))

# ── Optional deps ─────────────────────────────────────────────────
try:
    from pedalboard import (Pedalboard, Reverb, Delay,
                             LowpassFilter, HighpassFilter,
                             PitchShift, Gain,
                             NoiseGate, Compressor, Limiter)
    from pedalboard.io import AudioFile
    HAS_PEDALBOARD = True
except ImportError:
    HAS_PEDALBOARD = False

try:
    from scipy.signal import resample_poly
    HAS_SCIPY_RESAMPLE = True
except ImportError:
    HAS_SCIPY_RESAMPLE = False

if HAS_SCIPY_RESAMPLE:
    log.info("audio.py: resample backend = scipy.signal.resample_poly (fast)")
else:
    log.warning("audio.py: resample backend = np.interp fallback "
                "(SLOW — scipy not importable, check it's actually installed)")

try:
    import sounddevice as sd
    HAS_SOUNDDEVICE = True
except ImportError:
    HAS_SOUNDDEVICE = False

try:
    from pydub import AudioSegment
    HAS_PYDUB = True
except ImportError:
    HAS_PYDUB = False

try:
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    from comtypes import CLSCTX_ALL
    HAS_PYCAW = True
except ImportError:
    HAS_PYCAW = False

# Reserved channels
# NOTE: CH_DECK_B used to be 507, which sat *inside* the soundboard's own
# 0-507 slot range (508 slots) and collided with the last soundboard slot -
# both would have played on the same pygame channel. Reserved channels now
# all live at/above SOUNDBOARD_MAX_SLOTS so they can never overlap a slot.
#
# SOUNDBOARD_MAX_SLOTS is intentionally set far higher than any realistic
# soundboard setup needs (previously a hard 508 cap, which some users were
# already exceeding). Reserved channel positions are fixed constants, not
# computed from actual usage, so a currently-playing sound on Deck B /
# Queue / Recorder / FX preview never has its channel number change under
# it at runtime.
SOUNDBOARD_MAX_SLOTS = 4092  # soundboard uses channels 0-4091
CH_FX_PREV  = 4092   # FX preview
CH_RECORDER = 4093   # tape recorder playback
CH_QUEUE    = 4094   # music queue / Deck A
CH_DECK_B   = 4095   # Deck B
# Pinned buttons previously reused raw pygame channels 0-7, which are
# also the first 8 soundboard slots' channels — a real collision (a
# pinned sound and an ordinary soundboard sound could fight over the
# same channel). Pinned slots now get their own dedicated range.
PINNED_SLOT_BASE = 4096   # pinned buttons use channels 4096-4103


# ═══════════════════════════════════════════════════════════════
# AUDIO MANAGER
# ═══════════════════════════════════════════════════════════════

class AudioManager:
    """
    Wraps pygame.mixer for all soundboard / queue playback.
    Channels 0-4091: soundboard slots
    Channel 4092:    FX preview
    Channel 4093:    tape recorder playback
    Channel 4094:    music queue
    Channel 4095:    Deck B
    """

    def __init__(self):
        self.initialized      = False
        self.loudness_analyzer = None   # attached via attach_loudness() once cfg exists
        self.sounds:    dict  = {}      # idx → pygame.Sound
        self._prefetch_cache: dict    = {}   # path -> pre-decoded Sound
        self._prefetch_inflight: set  = set()  # paths currently decoding
        self._prefetch_lock            = threading.Lock()
        self.raw_sounds:dict  = {}      # idx → file path
        self._board_channel_vol: dict = {}  # board idx -> that button's own volume,
                                             # remembered from play() so
                                             # _update_all_volumes() can recombine
                                             # it with a fresh dynamic mix value
                                             # without touching the Sound object
        self.master_vol       = 1.0
        self.board_vol        = 1.0     # Soundboard volume
        self.queue_vol        = 1.0     # Queue volume (also Deck A)
        self.deck_b_vol       = 1.0     # Deck B volume
        self.board_gain_db    = 0       # Soundboard gain boost/cut (-60 to +12 dB, 0=unity)
        self._vu_deck_a       = 0.0
        self._vu_deck_b       = 0.0
        self._fade_vol        = 1.0
        self._dur_cache:dict  = {}   # path → float seconds
        self._muted           = False
        self._vu_level        = 0.0
        self._vu_rec_level    = 0.0
        self._vu_lock         = threading.Lock()
        self._now_playing:dict = {}
        self._play_order:list  = []
        self._last_gc         = time.monotonic()
        self._gc_interval     = 60.0  # gc every 60 seconds
        self._try_init()

    def _maybe_gc(self):
        """Run garbage collection if enough time has passed."""
        now = time.monotonic()
        if now - self._last_gc > self._gc_interval:
            gc.collect()
            self._last_gc = now
            log.debug("GC cycle completed")

    def _resolve_sdl_output_name(self, name: str) -> str:
        """Match `name` (saved via pycaw's naming convention) against
        SDL's OWN playback device list, and return the exact string SDL
        itself reports — not the pycaw-formatted name we saved. A
        mismatch here means SDL_AUDIO_DEVICE_NAME silently fails to
        match anything, and pygame quietly falls back to the system
        default output with no error at all. That's indistinguishable
        from "working" until you notice audio isn't where you expected."""
        if not name or name == "Default (System)":
            return ""
        if not hasattr(pygame.mixer, "get_sdl_audio_device_names"):
            # Not available on this pygame build — pass the name
            # through as-is (the pre-existing behavior, confirmed
            # working for soundboard/queue routing).
            return name
        try:
            sdl_names = pygame.mixer.get_sdl_audio_device_names(False)
        except Exception as e:
            log.warning("audio.py:_resolve_sdl_output_name: %s", e)
            return name  # best effort — pass through as-is

        needle = name.lower()
        # Exact match first, then substring either direction.
        for sdl_name in sdl_names:
            if sdl_name.lower() == needle:
                return sdl_name
        for sdl_name in sdl_names:
            if needle in sdl_name.lower() or sdl_name.lower() in needle:
                log.info(
                    "audio.py: matched saved output device '%s' -> "
                    "SDL device '%s'", name, sdl_name)
                return sdl_name
        log.warning(
            "audio.py: saved output device '%s' did not match ANY SDL "
            "playback device (%s) — falling back to system default. "
            "Re-select it in Settings -> Audio.",
            name, list(sdl_names))
        return ""

    def _try_init(self, device_name: str = ""):
        try:
            pygame.mixer.quit()
        except Exception as e:
            log.warning("audio.py:_try_init: %s", e)

        def _attempt(name):
            sdl_name = self._resolve_sdl_output_name(name)
            if sdl_name:
                os.environ["SDL_AUDIO_DEVICE_NAME"] = sdl_name
            else:
                os.environ.pop("SDL_AUDIO_DEVICE_NAME", None)
            pygame.mixer.pre_init(44100, -16, 2, 1024)
            pygame.mixer.init()
            pygame.mixer.set_num_channels(4104)  # SOUNDBOARD_MAX_SLOTS (4092) + 4 reserved + 8 pinned

        try:
            _attempt(device_name)
            self.initialized = True
            self.sounds.clear()
            self.raw_sounds.clear()
            log.info(f"Mixer initialised → '{device_name or 'Default'}'")
        except Exception as e:
            log.error(f"Mixer init error: {e}")
            self.initialized = False
            # A saved device name can go stale (renamed, unplugged,
            # driver changed) — fall back to the system default rather
            # than leaving all audio completely dead. Losing every
            # sound mid-show is far worse than silently using the
            # default output; re-select the right device in
            # Settings → Audio when convenient.
            if device_name and device_name != "Default (System)":
                log.warning(
                    f"audio.py:_try_init: '{device_name}' unavailable, "
                    f"falling back to system default")
                try:
                    _attempt("")
                    self.initialized = True
                    self.sounds.clear()
                    self.raw_sounds.clear()
                    log.info("Mixer initialised → Default (fallback)")
                except Exception as e2:
                    log.error(f"Mixer init error (fallback also failed): {e2}")
                    self.initialized = False

    def _delayed_output_monitor(self):
        """Start output VU monitor after a short delay to let mixer settle."""
        time.sleep(1.5)
        try:
            self.start_output_vu_monitor()
        except Exception as e:
            log.warning("audio.py:_delayed_output_monitor: %s", e)

    def reinit(self, device_name: str = ""):
        self._try_init(device_name)

    # ── Device enumeration ────────────────────────────────────────

    @staticmethod
    def _pycaw_list(want_input: bool) -> list[tuple[int, str]]:
        """
        Use pycaw GetAllDevices() with EDataFlow filter to get proper
        Windows FriendlyName for each device — exactly the names shown
        in Windows Sound settings, Voicemeeter, and Mixxx.
        """
        if not HAS_PYCAW:
            return []
        try:
            from pycaw.pycaw import AudioUtilities
            from pycaw.constants import EDataFlow, DEVICE_STATE
            flow = (EDataFlow.eCapture.value
                    if want_input else EDataFlow.eRender.value)
            devs = AudioUtilities.GetAllDevices(
                data_flow=flow,
                device_state=DEVICE_STATE.ACTIVE.value)
            vm, others = [], []
            for d in devs:
                name = d.FriendlyName
                if not name:
                    continue
                (vm if "voicemeeter" in name.lower()
                 else others).append((-1, name))
            return vm + others
        except Exception as e:
            log.warning(f"pycaw device list: {e}")
            return []

    @staticmethod
    def _sd_devices(want_input: bool) -> list[tuple[int, str]]:
        """
        Fallback when pycaw unavailable.
        sounddevice with host-API deduplication.
        """
        if not HAS_SOUNDDEVICE:
            return []
        seen, result = set(), []
        try:
            for i, d in enumerate(sd.query_devices()):
                out_ch = d["max_output_channels"]
                in_ch  = d["max_input_channels"]
                if want_input:
                    if in_ch <= 0 or in_ch < out_ch:
                        continue
                else:
                    if out_ch <= 0 or out_ch < in_ch:
                        continue
                base = d["name"].split(" (")[0].strip()
                key  = base.lower()
                if key in seen:
                    continue
                seen.add(key)
                result.append((i, base))
        except Exception as e:
            log.warning("audio.py:_sd_devices: %s", e)
        return result

    def get_output_devices(self) -> list[tuple[int, str]]:
        """Output devices — proper Windows names via pycaw."""
        devices = [(-1, "Default (System)")]
        devs    = self._pycaw_list(want_input=False)
        if not devs:
            devs = self._sd_devices(want_input=False)
        devices += devs
        return devices

    def get_input_devices(self) -> list[tuple[int, str]]:
        """Input devices — proper Windows names via pycaw."""
        devices = [(-1, "Default (System)")]
        devs    = self._pycaw_list(want_input=True)
        if not devs:
            devs = self._sd_devices(want_input=True)
        devices += devs
        return devices

    # ── FX processing ─────────────────────────────────────────────

    def _apply_fx(self, path: str, fx: dict):
        if not HAS_PEDALBOARD:
            return pygame.mixer.Sound(path)
        try:
            effects = []
            if fx.get("volume",   {}).get("enabled"):
                effects.append(Gain(gain_db=20*(fx["volume"]["value"]-1.0)))
            if fx.get("pitch",    {}).get("enabled"):
                effects.append(PitchShift(semitones=fx["pitch"]["value"]))
            if fx.get("reverb",   {}).get("enabled"):
                rm = fx["reverb"]["value"]
                effects.append(Reverb(room_size=rm, wet_level=rm*0.6))
            if fx.get("echo",     {}).get("enabled"):
                mx = fx["echo"]["value"]
                effects.append(Delay(delay_seconds=0.35,
                                     feedback=mx*0.4, mix=mx))
            if fx.get("lowpass",  {}).get("enabled"):
                effects.append(LowpassFilter(
                    cutoff_frequency_hz=fx["lowpass"]["value"]))
            if fx.get("highpass", {}).get("enabled"):
                effects.append(HighpassFilter(
                    cutoff_frequency_hz=fx["highpass"]["value"]))
            if not effects:
                return pygame.mixer.Sound(path)

            board = Pedalboard(effects)
            with AudioFile(path) as f:
                audio, sr = f.read(f.frames), f.samplerate

            # Ensure stereo — pedalboard effects expect consistent channel depth
            if audio.ndim == 1:
                audio = np.stack([audio, audio])
            elif audio.shape[0] == 1:
                audio = np.vstack([audio, audio])

            if fx.get("speed", {}).get("enabled"):
                    spd = max(0.25, min(4.0, fx["speed"]["value"]))
                    if spd != 1.0:
                        new_len   = int(audio.shape[1] / spd)
                        resampled = np.zeros((audio.shape[0], new_len),
                                             dtype=audio.dtype)
                        for ch in range(audio.shape[0]):
                            resampled[ch] = np.interp(
                                np.linspace(0, audio.shape[1]-1, new_len),
                                np.arange(audio.shape[1]), audio[ch])
                        audio = resampled
            processed = np.clip(board(audio, sr), -1.0, 1.0)

            # Same missing-conversion issue as _decode_sound_direct —
            # pedalboard processes at the file's own rate and doesn't
            # resample to what pygame.mixer is actually initialized at.
            processed = self._resample_to_mixer_rate(processed, sr)

            arr = (processed.T * 32767).astype(np.int16)
            if arr.ndim == 1:
                arr = np.column_stack([arr, arr])
            return pygame.sndarray.make_sound(np.ascontiguousarray(arr))
        except Exception as e:
            log.warning(f"FX error: {e}")
            try:
                return pygame.mixer.Sound(path)
            except Exception as e:
                log.warning("audio.py:_apply_fx: %s", e)
                return None

    # ── Playback ──────────────────────────────────────────────────

    def attach_loudness(self, cfg):
        """Attach the loudness analyzer once cfg is available (cfg is
        constructed before AudioManager elsewhere, so this is a
        separate step rather than a constructor argument)."""
        try:
            from loudness import LoudnessAnalyzer
            self.loudness_analyzer = LoudnessAnalyzer(cfg)
        except Exception as e:
            log.warning("audio.py:attach_loudness: %s", e)

    def _loudness_gain(self, path: str) -> float:
        if self.loudness_analyzer is None or not path:
            return 1.0
        try:
            self.loudness_analyzer.enqueue(path)
            return self.loudness_analyzer.gain_for(path)
        except Exception as e:
            log.warning("audio.py:_loudness_gain: %s", e)
            return 1.0

    def _resample_to_mixer_rate(self, audio: np.ndarray, sr: int) -> np.ndarray:
        """Convert `audio` (shape [channels, samples]) from `sr` to the
        mixer's fixed 44100 Hz, preserving pitch and duration.

        Uses scipy's resample_poly — proper polyphase FIR-filter-based
        rate conversion, and meaningfully faster than naive per-sample
        linear interpolation at the sample counts involved in a full
        track (millions of samples for a multi-minute song). scipy is
        already a hard dependency of this app; the linear-interpolation
        fallback only exists as a last-resort safety net."""
        MIXER_RATE = 44100
        if sr == MIXER_RATE:
            return audio
        if HAS_SCIPY_RESAMPLE:
            g = gcd(int(MIXER_RATE), int(sr))
            up, down = MIXER_RATE // g, sr // g
            return resample_poly(audio, up, down, axis=1)
        nch, nf = audio.shape
        new_len = max(1, int(nf * MIXER_RATE / sr))
        resampled = np.zeros((nch, new_len), dtype=audio.dtype)
        old_idx = np.arange(nf)
        new_idx = np.linspace(0, nf - 1, new_len)
        for ch in range(nch):
            resampled[ch] = np.interp(new_idx, old_idx, audio[ch])
        return resampled

    def _decode_sound_direct(self, path: str):
        """Decode an audio file WITHOUT going through SDL_mixer's own
        file loader (pygame.mixer.Sound(path)) — that internal decoder
        appears to briefly contend with whatever's already playing on
        another channel, causing an audible glitch, regardless of which
        Python thread calls it. Reading the file ourselves via
        pedalboard/numpy and handing pygame a raw sample buffer instead
        (pygame.sndarray.make_sound) skips that internal decoder
        entirely — this is the same technique already used for FX
        processing elsewhere in this file, just applied to the plain
        (no-FX) case too now."""
        if not HAS_PEDALBOARD:
            return pygame.mixer.Sound(path)
        try:
            with AudioFile(path) as f:
                audio = f.read(f.frames)
                sr = f.samplerate
            if audio.ndim == 1:
                audio = np.stack([audio, audio])
            elif audio.shape[0] == 1:
                audio = np.vstack([audio, audio])

            # pygame.mixer is hard-initialized at 44100 Hz (see
            # AudioManager.__init__ below). pygame.sndarray.make_sound()
            # plays a raw array back at whatever rate the mixer was set
            # to — it has no idea what rate the source file actually
            # was, unlike pygame.mixer.Sound(path) (which we're
            # deliberately NOT using here, per the note above) where
            # SDL_mixer handles that conversion internally. Any file
            # that isn't natively 44100 Hz — 48kHz being extremely
            # common — would otherwise play back at the wrong speed and
            # pitch on every single load, not just when seeking.
            audio = self._resample_to_mixer_rate(audio, sr)

            arr = (np.clip(audio, -1.0, 1.0).T * 32767).astype(np.int16)
            if arr.ndim == 1:
                arr = np.column_stack([arr, arr])
            return pygame.sndarray.make_sound(np.ascontiguousarray(arr))
        except Exception as e:
            log.warning("audio.py:_decode_sound_direct(%s): %s", path, e)
            return pygame.mixer.Sound(path)

    def prefetch(self, path: str):
        """Decode `path` ahead of time on a background thread and cache
        the resulting Sound object, keyed by path. If prepare() is
        later called for this same path (no FX), it reuses this
        already-decoded Sound instead of decoding fresh — the decode
        step is the part that can cause a brief audible glitch on
        whatever else is already playing, so doing it ahead of time,
        off the critical path, is what actually fixes that.
        Safe/cheap to call speculatively (e.g. on mouse-down before a
        user has committed to loading a track) — a wasted prefetch
        just gets evicted later, no correctness cost."""
        if not self.initialized or not path or not os.path.exists(path):
            return
        if path in self._prefetch_cache or path in self._prefetch_inflight:
            return
        self._prefetch_inflight.add(path)

        def _worker(p=path):
            try:
                snd = self._decode_sound_direct(p)
                with self._prefetch_lock:
                    self._prefetch_cache[p] = snd
                    # Cap cache size — evict oldest if over budget.
                    if len(self._prefetch_cache) > 6:
                        oldest = next(iter(self._prefetch_cache))
                        if oldest != p:
                            del self._prefetch_cache[oldest]
            except Exception as e:
                log.warning("audio.py:prefetch(%s): %s", p, e)
            finally:
                self._prefetch_inflight.discard(p)

        threading.Thread(target=_worker, daemon=True).start()

    def prepare(self, idx: int, path: str, fx: dict) -> bool:
        """Prepare a sound — FX processing done on a bg thread if needed."""
        if not self.initialized or not path or not os.path.exists(path):
            return False
        # Bounds check — never exceed channel count
        try:
            nc = pygame.mixer.get_num_channels()
            if idx >= nc:
                log.warning(f"Prepare: idx {idx} >= {nc} channels")
                return False
        except Exception as e:
            log.warning("audio.py:prepare: %s", e)
        
        # Free old sound object to prevent memory buildup. Uses pop()
        # with a default instead of an `in` check + separate del — this
        # method can be called concurrently for the same channel (rapid
        # back-to-back loads, e.g. from Auto DJ or Auto-Segue), and a
        # check-then-delete on a shared dict is a real race condition —
        # it's what was producing repeated "KeyError: <channel>"
        # warnings (visible as "audio.py:prepare: 4095", Deck B's
        # channel number, in the log).
        if idx in self.sounds:
            try:
                pygame.mixer.Channel(idx).stop()
            except Exception as e:
                log.warning("audio.py:prepare: %s", e)
        self.sounds.pop(idx, None)

        # Reuse a prefetched (already-decoded) Sound if one's ready and
        # no FX are needed — skips the expensive decode step entirely.
        has_fx_requested = fx and any(
            v.get("enabled") for v in fx.values() if isinstance(v, dict))
        if not has_fx_requested:
            with self._prefetch_lock:
                cached = self._prefetch_cache.pop(path, None)
            if cached is not None:
                try:
                    # Static per-file layer only (loudness leveling). Master
                    # volume / duck fade are NOT baked in here — they're
                    # applied purely at the Channel level in play()/
                    # _update_all_volumes(), so ducking never leaves a
                    # stale low volume baked into this Sound after it
                    # releases.
                    cached.set_volume(self._loudness_gain(path))
                    self.sounds[idx]     = cached
                    self.raw_sounds[idx] = path
                    self._maybe_gc()
                    return True
                except Exception as e:
                    log.warning("audio.py:prepare (prefetched): %s", e)
                    # Fall through to normal decode below.
        
        # Check if any FX are actually enabled
        has_fx = (
            HAS_PEDALBOARD and
            any(v.get("enabled") for v in fx.values()
                if isinstance(v, dict))
        ) if fx else False

        if not has_fx:
            # No FX — fast path, safe on main thread
            try:
                snd = self._decode_sound_direct(path)
                # Static per-file layer only — see note above.
                snd.set_volume(self._loudness_gain(path))
                self.sounds[idx]     = snd
                self.raw_sounds[idx] = path
                self._maybe_gc()
                return True
            except Exception as e:
                log.warning(f"Prepare [{idx}]: {e}")
                return False
        else:
            # FX enabled — process synchronously so play() gets the FX sound
            try:
                snd = self._apply_fx(path, fx)
                if snd:
                    # Static per-file layer only — see note above.
                    snd.set_volume(self._loudness_gain(path))
                    self.sounds[idx]     = snd
                    self.raw_sounds[idx] = path
                    self._maybe_gc()
                    return True
                else:
                    # FX failed — fall back to raw
                    raw_snd = pygame.mixer.Sound(path)
                    # Static per-file layer only — see note above.
                    raw_snd.set_volume(self._loudness_gain(path))
                    self.sounds[idx]     = raw_snd
                    self.raw_sounds[idx] = path
                    self._maybe_gc()
                    return True
            except Exception as e:
                log.warning(f"FX prepare [{idx}]: {e}")
                try:
                    raw_snd = pygame.mixer.Sound(path)
                    # Static per-file layer only — see note above.
                    raw_snd.set_volume(self._loudness_gain(path))
                    self.sounds[idx]     = raw_snd
                    self.raw_sounds[idx] = path
                    self._maybe_gc()
                    return True
                except Exception as e:
                    log.warning("audio.py:prepare: %s", e)
                    return False

    def play(self, idx: int, loop=False, overlap=False, volume=1.0):
        if not self.initialized or idx not in self.sounds:
            return
        try:
            nc = pygame.mixer.get_num_channels()
            if idx >= nc:
                return
            ch = pygame.mixer.Channel(idx)
            if not overlap:
                ch.stop()
            ch.play(self.sounds[idx], loops=-1 if loop else 0)
            # Apply per-button volume combined with appropriate channel volume
            vol_clamped = min(1.0, max(0.0, volume))
            if idx == CH_QUEUE:
                effective_vol = vol_clamped * self._effective_queue_vol()
            elif idx == CH_DECK_B:
                effective_vol = vol_clamped * self._effective_deck_b_vol()
            else:
                # Remember this channel's own per-button volume so
                # _update_all_volumes() can recombine it correctly with a
                # fresh dynamic mix value later (duck engaging/releasing,
                # board slider moving) — instead of overwriting the
                # Sound's own baked-in volume (loudness leveling), which
                # is what silently wiped it out before.
                self._board_channel_vol[idx] = vol_clamped
                effective_vol = vol_clamped * self._effective_board_vol()
            ch.set_volume(effective_vol)
        except Exception as e:
            log.warning(f"Play [{idx}]: {e}")

    def stop(self, idx: int):
        if self.initialized:
            try:
                nc = pygame.mixer.get_num_channels()
                if idx < nc:
                    pygame.mixer.Channel(idx).stop()
            except Exception as e:
                log.warning(f"Stop [{idx}]: {e}")
        self._board_channel_vol.pop(idx, None)

    def fade_stop(self, idx: int, ms: int = 3000):
        if self.initialized:
            pygame.mixer.Channel(idx).fadeout(ms)

    def stop_all(self):
        if self.initialized:
            pygame.mixer.stop()
        self._board_channel_vol.clear()

    def pause_all(self):
        """Freeze every currently-playing channel in place (resumable),
        as opposed to stop_all() which ends playback entirely."""
        if self.initialized:
            pygame.mixer.pause()

    def unpause_all(self):
        """Resume everything frozen by pause_all()."""
        if self.initialized:
            pygame.mixer.unpause()

    def cleanup(self):
        """Free all resources — call on app close."""
        self.stop_all()
        # Free all stored Sound objects
        for idx in list(self.sounds.keys()):
            try:
                del self.sounds[idx]
            except Exception as e:
                log.warning("audio.py:cleanup: %s", e)
        self.sounds.clear()
        self.raw_sounds.clear()
        self._board_channel_vol.clear()
        self._dur_cache.clear()
        self._now_playing.clear()
        self._play_order.clear()
        gc.collect()
        log.info("AudioManager cleanup complete")

    def is_playing(self, idx: int) -> bool:
        if not self.initialized:
            return False
        try:
            nc = pygame.mixer.get_num_channels()
            if idx >= nc:
                return False
            return bool(pygame.mixer.Channel(idx).get_busy())
        except Exception as e:
            log.warning("audio.py:is_playing: %s", e)
            return False

    def any_playing_in_range(self, start: int, count: int) -> bool:
        if not self.initialized:
            return False
        nc = pygame.mixer.get_num_channels()
        return any(pygame.mixer.Channel(start+i).get_busy()
                   for i in range(count) if start+i < nc)

    # ── Now-playing tracker ───────────────────────────────────────

    def notify_play(self, ch: int, label: str, bank: str,
                    path: str, duration: float):
        self._now_playing[ch] = {
            "label":    label, "bank": bank, "path": path,
            "start":    time.monotonic(), "duration": duration,
            "paused":   False, "paused_elapsed": 0.0,
        }
        if ch in self._play_order:
            self._play_order.remove(ch)
        self._play_order.append(ch)
        if len(self._play_order) > 64:
            self._play_order = self._play_order[-32:]

    def notify_pause(self, ch: int):
        """Freeze elapsed-time tracking for one now-playing channel —
        without this, the displayed elapsed time keeps counting up
        from wall-clock time even while actually paused."""
        info = self._now_playing.get(ch)
        if info and not info.get("paused", False):
            info["paused"] = True
            info["paused_elapsed"] = (time.monotonic()
                                       - info.get("start", time.monotonic()))

    def notify_resume(self, ch: int):
        """Resume elapsed-time tracking for one now-playing channel."""
        info = self._now_playing.get(ch)
        if info and info.get("paused", False):
            info["paused"] = False
            info["start"] = time.monotonic() - info.get("paused_elapsed", 0.0)

    def notify_pause_all(self):
        """Freeze elapsed-time tracking for every now-playing channel —
        used alongside pause_all() to catch soundboard channels, which
        have no individual pause/resume widget to hook into."""
        now = time.monotonic()
        for info in self._now_playing.values():
            if not info.get("paused", False):
                info["paused"] = True
                info["paused_elapsed"] = now - info.get("start", now)

    def notify_resume_all(self):
        """Resume elapsed-time tracking for every now-playing channel."""
        now = time.monotonic()
        for info in self._now_playing.values():
            if info.get("paused", False):
                info["paused"] = False
                info["start"] = now - info.get("paused_elapsed", 0.0)

    def get_now_playing(self):
        for ch in reversed(self._play_order):
            if self.is_playing(ch) and ch in self._now_playing:
                return (ch, self._now_playing[ch])
        return None

    def get_sound_duration(self, path: str) -> float:
        if path in self._dur_cache:
            return self._dur_cache[path]
        dur = 0.0
        # Read duration from file metadata (frames / samplerate) rather
        # than fully decoding via pygame.mixer.Sound(...).get_length() —
        # that call touches the same SDL mixer subsystem actual playback
        # uses, and doing it on the main thread (as the async load path
        # does, to know the duration before the real decode even starts)
        # was causing a brief audible glitch on whatever else was
        # already playing. Reading metadata doesn't touch the mixer at
        # all, so it can't interfere with anything currently playing.
        if HAS_PEDALBOARD:
            try:
                with AudioFile(path) as f:
                    dur = f.frames / f.samplerate if f.samplerate else 0.0
            except Exception as e:
                log.warning("audio.py:get_sound_duration (metadata): %s", e)
                dur = 0.0
        if not dur:
            try:
                dur = pygame.mixer.Sound(path).get_length()
            except Exception as e:
                log.warning("audio.py:get_sound_duration: %s", e)
                dur = 0.0
        self._dur_cache[path] = dur
        return dur

    def get_duration_str(self, path: str) -> str:
        s = self.get_sound_duration(path)
        return f"{int(s//60)}:{int(s%60):02d}" if s else "--:--"

    # ── Volume / mute / fade ──────────────────────────────────────

    def _effective_vol(self) -> float:
        if self._muted:
            return 0.0
        return max(0.0, min(1.0, self.master_vol * self._fade_vol))

    def _effective_board_vol(self) -> float:
        """Effective volume for soundboard sounds, including gain boost/cut."""
        if self._muted:
            return 0.0
        # Convert dB gain to linear multiplier: 10^(dB/20).
        # Works for boost (+dB) and cut (-dB) alike — no special-casing
        # needed, unity (1.0x) falls out naturally at 0dB.
        gain_mult = 10 ** (self.board_gain_db / 20.0)
        raw_vol = self.master_vol * self._fade_vol * self.board_vol * gain_mult
        return max(0.0, min(1.0, raw_vol))

    def _effective_queue_vol(self) -> float:
        """Effective volume for queue/music sounds."""
        if self._muted:
            return 0.0
        return max(0.0, min(1.0, self.master_vol * self._fade_vol * self.queue_vol))

    def set_master_volume(self, v: float):
        self.master_vol = max(0.0, min(1.0, float(v)))
        self._update_all_volumes()

    def set_board_volume(self, v: float):
        """Set soundboard volume (0.0 - 1.0)."""
        self.board_vol = max(0.0, min(1.0, float(v)))
        self._update_all_volumes()

    def set_board_gain_db(self, db: float):
        """Set soundboard gain boost/cut (-60 to +12 dB; 0 = unity)."""
        self.board_gain_db = max(-60.0, min(12.0, float(db)))
        self._update_all_volumes()

    def set_queue_volume(self, v: float):
        """Set queue/music volume (0.0 - 1.0)."""
        self.queue_vol = max(0.0, min(1.0, float(v)))
        # Update queue channel specifically
        try:
            if self.initialized:
                pygame.mixer.Channel(CH_QUEUE).set_volume(self._effective_queue_vol())
        except Exception as e:
            log.warning("audio.py:set_queue_volume: %s", e)
            pass

    def set_deck_b_volume(self, v: float):
        """Set Deck B volume (0.0 - 1.0)."""
        self.deck_b_vol = max(0.0, min(1.0, float(v)))
        try:
            if self.initialized:
                eff = max(0.0, min(1.0, self.master_vol * self._fade_vol * self.deck_b_vol))
                pygame.mixer.Channel(CH_DECK_B).set_volume(eff)
        except Exception as e:
            log.warning("audio.py:set_deck_b_volume: %s", e)

    def _effective_deck_b_vol(self) -> float:
        if self._muted:
            return 0.0
        return max(0.0, min(1.0, self.master_vol * self._fade_vol * self.deck_b_vol))

    def get_deck_vu(self, deck: str) -> float:
        """Return a simple VU value for 'A' or 'B' deck."""
        ch_idx = CH_QUEUE if deck == "A" else CH_DECK_B
        attr   = "_vu_deck_a" if deck == "A" else "_vu_deck_b"
        try:
            busy = self.initialized and pygame.mixer.Channel(ch_idx).get_busy()
        except Exception:
            busy = False
        cur = getattr(self, attr, 0.0)
        if busy:
            vol = self._effective_queue_vol() if deck == "A" else self._effective_deck_b_vol()
            cur = min(0.85, cur * 0.10 + 0.85 * 0.90 * vol)
        else:
            cur = max(0.0, cur - 0.18)
        setattr(self, attr, cur)
        return cur

    def _update_all_volumes(self):
        """Update volumes on all channels."""
        board_ev  = self._effective_board_vol()
        queue_ev  = self._effective_queue_vol()
        deck_b_ev = self._effective_deck_b_vol()
        # Soundboard channels (0-507, below the reserved range). Applied
        # via Channel.set_volume(), never Sound.set_volume(). The Sound's
        # own volume holds that file's static, one-time-baked loudness
        # leveling gain — touching it here used to silently wipe that out
        # (and any per-button volume) every time the duck or a slider
        # moved. Recombine each channel's own remembered per-button volume
        # with the fresh dynamic mix value instead.
        for idx in list(self.sounds.keys()):
            if idx < SOUNDBOARD_MAX_SLOTS:
                try:
                    btn_vol = self._board_channel_vol.get(idx, 1.0)
                    pygame.mixer.Channel(idx).set_volume(btn_vol * board_ev)
                except Exception as e:
                    log.warning("audio.py:_update_all_volumes board: %s", e)
        # Queue / Deck A channel
        try:
            if self.initialized:
                pygame.mixer.Channel(CH_QUEUE).set_volume(queue_ev)
        except Exception as e:
            log.warning("audio.py:_update_all_volumes: %s", e)
        # Deck B channel
        try:
            if self.initialized:
                pygame.mixer.Channel(CH_DECK_B).set_volume(deck_b_ev)
        except Exception as e:
            log.warning("audio.py:_update_all_volumes deck_b: %s", e)

    def set_performance_fade(self, v: float):
        self._fade_vol = max(0.0, min(1.0, float(v)))
        self._update_all_volumes()

    def set_muted(self, muted: bool):
        self._muted = muted
        self._update_all_volumes()

    def toggle_mute(self) -> bool:
        self.set_muted(not self._muted)
        return self._muted

    @property
    def muted(self) -> bool:
        return self._muted

    def get_performance_fade(self) -> float:
        return self._fade_vol

    # ── VU levels ─────────────────────────────────────────────────

    def get_vu_level(self) -> float:
        """Snappy VU for soundboard/queue channels."""
        ev     = self._effective_vol()
        # Only check channels that actually have a soundboard sound loaded,
        # rather than blindly scanning a fixed range. The old range(248)
        # was a stale bound from before SOUNDBOARD_MAX_SLOTS was raised to
        # 4092 — any sound playing on a higher-bank channel (>=248) never
        # registered on the meter. Iterating self.sounds is both correct
        # for the full channel range and cheaper than a 4092-wide scan.
        active = 0
        if self.initialized:
            for i in self.sounds.keys():
                if i < SOUNDBOARD_MAX_SLOTS:
                    try:
                        if pygame.mixer.Channel(i).get_busy():
                            active += 1
                    except Exception:
                        pass
        try:
            if self.initialized and pygame.mixer.Channel(CH_QUEUE).get_busy():
                active += 1
        except Exception as e:
            log.warning("audio.py:get_vu_level: %s", e)
            pass
        with self._vu_lock:
            if active == 0 or ev < 0.01:
                self._vu_level = max(0.0, self._vu_level - 0.30)  # faster decay
            else:
                raw    = min(1.0, 0.25 + active * 0.14)
                target = raw * ev
                self._vu_level = self._vu_level * 0.05 + target * 0.95  # fast attack
        return self._vu_level

    def get_recorder_vu_level(self) -> float:
        """VU for tape recorder playback channel."""
        if not hasattr(self, "_vu_rec"):
            self._vu_rec = 0.0
        try:
            busy = self.initialized and pygame.mixer.Channel(CH_RECORDER).get_busy()
        except Exception as e:
            log.warning("audio.py:get_recorder_vu_level: %s", e)
            busy = False
        if busy:
            self._vu_rec = min(0.72, self._vu_rec * 0.12 + 0.72 * 0.88)
        else:
            self._vu_rec = max(0.0, self._vu_rec - 0.20)
        return self._vu_rec

    def get_soundboard_vu_level(self) -> float:
        """VU for soundboard channels based on active channel count."""
        if not hasattr(self, "_vu_board"):
            self._vu_board = 0.0
        active = 0
        if self.initialized:
            # Iterate loaded soundboard sounds rather than a fixed range —
            # see note in get_vu_level(). range(248) missed any sound on a
            # channel >=248 once SOUNDBOARD_MAX_SLOTS grew to 4092.
            for i in self.sounds.keys():
                if i < SOUNDBOARD_MAX_SLOTS:
                    try:
                        if pygame.mixer.Channel(i).get_busy():
                            active += 1
                    except Exception as e:
                        log.warning("audio.py:get_soundboard_vu_level: %s", e)
        ev = self._effective_board_vol()
        if active == 0 or ev < 0.01:
            self._vu_board = max(0.0, self._vu_board - 0.30)
        else:
            raw    = min(1.0, 0.25 + active * 0.18)
            target = raw * ev
            self._vu_board = self._vu_board * 0.05 + target * 0.95
        return self._vu_board

    def get_queue_vu_level(self) -> float:
        """VU for queue/Deck A based on channel busy state."""
        if not hasattr(self, "_vu_queue"):
            self._vu_queue = 0.0
        ev = self._effective_queue_vol()
        try:
            busy = self.initialized and pygame.mixer.Channel(CH_QUEUE).get_busy()
        except Exception as e:
            log.warning("audio.py:get_queue_vu_level: %s", e)
            busy = False
        if busy and ev > 0.01:
            self._vu_queue = min(0.85, self._vu_queue * 0.08 + 0.85 * 0.92 * ev)
        else:
            self._vu_queue = max(0.0, self._vu_queue - 0.18)
        return self._vu_queue

    def start_broadcast_vu_monitor(self, device_name: str = ""):
        """
        Start a background sounddevice stream to read levels from a
        specific Windows audio device (e.g. a Voicemeeter output).
        Does NOT start if no device is selected — avoids reading the
        wrong device and showing erratic levels on silence.
        """
        if not HAS_SOUNDDEVICE:
            return

        # Don't auto-open on Default — user must pick an explicit device
        if not device_name or device_name in ("Default (System)", ""):
            self._stop_broadcast_vu_monitor()
            if not hasattr(self, "_vu_broadcast"):
                self._vu_broadcast = 0.0
            if not hasattr(self, "_vu_broadcast_lock"):
                self._vu_broadcast_lock = threading.Lock()
            return

        self._stop_broadcast_vu_monitor()
        if not hasattr(self, "_vu_broadcast"):
            self._vu_broadcast = 0.0
        if not hasattr(self, "_vu_broadcast_lock"):
            self._vu_broadcast_lock = threading.Lock()

        NOISE_FLOOR = 0.004   # below this RMS → treat as silence

        def _callback(indata, frames, time_info, status):
            rms = _safe_rms(indata)
            if rms < NOISE_FLOOR:
                rms = 0.0
            with self._vu_broadcast_lock:
                cur = self._vu_broadcast
                if rms > cur:
                    self._vu_broadcast = cur * 0.1 + rms * 0.9  # fast attack
                else:
                    self._vu_broadcast = max(0.0, cur - 0.15)   # fast decay

        try:
            dev = None
            devs = sd.query_devices()
            for i, d in enumerate(devs):
                if d["name"] == device_name and d["max_input_channels"] > 0:
                    dev = i
                    break
            if dev is None:
                log.warning(f"audio.py:start_broadcast_vu_monitor: device {device_name!r} not found")
                return
            self._broadcast_stream = sd.InputStream(
                samplerate=44100, channels=1,
                dtype="float32", device=dev,
                blocksize=2048,
                callback=_callback)
            self._broadcast_stream.start()
            log.info(f"Broadcast VU monitor started (device={device_name!r})")
        except Exception as e:
            log.warning(f"audio.py:start_broadcast_vu_monitor: {e}")
            self._broadcast_stream = None

    def _stop_broadcast_vu_monitor(self):
        stream = getattr(self, "_broadcast_stream", None)
        if stream:
            try:
                stream.stop()
                stream.close()
            except Exception as e:
                log.warning("audio.py:_stop_broadcast_vu_monitor: %s", e)
            self._broadcast_stream = None

    def get_broadcast_vu_level(self) -> float:
        """Return the current broadcast device VU level (0.0–1.0)."""
        if not hasattr(self, "_vu_broadcast"):
            return 0.0
        with getattr(self, "_vu_broadcast_lock", threading.Lock()):
            return min(1.0, self._vu_broadcast * 6.0)


# ═══════════════════════════════════════════════════════════════
# RECORDER MANAGER
# ═══════════════════════════════════════════════════════════════

class RecorderManager:
    """
    Captures system loopback via sounddevice, stores in memory,
    auto-saves on stop. Playback via pygame channel 249.

    States: idle | recording | stopped | playing
    """

    SAMPLERATE = 44100
    CHANNELS   = 2
    CHUNK_SECS = 0.1

    def __init__(self, recording_dir: Path):
        self.recording_dir  = Path(recording_dir)
        self.recording_dir.mkdir(parents=True, exist_ok=True)
        self._state          = "idle"
        self._chunks: list   = []
        self._stream         = None
        self._active_samplerate = self.SAMPLERATE  # set per-session in start_recording()
        self._lock           = threading.Lock()
        self._rec_start      = None
        self._current_file   = None
        self._pb_snd         = None
        self._pb_start       = None
        self._pb_loop        = False
        self._pb_len         = 0.0
        self._fx_token       = 0    # incremented to cancel in-flight fx threads
        self._fx_lock        = threading.Lock()
        self._tmp_files: list = []  # temp fx files to clean up
        self._fx_thread      = None # current FX processing thread
        self._last_gc        = time.monotonic()
        self._ensure_mixer()

    def _ensure_mixer(self):
        try:
            if not pygame.mixer.get_init():
                pygame.mixer.init(44100, -16, 2, 1024)
                pygame.mixer.set_num_channels(4104)  # SOUNDBOARD_MAX_SLOTS (4092) + 4 reserved + 8 pinned
        except Exception as e:
            log.warning(f"Recorder mixer: {e}")

    # ── State ─────────────────────────────────────────────────────

    @property
    def state(self) -> str:
        return self._state

    def is_recording(self) -> bool:
        return self._state == "recording"

    def is_playing(self) -> bool:
        try:
            nc = pygame.mixer.get_num_channels()
            if CH_RECORDER >= nc:
                log.warning(
                    "RecorderManager.is_playing: CH_RECORDER=%d but "
                    "pygame only has %d channels — recorder channel is "
                    "out of range, playback would be silent.",
                    CH_RECORDER, nc)
                return False
            return bool(pygame.mixer.Channel(CH_RECORDER).get_busy())
        except Exception as e:
            log.warning("audio.py:is_playing: %s", e)
            return False

    # ── Recording ─────────────────────────────────────────────────

    def start_recording(self, input_device: str = "") -> bool:
        if self._state == "recording" or not HAS_SOUNDDEVICE:
            return False
        self._chunks    = []
        self._rec_start = time.monotonic()
        try:
            dev = self._find_input_device(input_device)
            # Use the SELECTED device's own sample rate rather than
            # assuming 44100 — Voicemeeter's virtual devices (and many
            # others) commonly only accept their own configured rate
            # (e.g. 48000, matching Voicemeeter's own Hardware Out
            # setting) over MME, and opening a stream at a rate the
            # device doesn't support fails outright with PortAudio
            # error -9997 "Invalid sample rate".
            sr = self.SAMPLERATE
            if dev is not None:
                try:
                    dev_info = sd.query_devices(dev, kind="input")
                    dev_sr = int(dev_info.get("default_samplerate") or 0)
                    if dev_sr:
                        sr = dev_sr
                except Exception as e:
                    log.warning(
                        "RecorderManager.start_recording: couldn't read "
                        "device sample rate, using default %dHz: %s",
                        self.SAMPLERATE, e)
            self._active_samplerate = sr
            self._stream = sd.InputStream(
                samplerate=sr, channels=self.CHANNELS,
                dtype="float32", device=dev,
                blocksize=int(sr * self.CHUNK_SECS),
                callback=self._callback)
            self._stream.start()
            self._state = "recording"
            log.info(f"Recording started (device={dev!r}, samplerate={sr})")
            return True
        except Exception as e:
            log.error(f"Record start error: {e}")
            self._stream = None
            self._state  = "idle"
            return False

    def _find_input_device(self, preferred: str = ""):
        if not HAS_SOUNDDEVICE:
            return None
        try:
            devs = sd.query_devices()
            if preferred and preferred != "Default (System)":
                candidates = []
                for i, d in enumerate(devs):
                    if (preferred.lower() in d["name"].lower()
                            and d["max_input_channels"] > 0):
                        try:
                            api_name = sd.query_hostapis(
                                d["hostapi"])["name"]
                        except Exception:
                            api_name = ""
                        candidates.append((i, d["name"], api_name))
                if candidates:
                    # Windows commonly lists the SAME device once per
                    # host API (MME, WASAPI, WDM-KS, DirectSound).
                    # Voicemeeter typically only listens on the MME or
                    # WASAPI variant — writing to a DirectSound/WDM-KS
                    # variant with the identical name produces no error
                    # at all, just silence on Voicemeeter's end.
                    if len(candidates) > 1:
                        log.info(
                            "RecorderManager._find_input_device: %d "
                            "devices matched '%s' across host APIs: %s",
                            len(candidates), preferred,
                            [(n, a) for _, n, a in candidates])
                    for want_api in ("MME", "Windows DirectSound",
                                    "Windows WASAPI"):
                        for i, n, a in candidates:
                            if a == want_api:
                                log.info(
                                    "RecorderManager._find_input_device: "
                                    "preferring %s variant -> '%s' (idx %d)",
                                    want_api, n, i)
                                return i
                    i, n, a = candidates[0]
                    log.info(
                        "RecorderManager._find_input_device: no MME/WASAPI "
                        "variant found, using '%s' (idx %d, %s)", n, i, a)
                    return i
                log.warning(
                    "RecorderManager._find_input_device: configured "
                    "device '%s' did NOT match any input device by exact "
                    "name — falling back to a Voicemeeter/Stereo Mix "
                    "guess instead. This can silently record the wrong "
                    "(possibly silent) source.", preferred)
            for i, d in enumerate(devs):
                nl = d["name"].lower()
                if d["max_input_channels"] > 0 and "voicemeeter" in nl:
                    log.info(
                        "RecorderManager._find_input_device: falling "
                        "back to Voicemeeter match -> '%s' (idx %d)",
                        d["name"], i)
                    return i
            for i, d in enumerate(devs):
                nl = d["name"].lower()
                if d["max_input_channels"] > 0 and any(
                        k in nl for k in ("stereo mix","loopback","wave out")):
                    log.info(
                        "RecorderManager._find_input_device: falling "
                        "back to Stereo Mix/loopback match -> '%s' (idx %d)",
                        d["name"], i)
                    return i
        except Exception as e:
            log.warning("audio.py:_find_input_device: %s", e)
            pass
        return None

    def _callback(self, indata, frames, time_info, status):
        with self._lock:
            self._chunks.append(indata.copy())

    def stop_recording(self):
        if self._state != "recording":
            return
        try:
            if self._stream:
                self._stream.stop()
                self._stream.close()
                self._stream = None
        except Exception as e:
            log.warning(f"Record stop error: {e}")
        self._state = "stopped"
        log.info(f"Recording stopped — {len(self._chunks)} chunks")

    def stop_and_save(self, fmt: str = "wav") -> Path | None:
        """Stop recording, auto-save, pre-load for playback."""
        self.stop_recording()
        # Take a safe snapshot of chunks under lock before saving
        with self._lock:
            if not self._chunks:
                return None
            chunks_snapshot = list(self._chunks)
            self._chunks = []
        path = self._save_chunks(chunks_snapshot, fmt=fmt)
        if path:
            try:
                peak = float(np.max(np.abs(np.concatenate(chunks_snapshot))))
                log.info(
                    "RecorderManager.stop_and_save: peak level of "
                    "recorded audio = %.4f (near 0 means the recording "
                    "device likely captured silence, not your voice)",
                    peak)
            except Exception as e:
                log.warning("RecorderManager.stop_and_save peak check: %s", e)
            try:
                snd = pygame.mixer.Sound(str(path))
                self._pb_snd = snd
                self._pb_len = snd.get_length()
                self._current_file = str(path)
            except Exception as e:
                log.warning(f"Pre-load error: {e}")
        return path

    def get_elapsed(self) -> float:
        if self._rec_start is None or self._state != "recording":
            return 0.0
        return time.monotonic() - self._rec_start

    # ── Save / discard ────────────────────────────────────────────

    def save(self, fmt: str = "wav") -> Path | None:
        with self._lock:
            if not self._chunks:
                return None
            chunks_snapshot = list(self._chunks)
            self._chunks = []
        return self._save_chunks(chunks_snapshot, fmt=fmt)

    def _save_chunks(self, chunks: list, fmt: str = "wav") -> Path | None:
        """Write a snapshot of chunks to disk — safe to call from any thread."""
        if not chunks:
            return None
        ts       = datetime.now().strftime("%Y%m%d_%H%M%S")
        wav_path = self.recording_dir / f"recording_{ts}.wav"
        try:
            audio = np.concatenate(chunks, axis=0)
            i16   = (audio * 32767).astype(np.int16)
            with wave.open(str(wav_path), "w") as wf:
                wf.setnchannels(self.CHANNELS)
                wf.setsampwidth(2)
                wf.setframerate(getattr(self, "_active_samplerate", self.SAMPLERATE))
                wf.writeframes(i16.tobytes())
            if fmt == "mp3" and HAS_PYDUB:
                mp3 = wav_path.with_suffix(".mp3")
                AudioSegment.from_wav(str(wav_path)).export(
                    str(mp3), format="mp3", bitrate="192k")
                wav_path.unlink()
                final = mp3
            else:
                final = wav_path
            self._state        = "idle"
            self._current_file = str(final)
            log.info(f"Saved → {final}")
            return final
        except Exception as e:
            log.error(f"Save error: {e}")
            return None

    def discard(self):
        with self._lock:
            self._chunks = []
        self._state = "idle"

    def set_recordings_folder(self, path: str):
        p = Path(path)
        try:
            p.mkdir(parents=True, exist_ok=True)
            self.recording_dir = p
        except Exception as e:
            log.warning(f"Set folder error: {e}")

    def delete_file(self, path: str) -> bool:
        try:
            p = Path(path)
            if p.exists():
                p.unlink()
                return True
        except Exception as e:
            log.warning(f"Delete error: {e}")
        return False

    # ── Playback ──────────────────────────────────────────────────

    def load_and_play(self, path: str, loop: bool = False) -> bool:
        self.stop_playback()
        try:
            nc = pygame.mixer.get_num_channels()
            log.info("RecorderManager.load_and_play: CH_RECORDER=%d, "
                     "pygame channels=%d", CH_RECORDER, nc)
            if CH_RECORDER >= nc:
                log.warning(
                    "RecorderManager.load_and_play: CH_RECORDER=%d is "
                    "out of range for pygame's current %d channels — "
                    "playback would be silent even though pygame may "
                    "not raise an error for it. Something reset the "
                    "channel count after AudioManager set it up.",
                    CH_RECORDER, nc)
                return False
            snd = pygame.mixer.Sound(str(path))
            self._pb_snd   = snd
            self._pb_len   = snd.get_length()
            self._pb_loop  = loop
            self._pb_start = time.monotonic()
            self._current_file = str(path)
            pygame.mixer.Channel(CH_RECORDER).play(
                snd, loops=-1 if loop else 0)
            self._state = "playing"
            return True
        except Exception as e:
            log.warning(f"Playback error: {e}")
            return False

    def stop_playback(self):
        try:
            pygame.mixer.Channel(CH_RECORDER).stop()
        except Exception as e:
            log.warning("audio.py:stop_playback: %s", e)
            pass
        # Free old sound object
        if self._pb_snd is not None:
            try:
                del self._pb_snd
            except Exception as e:
                log.warning("audio.py:stop_playback: %s", e)
                pass
            self._pb_snd = None
        if self._state == "playing":
            self._state = "idle"
        self._pb_start = None

    def get_playback_position(self) -> float:
        if self._pb_start is None or not self.is_playing():
            return 0.0
        elapsed = time.monotonic() - self._pb_start
        if self._pb_loop:
            return elapsed % max(self._pb_len, 0.001)
        return min(elapsed, self._pb_len)

    def get_playback_length(self) -> float:
        return self._pb_len

    # ── Effect processing ─────────────────────────────────────────

    def apply_effects_and_play(self, path: str, fx_set: set,
                                fx_cfg: dict, loop: bool = False,
                                on_done=None):
        """Process file with effects in bg thread then play.
        Waits for any previous FX thread to finish before starting.
        """
        # Wait for previous FX thread to complete (max 2 seconds)
        if self._fx_thread and self._fx_thread.is_alive():
            self._fx_thread.join(timeout=2.0)
        
        with self._fx_lock:
            self._fx_token += 1
            my_token = self._fx_token

        def _worker():
            result = self._process_effects(path, fx_set, fx_cfg)
            # Check if we were cancelled by a newer request
            with self._fx_lock:
                if my_token != self._fx_token:
                    # Clean up temp file if we made one
                    if result and result != path:
                        try: Path(result).unlink(missing_ok=True)
                        except Exception: pass
                    return
            target = result if result else path
            ok = self.load_and_play(target, loop=loop)
            # Track and clean old temp files — keep only 1
            if result and result != path:
                with self._fx_lock:
                    self._tmp_files.append(result)
                    while len(self._tmp_files) > 1:
                        old = self._tmp_files.pop(0)
                        try: Path(old).unlink(missing_ok=True)
                        except Exception: pass
            # Periodic garbage collection
            if time.monotonic() - self._last_gc > 30.0:
                gc.collect()
                self._last_gc = time.monotonic()
            if on_done:
                try:
                    on_done(ok)
                except Exception as e:
                    log.warning("audio.py:_worker: %s", e)
                    pass  # widget may have been destroyed
        
        self._fx_thread = threading.Thread(target=_worker, daemon=True)
        self._fx_thread.start()

    def _process_effects(self, src: str, fx_set: set,
                          fx_cfg: dict) -> str | None:
        try:
            import tempfile

            def _p(key, param, default):
                return fx_cfg.get(key, {}).get(param, default)

            # Load
            try:
                with AudioFile(src) as f:
                    audio, sr = f.read(f.frames), f.samplerate
                HAS_PB = True
            except Exception as e:
                log.warning("audio.py:_process_effects: %s", e)
                HAS_PB = False
                with wave.open(src, "rb") as wf:
                    sr    = wf.getframerate()
                    nch   = wf.getnchannels()
                    raw   = wf.readframes(wf.getnframes())
                    samp  = np.frombuffer(raw, np.int16).astype(np.float32)
                    samp /= 32768.0
                    audio = samp.reshape(-1, nch).T

            # Pedalboard effects
            if HAS_PB and HAS_PEDALBOARD:
                fx = []
                if "chipmunk" in fx_set:
                    fx.append(PitchShift(
                        semitones=_p("chipmunk","semitones",6.0)))
                elif "deep" in fx_set:
                    fx.append(PitchShift(
                        semitones=_p("deep","semitones",-6.0)))
                if "reverb" in fx_set:
                    rs  = _p("reverb","room_size",0.75)
                    wet = _p("reverb","wet",0.5)
                    fx.append(Reverb(room_size=rs, wet_level=wet,
                                     dry_level=1-wet))
                if "echo" in fx_set:
                    fx.append(Delay(
                        delay_seconds=_p("echo","delay",0.4),
                        feedback=_p("echo","feedback",0.45),
                        mix=_p("echo","mix",0.5)))
                if "lofi" in fx_set:
                    fx.append(LowpassFilter(
                        cutoff_frequency_hz=_p("lofi","lowpass",3200.0)))
                    fx.append(HighpassFilter(
                        cutoff_frequency_hz=_p("lofi","highpass",500.0)))
                    fx.append(Gain(gain_db=-3))
                if fx:
                    audio = Pedalboard(fx)(audio, sr)

            # Speed
            if "chipmunk" in fx_set:
                audio = self._resample(audio,
                                       _p("chipmunk","speed",1.35))
            elif "deep" in fx_set:
                audio = self._resample(audio, _p("deep","speed",0.72))

            if "reverse" in fx_set:
                audio = audio[:, ::-1]

            audio = np.clip(audio, -1.0, 1.0)
            out   = (audio.T * 32767).astype(np.int16)
            if out.ndim == 1:
                out = np.column_stack([out, out])

            tmp = tempfile.NamedTemporaryFile(
                suffix=".wav", delete=False, dir=self.recording_dir)
            tmp.close()
            with wave.open(tmp.name, "wb") as wf:
                wf.setnchannels(out.shape[1])
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(out.tobytes())
            return tmp.name
        except Exception as e:
            log.warning(f"Effect processing: {e}")
            return None

    def _resample(self, audio: np.ndarray, factor: float) -> np.ndarray:
        nch, nf = audio.shape
        new_len = max(1, int(nf / factor))
        out     = np.zeros((nch, new_len), dtype=audio.dtype)
        for c in range(nch):
            out[c] = np.interp(
                np.linspace(0, nf-1, new_len),
                np.arange(nf), audio[c])
        return out

    def cleanup(self):
        """Free all resources — call on app close."""
        self.stop_playback()
        self.stop_recording()
        # Wait for FX thread to finish
        if self._fx_thread and self._fx_thread.is_alive():
            self._fx_thread.join(timeout=1.0)
        # Delete all temp files
        with self._fx_lock:
            for tmp in self._tmp_files:
                try: Path(tmp).unlink(missing_ok=True)
                except Exception: pass
            self._tmp_files.clear()
        # Clear recording chunks
        with self._lock:
            self._chunks.clear()
        # Free playback sound
        if self._pb_snd:
            try: del self._pb_snd
            except Exception: pass
            self._pb_snd = None
        gc.collect()
        log.info("RecorderManager cleanup complete")

    # ── Recordings list ───────────────────────────────────────────

    def list_recordings(self) -> list[dict]:
        out = []
        try:
            for p in sorted(self.recording_dir.iterdir(),
                            key=lambda f: f.stat().st_mtime, reverse=True):
                if p.suffix.lower() in (".wav", ".mp3"):
                    mt = datetime.fromtimestamp(p.stat().st_mtime)
                    out.append({
                        "path":        str(p),
                        "filename":    p.name,
                        "size_mb":     round(p.stat().st_size/1_048_576, 1),
                        "recorded_at": mt.strftime("%Y-%m-%d %H:%M"),
                    })
        except Exception as e:
            log.warning(f"List recordings: {e}")
        return out


# ═══════════════════════════════════════════════════════════════
# MIC MANAGER
# ═══════════════════════════════════════════════════════════════

class MicManager:
    """
    Controls the Windows default input device (mute/gain) via pycaw,
    reads live mic level via sounddevice, and runs auto-ducking of
    the performance fade slider when voice is detected.
    """

    POLL_MS      = 80    # mic level poll interval

    def __init__(self, cfg):
        self.cfg            = cfg
        self._muted         = False
        self._pre_mute_vol  = 1.0   # volume before mute
        self._level         = 0.0
        self._level_lock    = threading.Lock()
        self._duck_active   = False
        self._pre_duck_fade = 1.0
        self._vol_intf      = None

        # Init with saved device (or default mic)
        saved = cfg.config.get("mic_input_device", "Default (System)")
        self.reinit(saved)

        # Start mic level polling thread
        if HAS_SOUNDDEVICE:
            threading.Thread(target=self._poll_level,
                             daemon=True).start()

    def reinit(self, device_name: str = "Default (System)"):
        """Bind to the named Windows input device via pycaw."""
        self._vol_intf = None
        if not HAS_PYCAW:
            return
        try:
            from pycaw.pycaw import AudioUtilities
            from pycaw.constants import EDataFlow, DEVICE_STATE
            # Get active capture devices with proper FriendlyNames
            devs = AudioUtilities.GetAllDevices(
                data_flow=EDataFlow.eCapture.value,
                device_state=DEVICE_STATE.ACTIVE.value)
            target = None
            if device_name == "Default (System)":
                target = AudioUtilities.GetMicrophone()
            else:
                for d in devs:
                    if (d.FriendlyName and
                            device_name.lower() ==
                            d.FriendlyName.lower()):
                        target = d
                        break
                # Partial match fallback
                if target is None:
                    for d in devs:
                        if (d.FriendlyName and
                                device_name.lower() in
                                d.FriendlyName.lower()):
                            target = d
                            break
            # Last resort: default microphone
            if target is None:
                target = AudioUtilities.GetMicrophone()
            if target:
                # target is a pycaw AudioDevice wrapper;
                # Activate() lives on the underlying IMMDevice (_dev)
                raw = getattr(target, '_dev', target)
                intf = raw.Activate(
                    IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                self._vol_intf = intf.QueryInterface(
                    IAudioEndpointVolume)
                log.info(f"MicManager bound to: "
                         f"{getattr(target, 'FriendlyName', device_name)}")
            else:
                log.warning("MicManager: no input device found")
        except Exception as e:
            log.warning(f"MicManager reinit: {e}")

    # ── Level polling ─────────────────────────────────────────────

    def _poll_level(self):
        """Read mic RMS level continuously in background thread."""
        cached_dev_name = None
        cached_dev_idx  = None
        cached_sr       = 44100
        # Error-flood suppression: a device that can't open (e.g. held
        # exclusively by Voicemeeter/Rocket, or a DirectSound host error)
        # used to fail every 0.3s forever and log every single failure —
        # thousands of identical WARNING lines in a single session. Log
        # the first failure, then suppress identical repeats and only
        # emit a periodic consolidated reminder with a running count.
        # Also back the retry interval off while failing so a persistently
        # broken device isn't hammered several times a second.
        last_err_str   = None
        fail_streak    = 0
        REMINDER_EVERY = 100   # after the first, log again every Nth repeat
        while True:
            try:
                dev_name = self.cfg.config.get(
                    "mic_input_device", "Default (System)")
                # Only re-scan devices when name changes
                if dev_name != cached_dev_name:
                    cached_dev_name = dev_name
                    cached_dev_idx  = None
                    if dev_name != "Default (System)":
                        for i, d in enumerate(sd.query_devices()):
                            if (d["max_input_channels"] > 0 and
                                    dev_name.lower() in
                                    d["name"].lower()):
                                cached_dev_idx = i
                                break
                    info = sd.query_devices(
                        cached_dev_idx, kind="input")
                    cached_sr = int(info["default_samplerate"])
                data = sd.rec(
                    int(cached_sr * 0.05), samplerate=cached_sr,
                    channels=1, dtype="float32",
                    device=cached_dev_idx, blocking=True)
                rms = _safe_rms(data)
                with self._level_lock:
                    self._level = min(1.0, rms * 8.0)
                # Recovered — if we'd been failing, say so once, then reset.
                if fail_streak:
                    log.info("audio.py:_poll_level: mic level polling "
                             "recovered after %d failed attempt(s)",
                             fail_streak)
                    fail_streak  = 0
                    last_err_str = None
            except Exception as e:
                err_str = str(e)
                if err_str != last_err_str:
                    # A new/different error — log it once at full detail.
                    log.warning("audio.py:_poll_level: %s", err_str)
                    last_err_str = err_str
                    fail_streak  = 1
                else:
                    fail_streak += 1
                    if fail_streak % REMINDER_EVERY == 0:
                        log.warning(
                            "audio.py:_poll_level: same mic-input error "
                            "still occurring (%d times): %s",
                            fail_streak, err_str)
                with self._level_lock:
                    self._level = 0.0
                cached_dev_name = None   # force re-scan next tick
                # Back off: brief while transient, longer once clearly stuck.
                time.sleep(0.3 if fail_streak < 10 else 2.0)

    def get_level(self) -> float:
        with self._level_lock:
            return self._level

    # ── Mute / gain ───────────────────────────────────────────────

    @property
    def is_bound(self) -> bool:
        """True if pycaw successfully bound to a real device."""
        return self._vol_intf is not None

    def is_muted(self) -> bool:
        return self._muted

    def set_mute(self, muted: bool):
        self._muted = muted
        if self._vol_intf:
            try:
                if muted:
                    # Save current volume, then zero it + set mute flag
                    self._pre_mute_vol = \
                        self._vol_intf.GetMasterVolumeLevelScalar()
                    self._vol_intf.SetMasterVolumeLevelScalar(0.0, None)
                    self._vol_intf.SetMute(1, None)
                else:
                    # Clear mute flag, restore saved volume
                    self._vol_intf.SetMute(0, None)
                    self._vol_intf.SetMasterVolumeLevelScalar(
                        max(0.05, self._pre_mute_vol), None)
            except Exception as e:
                log.warning(f"MicManager set_mute: {e}")

    def toggle_mute(self) -> bool:
        self.set_mute(not self._muted)
        return self._muted

    def get_gain(self) -> float:
        """Return 0.0–1.0 scalar gain."""
        if self._vol_intf:
            try:
                return self._vol_intf.GetMasterVolumeLevelScalar()
            except Exception as e:
                log.warning("audio.py:get_gain: %s", e)
                pass
        return 1.0

    def set_gain(self, v: float):
        if self._vol_intf:
            try:
                self._vol_intf.SetMasterVolumeLevelScalar(
                    max(0.0, min(1.0, v)), None)
            except Exception as e:
                log.warning(f"MicManager set_gain: {e}")

    # ── PTT ───────────────────────────────────────────────────────

    # ── Manual duck ───────────────────────────────────────────────

    def duck_smooth(self, start: float, end: float,
                    duration_secs: float, after_fn,
                    fade_setter, on_done=None):
        """
        Smoothly move the VOL/FADE fader from start→end over
        duration_secs using tkinter after() calls.
        Each call cancels any previous in-progress fade.
        after_fn   : widget.after
        fade_setter: callable(float) that sets the slider value
        on_done    : optional callback when fade completes
        """
        # Increment token — any running fade with an older token stops
        self._fade_token = getattr(self, '_fade_token', 0) + 1
        token   = self._fade_token
        steps   = max(20, int(duration_secs * 30))
        step_ms = max(16, int(duration_secs * 1000 / steps))

        def _step(i):
            if self._fade_token != token:
                return   # superseded by a newer fade — stop
            val = start + (end - start) * (i / steps)
            try:
                fade_setter(val)
            except Exception as e:
                log.warning("audio.py:_step: %s", e)
                pass
            if i < steps:
                after_fn(step_ms, lambda ii=i+1: _step(ii))
            elif on_done:
                try: on_done()
                except Exception: pass
        _step(0)


# ═══════════════════════════════════════════════════════════════
# MIC PROCESSOR — real-time compressor chain
# ═══════════════════════════════════════════════════════════════

class MicProcessor:
    """
    Real-time mic processing: captures raw mic audio via sounddevice,
    runs it through a NoiseGate -> Compressor -> Limiter chain (via
    pedalboard) with a preset-specific makeup gain, and streams the
    processed result out to a separate output device — typically a
    VB-Cable input — so Voicemeeter can pick it up on its own strip.

    This mirrors the same external-processing pattern already used by
    VoiceMod in this rig: raw mic in, processed audio out to a virtual
    cable, Voicemeeter treats it as just another strip.

    Disabled/stopped by default. The mic's raw signal is completely
    untouched unless this is explicitly started — Voicemeeter routing
    changes (removing the raw mic from output buses) are a separate,
    manual step the user does once the processed strip is confirmed
    working.
    """

    PRESETS = {
        "gentle": {
            "label":               "Gentle",
            "gate_threshold_db":   -55.0,
            "gate_ratio":          1.5,
            "gate_attack_ms":      2.0,
            "gate_release_ms":     150.0,
            "comp_threshold_db":   -20.0,
            "comp_ratio":          2.5,
            "comp_attack_ms":      10.0,
            "comp_release_ms":     200.0,
            "limiter_threshold_db": -3.0,
            "limiter_release_ms":  100.0,
            "makeup_gain_db":      3.0,
        },
        "broadcast": {
            "label":               "Broadcast",
            "gate_threshold_db":   -50.0,
            "gate_ratio":          2.0,
            "gate_attack_ms":      2.0,
            "gate_release_ms":     120.0,
            "comp_threshold_db":   -24.0,
            "comp_ratio":          4.0,
            "comp_attack_ms":      5.0,
            "comp_release_ms":     150.0,
            "limiter_threshold_db": -2.0,
            "limiter_release_ms":  80.0,
            "makeup_gain_db":      6.0,
        },
        "aggressive": {
            "label":               "Aggressive",
            "gate_threshold_db":   -45.0,
            "gate_ratio":          3.0,
            "gate_attack_ms":      1.0,
            "gate_release_ms":     80.0,
            "comp_threshold_db":   -28.0,
            "comp_ratio":          8.0,
            "comp_attack_ms":      2.0,
            "comp_release_ms":     100.0,
            "limiter_threshold_db": -1.0,
            "limiter_release_ms":  50.0,
            "makeup_gain_db":      9.0,
        },
        "custom": {
            # Starting point when someone first tweaks a parameter —
            # a copy of Broadcast's values, then mutated in place by
            # set_param(). Overwritten at __init__ time from saved
            # config if the person already has custom values.
            "label":               "Custom",
            "gate_threshold_db":   -50.0,
            "gate_ratio":          2.0,
            "gate_attack_ms":      2.0,
            "gate_release_ms":     120.0,
            "comp_threshold_db":   -24.0,
            "comp_ratio":          4.0,
            "comp_attack_ms":      5.0,
            "comp_release_ms":     150.0,
            "limiter_threshold_db": -2.0,
            "limiter_release_ms":  80.0,
            "makeup_gain_db":      6.0,
        },
    }
    PRESET_ORDER = ["gentle", "broadcast", "aggressive", "custom"]

    # (config key, display label, min, max, unit, section) — drives the
    # Advanced Mic Processing dialog's sliders generically.
    PARAM_SPECS = [
        ("gate_threshold_db",    "Threshold",   -60.0, 0.0,   "dB", "GATE"),
        ("gate_ratio",           "Ratio",         1.0, 10.0,  "x",  "GATE"),
        ("gate_attack_ms",       "Attack",        0.1, 50.0,  "ms", "GATE"),
        ("gate_release_ms",      "Release",      10.0, 500.0, "ms", "GATE"),
        ("comp_threshold_db",    "Threshold",   -60.0, 0.0,   "dB", "COMPRESSOR"),
        ("comp_ratio",           "Ratio",         1.0, 20.0,  "x",  "COMPRESSOR"),
        ("comp_attack_ms",       "Attack",        0.1, 50.0,  "ms", "COMPRESSOR"),
        ("comp_release_ms",      "Release",      10.0, 500.0, "ms", "COMPRESSOR"),
        ("limiter_threshold_db", "Threshold",   -20.0, 0.0,   "dB", "LIMITER"),
        ("limiter_release_ms",   "Release",      10.0, 500.0, "ms", "LIMITER"),
        ("makeup_gain_db",       "Makeup Gain", -12.0, 24.0,  "dB", "OUTPUT"),
    ]

    BLOCK_SIZE = 2048   # frames per audio callback (~46ms @ 44.1kHz)
    # Was 512 (~12ms) — too tight for Gate+Compressor then
    # Pitch+Reverb+Limiter to finish before the output device needed
    # the next chunk, causing "output underflow" (silence/glitches
    # instead of real audio) regardless of what the sliders were set
    # to. If underflow still occurs on your machine, this can be
    # raised further (4096 = ~93ms) at the cost of more latency.

    def __init__(self, cfg):
        self.cfg          = cfg
        self._stream      = None
        self._in_stream   = None
        self._out_stream  = None
        self._bridge_buf  = np.zeros(0, dtype=np.float32)
        self._bridge_lock = threading.Lock()
        self._running     = False
        self._board_lock  = threading.Lock()
        self._dynamics_board = None
        self._fx_board       = None
        self._makeup_mult = 1.0
        self._out_buf = np.zeros(0, dtype=np.float32)
        mp_cfg            = cfg.config.get("mic_processing", {})
        self._preset_key  = mp_cfg.get("preset", "broadcast")
        if self._preset_key not in self.PRESETS:
            self._preset_key = "broadcast"
        saved_custom = mp_cfg.get("custom_params", {})
        if saved_custom:
            self.PRESETS["custom"].update(saved_custom)
        self._bypass      = False  # A/B monitor toggle — True = raw passthrough
        self._gr_db       = 0.0
        self._gr_lock     = threading.Lock()
        self._last_error  = ""
        self._rebuild_board()

    # ── Preset management ───────────────────────────────────────────

    def _rebuild_board(self):
        if not HAS_PEDALBOARD:
            with self._board_lock:
                self._dynamics_board = None
                self._fx_board       = None
                self._makeup_mult    = 1.0
            return
        p = self.PRESETS.get(self._preset_key, self.PRESETS["broadcast"])
        # Gate+Compressor only — this is the stage the GR meter measures.
        dynamics_board = Pedalboard([
            NoiseGate(threshold_db=p["gate_threshold_db"],
                      ratio=p["gate_ratio"],
                      attack_ms=p["gate_attack_ms"],
                      release_ms=p["gate_release_ms"]),
            Compressor(threshold_db=p["comp_threshold_db"],
                       ratio=p["comp_ratio"],
                       attack_ms=p["comp_attack_ms"],
                       release_ms=p["comp_release_ms"]),
        ])
        # Just the Limiter — Pitch/Reverb were removed from live mic
        # processing entirely (they never worked correctly in this
        # streaming, block-by-block context and weren't worth chasing
        # further; the one-off FX system for soundboard/recorder files
        # elsewhere in this file is unaffected and still has both).
        fx_board = Pedalboard([
            Limiter(threshold_db=p["limiter_threshold_db"],
                    release_ms=p["limiter_release_ms"]),
        ])
        mult = 10 ** (p["makeup_gain_db"] / 20.0)
        with self._board_lock:
            self._dynamics_board = dynamics_board
            self._fx_board       = fx_board
            self._makeup_mult    = mult

    def set_preset(self, key: str):
        """Switch presets live — safe to call while the stream is
        running; the new board takes effect on the next audio block."""
        if key not in self.PRESETS:
            return
        self._preset_key = key
        self._rebuild_board()
        mp_cfg = self.cfg.config.setdefault("mic_processing", {})
        mp_cfg["preset"] = key
        self.cfg.save()

    def get_preset(self) -> str:
        return self._preset_key

    def seed_custom_from(self, source_key: str):
        """Copy a named preset's values into 'custom' and switch to it
        — used when the person starts tweaking a slider while a named
        preset is active, so they're adjusting FROM where they were
        rather than from whatever 'custom' last held."""
        if source_key not in self.PRESETS or source_key == "custom":
            return
        label = self.PRESETS["custom"]["label"]
        self.PRESETS["custom"] = dict(self.PRESETS[source_key])
        self.PRESETS["custom"]["label"] = label
        self.set_preset("custom")

    def set_param(self, key: str, value: float):
        """Live-adjust a single Gate/Compressor/Limiter/makeup
        parameter. Always writes into the 'custom' slot and switches
        to it — if a named preset (Gentle/Broadcast/Aggressive) is
        currently active, seed_custom_from() should be called first
        (by the UI, once, on first touch) so the starting values match
        what was actually playing rather than jumping to whatever
        'custom' last held."""
        valid_keys = {spec[0] for spec in self.PARAM_SPECS}
        if key not in valid_keys:
            return
        if self._preset_key != "custom":
            self.seed_custom_from(self._preset_key)
        self.PRESETS["custom"][key] = float(value)
        self._rebuild_board()
        mp_cfg = self.cfg.config.setdefault("mic_processing", {})
        mp_cfg["preset"] = "custom"
        mp_cfg.setdefault("custom_params", {})[key] = float(value)
        # Not saved to disk on every slider tick (matches the pattern
        # for other live sliders elsewhere) — call save_custom_params()
        # when the person is done adjusting (e.g. dialog close).

    def get_param(self, key: str) -> float:
        preset = self.PRESETS.get(self._preset_key, self.PRESETS["broadcast"])
        return float(preset.get(key, 0.0))

    def save_custom_params(self):
        mp_cfg = self.cfg.config.setdefault("mic_processing", {})
        mp_cfg["custom_params"] = {
            k: v for k, v in self.PRESETS["custom"].items() if k != "label"}
        self.cfg.save()

    def set_bypass(self, bypass: bool):
        """A/B monitor toggle — True sends the raw mic straight through
        (no gate/compressor/pitch/reverb/limiter at all), False runs
        the normal chain. Not persisted to config — purely a live
        listening toggle for the current session."""
        self._bypass = bool(bypass)

    def get_bypass(self) -> bool:
        return self._bypass

    @staticmethod
    def get_default_output_name():
        """The system's current default playback device, by
        sounddevice's own naming (matches what _resolve_device expects) —
        used for the one-click Quick Test (monitor to speakers)."""
        if not HAS_SOUNDDEVICE:
            return None
        try:
            info = sd.query_devices(kind="output")
            return info.get("name")
        except Exception as e:
            log.warning("MicProcessor.get_default_output_name: %s", e)
            return None

    # ── Live Pitch / Reverb ──────────────────────────────────────────
    # ── Gain-reduction meter ─────────────────────────────────────────

    def get_gain_reduction_db(self) -> float:
        """Approximate gain reduction being applied right now (gate +
        compressor + limiter combined, before makeup gain), smoothed
        for display. This is a peak-based estimate for metering
        purposes, not a sample-accurate GR trace."""
        with self._gr_lock:
            return self._gr_db

    # ── Stream lifecycle ─────────────────────────────────────────────

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def last_error(self) -> str:
        return self._last_error

    @staticmethod
    def _resolve_device(name: str, want_input: bool):
        """Match a device by substring against sounddevice's device
        list — same convention the rest of the app uses for matching
        saved device names (e.g. 'CABLE-B' matches 'CABLE-B Input
        (VB-Audio Cable B)').

        Windows/PortAudio commonly lists the SAME virtual cable multiple
        times, once per host API (MME, WASAPI, WDM-KS, DirectSound).
        Voicemeeter's virtual cables are most reliably fed via MME or
        DirectSound — WASAPI frequently opens without any error at all
        but carries no audible signal through them. When more than one
        match exists, this prefers MME, then DirectSound, then WASAPI,
        over whatever would otherwise enumerate first.
        """
        if not name:
            return None
        try:
            hostapis = sd.query_hostapis()
            matches = []
            for i, d in enumerate(sd.query_devices()):
                ch = (d["max_input_channels"] if want_input
                      else d["max_output_channels"])
                if ch > 0 and name.lower() in d["name"].lower():
                    api_name = hostapis[d["hostapi"]]["name"]
                    matches.append((i, d["name"], api_name))
            if not matches:
                return None
            if len(matches) > 1:
                log.info(
                    "MicProcessor._resolve_device: %d devices matched "
                    "'%s' — %s",
                    len(matches), name,
                    "; ".join(f"idx {i} '{n}' via {a}"
                             for i, n, a in matches))
                for pref in ("mme", "directsound", "wasapi"):
                    for i, n, a in matches:
                        if pref in a.lower():
                            log.info(
                                "MicProcessor._resolve_device: preferring "
                                "%s variant -> idx %d '%s' via %s",
                                pref.upper(), i, n, a)
                            return i
                log.warning(
                    "MicProcessor._resolve_device: no MME/DirectSound/"
                    "WASAPI variant found among matches for '%s' — using "
                    "the first match (idx %d via %s).",
                    name, matches[0][0], matches[0][2])
            return matches[0][0]
        except Exception as e:
            log.warning("MicProcessor._resolve_device: %s", e)
        return None

    def start(self, input_device: str, output_device: str) -> bool:
        """Start real-time processing using two INDEPENDENT streams (one
        for capture, one for playback) bridged by a small buffer —
        NOT a single combined duplex stream. PortAudio frequently
        refuses to open one stream spanning two unrelated devices
        (especially across host APIs, e.g. a physical mic + a virtual
        cable) with "Illegal combination of I/O devices" — running two
        separate streams sidesteps that restriction entirely, since
        each only has to work with its own device.
        input_device and output_device are substrings matched against
        sounddevice's device names (e.g. input_device='Ffine Mic',
        output_device='CABLE-B')."""
        if not HAS_SOUNDDEVICE or not HAS_PEDALBOARD:
            self._last_error = ("Missing sounddevice or pedalboard — "
                                 "run: pip install sounddevice pedalboard")
            log.warning("MicProcessor.start: %s", self._last_error)
            return False

        self.stop()  # ensure no duplicate stream is left running

        try:
            in_idx  = self._resolve_device(input_device,  want_input=True)
            out_idx = self._resolve_device(output_device, want_input=False)
            if in_idx is None:
                self._last_error = f"Input device not found: {input_device}"
                log.warning("MicProcessor.start: %s", self._last_error)
                return False
            if out_idx is None:
                self._last_error = f"Output device not found: {output_device}"
                log.warning("MicProcessor.start: %s", self._last_error)
                return False

            in_info  = sd.query_devices(in_idx,  kind="input")
            out_info = sd.query_devices(out_idx, kind="output")
            in_sr    = int(in_info.get("default_samplerate") or 44100)
            out_sr   = int(out_info.get("default_samplerate") or in_sr)
            resample_needed = (in_sr != out_sr)
            if resample_needed:
                log.info(
                    "MicProcessor.start: capturing at %dHz ('%s'), "
                    "playing out at %dHz ('%s') — resampling between "
                    "the two independent streams.",
                    in_sr, input_device, out_sr, output_device)

            self._bridge_buf  = np.zeros(0, dtype=np.float32)
            self._bridge_lock = threading.Lock()

            def _input_callback(indata, frames, time_info, status):
                if status:
                    log.warning("MicProcessor input stream status: %s", status)
                try:
                    mono_in = indata[:, 0] if indata.ndim > 1 else indata

                    if self._bypass:
                        # A/B monitor: raw passthrough, no processing.
                        out_mono = mono_in
                        with self._gr_lock:
                            self._gr_db = 0.0
                    else:
                        with self._board_lock:
                            dynamics = self._dynamics_board
                            fx       = self._fx_board
                            makeup   = self._makeup_mult
                        if dynamics is None or fx is None:
                            out_mono = mono_in
                        else:
                            block = mono_in.reshape(1, -1).astype(np.float32)
                            pre_peak = (float(np.max(np.abs(block)))
                                       if block.size else 0.0)

                            # Stage 1 — Gate + Compressor. GR measured
                            # here, before the Limiter touches the signal.
                            dyn_out = dynamics(block, in_sr, reset=False)
                            post_dyn_peak = (float(np.max(np.abs(dyn_out)))
                                             if dyn_out.size else 0.0)

                            # Stage 2 — Limiter.
                            processed = fx(dyn_out, in_sr, reset=False)
                            processed = np.clip(processed * makeup, -1.0, 1.0)
                            out_mono = (processed[0] if processed.size
                                       else np.zeros(0, dtype=np.float32))

                            if pre_peak > 1e-6 and post_dyn_peak > 1e-6:
                                gr = max(0.0, 20 * float(
                                    np.log10(pre_peak / post_dyn_peak)))
                            else:
                                gr = 0.0
                            with self._gr_lock:
                                self._gr_db = self._gr_db * 0.7 + gr * 0.3

                    if resample_needed and out_mono.size:
                        new_len = max(1, int(round(
                            out_mono.size * out_sr / in_sr)))
                        out_mono = np.interp(
                            np.linspace(0, out_mono.size - 1, new_len),
                            np.arange(out_mono.size), out_mono
                        ).astype(np.float32)

                    with self._bridge_lock:
                        self._bridge_buf = np.concatenate(
                            [self._bridge_buf, out_mono])
                        # Safety cap so a stalled output stream can't
                        # let latency creep up unbounded.
                        max_buf = out_sr  # ~1 second
                        if len(self._bridge_buf) > max_buf:
                            self._bridge_buf = self._bridge_buf[-max_buf:]
                except Exception as e:
                    log.warning("MicProcessor input callback error: %s", e)

            def _output_callback(outdata, frames, time_info, status):
                if status:
                    log.warning("MicProcessor output stream status: %s", status)
                try:
                    with self._bridge_lock:
                        buf = self._bridge_buf
                        if len(buf) >= frames:
                            out_mono = buf[:frames]
                            self._bridge_buf = buf[frames:]
                        else:
                            pad = np.zeros(frames - len(buf), dtype=np.float32)
                            out_mono = np.concatenate([buf, pad])
                            self._bridge_buf = np.zeros(0, dtype=np.float32)
                    outdata[:, 0] = out_mono
                    if outdata.shape[1] > 1:
                        outdata[:, 1] = out_mono
                except Exception as e:
                    log.warning("MicProcessor output callback error: %s", e)
                    try:
                        outdata.fill(0)
                    except Exception:
                        pass

            self._in_stream = sd.InputStream(
                device=in_idx, samplerate=in_sr,
                blocksize=self.BLOCK_SIZE, channels=1,
                dtype="float32", callback=_input_callback)
            self._out_stream = sd.OutputStream(
                device=out_idx, samplerate=out_sr,
                blocksize=self.BLOCK_SIZE, channels=2,
                dtype="float32", callback=_output_callback)
            self._in_stream.start()
            self._out_stream.start()
            self._stream = True  # sentinel — is_running checks this

            self._running    = True
            self._last_error = ""
            log.info("MicProcessor started: '%s' @ %dHz -> '%s' @ %dHz",
                     input_device, in_sr, output_device, out_sr)
            return True
        except Exception as e:
            self._last_error = str(e)
            log.warning("MicProcessor.start failed: %s", e)
            self._running = False
            self._stream  = None
            try:
                if getattr(self, "_in_stream", None):
                    self._in_stream.close()
            except Exception:
                pass
            try:
                if getattr(self, "_out_stream", None):
                    self._out_stream.close()
            except Exception:
                pass
            self._in_stream  = None
            self._out_stream = None
            return False

    def stop(self):
        for attr in ("_in_stream", "_out_stream"):
            s = getattr(self, attr, None)
            if s is not None:
                try:
                    s.stop()
                    s.close()
                except Exception as e:
                    log.warning("MicProcessor.stop (%s): %s", attr, e)
                setattr(self, attr, None)
        self._stream = None
        self._running = False
        self._bypass = False
        self._out_buf = np.zeros(0, dtype=np.float32)
        with self._bridge_lock:
            self._bridge_buf = np.zeros(0, dtype=np.float32)
        with self._gr_lock:
            self._gr_db = 0.0
