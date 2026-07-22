#!/usr/bin/env python3
"""APC Macropad -- Turn your AKAI APCmini into a configurable macro pad + OBS controller.

Usage:
  python main.py                    # Run engine (MIDI + OBS + LED)
  python main.py --gui              # Open configuration editor
  python main.py --learn            # MIDI learn mode (discover note/CC numbers)
  python main.py --list-devices     # List available MIDI devices
  python main.py --config other.toml  # Use alternate config file
"""

import argparse
import asyncio
import os
import queue
import signal
import sys
import time

try:
    import tomllib
except ImportError:
    try:
        import tomli as tomllib
    except ImportError:
        print("ERROR: Need Python 3.11+ or 'pip install tomli'", file=sys.stderr)
        sys.exit(1)

from midi_listener import MidiListener, list_midi_devices
from midi_feedback import LedFeedback
from obs_controller import ObsController
from executor import Executor
from mapper import Mapper


def log(level, message):
    timestamp = time.strftime("%H:%M:%S")
    level_str = level.upper().ljust(5)
    print(f"[{timestamp}] {level_str} {message}", flush=True)


def load_config(path):
    try:
        with open(path, "rb") as f:
            config = tomllib.load(f)
    except FileNotFoundError:
        log("error", f"Config file not found: {path}")
        sys.exit(1)
    except Exception as e:
        log("error", f"Failed to parse config: {e}")
        sys.exit(1)

    config.setdefault("device", {})
    config.setdefault("obs", {})
    config.setdefault("pads", [])
    config.setdefault("faders", [])
    config.setdefault("settings", {})
    config.setdefault("led", {})
    return config


# ── Learn Mode ──────────────────────────────────────────────────

def learn_mode(config):
    device_name = config.get("device", {}).get("name", "APC mini")
    log("info", f"Learn mode -- looking for MIDI device matching '{device_name}'")

    listener = MidiListener(device_name, queue.Queue(), log_fn=log)
    listener.start()

    print()
    print("-" * 60)
    print("  MIDI Learn Mode")
    print("  Press pads/faders on your APCmini to see their numbers.")
    print("  Press Ctrl+C to exit.")
    print("-" * 60)
    print(f"{'Type':<12} {'Note':<8} {'CC':<8} {'Value':<8} {'Channel'}")
    print("-" * 60)

    try:
        while True:
            try:
                event = listener.event_queue.get(timeout=0.5)
            except queue.Empty:
                time.sleep(0.01)
                continue

            if event.type == "pad_press":
                print(f"{'PAD PRESS':<12} {event.note:<8} {'-':<8} {event.velocity:<8} {event.channel}")
            elif event.type == "pad_release":
                print(f"{'PAD RELEASE':<12} {event.note:<8} {'-':<8} {'0':<8} {event.channel}")
            elif event.type == "fader":
                print(f"{'FADER':<12} {'-':<8} {event.cc:<8} {event.value:<8} {event.channel}")
    except KeyboardInterrupt:
        print("\n")
        log("info", "Learn mode exited.")
    finally:
        listener.stop()


def list_devices_mode():
    devices = list_midi_devices()
    if not devices:
        print("No MIDI input devices found.")
        return
    print("Available MIDI input devices:")
    for i, name in enumerate(devices, 1):
        print(f"  {i}. {name}")


# ── GUI Mode ────────────────────────────────────────────────────

def gui_mode(config, config_path):
    """Launch the DearPyGui configuration editor."""
    try:
        from gui import run_gui
    except ImportError as e:
        log("error", f"GUI dependencies not found: {e}")
        log("error", "Install with: pip install dearpygui")
        sys.exit(1)
    log("info", "Launching configuration GUI...")
    run_gui(config, config_path)


# ── Engine Mode ─────────────────────────────────────────────────

async def run_engine(config):
    """Main execution loop -- MIDI listener + LED feedback + OBS WebSocket."""
    device_name = config.get("device", {}).get("name", "APC mini mk2")
    obs_cfg = config.get("obs", {})
    led_cfg = config.get("led", {})
    debug_midi = config.get("settings", {}).get("debug_midi", False)

    # ── Setup Components ────────────────────────────────────────
    event_queue = queue.Queue()

    obs = ObsController(
        host=obs_cfg.get("host", "localhost"),
        port=obs_cfg.get("port", 4455),
        password=obs_cfg.get("password", ""),
        log_fn=log,
    )

    executor = Executor(obs, log_fn=log)
    mapper = Mapper(config, log_fn=log)

    led = LedFeedback(device_name, log_fn=log)
    led.load_from_config(config)

    pads_mapped = len(mapper._pad_map)
    faders_mapped = len(mapper._fader_map)
    log("info", f"Loaded config: {pads_mapped} pads, {faders_mapped} faders mapped")

    # ── Start MIDI Listener ─────────────────────────────────────
    listener = MidiListener(device_name, event_queue, log_fn=log)
    listener.start()

    # ── Start LED Feedback ──────────────────────────────────────
    if led.connect():
        led.start()
        log("info", "LED feedback started")
    else:
        log("warning", "LED feedback not available -- pads won't light up")

    # ── Connect to OBS (optional, don't block) ──────────────────
    if not await obs.connect():
        log("warning", "OBS not connected -- OBS actions will be ignored until OBS starts")
        log("info", "Standalone mode active: MIDI macros, LED patterns available")

    # ── Track State ─────────────────────────────────────────────
    _last_fader_value = {}
    _was_streaming = False
    _was_recording = False
    _was_vcam = False

    # Shutdown flag
    shutdown = False

    def handle_signal(sig, frame):
        nonlocal shutdown
        log("info", "Shutting down...")
        shutdown = True

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    last_obs_retry = time.time()
    last_obs_status_check = time.time()

    # ── Main Loop ───────────────────────────────────────────────
    while not shutdown:
        # OBS reconnection
        if not obs.connected:
            now = time.time()
            if now - last_obs_retry > obs_cfg.get("reconnect_delay", 3):
                last_obs_retry = now
                if await obs.connect():
                    log("info", "OBS reconnected")

        # OBS status check for LED feedback (every 2 seconds)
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
                        _was_streaming = streaming
                        _was_recording = recording
                        _was_vcam = vcam
                        led.show_obs_status(streaming, recording, vcam)
                except Exception:
                    pass

        # Process MIDI events
        try:
            while True:
                event = event_queue.get_nowait()

                if debug_midi:
                    log("debug", f"MIDI: {event}")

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
                    log("info", f"Pad {note} -> {action.get('label', action.get('action', '?'))}")

                    # Flash the pad for visual feedback
                    led.flash_pad(note, "white", 0.1)

                    error = await executor.execute_async(action)
                    if error:
                        log("error", error)

                elif event_type == "release":
                    release_action = action.get("release_action")
                    if release_action:
                        await executor.execute_async({"action": release_action})

        except queue.Empty:
            pass

        await asyncio.sleep(0.005)

    # ── Cleanup ─────────────────────────────────────────────────
    log("info", "Stopping components...")
    listener.stop()
    led.stop()
    led.disconnect()
    await obs.disconnect()
    log("info", "APC Macropad stopped.")


# ── Entry Point ─────────────────────────────────────────────────

def get_app_dir():
    """Directory containing the executable or script."""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def get_config_dir():
    """Directory where config.toml is stored (user-writable).
    For installed exe: %APPDATA%/APC-Macropad/
    For portable exe: same directory as the exe
    For dev: same directory as the script
    """
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(sys.executable)
        # If installed to a write-protected dir (Program Files), use AppData
        appdata = os.environ.get("APPDATA", "")
        if appdata and "Program Files" in exe_dir:
            cfg_dir = os.path.join(appdata, "APC-Macropad")
        else:
            cfg_dir = exe_dir
    else:
        cfg_dir = os.path.dirname(os.path.abspath(__file__))
    os.makedirs(cfg_dir, exist_ok=True)
    return cfg_dir


def resolve_config_path(explicit_path):
    """Resolve config path, seeding default from bundle if running frozen."""
    if explicit_path:
        return explicit_path

    config_path = os.path.join(get_config_dir(), "config.toml")

    if getattr(sys, 'frozen', False) and not os.path.exists(config_path):
        bundled = os.path.join(sys._MEIPASS, "config.toml")
        if os.path.exists(bundled):
            import shutil
            shutil.copy(bundled, config_path)
            log("info", f"Default config seeded to {config_path}")

    return config_path


def main():
    parser = argparse.ArgumentParser(
        description="APC Macropad -- MIDI macro pad + OBS controller"
    )
    parser.add_argument("--config", default=None, help="Path to config.toml")
    parser.add_argument("--gui", action="store_true", help="Open configuration GUI")
    parser.add_argument("--learn", action="store_true", help="MIDI learn mode")
    parser.add_argument("--list-devices", action="store_true", help="List MIDI devices")
    args = parser.parse_args()

    config_path = resolve_config_path(args.config)
    config = load_config(config_path)

    if args.list_devices:
        list_devices_mode()
        return

    if args.learn:
        learn_mode(config)
        return

    if args.gui:
        gui_mode(config, config_path)
        return

    # Normal engine mode
    log("info", f"APC Macropad starting (config: {config_path})")
    log("info", "Press Ctrl+C to stop. Use --gui to configure.")

    try:
        asyncio.run(run_engine(config))
    except KeyboardInterrupt:
        log("info", "Interrupted.")


if __name__ == "__main__":
    main()
