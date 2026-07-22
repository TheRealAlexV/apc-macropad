"""APC Macropad — MIDI listener thread."""

import threading
import time
import mido


class MidiEvent:
    __slots__ = ("type", "note", "velocity", "cc", "value", "channel", "timestamp")

    def __init__(self, type, timestamp, **kw):
        self.type = type          # "pad_press", "pad_release", "fader", "note_on", "note_off"
        self.timestamp = timestamp
        self.note = kw.get("note")
        self.velocity = kw.get("velocity")
        self.cc = kw.get("cc")
        self.value = kw.get("value")
        self.channel = kw.get("channel", 0)

    def __repr__(self):
        parts = [f"type={self.type}"]
        if self.note is not None:
            parts.append(f"note={self.note}")
        if self.velocity is not None:
            parts.append(f"vel={self.velocity}")
        if self.cc is not None:
            parts.append(f"cc={self.cc}")
        if self.value is not None:
            parts.append(f"val={self.value}")
        return f"MidiEvent({', '.join(parts)})"


class MidiListener:
    """Background thread that reads MIDI input and pushes events to a queue."""

    def __init__(self, device_name, event_queue, log_fn=None):
        self.device_name = device_name.lower()
        self.event_queue = event_queue
        self._thread = None
        self._running = False
        self.port_name = None
        self.connected = False
        self._log = log_fn or (lambda *a, **kw: None)

    def find_port(self):
        try:
            for name in mido.get_input_names():
                if self.device_name in name.lower():
                    return name
        except Exception as e:
            self._log("error", f"MIDI device discovery failed: {e}")
        return None

    def start(self):
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=2)

    def _run(self):
        warned_missing = False
        while self._running:
            self.port_name = self.find_port()
            if not self.port_name:
                self.connected = False
                if not warned_missing:
                    self._log("warning", f"MIDI device '{self.device_name}' not found. Waiting...")
                    warned_missing = True
                time.sleep(1)
                continue

            try:
                warned_missing = False
                with mido.open_input(self.port_name) as port:
                    self.connected = True
                    self._log("info", f"Connected to MIDI input: {self.port_name}")
                    for msg in port:
                        if not self._running:
                            break
                        event = self._normalize(msg)
                        if event:
                            self.event_queue.put(event)
            except Exception as e:
                self.connected = False
                self._log("error", f"MIDI input '{self.port_name}' failed: {e}")
                time.sleep(1)

    def _normalize(self, msg):
        ts = time.time()
        t = msg.type

        if t == "note_on" and msg.velocity is not None and msg.velocity > 0:
            return MidiEvent("pad_press", ts, note=msg.note, velocity=msg.velocity, channel=msg.channel)
        if t == "note_off" or (t == "note_on" and (msg.velocity is None or msg.velocity == 0)):
            return MidiEvent("pad_release", ts, note=msg.note, velocity=0, channel=msg.channel)
        if t == "control_change":
            return MidiEvent("fader", ts, cc=msg.control, value=msg.value, channel=msg.channel)
        if t == "note_on":
            return MidiEvent("note_on", ts, note=msg.note, velocity=msg.velocity, channel=msg.channel)
        if t == "note_off":
            return MidiEvent("note_off", ts, note=msg.note, channel=msg.channel)

        return None


def list_midi_devices():
    """Return list of available MIDI input device names."""
    try:
        return list(mido.get_input_names())
    except Exception:
        return []
