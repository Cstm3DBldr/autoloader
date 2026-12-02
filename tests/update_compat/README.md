# Printer-software update test

Runs the autoloader against the printer software the Voron would be updated
to, **off the printer**, before anything is updated for real. Built
2026-12-02 for the update plan in `TODO.md` ("The printer's software is far
behind"). The findings are in [`docs/UPDATE_TEST.md`](../../docs/UPDATE_TEST.md).

Nothing here writes to the printer. The only contact is one read-only
`tar` of `~/printer_data/config` over ssh.

## Run it

Windows (Docker Desktop), from any folder. The path is this checkout's:

```powershell
powershell -ExecutionPolicy Bypass -File "C:\Users\Mike\Claude Project Files\Autoloader\tests\update_compat\run.ps1"
```

Git Bash, Linux or WSL: `bash tests/update_compat/run.sh`.

- `-NoPull` / `--no-pull`: use the cached config copy instead of a fresh one.
- Stages, e.g. `-Stages "klipper ks"` / `run.sh --no-pull klipper ks`:
  `setup`, `dicts`, `klipper`, `moonraker`, `ks`, `scripts`, or one
  scenario such as `klipper:target`. The default is all of them.

The first run clones Klipper, klipper-toolchanger, Moonraker and KlipperScreen,
compiles firmware for three boards at three Klipper versions, and builds the
Python environments: 20-40 minutes. Everything is cached in the Docker volume
`sa-update-compat-cache`, so later runs take a few minutes per stage.
Results land in `results/` (git-ignored). `results/summary.md` is the
table the report quotes.

## What it is

A Debian 11 container with Python 3.9, which is exactly what the Voron runs.
Every pinned version is in `versions.env`, and nowhere else.

| Piece | How it runs here |
|---|---|
| Klipper | The real host, in file-output mode (`klippy.py -o /dev/null -d <dict>`), on the Voron's own config. The MCU dictionaries are compiled from source for the three board types (`mcu/*.config`). Their message counts match the "Loaded MCU" lines in the printer's klippy.log exactly. The API socket is live, so Moonraker connects as it does on the printer. |
| klipper-toolchanger | Its extras symlinked in, as its `install.sh` does. |
| Moonraker | The real server with `sa_moonraker`, on the Voron's `moonraker.conf`. Its env is rebuilt from the printer's `pip freeze` (`envs/`), then updated the way the update manager does it. |
| KlipperScreen | The real app on Xvfb at 800x480. The autoloader's own `post_update.sh` installs the panels, as Update Manager does. A test add-on (`lib/ks_driver.py`) opens every `sa_*` panel, records what it received, screenshots it, then checks the touchscreen follows a guide opened from outside. |

File-output mode runs the whole host (planning, step compression,
encoding) but no board ever answers. `lib/sa_testkit.py`, a Klipper extra
loaded only here, supplies the few answers the autoloader needs:
- the selector endstop, which reads TRIGGERED at position 0;
- the dock probes, so T0 reads as mounted;
- the heaters, which read their target;
- sensor flips on request.

It also runs two checks that need Python rather than G-code: the
`save_variables` race and the `drive_to_sensor` move. Every way the test
config differs from the printer's is listed in `ADAPTATIONS` in
`lib/scenarios.py`.

Each scenario runs two copies of the autoloader:
- **baseline**: `origin/printer-dev`, what the Voron runs;
- **candidate**: this working tree.

So a fix shows up as a difference between the two, not as an assertion.

## Files

| File | Does |
|---|---|
| `run.ps1` / `run.sh` | Start Docker, copy the config, build the image, run the stages |
| `Dockerfile` | Debian 11, Python 3.9, arm-none-eabi, GTK + Xvfb |
| `versions.env` | Every pinned revision, current and target |
| `in_container.sh` | Clone, check out, build dictionaries, dispatch stages |
| `mcu/*.config` | Firmware build configs for the Manta M8P, MMB CAN and EBB36 |
| `envs/` | The Voron's Python environments, from `pip freeze` |
| `lib/scenarios.py` | Klipper scenarios and the step list |
| `lib/frontends.py` | Moonraker, KlipperScreen and the hook-script checks |
| `lib/sa_testkit.py` | Test-only Klipper extra (models, injection, race test) |
| `lib/ks_driver.py` | Test-only KlipperScreen add-on |
| `lib/klippy_api.py` | Client for Klipper's API socket |
| `lib/summary.py` | `results/*.json` to `results/summary.md` |
