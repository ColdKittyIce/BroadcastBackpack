"""
midi.py — MIDI controller integration for Broadcast Backpack.

Built and verified against Akai's official "APC mini mk2 Communications
Protocol v1.0": pad grid notes, track/scene button notes, fader CC
numbers, and the RGB LED color table below are taken directly from that
document, not guessed. Other class-compliant MIDI controllers will work
for raw note/CC input, but the LED color/behavior tables here are
APC Mini MK2 specific — a different controller's LEDs (if it has any)
won't necessarily respond to the same messages.
"""
import logging
import threading
import time

log = logging.getLogger(__name__)

try:
    import mido
    # Use mido's pygame backend instead of python-rtmidi. python-rtmidi
    # has no prebuilt wheel for newer Python versions (e.g. 3.13 at the
    # time of writing) and falls back to compiling from source, which
    # needs a C++ build toolchain most machines don't have installed.
    # pygame is already a hard dependency of this app and bundles its
    # own PortMidi, so this needs nothing extra to install.
    mido.set_backend("mido.backends.pygame")
    HAS_MIDI = True
except Exception as e:
    HAS_MIDI = False
    log.warning(f"midi.py: mido/pygame MIDI backend not available: {e}")


# ── APC Mini MK2 hardware map (from Akai's official protocol doc) ──

PAD_NOTE_MIN, PAD_NOTE_MAX = 0, 63           # 8x8 clip-launch grid
TRACK_BTN_NOTES = list(range(0x64, 0x6C))    # 100-107, Track 1-8 (red LED)
SCENE_BTN_NOTES = list(range(0x70, 0x78))    # 112-119, Scene 1-8 (green LED)
SHIFT_NOTE      = 0x7A                       # 122, no LED
FADER_CCS       = list(range(0x30, 0x39))    # 48-56, Faders 1-8 + Master


def pad_note(row: int, col: int) -> int:
    """Row 0 = bottom, Col 0 = left — matches the APC Mini MK2's own
    grid numbering (note 0 is the bottom-left pad)."""
    return row * 8 + col


def pad_row_col(note: int):
    return divmod(note, 8)


# Fixed 128-color RGB palette for pad LEDs (velocity -> hex), transcribed
# from Akai's protocol doc. Only the byte value matters for output; the
# hex values here are used to find the closest match to an arbitrary
# app color (e.g. a soundboard bank's custom color).
PAD_PALETTE_HEX = {
    0: "000000", 1: "1E1E1E", 2: "7F7F7F", 3: "FFFFFF", 4: "FF4C4C",
    5: "FF0000", 6: "590000", 7: "190000", 8: "FFBD6C", 9: "FF5400",
    10: "591D00", 11: "271B00", 12: "FFFF4C", 13: "FFFF00", 14: "595900",
    15: "191900", 16: "88FF4C", 17: "54FF00", 18: "1D5900", 19: "142B00",
    20: "4CFF4C", 21: "00FF00", 22: "005900", 23: "001900", 24: "4CFF5E",
    25: "00FF19", 26: "00590D", 27: "001902", 28: "4CFF88", 29: "00FF55",
    30: "00591D", 31: "001F12", 32: "4CFFB7", 33: "00FF99", 34: "005935",
    35: "001912", 36: "4CC3FF", 37: "00A9FF", 38: "004152", 39: "001019",
    40: "4C88FF", 41: "0055FF", 42: "001D59", 43: "000819", 44: "4C4CFF",
    45: "0000FF", 46: "000059", 47: "000019", 48: "874CFF", 49: "5400FF",
    50: "190064", 51: "0F0030", 52: "FF4CFF", 53: "FF00FF", 54: "590059",
    55: "190019", 56: "FF4C87", 57: "FF0054", 58: "59001D", 59: "220013",
    60: "FF1500", 61: "993500", 62: "795100", 63: "436400", 64: "033900",
    65: "005735", 66: "00547F", 67: "0000FF", 68: "00454F", 69: "2500CC",
    70: "7F7F7F", 71: "202020", 72: "FF0000", 73: "BDFF2D", 74: "AFED06",
    75: "64FF09", 76: "108B00", 77: "00FF87", 78: "00A9FF", 79: "002AFF",
    80: "3F00FF", 81: "7A00FF", 82: "B21A7D", 83: "402100", 84: "FF4A00",
    85: "88E106", 86: "72FF15", 87: "00FF00", 88: "3BFF26", 89: "59FF71",
    90: "38FFCC", 91: "5B8AFF", 92: "3151C6", 93: "877FE9", 94: "D31DFF",
    95: "FF005D", 96: "FF7F00", 97: "B9B000", 98: "90FF00", 99: "835D07",
    100: "392B00", 101: "144C10", 102: "0D5038", 103: "15152A",
    104: "16205A", 105: "693C1C", 106: "A8000A", 107: "DE513D",
    108: "D86A1C", 109: "FFE126", 110: "9EE12F", 111: "67B50F",
    112: "1E1E30", 113: "DCFF6B", 114: "80FFBD", 115: "9A99FF",
    116: "8E66FF", 117: "404040", 118: "757575", 119: "E0FFFF",
    120: "A00000", 121: "350000", 122: "1AD000", 123: "074200",
    124: "B9B000", 125: "3F3100", 126: "B35F00", 127: "4B1502",
}

# Friendly names for the colors this app actually uses (a small, distinct
# subset of the full 128 — enough for state feedback without needing to
# memorize velocity numbers).
PAD_COLOR = {
    "off": 0, "white": 3, "red": 5, "green": 21, "amber": 13,
    "blue": 45, "orange": 9, "purple": 53, "teal": 33,
}

# RGB pad brightness/behavior -> MIDI channel (status byte = 0x90 | ch).
# Behavior is picked by which channel the Note On is sent on, not by a
# data byte — this is specific to the APC Mini MK2 protocol.
PAD_BEHAVIOR = {
    "solid10": 0, "solid25": 1, "solid50": 2, "solid65": 3,
    "solid75": 4, "solid90": 5, "solid100": 6,
    "pulse16": 7, "pulse8": 8, "pulse4": 9, "pulse2": 10,
    "blink24": 11, "blink16": 12, "blink8": 13, "blink4": 14, "blink2": 15,
}

# Single-color Track/Scene button LED states
BTN_LED = {"off": 0x00, "on": 0x01, "blink": 0x02}


def nearest_pad_color(hex_color: str) -> int:
    """Find the closest velocity in the fixed 128-color pad palette to
    an arbitrary app hex color (e.g. a soundboard bank's custom color).
    Simple Euclidean RGB distance — good enough for "looks about right"
    matching, not colorimetrically precise."""
    if not hex_color:
        return PAD_COLOR["off"]
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return PAD_COLOR["off"]
    try:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError:
        return PAD_COLOR["off"]

    best_v, best_dist = 0, float("inf")
    for v, hx in PAD_PALETTE_HEX.items():
        pr, pg, pb = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
        dist = (r - pr) ** 2 + (g - pg) ** 2 + (b - pb) ** 2
        if dist < best_dist:
            best_dist, best_v = dist, v
    return best_v


# Actions mappable to a single MIDI note (button/pad press).
# "hold" = momentary (press engages, release disengages)
# "toggle"/"oneshot" = fires once on press only
MIDI_NOTE_ACTIONS = [
    ("cough",        "Cough (Push-to-Talk Mute)", "hold"),
    ("ptt_duck",     "PTT Duck (Hold to Duck)",    "hold"),
    ("lock_duck",    "Lock Duck (Toggle)",         "toggle"),
    ("mute_mic",     "Mute Mic (Toggle)",          "toggle"),
    ("pause_all",    "Pause/Resume All Audio",     "toggle"),
    ("stop_all",     "Stop All Audio",             "oneshot"),
    ("panic",        "Panic (Stop All)",           "oneshot"),
    ("go_live",      "Go Live / End Live",         "toggle"),
    ("auto_dj",      "Auto DJ Toggle",             "toggle"),
    ("deck_a_prev",  "Deck A Previous Track",      "oneshot"),
    ("deck_a_play",  "Deck A Play/Pause",          "toggle"),
    ("deck_a_stop",  "Deck A Stop",                "oneshot"),
    ("deck_a_next",  "Deck A Next Track",          "oneshot"),
    ("deck_b_prev",  "Deck B Previous Track",      "oneshot"),
    ("deck_b_play",  "Deck B Play/Pause",          "toggle"),
    ("deck_b_stop",  "Deck B Stop",                "oneshot"),
    ("deck_b_next",  "Deck B Next Track",          "oneshot"),
    ("pinned_1",     "Pinned Sound 1",             "oneshot"),
    ("pinned_2",     "Pinned Sound 2",             "oneshot"),
    ("pinned_3",     "Pinned Sound 3",             "oneshot"),
    ("pinned_4",     "Pinned Sound 4",             "oneshot"),
    ("pinned_5",     "Pinned Sound 5",             "oneshot"),
    ("pinned_6",     "Pinned Sound 6",             "oneshot"),
    ("pinned_7",     "Pinned Sound 7",             "oneshot"),
    ("pinned_8",     "Pinned Sound 8",             "oneshot"),
    ("bank_prev",    "Soundboard: Previous Bank",  "oneshot"),
    ("bank_next",    "Soundboard: Next Bank",      "oneshot"),
    ("record_toggle",     "Recorder: Record/Stop",      "toggle"),
    ("recorder_play",     "Recorder: Play",             "oneshot"),
    ("recorder_stop",     "Recorder: Stop",             "oneshot"),
    ("recorder_loop",     "Recorder: Toggle Loop",      "toggle"),
    ("recorder_fx_chipmunk", "Recorder FX: Chipmunk",   "toggle"),
    ("recorder_fx_deep",     "Recorder FX: Deep",       "toggle"),
    ("recorder_fx_reverb",   "Recorder FX: Reverb",     "toggle"),
    ("recorder_fx_echo",     "Recorder FX: Echo",       "toggle"),
    ("recorder_fx_lofi",     "Recorder FX: Lo-Fi",      "toggle"),
    ("recorder_fx_reverse",  "Recorder FX: Reverse",    "toggle"),
]

# Actions mappable to a continuous MIDI CC (fader)
MIDI_CC_ACTIONS = [
    ("mic_gain",      "Mic Gain"),
    ("board_volume",  "Board Volume"),
    ("queue_volume",  "Queue Volume"),
    ("crossfader",    "Deck Crossfader (A/B)"),
    ("master_volume", "Master Volume"),
    ("board_gain",    "Board Gain (dB boost/cut)"),
    ("deck_b_volume", "Deck B Volume"),
    ("duck_fade",     "Duck / Performance Fade"),
]

# Simple blink-speed lookup for the Settings UI, mapped onto the real
# blink channels in PAD_BEHAVIOR above. "solid" (no blink) is the
# default — matches every mapping's existing look until someone
# explicitly opts into a blink speed for that pad.
BLINK_SPEEDS = {
    "solid":  None,       # not a real PAD_BEHAVIOR key — means "don't blink"
    "slow":   "blink16",
    "medium": "blink8",
    "fast":   "blink4",
}
BLINK_SPEED_ORDER = ["solid", "slow", "medium", "fast"]


class MidiManager:
    """Owns the MIDI input/output ports, dispatches incoming messages to
    registered handlers, and sends LED feedback back to the controller.
    Runs its own listener thread; handlers are called from that thread,
    so anything touching Tkinter widgets should hop back via .after(0, ...)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self._in_port = None
        self._out_port = None
        self._listener_thread = None
        self._running = False
        self._clock_thread = None
        self._clock_running = False
        self._clock_bpm = 120.0  # blink/pulse rates on the hardware are
                                  # synced to this — see _clock_loop()
        self._note_handlers = {}    # note -> callable(is_press: bool)
        self._cc_handlers = {}      # cc   -> callable(value_0_1: float)
        self._learn_callback = None
        self._lock = threading.Lock()
        # Feedback-loop protection: if LED output gets routed back into
        # input (easy to do by accident with virtual cables like
        # loopMIDI/MIDI-OX — a real hardware controller can't do this),
        # every LED update would otherwise be read back as a fake press,
        # retriggering more sounds, more LED updates, more fake
        # presses... forever. Two independent guards below stop that.
        self._last_note_time = {}   # note -> monotonic time of last accepted trigger
        self._recent_sent = {}      # (note, velocity) -> monotonic time we sent it
        self._debounce_secs = 0.12  # no human presses a pad faster than this
        self._echo_window_secs = 0.5

    # ── Device discovery ─────────────────────────────────────────────
    @staticmethod
    def list_input_ports():
        if not HAS_MIDI:
            return []
        try:
            return list(mido.get_input_names())
        except Exception as e:
            log.warning(f"midi.py:list_input_ports: {e}")
            return []

    @staticmethod
    def list_output_ports():
        if not HAS_MIDI:
            return []
        try:
            return list(mido.get_output_names())
        except Exception as e:
            log.warning(f"midi.py:list_output_ports: {e}")
            return []

    # ── Connection ────────────────────────────────────────────────────
    def connect(self, input_name: str, output_name: str = "") -> bool:
        was_connected = self.connected
        self.disconnect()
        if was_connected:
            # Some virtual MIDI drivers (loopMIDI included) don't
            # release a closed port instantly — trying to reopen the
            # same name immediately can fail with "already opened"
            # even though it's our own connection being closed.
            time.sleep(0.2)
        if not HAS_MIDI:
            log.warning("midi.py:connect: mido/pygame MIDI backend not available")
            return False
        if not input_name:
            log.warning("midi.py:connect: no input device name given")
            return False

        available_in  = self.list_input_ports()
        available_out = self.list_output_ports()
        log.info(f"midi.py:connect: requested input={input_name!r} "
                 f"output={output_name or input_name!r} | "
                 f"available inputs={available_in} | "
                 f"available outputs={available_out}")
        if input_name not in available_in:
            log.warning(
                f"midi.py:connect: {input_name!r} not found in the "
                f"current input device list — it may be disconnected, "
                f"in use by another program, or enumerated under a "
                f"slightly different name than what was saved.")

        try:
            self._in_port = mido.open_input(input_name)
        except Exception as e:
            log.warning(f"midi.py:connect (input {input_name!r}): {e}")
            self._in_port = None
            return False
        out_name = output_name or input_name
        if out_name not in available_out:
            log.warning(
                f"midi.py:connect: output {out_name!r} not found in "
                f"the current output device list ({available_out}) — "
                f"LED feedback won't work even though input is connected.")
        try:
            self._out_port = mido.open_output(out_name)
        except Exception as e:
            log.warning(f"midi.py:connect (output {out_name!r}): {e}")
            self._out_port = None

        self._running = True
        self._listener_thread = threading.Thread(
            target=self._listen, daemon=True)
        self._listener_thread.start()
        self._start_clock()
        log.info(f"MIDI connected: in={input_name!r} out={out_name!r}")
        return True

    def _start_clock(self):
        """Send a steady MIDI Timing Clock (24 pulses per quarter note)
        to the output port. Per Akai's own APC mini mk2 communication
        protocol, pad blink/pulse LED behavior is synced to an external
        MIDI clock — without one, the hardware has no timing reference
        and a 'blink' command can just render as static/solid."""
        if self._out_port is None:
            return
        self._clock_running = True
        self._clock_thread = threading.Thread(
            target=self._clock_loop, daemon=True)
        self._clock_thread.start()

    def _stop_clock(self):
        self._clock_running = False
        if self._clock_thread is not None:
            self._clock_thread.join(timeout=0.5)
            self._clock_thread = None
        if self._out_port is not None:
            try:
                self._out_port.send(mido.Message("stop"))
            except Exception:
                pass

    def _clock_loop(self):
        interval = 60.0 / self._clock_bpm / 24.0  # 24 pulses per quarter note
        next_tick = time.monotonic()
        try:
            self._out_port.send(mido.Message("start"))
        except Exception as e:
            log.warning(f"midi.py:_clock_loop start: {e}")
        while self._clock_running:
            try:
                if self._out_port is not None:
                    self._out_port.send(mido.Message("clock"))
            except Exception as e:
                log.warning(f"midi.py:_clock_loop: {e}")
                break
            next_tick += interval
            sleep_for = next_tick - time.monotonic()
            if sleep_for > 0:
                time.sleep(sleep_for)
            else:
                # Fell behind — resync instead of accumulating drift.
                next_tick = time.monotonic()

    def disconnect(self):
        self._running = False
        self._stop_clock()
        if self._in_port is not None:
            try: self._in_port.close()
            except Exception: pass
            self._in_port = None
        if self._out_port is not None:
            try: self._out_port.close()
            except Exception: pass
            self._out_port = None

    @property
    def connected(self) -> bool:
        return self._in_port is not None

    # ── Listener thread ───────────────────────────────────────────────
    def _listen(self):
        while self._running and self._in_port is not None:
            try:
                for msg in self._in_port.iter_pending():
                    self._handle_message(msg)
            except Exception as e:
                log.warning(f"midi.py:_listen: {e}")
            time.sleep(0.01)

    def _handle_message(self, msg):
        try:
            if self._learn_callback is not None:
                if msg.type in ("note_on", "note_off"):
                    cb = self._learn_callback
                    self._learn_callback = None
                    cb("note", msg.note)
                elif msg.type == "control_change":
                    cb = self._learn_callback
                    self._learn_callback = None
                    cb("cc", msg.control)
                return

            now = time.monotonic()

            if msg.type == "note_on" and msg.velocity > 0:
                # Guard 1: does this look like our own LED output
                # echoing back in (identical note+velocity we just
                # sent, within the echo window)?
                sent_at = self._recent_sent.get((msg.note, msg.velocity))
                if sent_at is not None and (now - sent_at) < self._echo_window_secs:
                    return
                # Guard 2: debounce — no human presses the same pad
                # this fast; a burst this quick means something's
                # feeding messages back in rather than a real press.
                last = self._last_note_time.get(msg.note)
                if last is not None and (now - last) < self._debounce_secs:
                    return
                self._last_note_time[msg.note] = now

                fn = self._note_handlers.get(msg.note)
                if fn: fn(True)
            elif msg.type == "note_off" or (
                    msg.type == "note_on" and msg.velocity == 0):
                fn = self._note_handlers.get(msg.note)
                if fn: fn(False)
            elif msg.type == "control_change":
                fn = self._cc_handlers.get(msg.control)
                if fn: fn(msg.value / 127.0)
        except Exception as e:
            log.warning(f"midi.py:_handle_message: {e}")

    # ── Mapping ───────────────────────────────────────────────────────
    def bind_note(self, note: int, handler):
        """handler(is_press: bool)"""
        with self._lock:
            self._note_handlers[note] = handler

    def unbind_note(self, note: int):
        with self._lock:
            self._note_handlers.pop(note, None)

    def bind_cc(self, cc: int, handler):
        """handler(value_0_to_1: float)"""
        with self._lock:
            self._cc_handlers[cc] = handler

    def unbind_cc(self, cc: int):
        with self._lock:
            self._cc_handlers.pop(cc, None)

    def clear_bindings(self):
        with self._lock:
            self._note_handlers.clear()
            self._cc_handlers.clear()

    # ── MIDI Learn ────────────────────────────────────────────────────
    def start_learn(self, callback):
        """callback(kind: 'note'|'cc', number: int) fires once, on the
        next MIDI message received, then clears itself automatically."""
        self._learn_callback = callback

    def stop_learn(self):
        self._learn_callback = None

    @property
    def learning(self) -> bool:
        return self._learn_callback is not None

    # ── LED output ────────────────────────────────────────────────────
    def set_pad_color(self, note: int, color=0, behavior="solid100"):
        """color: a raw 0-127 velocity (int), a PAD_COLOR name, or a hex
        string. behavior: a raw 0-15 channel number (int) for direct
        Bright/Blink control, or one of the named PAD_BEHAVIOR strings."""
        if self._out_port is None or not HAS_MIDI:
            return
        try:
            if isinstance(behavior, int):
                channel = max(0, min(15, behavior))
            else:
                channel = PAD_BEHAVIOR.get(behavior, 6)
            if isinstance(color, str) and color.startswith("#"):
                velocity = nearest_pad_color(color)
            elif isinstance(color, str):
                velocity = PAD_COLOR.get(color, 0)
            else:
                velocity = max(0, min(127, int(color)))
            self._recent_sent[(note, velocity)] = time.monotonic()
            self._out_port.send(mido.Message(
                "note_on", channel=channel, note=note, velocity=velocity))
        except Exception as e:
            log.warning(f"midi.py:set_pad_color: {e}")

    def set_button_led(self, note: int, state: str = "off"):
        """For Track/Scene buttons (single-color LEDs, always channel 0)."""
        if self._out_port is None or not HAS_MIDI:
            return
        try:
            velocity = BTN_LED.get(state, 0)
            self._recent_sent[(note, velocity)] = time.monotonic()
            self._out_port.send(mido.Message(
                "note_on", channel=0, note=note, velocity=velocity))
        except Exception as e:
            log.warning(f"midi.py:set_button_led: {e}")

    def all_pads_off(self):
        for n in range(PAD_NOTE_MIN, PAD_NOTE_MAX + 1):
            self.set_pad_color(n, "off")

    def all_buttons_off(self):
        for n in TRACK_BTN_NOTES + SCENE_BTN_NOTES:
            self.set_button_led(n, "off")
