"""APC Macropad — DearPyGui configuration + control interface.

Visual 8x8 pad grid editor with MIDI learn, action configuration,
LED color picker, fader config, OBS settings, profile management,
and an embedded engine (Start/Stop) with a live status panel.
"""

import os
import queue
import threading
import time
from collections import deque
from typing import Any

import dearpygui.dearpygui as dpg

from midi_feedback import DEFAULT_COLORS, DEFAULT_COLOR_NAMES
from engine import Engine

# ── Color Helpers ────────────────────────────────────────────────

# Map MIDI velocity palette names to approximate RGB for GUI display
_PALETTE_RGB = {
    "off":           (40, 40, 40),
    "red":           (180, 30, 30),
    "red_dark":      (100, 15, 15),
    "red_bright":    (255, 40, 40),
    "amber":         (200, 120, 20),
    "orange":        (220, 90, 20),
    "yellow":        (200, 190, 30),
    "yellow_bright": (255, 240, 50),
    "green":         (30, 180, 40),
    "green_bright":  (50, 255, 60),
    "cyan":          (30, 200, 200),
    "cyan_bright":   (50, 255, 255),
    "blue":          (40, 80, 220),
    "blue_bright":   (60, 120, 255),
    "purple":        (140, 40, 200),
    "magenta":       (200, 50, 200),
    "pink":          (220, 100, 160),
    "pink_bright":   (255, 130, 200),
    "white":         (220, 220, 220),
    "white_warm":    (240, 220, 180),
}

def color_to_rgb(name):
    """Convert a color name to RGB tuple for GUI display."""
    return _PALETTE_RGB.get(name, (60, 60, 60))

def rgb_to_dpg(rgb):
    """Convert (R, G, B) to DearPyGui color list [R, G, B, 255] (0-1 range)."""
    return [rgb[0] / 255, rgb[1] / 255, rgb[2] / 255, 1.0]


# ── Button Theme Registry ────────────────────────────────────────
# Themes are created once at the top level and reused for every button
# with that color. Creating/deleting themes per-refresh is unreliable
# in DearPyGui, so we cache them for the life of the process.

_color_themes = {}


def get_color_theme(color_name):
    """Return a cached DearPyGui button theme for an LED color name."""
    if color_name in _color_themes:
        return _color_themes[color_name]

    rgb = color_to_rgb(color_name)
    dpg_color = rgb_to_dpg(rgb)
    theme = dpg.add_theme()
    with dpg.theme_component(dpg.mvButton, parent=theme):
        dpg.add_theme_color(dpg.mvThemeCol_Button, dpg_color)
        dpg.add_theme_color(
            dpg.mvThemeCol_ButtonHovered,
            [min(rgb[0] / 255 + 0.15, 1), min(rgb[1] / 255 + 0.15, 1),
             min(rgb[2] / 255 + 0.15, 1), 1.0],
        )
        dpg.add_theme_color(
            dpg.mvThemeCol_ButtonActive,
            [min(rgb[0] / 255 + 0.3, 1), min(rgb[1] / 255 + 0.3, 1),
             min(rgb[2] / 255 + 0.3, 1), 1.0],
        )
        dpg.add_theme_color(dpg.mvThemeCol_Text, [1, 1, 1, 1])

    _color_themes[color_name] = theme
    return theme


# ── Action Type Definitions ──────────────────────────────────────

ACTION_TYPES = [
    ("obs_scene",           "OBS: Switch Scene"),
    ("obs_stream",          "OBS: Start/Stop Stream"),
    ("obs_record",          "OBS: Start/Stop Record"),
    ("obs_virtualcam",      "OBS: Toggle Virtual Cam"),
    ("obs_source_mute",     "OBS: Mute Source"),
    ("obs_source_toggle",   "OBS: Show/Hide Source"),
    ("obs_volume_mute",     "OBS: Volume Mute"),
    ("obs_filter",          "OBS: Toggle Filter"),
    ("keystroke",           "Keyboard Shortcut"),
    ("launch",              "Launch Application"),
    ("shell",               "Run Command"),
    ("media",               "Media Key"),
]

def get_action_display(action_type):
    for atype, display in ACTION_TYPES:
        if atype == action_type:
            return display
    return action_type

# ── GUI State ────────────────────────────────────────────────────

class GuiState:
    def __init__(self):
        self.config = {}
        self.config_path = ""
        self.selected_pad: int | None = None       # note 0-63 currently being edited
        self.selected_fader: int | None = None    # cc index in faders list
        self.pads_config = {}          # {note: config_dict}
        self.faders_config = []        # [{cc, label, action, ...}]
        self.pending = False           # unsaved changes
        self.midi_learn_note = None    # if set, next pad press maps to this note
        self.midi_learn_fader: int | None = None  # if set, next fader CC maps to this
        self.engine_running = False
        self.engine: Any = None        # Engine instance (set at runtime)
        self.log_lines = deque(maxlen=200)
        self.engine_callbacks: Any = None  # dict of callbacks (set at runtime)

    def set_config(self, config, path):
        self.config = config
        self.config_path = path
        self.pads_config = {}
        self.faders_config = []
        for pad in config.get("pads", []):
            note = pad.get("note")
            if note is not None:
                self.pads_config[note] = dict(pad)
        for fader in config.get("faders", []):
            self.faders_config.append(dict(fader))
        self.pending = False

    def to_config(self):
        """Convert GUI state back to config dict."""
        config = dict(self.config)
        config["pads"] = [
            {**cfg, "note": note}
            for note, cfg in sorted(self.pads_config.items())
        ]
        config["faders"] = [
            {**cfg}
            for cfg in self.faders_config
        ]
        config.setdefault("device", {})
        config.setdefault("obs", {})
        config.setdefault("settings", {})
        config.setdefault("led", {})
        return config


state = GuiState()


# ── Pad Grid ─────────────────────────────────────────────────────

def build_pad_grid():
    """Build the 8x8 pad button grid."""
    with dpg.child_window(tag="pad_grid_container", width=400, height=420):
        with dpg.table(header_row=False, borders_innerH=True, borders_innerV=True,
                       policy=dpg.mvTable_SizingFixedFit):
            dpg.add_table_column(width=48)
            dpg.add_table_column(width=48)
            dpg.add_table_column(width=48)
            dpg.add_table_column(width=48)
            dpg.add_table_column(width=48)
            dpg.add_table_column(width=48)
            dpg.add_table_column(width=48)
            dpg.add_table_column(width=48)

            for row in range(8):
                with dpg.table_row():
                    for col in range(8):
                        note = row * 8 + col
                        tag = f"pad_{note}"
                        label = f"{note}"
                        cfg = state.pads_config.get(note)
                        color_name = "off"
                        if cfg:
                            led = cfg.get("led", {})
                            color_name = led.get("color", "off") if led else "off"
                            label = cfg.get("label", "")[:5] or f"{note}"

                        with dpg.table_cell():
                            dpg.add_button(
                                label=label,
                                tag=tag,
                                width=46, height=42,
                                callback=on_pad_clicked,
                                user_data=note,
                            )
                            dpg.bind_item_theme(tag, get_color_theme(color_name))


def refresh_pad_grid():
    """Refresh all pad button colors and labels."""
    for row in range(8):
        for col in range(8):
            note = row * 8 + col
            tag = f"pad_{note}"
            if not dpg.does_item_exist(tag):
                continue

            cfg = state.pads_config.get(note)
            color_name = "off"
            label = f"{note}"
            if cfg:
                led = cfg.get("led", {})
                color_name = led.get("color", "off") if led else "off"
                label = cfg.get("label", "")[:5] or f"{note}"

            dpg.set_item_label(tag, label)
            dpg.bind_item_theme(tag, get_color_theme(color_name))


def on_pad_clicked(sender, app_data, user_data):
    note = user_data
    state.selected_pad = note
    state.selected_fader = None
    refresh_config_panel()


# ── Config Panel (Right Side) ────────────────────────────────────

def refresh_config_panel():
    """Rebuild the config panel for the currently selected pad/fader."""
    if dpg.does_item_exist("config_panel"):
        dpg.delete_item("config_panel")

    with dpg.child_window(tag="config_panel", parent="right_column", height=-1):

        if state.selected_pad is not None:
            _build_pad_config(state.selected_pad)
        elif state.selected_fader is not None:
            _build_fader_config(state.selected_fader)
        else:
            dpg.add_text("Select a pad from the grid to configure it.")
            dpg.add_spacer()
            dpg.add_separator()
            dpg.add_text("Quick Actions:")
            dpg.add_button(label="Clear All Pads", callback=_clear_all_pads)
            dpg.add_button(label="New Fader Mapping", callback=_add_fader)


def _build_pad_config(note):
    cfg = state.pads_config.get(note, {"note": note})
    dpg.add_text(f"Pad {note} - Configuration")
    dpg.add_separator()

    # Label
    dpg.add_text("Label:")
    dpg.add_input_text(
        tag=f"pad_label_{note}",
        default_value=cfg.get("label", ""),
        width=240,
        callback=_on_field_changed,
    )

    # Action type
    dpg.add_text("Action:")
    current_action = cfg.get("action", "")
    action_items = [display for atype, display in ACTION_TYPES]
    current_idx = 0
    for i, (atype, display) in enumerate(ACTION_TYPES):
        if atype == current_action:
            current_idx = i
            break

    dpg.add_combo(
        tag=f"pad_action_{note}",
        items=action_items,
        default_value=action_items[current_idx] if action_items else "",
        width=240,
        callback=lambda s, a, u: _on_action_changed(u, a),
        user_data=note,
    )

    dpg.add_spacer()

    # Action-specific parameters
    _build_action_params(note, cfg)

    dpg.add_separator()
    dpg.add_spacer()

    # LED settings
    _build_led_config(note, cfg)

    dpg.add_separator()
    dpg.add_spacer()

    with dpg.group(horizontal=True):
        dpg.add_button(label="MIDI Learn", callback=lambda: _start_midi_learn(note))
        dpg.add_button(label="Clear", callback=lambda: _clear_pad(note))
        dpg.add_button(label="Remove", callback=lambda: _remove_pad(note))

    if state.midi_learn_note == note:
        dpg.add_text("Listening... press the physical pad to assign.",
                     color=[255, 200, 50, 255])


def _build_action_params(note, cfg):
    action = cfg.get("action", "")
    tag_prefix = f"pad_param_{note}_"

    if action == "obs_scene":
        dpg.add_text("Scene Name:")
        dpg.add_input_text(tag=tag_prefix + "scene", default_value=cfg.get("scene", ""),
                          width=240, callback=_on_field_changed)

    elif action == "obs_source_mute":
        dpg.add_text("Source Name:")
        dpg.add_input_text(tag=tag_prefix + "source", default_value=cfg.get("source", ""),
                          width=240, callback=_on_field_changed)

    elif action == "obs_source_toggle":
        dpg.add_text("Scene Name:")
        dpg.add_input_text(tag=tag_prefix + "scene", default_value=cfg.get("scene", ""),
                          width=240, callback=_on_field_changed)
        dpg.add_text("Source Name:")
        dpg.add_input_text(tag=tag_prefix + "source", default_value=cfg.get("source", ""),
                          width=240, callback=_on_field_changed)

    elif action == "obs_volume_mute":
        dpg.add_text("Source Name:")
        dpg.add_input_text(tag=tag_prefix + "source", default_value=cfg.get("source", ""),
                          width=240, callback=_on_field_changed)

    elif action == "obs_filter":
        dpg.add_text("Source Name:")
        dpg.add_input_text(tag=tag_prefix + "source", default_value=cfg.get("source", ""),
                          width=240, callback=_on_field_changed)
        dpg.add_text("Filter Name:")
        dpg.add_input_text(tag=tag_prefix + "filter", default_value=cfg.get("filter", ""),
                          width=240, callback=_on_field_changed)

    elif action == "keystroke":
        dpg.add_text("Key Combination (e.g., ctrl+c):")
        dpg.add_input_text(tag=tag_prefix + "keys", default_value=cfg.get("keys", ""),
                          width=240, callback=_on_field_changed)

    elif action == "launch":
        dpg.add_text("Program Path:")
        dpg.add_input_text(tag=tag_prefix + "path", default_value=cfg.get("path", ""),
                          width=240, callback=_on_field_changed)

    elif action == "shell":
        dpg.add_text("Command:")
        dpg.add_input_text(tag=tag_prefix + "command", default_value=cfg.get("command", ""),
                          width=240, callback=_on_field_changed)

    elif action == "media":
        media_opts = ["play_pause", "next", "prev", "vol_up", "vol_down", "mute"]
        dpg.add_text("Media Command:")
        current_media = cfg.get("command", "play_pause")
        dpg.add_combo(tag=tag_prefix + "command", items=media_opts,
                     default_value=current_media, width=240,
                     callback=_on_field_changed)


def _build_color_picker(note, current_color):
    """Build a grid of color swatch buttons for visual color selection."""
    swatch_size = 26
    per_row = 7
    color_names = DEFAULT_COLOR_NAMES

    with dpg.table(header_row=False, borders_innerH=False, borders_innerV=False,
                   policy=dpg.mvTable_SizingFixedFit):
        for _ in range(per_row):
            dpg.add_table_column()

        for i in range(0, len(color_names), per_row):
            with dpg.table_row():
                for name in color_names[i:i+per_row]:
                    tag = f"pad_swatch_{note}_{name}"
                    with dpg.table_cell():
                        dpg.add_button(
                            label="X" if name == current_color else "",
                            tag=tag,
                            width=swatch_size, height=swatch_size,
                            callback=lambda s, a, u, c=name: _on_led_changed(u, "color", c),
                            user_data=note,
                        )
                        dpg.bind_item_theme(tag, get_color_theme(name))

    dpg.add_text(f"Current color: {current_color}")


def _build_led_config(note, cfg):
    led = cfg.get("led", {})
    dpg.add_text("LED Color:")
    color_name = led.get("color", "off")
    _build_color_picker(note, color_name)

    dpg.add_spacer()
    dpg.add_text("Pattern:")
    patterns = ["static", "blink", "breathe", "double_blink"]
    current_pattern = led.get("pattern", "static")
    dpg.add_combo(
        tag=f"pad_led_pattern_{note}",
        items=patterns,
        default_value=current_pattern,
        width=160,
        callback=lambda s, a, u: _on_led_changed(u, "pattern", a),
        user_data=note,
    )

    dpg.add_text("Pattern Speed:")
    current_speed = led.get("speed", 1.0)
    dpg.add_slider_float(
        tag=f"pad_led_speed_{note}",
        default_value=current_speed,
        min_value=0.1, max_value=10.0,
        width=220,
        callback=lambda s, a, u: _on_led_changed(u, "speed", a),
        user_data=note,
    )


def _on_action_changed(note, display_name):
    """When action type combo changes."""
    for atype, display in ACTION_TYPES:
        if display == display_name:
            cfg = state.pads_config.get(note, {"note": note})
            cfg["action"] = atype
            state.pads_config[note] = cfg
            state.pending = True
            refresh_pad_grid()
            refresh_config_panel()
            return


def _on_field_changed(sender, app_data, user_data):
    """Generic field change handler — save to config."""
    if state.selected_pad is not None:
        note = state.selected_pad
        cfg = state.pads_config.get(note, {"note": note})
        tag = dpg.get_item_label(sender) or ""
        # Extract field from tag naming convention
        tag_str = dpg.get_item_alias(sender)
        if tag_str and tag_str.startswith("pad_param_"):
            # pad_param_{note}_{fieldname}
            parts = tag_str.split("_", 3)
            if len(parts) >= 3:
                field = parts[3] if len(parts) > 3 else ""
                if field:
                    cfg[field] = app_data
        elif tag_str and tag_str.startswith("pad_label_"):
            cfg["label"] = app_data
        else:
            return

        state.pads_config[note] = cfg
        state.pending = True
        refresh_pad_grid()

    elif state.selected_fader is not None:
        idx = state.selected_fader
        if idx < len(state.faders_config):
            cfg = state.faders_config[idx]
            tag_str = dpg.get_item_alias(sender)
            if tag_str and tag_str.startswith(f"fader_label_"):
                cfg["label"] = app_data
            elif tag_str and tag_str.startswith(f"fader_source_"):
                cfg["source"] = app_data
            elif tag_str and tag_str.startswith(f"fader_filter_"):
                cfg["filter"] = app_data
            elif tag_str and tag_str.startswith(f"fader_setting_"):
                cfg["setting"] = app_data
            elif tag_str and tag_str.startswith(f"fader_min_"):
                cfg["min_value"] = float(app_data)
            elif tag_str and tag_str.startswith(f"fader_max_"):
                cfg["max_value"] = float(app_data)
            elif tag_str and tag_str.startswith(f"fader_cc_"):
                try:
                    cfg["cc"] = int(app_data)
                except ValueError:
                    pass
            state.faders_config[idx] = cfg
            state.pending = True


def _on_led_changed(note, field, value):
    cfg = state.pads_config.get(note, {"note": note})
    led = dict(cfg.get("led", {}))
    led[field] = value
    cfg["led"] = led
    state.pads_config[note] = cfg
    state.pending = True
    refresh_pad_grid()


def _start_midi_learn(note):
    state.midi_learn_note = note
    if state.engine_callbacks and state.engine_callbacks.get("midi_learn"):
        state.engine_callbacks["midi_learn"](note)
    refresh_config_panel()


def _clear_pad(note):
    """Reset pad config to defaults."""
    state.pads_config[note] = {"note": note, "action": "", "label": ""}
    state.pending = True
    refresh_pad_grid()
    refresh_config_panel()


def _remove_pad(note):
    """Remove pad mapping entirely."""
    state.pads_config.pop(note, None)
    state.selected_pad = None
    state.pending = True
    refresh_pad_grid()
    refresh_config_panel()


def _clear_all_pads():
    state.pads_config.clear()
    state.faders_config.clear()
    state.pending = True
    refresh_pad_grid()
    refresh_config_panel()


def _add_fader():
    new_cc = max([f.get("cc", 47) for f in state.faders_config], default=47) + 1
    if new_cc > 56:
        new_cc = 48
        while any(f.get("cc") == new_cc for f in state.faders_config):
            new_cc += 1
    state.faders_config.append({
        "cc": new_cc,
        "label": f"Fader {len(state.faders_config)+1}",
        "action": "obs_volume",
        "source": "",
        "filter": "",
        "setting": "",
        "value_type": "float",
        "min_value": 0.0,
        "max_value": 1.0,
    })
    state.selected_fader = len(state.faders_config) - 1
    state.selected_pad = None
    state.pending = True
    refresh_config_panel()
    refresh_fader_list()


FADER_ACTIONS = [
    ("obs_volume",       "OBS: Audio Volume"),
    ("obs_filter_value", "OBS: Filter Value (analog)"),
]

def get_fader_action_display(action_type):
    for atype, display in FADER_ACTIONS:
        if atype == action_type:
            return display
    return action_type


def _build_fader_config(idx):
    if idx >= len(state.faders_config):
        return
    cfg = state.faders_config[idx]
    dpg.add_text(f"Fader {idx+1} - Configuration")
    dpg.add_separator()

    dpg.add_text("CC Number:")
    dpg.add_input_int(tag=f"fader_cc_{idx}", default_value=cfg.get("cc", 48),
                     width=100, callback=_on_field_changed)

    dpg.add_text("Label:")
    dpg.add_input_text(tag=f"fader_label_{idx}", default_value=cfg.get("label", ""),
                      width=260, callback=_on_field_changed)

    dpg.add_text("Action:")
    action = cfg.get("action", "obs_volume")
    action_items = [d for a, d in FADER_ACTIONS]
    dpg.add_combo(
        tag=f"fader_action_{idx}",
        items=action_items,
        default_value=get_fader_action_display(action),
        width=260,
        callback=lambda s, a, u: _on_fader_action(u, a),
        user_data=idx,
    )

    dpg.add_spacer()
    dpg.add_separator()

    if action == "obs_filter_value":
        dpg.add_text("Source Name (e.g. 'Main Live'):")
        dpg.add_input_text(tag=f"fader_source_{idx}", default_value=cfg.get("source", ""),
                          width=260, callback=_on_field_changed)

        dpg.add_text("Filter Name (e.g. 'HeadZoom'):")
        dpg.add_input_text(tag=f"fader_filter_{idx}", default_value=cfg.get("filter", ""),
                          width=260, callback=_on_field_changed)

        dpg.add_text("Setting Key (e.g. 'face_detection_zoom.zoom_level'):")
        dpg.add_input_text(tag=f"fader_setting_{idx}", default_value=cfg.get("setting", ""),
                          width=260, callback=_on_field_changed)

        dpg.add_text("Value Type:")
        value_type = cfg.get("value_type", "float")
        dpg.add_combo(
            tag=f"fader_valuetype_{idx}",
            items=["float", "int"],
            default_value=value_type,
            width=120,
            callback=lambda s, a, u: _on_fader_field(u, "value_type", a),
            user_data=idx,
        )

        dpg.add_text("Min Value:")
        dpg.add_input_double(tag=f"fader_min_{idx}", default_value=float(cfg.get("min_value", 0.0)),
                            width=120, callback=_on_field_changed, step=0.01)

        dpg.add_text("Max Value:")
        dpg.add_input_double(tag=f"fader_max_{idx}", default_value=float(cfg.get("max_value", 1.0)),
                            width=120, callback=_on_field_changed, step=0.01)

        dpg.add_spacer()
        dpg.add_text(
            "Slider (0-127) maps linearly to [Min, Max].\n"
            "Example: Min=0, Max=1 -> slider 63 = 0.5",
            color=[140, 140, 140, 255],
        )

    elif action == "obs_volume":
        dpg.add_text("Audio Source Name:")
        dpg.add_input_text(tag=f"fader_source_{idx}", default_value=cfg.get("source", ""),
                          width=260, callback=_on_field_changed)

    dpg.add_spacer()
    dpg.add_separator()
    with dpg.group(horizontal=True):
        dpg.add_button(label="MIDI Learn", callback=lambda: _start_midi_learn_fader(idx))
        dpg.add_button(label="Remove", callback=lambda: _remove_fader(idx))

    if state.midi_learn_fader == idx:
        dpg.add_text("Listening... move the physical fader to assign.",
                     color=[255, 200, 50, 255])


def _start_midi_learn_fader(idx):
    state.midi_learn_fader = idx
    if state.engine_callbacks and state.engine_callbacks.get("midi_learn"):
        state.engine_callbacks["midi_learn_fader"](idx)
    refresh_config_panel()


def _on_fader_action(idx, display_name):
    if idx >= len(state.faders_config):
        return
    for atype, display in FADER_ACTIONS:
        if display == display_name:
            state.faders_config[idx]["action"] = atype
            state.pending = True
            refresh_config_panel()
            refresh_fader_list()
            return


def _on_fader_field(idx, field, value):
    if idx < len(state.faders_config):
        state.faders_config[idx][field] = value
        state.pending = True


def _remove_fader(idx):
    if idx < len(state.faders_config):
        state.faders_config.pop(idx)
        state.selected_fader = None
        state.pending = True
        refresh_fader_list()
        refresh_config_panel()


# ── Fader List ───────────────────────────────────────────────────

def build_fader_list():
    """Show the list of configured faders."""
    refresh_fader_list()


def refresh_fader_list():
    if dpg.does_item_exist("fader_list"):
        dpg.delete_item("fader_list")

    with dpg.child_window(tag="fader_list", parent="right_column", height=-1):
        dpg.add_text("Fader Mappings")
        dpg.add_separator()
        if not state.faders_config:
            dpg.add_text("No faders configured.")
        for i, cfg in enumerate(state.faders_config):
            label = cfg.get("label", f"Fader {i+1}")
            dpg.add_button(
                label=f"CC {cfg.get('cc', '?')}: {label}",
                callback=lambda s, a, u: (
                    setattr(state, 'selected_fader', u),
                    setattr(state, 'selected_pad', None),
                    refresh_config_panel()
                ),
                user_data=i,
                width=240,
            )
        dpg.add_spacer()
        dpg.add_button(label="+ Add Fader", callback=_add_fader, width=120)


# ── OBS Settings Tab ─────────────────────────────────────────────

def build_obs_settings():
    obs = state.config.get("obs", {})
    dpg.add_text("OBS WebSocket Settings")
    dpg.add_separator()
    dpg.add_text("Host:")
    dpg.add_input_text(tag="obs_host", default_value=obs.get("host", "localhost"),
                      width=200, callback=_on_obs_changed)
    dpg.add_text("Port:")
    dpg.add_input_int(tag="obs_port", default_value=obs.get("port", 4455),
                     width=100, callback=_on_obs_changed)
    dpg.add_text("Password:")
    dpg.add_input_text(tag="obs_password", default_value=obs.get("password", ""),
                      width=200, callback=_on_obs_changed, password=True)
    dpg.add_text("Reconnect Delay (seconds):")
    dpg.add_input_int(tag="obs_reconnect", default_value=obs.get("reconnect_delay", 2),
                     width=100, callback=_on_obs_changed)


def _on_obs_changed(sender, app_data, user_data):
    obs = state.config.setdefault("obs", {})
    tag = dpg.get_item_alias(sender)
    if tag == "obs_host":
        obs["host"] = str(app_data)
    elif tag == "obs_port":
        obs["port"] = int(app_data)
    elif tag == "obs_password":
        obs["password"] = str(app_data)
    elif tag == "obs_reconnect":
        obs["reconnect_delay"] = int(app_data)
    state.pending = True


# ── LED Settings Tab ─────────────────────────────────────────────

def build_led_settings():
    led_cfg = state.config.get("led", {})
    idle_cfg = led_cfg.get("idle", {})
    dpg.add_text("Global LED Settings")
    dpg.add_separator()

    dpg.add_text("Idle Pattern:")
    patterns = ["none", "wave", "ripple", "pulse"]
    current_idle = idle_cfg.get("pattern", "none") or "none"
    dpg.add_combo(
        tag="led_idle_pattern",
        items=patterns,
        default_value=current_idle,
        width=150,
        callback=_on_led_global_changed,
    )

    dpg.add_text("Idle Speed:")
    dpg.add_slider_float(
        tag="led_idle_speed",
        default_value=idle_cfg.get("speed", 1.0),
        min_value=0.1, max_value=5.0,
        width=200,
        callback=_on_led_global_changed,
    )

    dpg.add_text("Default Pad Color:")
    default_color = led_cfg.get("default_color", "off")
    dpg.add_combo(
        tag="led_default_color",
        items=DEFAULT_COLOR_NAMES,
        default_value=default_color,
        width=150,
        callback=_on_led_global_changed,
    )

    dpg.add_spacer()
    dpg.add_separator()
    dpg.add_text("Quick Actions:")
    dpg.add_button(label="Turn All LEDs Off", callback=lambda: _set_all_leds("off"))
    dpg.add_button(label="Set All Pads to Blue", callback=lambda: _set_all_leds("blue"))


def _on_led_global_changed(sender, app_data, user_data):
    led_cfg = state.config.setdefault("led", {})
    idle_cfg = led_cfg.setdefault("idle", {})
    tag = dpg.get_item_alias(sender)
    if tag == "led_idle_pattern":
        idle_cfg["pattern"] = None if app_data == "none" else app_data
    elif tag == "led_idle_speed":
        idle_cfg["speed"] = app_data
    elif tag == "led_default_color":
        led_cfg["default_color"] = app_data
    state.pending = True


def _set_all_leds(color):
    for note in range(64):
        cfg = state.pads_config.get(note)
        if cfg:
            led = dict(cfg.get("led", {}))
            led["color"] = color
            led["pattern"] = "static"
            cfg["led"] = led
        else:
            state.pads_config[note] = {
                "note": note,
                "action": "",
                "label": "",
                "led": {"color": color, "pattern": "static", "speed": 1.0},
            }
    state.pending = True
    refresh_pad_grid()
    refresh_config_panel()


# ── Tab Management ───────────────────────────────────────────────

def on_tab_changed(sender, app_data, user_data):
    tab_name = app_data
    if dpg.does_item_exist("right_column"):
        # Clear right column
        for child in dpg.get_item_children("right_column", 1):
            dpg.delete_item(child)

    state.selected_pad = None
    state.selected_fader = None

    if tab_name == "Pads":
        with dpg.child_window(tag="config_panel", parent="right_column", height=-1):
            dpg.add_text("Select a pad on the left to configure it.")
    elif tab_name == "Faders":
        build_fader_list()
    elif tab_name == "OBS":
        with dpg.child_window(tag="obs_panel", parent="right_column", height=-1):
            build_obs_settings()
    elif tab_name == "LED":
        with dpg.child_window(tag="led_panel", parent="right_column", height=-1):
            build_led_settings()
    elif tab_name == "Settings":
        with dpg.child_window(tag="settings_panel", parent="right_column", height=-1):
            build_settings_tab()


def build_settings_tab():
    settings = state.config.get("settings", {})
    device = state.config.get("device", {})

    dpg.add_text("Device Settings")
    dpg.add_separator()
    dpg.add_text("MIDI Device Name (partial match):")
    dpg.add_input_text(
        tag="device_name",
        default_value=device.get("name", "APC mini mk2"),
        width=200,
        callback=lambda s, a, u: (
            state.config.setdefault("device", {}).__setitem__("name", a),
            setattr(state, 'pending', True)
        ),
    )

    dpg.add_spacer()
    dpg.add_text("Debug:")
    dpg.add_checkbox(
        tag="debug_midi",
        label="Log MIDI events",
        default_value=settings.get("debug_midi", False),
        callback=lambda s, a, u: (
            state.config.setdefault("settings", {}).__setitem__("debug_midi", a),
            setattr(state, 'pending', True)
        ),
    )


# ── Save / Load ──────────────────────────────────────────────────

def save_config(sender=None, app_data=None, user_data=None):
    config = state.to_config()
    content = _toml_dumps(config)
    path = state.config_path
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        state.pending = False
        _set_status(f"Saved to {path}")
    except Exception as e:
        _set_status(f"Save failed: {e}", error=True)


def _toml_dumps(config):
    """Minimal TOML serializer for our config structure."""
    lines = []
    lines.append("# APC Macropad — Configuration")
    lines.append("")

    # [device]
    device = config.get("device", {})
    lines.append("[device]")
    lines.append(f'name = "{device.get("name", "APC mini mk2")}"')
    lines.append("")

    # [obs]
    obs = config.get("obs", {})
    lines.append("[obs]")
    lines.append(f'host = "{obs.get("host", "localhost")}"')
    lines.append(f"port = {obs.get('port', 4455)}")
    lines.append(f'password = "{obs.get("password", "")}"')
    lines.append(f"reconnect_delay = {obs.get('reconnect_delay', 2)}")
    lines.append("")

    # [led]
    led = config.get("led", {})
    if led:
        lines.append("[led]")
        lines.append(f'default_color = "{led.get("default_color", "off")}"')
        idle = led.get("idle", {})
        if idle and idle.get("pattern"):
            lines.append("")
            lines.append("[led.idle]")
            lines.append(f'pattern = "{idle["pattern"]}"')
            lines.append(f"speed = {idle.get('speed', 1.0)}")
        lines.append("")

    # [[pads]]
    for pad in config.get("pads", []):
        lines.append("[[pads]]")
        lines.append(f"note = {pad['note']}")
        label = pad.get("label", "")
        lines.append(f'label = "{label}"')
        action = pad.get("action", "")
        lines.append(f'action = "{action}"')

        if action == "obs_scene":
            lines.append(f'scene = "{pad.get("scene", "")}"')
        elif action == "obs_source_mute":
            lines.append(f'source = "{pad.get("source", "")}"')
        elif action == "obs_source_toggle":
            lines.append(f'scene = "{pad.get("scene", "")}"')
            lines.append(f'source = "{pad.get("source", "")}"')
        elif action == "obs_volume_mute":
            lines.append(f'source = "{pad.get("source", "")}"')
        elif action == "obs_filter":
            lines.append(f'source = "{pad.get("source", "")}"')
            lines.append(f'filter = "{pad.get("filter", "")}"')
        elif action == "keystroke":
            lines.append(f'keys = "{pad.get("keys", "")}"')
        elif action == "launch":
            lines.append(f'path = "{pad.get("path", "")}"')
        elif action == "shell":
            lines.append(f'command = "{pad.get("command", "")}"')
        elif action == "media":
            lines.append(f'command = "{pad.get("command", "play_pause")}"')

        led_cfg = pad.get("led")
        if led_cfg:
            lines.append("")
            lines.append("[pads.led]")
            lines.append(f'color = "{led_cfg.get("color", "off")}"')
            lines.append(f'pattern = "{led_cfg.get("pattern", "static")}"')
            lines.append(f"speed = {led_cfg.get('speed', 1.0)}")
        lines.append("")

    # [[faders]]
    for fader in config.get("faders", []):
        lines.append("[[faders]]")
        lines.append(f"cc = {fader.get('cc', 0)}")
        lines.append(f'label = "{fader.get("label", "")}"')
        lines.append(f'action = "{fader.get("action", "obs_volume")}"')

        action = fader.get("action", "obs_volume")
        if action == "obs_volume":
            lines.append(f'source = "{fader.get("source", "")}"')
        elif action == "obs_filter_value":
            lines.append(f'source = "{fader.get("source", "")}"')
            lines.append(f'filter = "{fader.get("filter", "")}"')
            lines.append(f'setting = "{fader.get("setting", "")}"')
            lines.append(f'value_type = "{fader.get("value_type", "float")}"')
            lines.append(f"min_value = {fader.get('min_value', 0.0)}")
            lines.append(f"max_value = {fader.get('max_value', 1.0)}")
        lines.append("")

    # [settings]
    settings = config.get("settings", {})
    if settings:
        lines.append("[settings]")
        for key, val in settings.items():
            if isinstance(val, bool):
                lines.append(f"{key} = {str(val).lower()}")
            elif isinstance(val, str):
                lines.append(f'{key} = "{val}"')
            else:
                lines.append(f"{key} = {val}")
        lines.append("")

    return "\n".join(lines)


# ── Profile Management ───────────────────────────────────────────

def save_profile_as():
    """Save config to a new file via file dialog."""
    # DearPyGui file dialog
    with dpg.file_dialog(
        directory_selector=False,
        show=True,
        callback=_on_save_profile,
        tag="save_dialog",
        default_path=state.config_path,
        default_filename="profile.toml",
    ):
        dpg.add_file_extension(".toml", color=[0, 255, 0, 255])


def load_profile():
    with dpg.file_dialog(
        directory_selector=False,
        show=True,
        callback=_on_load_profile,
        tag="load_dialog",
        default_path=os.path.dirname(state.config_path),
    ):
        dpg.add_file_extension(".toml", color=[0, 255, 0, 255])


def _on_save_profile(sender, app_data, user_data):
    path = app_data.get("file_path_name", "")
    if path:
        state.config_path = path
        save_config()


def _on_load_profile(sender, app_data, user_data):
    path = app_data.get("file_path_name", "")
    if path:
        try:
            import tomllib
        except ImportError:
            import tomli as tomllib
        try:
            with open(path, "rb") as f:
                config = tomllib.load(f)
            state.set_config(config, path)
            refresh_pad_grid()
            refresh_config_panel()
            _set_status(f"Loaded {path}")
        except Exception as e:
            _set_status(f"Load failed: {e}", error=True)


# ── Status Bar ───────────────────────────────────────────────────

def _set_status(msg, error=False):
    if dpg.does_item_exist("status_text"):
        color = [255, 100, 100, 255] if error else [180, 180, 180, 255]
        dpg.set_value("status_text", msg)
        dpg.configure_item("status_text", color=color)


# ── Engine Control ───────────────────────────────────────────────

def _gui_log(level, message):
    """Log handler passed to the engine; appends to the GUI log buffer."""
    timestamp = time.strftime("%H:%M:%S")
    line = f"[{timestamp}] {level.upper():<5} {message}"
    state.log_lines.append(line)


def toggle_engine(sender=None, app_data=None, user_data=None):
    """Start or stop the embedded engine."""
    if state.engine_running:
        stop_engine()
    else:
        start_engine()


def start_engine():
    if state.engine_running:
        return
    # Use unsaved GUI state so the user can test without saving first
    config = state.to_config()
    config["settings"] = config.get("settings", {})
    config["settings"]["debug_midi"] = True

    state.engine = Engine(config, log_fn=_gui_log)
    state.engine.start()
    state.engine_running = True
    _gui_log("info", "Engine starting...")
    _refresh_engine_controls()


def stop_engine():
    if not state.engine_running:
        return
    _gui_log("info", "Stopping engine...")
    if state.engine:
        threading.Thread(target=state.engine.stop, daemon=True).start()
    state.engine_running = False
    _refresh_engine_controls()


def _refresh_engine_controls():
    """Update the Start/Stop button label."""
    if dpg.does_item_exist("engine_btn"):
        if state.engine_running:
            dpg.set_item_label("engine_btn", "■  Stop Engine")
            dpg.configure_item("engine_btn", user_data=True)
        else:
            dpg.set_item_label("engine_btn", "▶  Start Engine")
            dpg.configure_item("engine_btn", user_data=False)


def build_control_bar():
    """Top control bar: Start/Stop + status LEDs."""
    with dpg.group(horizontal=True):
        dpg.add_button(
            tag="engine_btn",
            label="▶  Start Engine",
            callback=toggle_engine,
            width=150, height=34,
        )
        dpg.add_spacer(width=20)

        dpg.add_text("Devices:")
        dpg.add_text(tag="status_midi", default_value="● MIDI", color=[120, 120, 120, 255])
        dpg.add_text(tag="status_led", default_value="● LED", color=[120, 120, 120, 255])
        dpg.add_text(tag="status_obs", default_value="● OBS", color=[120, 120, 120, 255])


def build_log_panel():
    """Scrolling engine log."""
    with dpg.child_window(tag="log_panel", height=150):
        dpg.add_text("Engine Log", color=[150, 150, 150, 255])
        dpg.add_separator()
        with dpg.child_window(tag="log_scroll", height=-1, autosize_x=True):
            dpg.add_text(tag="log_text", default_value="")


def _update_status_panel():
    """Periodically refresh status LEDs and log text, driven by the GUI render loop."""
    # Engine status
    if state.engine and state.engine.status:
        st = state.engine.status
        midi_col = [80, 220, 80, 255] if st.get("midi_connected") else [120, 120, 120, 255]
        led_col = [80, 220, 80, 255] if st.get("led_connected") else [120, 120, 120, 255]
        obs_col = [80, 220, 80, 255] if st.get("obs_connected") else [230, 150, 60, 255]

        if dpg.does_item_exist("status_midi"):
            dpg.configure_item("status_midi", color=midi_col)
            dpg.configure_item("status_led", color=led_col)
            dpg.configure_item("status_obs", color=obs_col)

    # Log text
    if dpg.does_item_exist("log_text"):
        dpg.set_value("log_text", "\n".join(state.log_lines))


# ── Main GUI ─────────────────────────────────────────────────────

def build_gui(config, config_path):
    """Build the entire GUI."""
    global state
    state.set_config(config, config_path)
    # Seed engine callbacks so MIDI-learn requests reach the running engine
    state.engine_callbacks = {
        "midi_learn": lambda note: _gui_log("info", f"MIDI learn requested for note {note}"),
        "midi_learn_fader": lambda idx: _gui_log("info", f"MIDI learn requested for fader {idx}"),
    }

    dpg.create_context()
    dpg.create_viewport(title="APC Macropad", width=1150, height=820)
    dpg.setup_dearpygui()

    with dpg.window(tag="main_window", label="APC Macropad", no_title_bar=False):
        # Menu bar
        with dpg.menu_bar():
            with dpg.menu(label="File"):
                dpg.add_menu_item(label="Save", callback=save_config)
                dpg.add_menu_item(label="Save As...", callback=save_profile_as)
                dpg.add_menu_item(label="Load...", callback=load_profile)
                dpg.add_separator()
                dpg.add_menu_item(label="Exit", callback=_on_exit)

            with dpg.menu(label="Engine"):
                dpg.add_menu_item(label="Start / Stop", callback=toggle_engine)

            with dpg.menu(label="Tools"):
                dpg.add_menu_item(label="Clear All Mappings", callback=_clear_all_pads)
                dpg.add_menu_item(label="List MIDI Devices", callback=_show_devices)

        # Control bar (Start/Stop + status)
        build_control_bar()
        dpg.add_separator()

        # Main layout: left = pads, right = tabs
        with dpg.group(horizontal=True):
            # Left: pad grid
            build_pad_grid()

            # Right: tabbed config area
            with dpg.child_window(tag="right_column", width=640, height=580):
                with dpg.tab_bar(
                    tag="config_tabs",
                    callback=lambda s, a, u: on_tab_changed(s, a, u),
                ):
                    with dpg.tab(label="Pads", tag="tab_pads"):
                        with dpg.child_window(tag="config_panel", height=-1):
                            dpg.add_text("Select a pad on the left to configure it.")
                    with dpg.tab(label="Faders", tag="tab_faders"):
                        pass
                    with dpg.tab(label="OBS", tag="tab_obs"):
                        with dpg.child_window(tag="obs_panel", height=-1):
                            build_obs_settings()
                    with dpg.tab(label="LED", tag="tab_led"):
                        with dpg.child_window(tag="led_panel", height=-1):
                            build_led_settings()
                    with dpg.tab(label="Settings", tag="tab_settings"):
                        with dpg.child_window(tag="settings_panel", height=-1):
                            build_settings_tab()

        dpg.add_separator()
        build_log_panel()

        # Status bar
        with dpg.group(horizontal=True):
            dpg.add_text(tag="status_text", default_value="Ready")
            dpg.add_spacer()
            dpg.add_text(tag="pending_indicator", default_value="", color=[200, 150, 50, 255])

    dpg.show_viewport()
    dpg.set_primary_window("main_window", True)

    # Periodic UI refresh (status LEDs, log, unsaved indicator)
    def ui_loop():
        while dpg.is_dearpygui_running():
            try:
                _update_status_panel()
                if dpg.does_item_exist("pending_indicator"):
                    dpg.set_value("pending_indicator", "[Unsaved]" if state.pending else "")
                _refresh_engine_controls()
            except Exception:
                pass
            time.sleep(0.3)

    threading.Thread(target=ui_loop, daemon=True).start()

    return state


def _on_exit():
    """Stop the engine cleanly, then close the GUI."""
    if state.engine_running:
        stop_engine()
        time.sleep(0.3)
    dpg.stop_dearpygui()


def _show_devices():
    from midi_listener import list_midi_devices
    devices = list_midi_devices()
    if not devices:
        _set_status("No MIDI devices found")
    else:
        _set_status("MIDI devices: " + ", ".join(devices))


def run_gui(config, config_path):
    """Entry point for GUI mode."""
    build_gui(config, config_path)
    dpg.start_dearpygui()
    # Clean up engine if still running
    if state.engine_running:
        stop_engine()
    dpg.destroy_context()
