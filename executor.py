"""APC Macropad — Action executor.

Translates action definitions into system commands:
keystroke, launch, shell, media, obs_scene, obs_stream, etc.
"""

import subprocess
import asyncio
from pynput.keyboard import Key, Controller as KbController, KeyCode

_kb = KbController()

_SPECIAL_KEYS = {
    "ctrl": Key.ctrl_l,
    "alt": Key.alt_l,
    "shift": Key.shift_l,
    "win": Key.cmd,
    "cmd": Key.cmd,
    "enter": Key.enter,
    "return": Key.enter,
    "tab": Key.tab,
    "space": Key.space,
    "escape": Key.esc,
    "esc": Key.esc,
    "backspace": Key.backspace,
    "delete": Key.delete,
    "up": Key.up,
    "down": Key.down,
    "left": Key.left,
    "right": Key.right,
    "home": Key.home,
    "end": Key.end,
    "pageup": Key.page_up,
    "pagedown": Key.page_down,
    "f1": Key.f1, "f2": Key.f2, "f3": Key.f3, "f4": Key.f4,
    "f5": Key.f5, "f6": Key.f6, "f7": Key.f7, "f8": Key.f8,
    "f9": Key.f9, "f10": Key.f10, "f11": Key.f11, "f12": Key.f12,
    "playpause": Key.media_play_pause,
    "nexttrack": Key.media_next,
    "prevtrack": Key.media_previous,
    "volumeup": Key.media_volume_up,
    "volumedown": Key.media_volume_down,
    "volumemute": Key.media_volume_mute,
    "`": KeyCode.from_char("`"),
    "/": KeyCode.from_char("/"),
}

MEDIA_KEYS = {
    "play_pause": Key.media_play_pause,
    "next": Key.media_next,
    "prev": Key.media_previous,
    "vol_up": Key.media_volume_up,
    "vol_down": Key.media_volume_down,
    "mute": Key.media_volume_mute,
}


class Executor:
    """Executes actions. OBS actions go through the ObsController."""

    def __init__(self, obs_ctrl, log_fn=None):
        self.obs = obs_ctrl
        self._log = log_fn or (lambda *a, **kw: None)

    def execute(self, action):
        """Dispatch an action dict. Returns error string or None on success."""
        action_type = action.get("action", action.get("type", ""))
        handler = getattr(self, f"_handle_{action_type}", None)
        if handler is None:
            return f"Unknown action type: {action_type}"
        try:
            return handler(action)
        except Exception as e:
            return f"Action '{action_type}' failed: {e}"

    async def execute_async(self, action):
        """Async dispatch for OBS actions."""
        action_type = action.get("action", action.get("type", ""))
        handler = getattr(self, f"_handle_async_{action_type}", None)
        if handler is None:
            # Fall back to sync handler
            return self.execute(action)
        try:
            return await handler(action)
        except Exception as e:
            return f"Action '{action_type}' failed: {e}"

    # ── Sync Handlers ────────────────────────────────────────────

    def _handle_keystroke(self, action):
        keys_str = action.get("keys", "")
        if not keys_str:
            return "No keys specified"
        parts = [p.strip().lower() for p in keys_str.split("+")]
        pressed = []
        try:
            keys = [self._parse_key(p) for p in parts]
            if not keys:
                return None
            modifiers = keys[:-1]
            final_key = keys[-1]
            for k in modifiers:
                _kb.press(k)
                pressed.append(k)
            _kb.press(final_key)
            _kb.release(final_key)
        finally:
            for k in reversed(pressed):
                try:
                    _kb.release(k)
                except Exception:
                    pass
        return None

    def _parse_key(self, part):
        if part in _SPECIAL_KEYS:
            return _SPECIAL_KEYS[part]
        if len(part) == 1:
            if "a" <= part <= "z":
                return KeyCode.from_vk(ord(part.upper()))
            if "0" <= part <= "9":
                return KeyCode.from_vk(ord(part))
            return KeyCode.from_char(part)
        return KeyCode.from_char(part)

    def _handle_launch(self, action):
        path = action.get("path", "")
        if not path:
            return "No path specified"
        subprocess.Popen(path, shell=True)
        return None

    def _handle_shell(self, action):
        command = action.get("command", "")
        if not command:
            return "No command specified"
        subprocess.Popen(command, shell=True)
        return None

    def _handle_media(self, action):
        command = action.get("command", "")
        key = MEDIA_KEYS.get(command)
        if key is None:
            return f"Unknown media command: {command}"
        _kb.tap(key)
        return None

    # ── Async Handlers (OBS) ─────────────────────────────────────

    async def _handle_async_obs_scene(self, action):
        scene = action.get("scene", "")
        if not scene:
            return "No scene specified"
        result = await self.obs.set_scene(scene)
        return None if result else "Failed to switch scene"

    async def _handle_async_obs_stream(self, action):
        await self.obs.toggle_stream()
        return None

    async def _handle_async_obs_record(self, action):
        await self.obs.toggle_record()
        return None

    async def _handle_async_obs_virtualcam(self, action):
        await self.obs.toggle_virtualcam()
        return None

    async def _handle_async_obs_source_mute(self, action):
        source = action.get("source", "")
        if not source:
            return "No source specified"
        await self.obs.toggle_source_mute(source)
        return None

    async def _handle_async_obs_source_toggle(self, action):
        scene = action.get("scene", "")
        source = action.get("source", "")
        visible = action.get("visible")
        if not scene or not source:
            return "scene and source required for source toggle"
        if visible is not None:
            await self.obs.set_source_visibility(scene, source, bool(visible))
        else:
            # Toggle would need current state — use specific visible value instead
            return "Use visible=true/false for source toggle"
        return None

    async def _handle_async_obs_volume(self, action):
        source = action.get("source", "")
        if not source:
            return "No source specified"
        # Volume is handled by the fader processing in mapper.py
        return None

    async def _handle_async_obs_volume_mute(self, action):
        source = action.get("source", "")
        if not source:
            return "No source specified"
        await self.obs.toggle_source_mute(source)
        return None

    # ── Fader-specific handling ──────────────────────────────────

    def midi_to_db(self, midi_value):
        """Convert MIDI CC value 0–127 to dB range (-60 to 0)."""
        normalized = midi_value / 127.0
        if normalized <= 0.001:
            return -100.0  # effectively muted
        # Convert linear 0–1 to dB using OBS's mul-to-dB: dB = 20*log10(mul)
        import math
        db = 20 * math.log10(normalized)
        return max(-60.0, min(0.0, db))

    def midi_to_range(self, midi_value, min_value, max_value, value_type="float"):
        """Map MIDI CC 0–127 to a value in [min_value, max_value].

        value_type: 'float' (continuous) or 'int' (discrete steps).
        """
        normalized = midi_value / 127.0
        value = min_value + normalized * (max_value - min_value)
        if value_type == "int":
            return int(round(value))
        return value

    async def handle_fader(self, fader_config, midi_value):
        """Handle a fader CC event."""
        action = fader_config.get("action", "")

        if action == "obs_volume":
            source = fader_config.get("source", "")
            db = self.midi_to_db(midi_value)
            await self.obs.set_volume(source, db)

        elif action == "obs_filter_value":
            source = fader_config.get("source", "")
            filter_name = fader_config.get("filter", "")
            setting = fader_config.get("setting", "")
            min_value = float(fader_config.get("min_value", 0.0))
            max_value = float(fader_config.get("max_value", 1.0))
            value_type = fader_config.get("value_type", "float")

            if not source or not filter_name or not setting:
                return "obs_filter_value requires source, filter, and setting"

            value = self.midi_to_range(midi_value, min_value, max_value, value_type)
            ok = await self.obs.set_filter_value(source, filter_name, setting, value)
            if not ok:
                return f"Failed to set {setting} on {filter_name}"
