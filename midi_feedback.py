"""APC Macropad — LED feedback controller for APC mini mk2.

Controls the RGB LEDs on the 64-pad grid via MIDI output.
Supports static colors and animated patterns (blink, breathe, wave).
"""

import math
import threading
import time
import mido


# Approximate APC mini mk2 palette: velocity -> (name, approximate hue)
# The actual palette is hardware-defined; these are tested approximations.
PALETTE = {
    0:  "off",
    1:  "red",
    2:  "red_dark",
    3:  "red_bright",
    5:  "amber",
    6:  "orange",
    9:  "yellow",
    11: "yellow_bright",
    13: "green",
    15: "green_bright",
    17: "cyan",
    19: "cyan_bright",
    21: "blue",
    23: "blue_bright",
    25: "purple",
    27: "magenta",
    29: "pink",
    31: "pink_bright",
    33: "white",
    36: "white_warm",
}

COLOR_MAP = {v: k for k, v in PALETTE.items()}

DEFAULT_COLORS = {
    "off":          0,
    "red":          1,
    "red_dark":     2,
    "red_bright":   3,
    "amber":        5,
    "orange":       6,
    "yellow":       9,
    "yellow_bright": 11,
    "green":        13,
    "green_bright": 15,
    "cyan":         17,
    "cyan_bright":  19,
    "blue":         21,
    "blue_bright":  23,
    "purple":       25,
    "magenta":      27,
    "pink":         29,
    "pink_bright":  31,
    "white":        33,
    "white_warm":   36,
}

DEFAULT_COLOR_NAMES = list(DEFAULT_COLORS.keys())


class LedFeedback:
    """Manages LED output to APC mini mk2 pads via MIDI."""

    def __init__(self, device_name="APC mini mk2", log_fn=None):
        self.device_name = device_name.lower()
        self._log = log_fn or (lambda *a, **kw: None)
        self._port = None
        self._port_name = None
        self._connected = False
        self._lock = threading.Lock()

        # Per-pad LED state: {note: {"color": str, "pattern": str, "pattern_speed": float, ...}}
        self._pad_configs = {}  # note -> config dict

        # Runtime LED state for patterns
        self._led_state = {}  # note -> current brightness (0-127)
        self._pattern_start = time.time()

        # Threading
        self._thread = None
        self._running = False
        self._interval = 1.0 / 30  # 30 FPS LED updates

        # Defaults
        self._default_color = "off"
        self._idle_pattern = None  # global idle pattern (wave, etc.)
        self._idle_speed = 1.0

    # ── Connection ───────────────────────────────────────────────

    def find_port(self):
        try:
            for name in mido.get_output_names():
                if self.device_name in name.lower():
                    return name
        except Exception as e:
            self._log("error", f"LED MIDI output discovery failed: {e}")
        return None

    def connect(self):
        self._port_name = self.find_port()
        if not self._port_name:
            self._log("warning", "LED: No APC mini mk2 output port found")
            return False
        try:
            self._port = mido.open_output(self._port_name)
            self._connected = True
            self._log("info", f"LED: Connected to {self._port_name}")
            return True
        except Exception as e:
            self._log("error", f"LED: Failed to open output: {e}")
            return False

    def disconnect(self):
        self._running = False
        self._connected = False
        if self._thread:
            self._thread.join(timeout=1)
        self.all_off()
        if self._port:
            try:
                self._port.close()
            except Exception:
                pass
            self._port = None

    @property
    def connected(self):
        return self._connected

    # ── Configuration ────────────────────────────────────────────

    def set_pad(self, note, color="off", pattern="static", speed=1.0):
        """Configure a pad's LED appearance."""
        with self._lock:
            self._pad_configs[note] = {
                "color": color,
                "pattern": pattern,
                "speed": speed,
            }
            # Set solid immediately for static
            if pattern == "static":
                vel = self._color_to_vel(color)
                self._send_note(note, vel)

    def set_pads_range(self, notes, color="off", pattern="static", speed=1.0):
        """Configure multiple pads at once."""
        for note in notes:
            self.set_pad(note, color, pattern, speed)

    def clear_pad(self, note):
        with self._lock:
            self._pad_configs.pop(note, None)
            self._send_note(note, 0)

    def set_all(self, color="off"):
        for note in range(64):
            self.set_pad(note, color, "static")

    def all_off(self):
        for note in range(64):
            self._send_note(note, 0)

    def set_idle_pattern(self, pattern=None, speed=1.0):
        """Set a global idle pattern for unmapped pads."""
        self._idle_pattern = pattern
        self._idle_speed = speed

    def load_from_config(self, config):
        """Load pad LED settings from config TOML dict."""
        for pad in config.get("pads", []):
            note = pad.get("note")
            led = pad.get("led", {})
            if note is not None and led:
                self.set_pad(
                    note,
                    color=led.get("color", self._default_color),
                    pattern=led.get("pattern", "static"),
                    speed=led.get("speed", 1.0),
                )

        idle = config.get("led", {}).get("idle", {})
        if idle:
            self._idle_pattern = idle.get("pattern")
            self._idle_speed = idle.get("speed", 1.0)
        self._default_color = config.get("led", {}).get("default_color", "off")

    # ── Pattern Engine ───────────────────────────────────────────

    def start(self):
        self._running = True
        self._pattern_start = time.time()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=1)

    def _run(self):
        while self._running:
            now = time.time() - self._pattern_start
            self._update_leds(now)
            time.sleep(self._interval)

    def _update_leds(self, elapsed):
        with self._lock:
            configs = dict(self._pad_configs)

        for note in range(64):
            cfg = configs.get(note)
            if cfg:
                vel = self._compute_pattern(cfg, elapsed)
            elif self._idle_pattern:
                vel = self._compute_idle(note, elapsed)
            else:
                continue

            if vel != self._led_state.get(note):
                self._led_state[note] = vel
                self._send_note(note, vel)

    def _compute_pattern(self, cfg, elapsed):
        pattern = cfg.get("pattern", "static")
        speed = cfg.get("speed", 1.0)
        color = cfg.get("color", "off")
        base_vel = self._color_to_vel(color)

        if pattern == "static":
            return base_vel

        t = elapsed * speed

        if pattern == "blink":
            # Square wave: on/off
            return base_vel if (t % 1.0) < 0.5 else 0

        elif pattern == "breathe":
            # Sine wave: smooth pulse
            brightness = (math.sin(t * math.pi * 2) + 1) / 2
            return int(base_vel * max(0.1, brightness))

        elif pattern == "double_blink":
            # Two quick blinks then pause
            phase = t % 1.5
            if phase < 0.15 or (0.3 < phase < 0.45):
                return base_vel
            return 0

        elif pattern == "chase":
            # Single lit pad moving (for pad-specific chase, not practical)
            return base_vel

        return base_vel

    def _compute_idle(self, note, elapsed):
        if not self._idle_pattern:
            return None

        row = note // 8
        col = note % 8

        if self._idle_pattern == "wave":
            # Rainbow wave across the grid
            phase = (row + col) * 0.3 + elapsed * self._idle_speed * 2
            brightness = (math.sin(phase) + 1) / 2
            if brightness < 0.1:
                return 0
            # Cycle through colors based on position
            hue_index = int((phase / (math.pi * 2) * 36) % 36)
            color_vels = [1, 5, 9, 13, 17, 21, 25, 29]
            base = color_vels[hue_index % len(color_vels)]
            return int(base * brightness)

        elif self._idle_pattern == "ripple":
            # Expanding ring from center
            cx, cy = 3.5, 3.5
            dist = math.sqrt((row - cx) ** 2 + (col - cy) ** 2)
            wave = (math.sin(dist * 1.5 - elapsed * self._idle_speed * 3) + 1) / 2
            if wave < 0.15:
                return 0
            return int(21 * wave)  # blue ripple

        elif self._idle_pattern == "pulse":
            brightness = (math.sin(elapsed * self._idle_speed * 2) + 1) / 2
            if brightness < 0.05:
                return 0
            return int(25 * brightness)

        return 0

    # ── OBS State Feedback ───────────────────────────────────────

    def show_obs_status(self, streaming=False, recording=False, virtualcam=False):
        """Update LEDs to reflect OBS state."""
        # Row 7 (last row, notes 56-63) reserved for status
        with self._lock:
            self.set_pad(56, "red_bright" if streaming else "red", "blink" if streaming else "static")
            self.set_pad(57, "red_bright" if recording else "red", "blink" if recording else "static")
            self.set_pad(58, "green_bright" if virtualcam else "green", "blink" if virtualcam else "static")

    def flash_pad(self, note, color="white", duration=0.15):
        """Brief flash for action feedback."""
        vel = self._color_to_vel(color)
        self._send_note(note, vel)
        threading.Thread(target=self._flash_off, args=(note, duration), daemon=True).start()

    def _flash_off(self, note, duration):
        time.sleep(duration)
        with self._lock:
            cfg = self._pad_configs.get(note)
            if cfg and cfg.get("pattern") == "static":
                vel = self._color_to_vel(cfg.get("color", "off"))
            else:
                vel = 0
            self._send_note(note, vel)

    # ── Internal ─────────────────────────────────────────────────

    def _color_to_vel(self, color):
        if isinstance(color, int):
            return max(0, min(127, color))
        if isinstance(color, str):
            return DEFAULT_COLORS.get(color, 0)
        return 0

    def _send_note(self, note, velocity):
        if not self._connected or not self._port:
            return
        try:
            msg = mido.Message("note_on", note=note, velocity=velocity, channel=0)
            self._port.send(msg)
        except Exception:
            pass

    # ── Utility ──────────────────────────────────────────────────

    @staticmethod
    def color_name_to_vel(name):
        return DEFAULT_COLORS.get(name, 0)

    @staticmethod
    def color_names():
        return list(DEFAULT_COLORS.keys())

    def get_state(self):
        """Return current LED state for GUI."""
        with self._lock:
            return {
                "connected": self._connected,
                "port_name": self._port_name,
                "pad_configs": dict(self._pad_configs),
                "idle_pattern": self._idle_pattern,
            }
