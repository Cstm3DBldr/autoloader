# Autoloader

**[Setup guide](docs/SETUP.md)** · [Install](docs/INSTALL.md) · [Commands](docs/COMMANDS.md) · [Configuration](docs/CONFIGURATION.md) · [Troubleshooting](docs/TROUBLESHOOTING.md)

Automatic filament loading and unloading for Klipper toolchangers such as the
StealthChanger. One filament path per toolhead: when a roll runs out, or you
swap colors between prints, it loads the new filament all the way to the
nozzle by itself.

![Autoloader status on the touchscreen](docs/images/ks_status.png)

## What it does

- **Loads and unloads** each toolhead from its own roll, all the way to the
  nozzle, with a formed tip on the way out.
- **Watches every print.** An encoder on each path measures the filament
  actually moving. If a tool stops feeding (a tangled roll, a clog, a slipping
  extruder) or a roll runs out, the print **pauses** and says why, with a
  button for the fix. It never fails the print.
- **Checks the material** before a print starts: a file sliced for ASA will
  not quietly print with PLA.
- **Guides calibration** step by step, on the touchscreen and in Mainsail at
  the same time.
- **Installs safely.** It checks your printer first, keeps exact copies of
  every file it edits, and undoes itself if Klipper will not start.

| Touchscreen | Mainsail |
|---|---|
| ![Load and unload](docs/images/ks_load_unload.png) | ![Mainsail panel](docs/images/mainsail_panel.png) |
| ![A pause that says why](docs/images/ks_dialog_not_feeding.png) | |

## Requirements

- A Klipper toolchanger running klipper-toolchanger
- Moonraker, with Mainsail or Fluidd
- A BTT MMB CAN V2.0 board, a drive motor, a selector motor, a servo, and an
  encoder and entry sensor for each path
- A filament sensor before and after each extruder's gears. The code can run
  without them, but that has not been tested on a printer yet, so for now
  they are required.
- Optional: KlipperScreen

The [install guide](docs/INSTALL.md) has the full list and the exact versions
it is confirmed on.

## Install

On the printer, over SSH:

```
git clone https://github.com/Cstm3DBldr/autoloader.git ~/autoloader
```

```
~/autoloader/install.sh
```

Then follow the calibration guide: **Autoloader, Calibration** on the
touchscreen, or the `AUTOLOADER_GUIDE` macro in Mainsail or Fluidd. The
[setup guide](docs/SETUP.md) has the whole route, from wiring and flashing the
board to the first load, with every calibration step on both screens.

To remove it again:

```
~/autoloader/install.sh --uninstall
```

See [Install](docs/INSTALL.md) for what it changes and how to undo it.

## Documentation

| | |
|---|---|
| [Install](docs/INSTALL.md) | Requirements, confirmed versions, install, update, uninstall |
| [Commands](docs/COMMANDS.md) | Every command and what it does |
| [Configuration](docs/CONFIGURATION.md) | Every setting, and how to change one |
| [Troubleshooting](docs/TROUBLESHOOTING.md) | Find your message or symptom |
| [How it works](docs/HOW_IT_WORKS.md) | The hardware, path states and every command in depth |
| [Status LEDs](docs/LEDS.md) | Optional toolhead LEDs |
| [Roadmap](ROADMAP.md) | What is planned and not built yet |
| [Contributing](CONTRIBUTING.md) | Reporting a problem, changing something; [AGENTS.md](AGENTS.md) has the rules |
| [Security](SECURITY.md) | Reporting a vulnerability privately |

## Status

First public release. It runs daily on a six-tool StealthChanger. Please
report problems and ideas in [Issues](https://github.com/Cstm3DBldr/autoloader/issues),
with `~/printer_data/logs/klippy.log` attached.

## License

[GPL-3.0-or-later](LICENSE), the same as Klipper, Moonraker and Mainsail.
