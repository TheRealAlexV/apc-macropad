# APC Macropad

Turn your AKAI APCmini into a fully configurable macro pad and OBS controller.

**Features:**
- 64 RGB pad grid with per-pad LED colors and animated patterns
- 9 motorized faders with MIDI CC mapping
- OBS Studio integration (scene switching, source mute, stream/record/vcam control, volume)
- System macros (keyboard shortcuts, app launch, media keys, shell commands)
- Configurable via GUI (DearPyGui) or TOML config file
- LED patterns: static, blink, breathe, double_blink + idle animations (wave, ripple, pulse)
- OBS state feedback on LEDs (stream/record/vcam status)
- Standalone mode — works without OBS for pure macro pad use
- Profiles (save/load multiple config files)

## Requirements

- Windows 10/11
- AKAI APC mini mk2 (or mk1 with limited LED support)
- OBS Studio 28+ with WebSocket server enabled (optional, for OBS actions)

## Quick Start

### Download

Download `APC-Macropad.exe` from [Releases](https://github.com/vaninollc/apc-macropad/releases) or run the installer.

### Run

```
APC-Macropad.exe              # Start engine (MIDI + LEDs + OBS)
APC-Macropad.exe --gui        # Open configuration editor
APC-Macropad.exe --learn      # Discover MIDI note/CC numbers
APC-Macropad.exe --list-devices   # List detected MIDI devices
APC-Macropad.exe --config myconfig.toml  # Use custom config
```

### Configure

Use `--gui` to open the visual config editor:
- Click any pad on the 8x8 grid to edit its action
- Set LED color, pattern, and speed per pad
- Configure fader mappings under the Faders tab
- Set OBS connection under the OBS tab
- Configure global LED idle patterns under the LED tab

Or edit `config.toml` directly (seed default on first run).

### OBS Setup

1. In OBS, go to Tools -> WebSocket Server Settings
2. Enable the WebSocket server
3. Set a password (default config expects `123qwe123`)
4. The port defaults to 4455

## Development

### Setup

```bash
git clone https://github.com/vaninollc/apc-macropad.git
cd apc-macropad
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

### Build

```bash
# Portable exe
python -m PyInstaller --onefile --name APC-Macropad --add-data "config.toml;." --console main.py

# Installer (requires NSIS)
makensis installer.nsi
```

## Config Format

```toml
[device]
name = "APC mini mk2"

[obs]
host = "localhost"
port = 4455
password = "123qwe123"

[led]
default_color = "off"

[led.idle]
pattern = "wave"
speed = 1.0

[[pads]]
note = 0
label = "Scene: Live"
action = "obs_scene"
scene = "Live"

[pads.led]
color = "green"
pattern = "static"
speed = 1.0

[[faders]]
cc = 48
label = "Desktop Volume"
action = "obs_volume"
source = "Desktop Audio"
```

### Action Types

| Type | Description | Parameters |
|------|-------------|------------|
| `obs_scene` | Switch OBS scene | `scene` |
| `obs_stream` | Toggle streaming | — |
| `obs_record` | Toggle recording | — |
| `obs_virtualcam` | Toggle virtual camera | — |
| `obs_source_mute` | Mute/unmute source | `source` |
| `obs_source_toggle` | Show/hide source in scene | `scene`, `source` |
| `obs_volume_mute` | Mute volume | `source` |
| `obs_filter` | Toggle filter | `source`, `filter` |
| `keystroke` | Send keyboard shortcut | `keys` (e.g. "ctrl+c") |
| `launch` | Launch application | `path` |
| `shell` | Run command | `command` |
| `media` | Media key | `command` (play_pause, next, prev, vol_up, vol_down, mute) |

### Fader Action Types (analog controls)

| Type | Description | Parameters |
|------|-------------|------------|
| `obs_volume` | Map slider to audio source volume (dB) | `source` |
| `obs_filter_value` | Map slider to a numeric filter setting | `source`, `filter`, `setting`, `min_value`, `max_value`, `value_type` |

The `obs_filter_value` action maps the slider (MIDI CC 0–127) linearly to
`[min_value, max_value]`. Example — control a "HeadZoom" filter's zoom level:

```toml
[[faders]]
cc = 50
label = "Zoom Level"
action = "obs_filter_value"
source = "Main Live"
filter = "HeadZoom"
setting = "face_detection_zoom.zoom_level"
value_type = "float"
min_value = 0.0
max_value = 1.0
```

### LED Colors

`off`, `red`, `red_dark`, `red_bright`, `amber`, `orange`, `yellow`, `yellow_bright`, `green`, `green_bright`, `cyan`, `cyan_bright`, `blue`, `blue_bright`, `purple`, `magenta`, `pink`, `pink_bright`, `white`, `white_warm`

### LED Patterns

`static`, `blink`, `breathe`, `double_blink`

## License

MIT
