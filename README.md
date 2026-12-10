# MIDI Phrase Meter

**English** · [Español](README.es.md)

A visual MIDI clock-driven phrase meter for tracking beats and 8/32-bar cycles.

MIDI Phrase Meter displays three large counters with stepped circular progress indicators in a resizable 4:3 layout. It supports MIDI Clock from a connected instrument or controller, plus an internal mock clock for testing without hardware.

> **Status:** Desktop prototype, tested during development with Elektron Digitakt II on macOS. The Raspberry Pi SPI TFT display version is planned but is not implemented in this script.

## Features

- **Beat:** 1–4 (assuming 4/4 time)
- **8 bars:** 1–8, repeating
- **32 bars:** 1–32, repeating, with a brief white flash at the phrase boundary
- Colored pie indicators advance in steps alongside their counters (not continuously between beats or bars)
- MIDI input dropdown and device-list refresh button
- MIDI Start resets to `1 / 1 / 1`; Continue resumes without reset
- After the first MIDI Stop, counting continues using incoming clock when available, or an estimated tempo when it disappears
- A second consecutive MIDI Stop resets and holds at `1 / 1 / 1`
- Adaptive MIDI-clock tempo estimation for free-running after transport stops
- Resizable interface, fullscreen mode, keyboard help, and an experimental macOS Retina/HiDPI renderer

## Requirements

- Python 3.10 or newer
- macOS or Linux
- A MIDI clock source via an available MIDI input (optional when using mock mode)

Python packages:

```bash
python3 -m pip install -r requirements.txt
```

For systems requiring an isolated environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Run

```bash
python3 midi-phrase-meter.py
```

Choose a MIDI input from the dropdown. Use **Refresh** to discover devices connected after startup. By default, the app prefers a device with `Digitakt` in its name, if present.

Without any hardware:

```bash
python3 midi-phrase-meter.py --mock
```

Other options:

```bash
python3 midi-phrase-meter.py --list-midi
python3 midi-phrase-meter.py --midi-port "Digitakt"
python3 midi-phrase-meter.py --mock --bpm 108
python3 midi-phrase-meter.py --standard-display
```

`--standard-display` bypasses the experimental Retina backend on macOS.

## Keyboard shortcuts

| Key | Action |
| --- | --- |
| **F1** or **H** | Toggle in-app Help |
| **F11** | Toggle fullscreen |
| **F10** | Show/hide MIDI toolbar |
| **F5** | Refresh MIDI inputs |
| **M** | Select the internal mock clock |
| **Space** | Start / reset counters to 1-1-1 |
| **S** | Stop (twice consecutively to reset and hold) |
| **R** | Manually reset counters |
| **F** | Test the white flash |
| **Up / Down** | Change mock tempo (1 BPM) |
| **Esc / Q** | Close Help/menu or exit |

The Help view also lists these controls inside the app.

## MIDI behavior

MIDI Clock uses 24 pulses per quarter note. The counters follow actual clock pulses rather than a BPM-derived timer while MIDI clock is present. At MIDI Stop, the app can free-run using a recent tempo estimate if the clock stops arriving. MIDI Start restores `1 / 1 / 1` as the authoritative downbeat.

The counter structure assumes **4/4**. All cycles are subdivisions of a 32-bar phrase. The display remains at `1 / 1 / 1` with empty pies until the first Start.

## Hardware plans

The desktop version can be prototyped with an Elektron Digitakt II sending MIDI Clock over USB. A Raspberry Pi Zero 2 W and three mirrored 320×240 SPI TFT screens are planned for a standalone stage device. The current app does **not** yet send frames to SPI TFT modules; its graphical interface runs in a desktop window.

## Contributing

Bug reports and pull requests are welcome. In particular, feedback on MIDI devices, tempo changes, display scaling, and macOS/Linux behavior is useful.

## Development and AI assistance

This project was developed with the assistance of OpenAI's ChatGPT. The concept, functional requirements, design decisions, and testing were directed by the project author. AI was used to generate, refine, and debug the implementation.

## License

This project is distributed under the GNU General Public License v3.0 (GPL-3.0). See [LICENSE](LICENSE).