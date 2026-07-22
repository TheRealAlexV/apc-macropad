"""APC Macropad — MIDI event mapper.

Maps incoming MIDI events to actions based on config.toml.
Handles pad press/release debouncing and fader smoothing.
"""

import time


class Mapper:
    """Maps MIDI events to configured actions."""

    def __init__(self, config, log_fn=None):
        self._log = log_fn or (lambda *a, **kw: None)
        self._pad_map = {}    # note → action config
        self._fader_map = {}  # cc → action config
        self._debounce_ms = config.get("settings", {}).get("debounce_ms", 50)
        self._last_pad_time = {}  # note → last press timestamp
        self._held_pads = set()   # currently held notes

        self._build_maps(config)

    def _build_maps(self, config):
        for pad in config.get("pads", []):
            note = pad.get("note")
            if note is not None:
                self._pad_map[note] = pad
                self._log("debug", f"  Mapped pad note={note} -> {pad.get('action')} ({pad.get('label', '')})")

        for fader in config.get("faders", []):
            cc = fader.get("cc")
            if cc is not None:
                self._fader_map[cc] = fader
                self._log("debug", f"  Mapped fader CC={cc} -> {fader.get('action')} ({fader.get('label', '')})")

    def map_event(self, event):
        """Map a MIDI event to (action_dict, event_type, value).
        Returns None if no mapping exists or event should be ignored.
        """
        now = time.time() * 1000

        if event.type in ("pad_press", "note_on"):
            note = event.note
            action = self._pad_map.get(note)
            if action is None:
                return None

            # Debounce
            last = self._last_pad_time.get(note, 0)
            if (now - last) < self._debounce_ms:
                return None
            self._last_pad_time[note] = now
            self._held_pads.add(note)

            return (action, "press", event)

        elif event.type in ("pad_release", "note_off"):
            note = event.note
            action = self._pad_map.get(note)
            if action is None:
                return None

            self._held_pads.discard(note)
            self._last_pad_time[note] = now

            return (action, "release", event)

        elif event.type == "fader":
            cc = event.cc
            action = self._fader_map.get(cc)
            if action is None:
                return None

            return (action, "fader", event)

        return None

    def get_pad_map_summary(self):
        """Return list of mapped notes for discovery."""
        return sorted(self._pad_map.keys())

    def get_fader_map_summary(self):
        """Return list of mapped CCs for discovery."""
        return sorted(self._fader_map.keys())
