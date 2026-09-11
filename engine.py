"""APC Macropad -- Engine: MIDI listener + LED feedback + OBS controller.

Wraps the main run loop in a start/stop-able class so it can run either
headless (``--start``) or embedded inside the configuration GUI.
"""

import asyncio
import queue
import threading
import time

from midi_listener import MidiListener
from midi_feedback import LedFeedback
from obs_controller import ObsController
from executor import Executor
from mapper import Mapper


class Engine:
    """Runs the MIDI -> action dispatch loop in a background thread."""

    def __init__(self, config, log_fn=None):
        self.config = config
        self._log = log_fn or (lambda *a, **kw: None)

        self._thread = None
        self._loop = None
        self._shutdown = threading.Event()
        self._running = False

        # Live status (read by the GUI)
        self.status = {
            "midi_connected": False,
            "led_connected": False,
            "obs_connected": False,
            "pads": 0,
            "faders": 0,
            "error": None,
        }

        # Components (created in _run)
        self._listener = None
        self._led = None
        self._obs = None

    # ── Lifecycle ────────────────────────────────────────────────

    @property
    def running(self):
        return self._running

    def start(self):
        if self._running:
            return
        self._shutdown.clear()
        self._running = True  # set synchronously so callers see it immediately
        self._thread = threading.Thread(target=self._thread_main, daemon=True)
        self._thread.start()

    def stop(self, timeout=5):
        if not self._running:
            return
        self._shutdown.set()
        if self._thread:
            self._thread.join(timeout=timeout)
        self._running = False

    def _thread_main(self):
        try:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            self._loop.run_until_complete(self._run())
        except Exception as e:
            self.status["error"] = str(e)
            self._log("error", f"Engine crashed: {e}")
        finally:
            try:
                if self._loop:
                    self._loop.close()
            except Exception:
                pass
            self._loop = None
            self._running = False

    # ── Main Loop ────────────────────────────────────────────────

    async def _run(self):
        config = self.config
        device_name = config.get("device", {}).get("name", "APC mini mk2")
        obs_cfg = config.get("obs", {})
        debug_midi = config.get("settings", {}).get("debug_midi", False)

        self._running = True
        self.status["error"] = None

        event_queue = queue.Queue()

        obs = ObsController(
            host=obs_cfg.get("host", "localhost"),
            port=obs_cfg.get("port", 4455),
            password=obs_cfg.get("password", ""),
            log_fn=self._log,
        )
        self._obs = obs

        executor = Executor(obs, log_fn=self._log)
        mapper = Mapper(config, log_fn=self._log)

        led = LedFeedback(device_name, log_fn=self._log)
        led.load_from_config(config)
        self._led = led

        self.status["pads"] = len(mapper._pad_map)
        self.status["faders"] = len(mapper._fader_map)
        self._log("info", f"Loaded config: {self.status['pads']} pads, "
                          f"{self.status['faders']} faders mapped")

        # MIDI listener
        listener = MidiListener(device_name, event_queue, log_fn=self._log)
        self._listener = listener
        listener.start()

        # LED feedback
        if led.connect():
            led.start()
            self.status["led_connected"] = True
            self._log("info", "LED feedback started")
        else:
            self.status["led_connected"] = False
            self._log("warning", "LED feedback not available -- pads won't light up")

        # OBS (optional)
        if await obs.connect():
            self.status["obs_connected"] = True
        else:
            self.status["obs_connected"] = False
            self._log("warning", "OBS not connected -- OBS actions ignored until OBS starts")
            self._log("info", "Standalone mode active: MIDI macros + LED patterns available")

        _last_fader_value = {}
        _was_streaming = _was_recording = _was_vcam = False
        last_obs_retry = time.time()
        last_obs_status_check = time.time()
        last_midi_state = False

        while not self._shutdown.is_set():
            # Reflect MIDI connection state
            midi_now = bool(listener.connected)
            if midi_now != last_midi_state:
                last_midi_state = midi_now
                self.status["midi_connected"] = midi_now

            # OBS reconnection
            if not obs.connected:
                self.status["obs_connected"] = False
                now = time.time()
                if now - last_obs_retry > obs_cfg.get("reconnect_delay", 3):
                    last_obs_retry = now
                    if await obs.connect():
                        self.status["obs_connected"] = True
                        self._log("info", "OBS reconnected")
            else:
                self.status["obs_connected"] = True

            # OBS status -> LED feedback
            if obs.connected:
                now = time.time()
                if now - last_obs_status_check > 2.0:
                    last_obs_status_check = now
                    try:
                        status = await obs.send("GetStreamStatus")
                        streaming = status.get("responseData", {}).get("outputActive", False) if status else False
                        status = await obs.send("GetRecordStatus")
                        recording = status.get("responseData", {}).get("outputActive", False) if status else False
                        status = await obs.send("GetVirtualCamStatus")
                        vcam = status.get("responseData", {}).get("outputActive", False) if status else False
                        if streaming != _was_streaming or recording != _was_recording or vcam != _was_vcam:
                            _was_streaming, _was_recording, _was_vcam = streaming, recording, vcam
                            led.show_obs_status(streaming, recording, vcam)
                    except Exception:
                        pass

            # Process MIDI events
            try:
                while True:
                    event = event_queue.get_nowait()
                    if debug_midi:
                        self._log("debug", f"MIDI: {event}")

                    result = mapper.map_event(event)
                    if result is None:
                        continue

                    action, event_type, event_data = result

                    if event_type == "fader":
                        cc = event_data.cc
                        midi_value = event_data.value
                        last = _last_fader_value.get(cc, -999)
                        if abs(midi_value - last) < 2:
                            continue
                        _last_fader_value[cc] = midi_value
                        await executor.handle_fader(action, midi_value)

                    elif event_type == "press":
                        note = event_data.note
                        self._log("info", f"Pad {note} -> {action.get('label', action.get('action', '?'))}")
                        led.flash_pad(note, "white", 0.1)
                        error = await executor.execute_async(action)
                        if error:
                            self._log("error", error)

                    elif event_type == "release":
                        release_action = action.get("release_action")
                        if release_action:
                            await executor.execute_async({"action": release_action})
            except queue.Empty:
                pass

            await asyncio.sleep(0.005)

        # Cleanup
        self._log("info", "Stopping components...")
        listener.stop()
        led.stop()
        led.disconnect()
        await obs.disconnect()
        self.status["midi_connected"] = False
        self.status["led_connected"] = False
        self.status["obs_connected"] = False
        self._log("info", "APC Macropad engine stopped.")


def run_engine_blocking(config, log_fn=None):
    """Run the engine until interrupted (headless --start mode)."""
    engine = Engine(config, log_fn=log_fn)
    engine.start()
    try:
        while engine.running:
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop()
