# Install

This adds the autoloader to a Klipper toolchanger. The install takes about ten
minutes; calibration takes longer, and a guide walks you through it.

## Before you start

| You need | |
|---|---|
| Printer | A Klipper toolchanger (StealthChanger or similar) running [KTC-Easy](https://github.com/jwellman80/klipper-toolchanger-easy) or [klipper-toolchanger](https://github.com/viesturz/klipper-toolchanger). See [Which toolchanger software](#which-toolchanger-software). |
| Host software | Moonraker, plus Mainsail or Fluidd. MainsailOS has everything. |
| Config sections | `[pause_resume]`, `[virtual_sdcard]` and `[respond]`. Mainsail's `mainsail.cfg` and Fluidd's `fluidd.cfg` include all three. |
| Autoloader board | BTT MMB CAN V2.0, flashed with Klipper firmware |
| Motors | A drive motor and a selector motor, each on a TMC5160 driver (BTT EZ5160 Pro) |
| Per path | An encoder and an entry sensor |
| Per toolhead | A filament sensor before the extruder's gears and one after them. On a BTT EBB36 these are PB5 and PB8. The code can run without them, but that has not been tested on a printer yet, so for now both are required. |
| Servo | One, to engage the drive gear |

| Optional | |
|---|---|
| KlipperScreen | For the touchscreen panels |
| Cooling pad, nozzle brush | If your printer has a `PARK_ON_COOLING_PAD` macro, the installer finds it |

The installer checks for Klipper, Moonraker and the three config sections
before it changes anything, and stops with a plain message if one is
missing. A missing `[toolchanger]` gets a warning: Klipper still starts, but
every load fails without it.

**Find the board's address first.** Power the printer off and on, then, before
Klipper connects to the board:

```
~/klippy-env/bin/python ~/klipper/scripts/canbus_query.py can0
```

It prints `canbus_uuid=1a2b3c4d5e6f` for each board not yet in your config.
Note the autoloader's. (USB board: `ls /dev/serial/by-id/`.) You can install
without it; the printer then runs as before until you add it.

## Confirmed versions

The autoloader is confirmed working on exactly these. Newer versions will
probably work; the table is what has been tested.

<!-- versions:start -->
| Component | Version | Note |
|---|---|---|
| Klipper | `v0.13.0-664-gb13ae529` | newest Klipper klipper-toolchanger runs on; do not take master |
| klipper-toolchanger | `94756df` | klipper-toolchanger main, 2026-12-02 |
| tapchanger | `c8d5cdb` | tapchanger, for Tap probes on every tool |
| Moonraker | `v0.11.0-11-g73e8d79` |  |
| KlipperScreen | `v0.4.7-240-g7aeb1d46` | touchscreen; optional |
| Mainsail | `v2.19.0` | the web panel needs a build with custom-panel support |
| Operating system | `Debian 11 bullseye aarch64` | Raspberry Pi OS / MainsailOS |
| Python | `3.9.2` |  |
| MCU firmware | `v0.13.0-231..328` | main board, toolhead boards and the autoloader board |
<!-- versions:end -->

### Which toolchanger software

Two versions of the toolchanger software are in use. The autoloader needs the
same few things from either: the `T0`, `T1`, ... commands, each tool's
extruder, and which tool is mounted.

- **[KTC-Easy](https://github.com/jwellman80/klipper-toolchanger-easy)**
  (klipper-toolchanger-easy) is the version the StealthChanger project
  recommends, and the one the autoloader is moving to. It needs Klipper
  0.13.0-707 or later. It provides what the autoloader uses, but the
  autoloader has not been confirmed on it yet; that is next, and the table
  above will change when it is.
- **[klipper-toolchanger](https://github.com/viesturz/klipper-toolchanger)**
  (viesturz) is the version the table above was confirmed on. It does not run
  on Klipper newer than the version in the table, so with it, do not update
  Klipper and do not press **Update all** in the Update Manager.

## Install

Connect to the printer over SSH, then run:

```
git clone https://github.com/Cstm3DBldr/autoloader.git ~/autoloader
```

```
~/autoloader/install.sh
```

The installer reads your printer and fills in most answers for you. A menu
opens to check them, the same kind Klipper uses to build firmware:

| Key | Does |
|---|---|
| Up / Down | move |
| Enter or Space | open a section, or switch an answer |
| `?` | explain the line |
| `Q` | save and continue |

Then it installs, restarts Klipper, Moonraker and KlipperScreen, and checks
that Klipper came back.

## What it changes

| Where | What | Uninstall |
|---|---|---|
| `printer.cfg` | One line, `[include autoloader/autoloader.cfg]`, above the SAVE_CONFIG block | removed exactly |
| `moonraker.conf` | `[sa_moonraker]` and `[update_manager autoloader]` | removed exactly |
| `KlipperScreen.conf` | One line, `[include sa_klipperscreen.conf]`. If you say yes when asked, it also turns `enable_addons` on | line removed exactly; `enable_addons` set back to off |
| `~/klipper/klippy/extras/` | Links to the autoloader's Python files | removed |
| `~/moonraker/moonraker/components/` | One link | removed |
| `~/KlipperScreen/` | The touchscreen panels in `panels/`, helper files, the start-up add-on in `addons/`, and icons in each theme | removed |
| KlipperScreen's `screen.py` | Only on a KlipperScreen without its own add-on loader: a start-up hook, unless you turn it off in the setup menu | removed |
| `~/printer_data/config/sa_klipperscreen.conf` | The touchscreen's Autoloader menu entry | removed |
| `~/printer_data/config/autoloader/` | The autoloader's config | removed; calibration kept aside |
| Mainsail | The Autoloader panel file in `~/mainsail/plugins/` and its entry in Moonraker's database, if your Mainsail supports custom panels | removed |

Nothing else. Every line it adds to your files sits between two marker lines,
except `enable_addons`, which goes where KlipperScreen reads it:

```
# >>> autoloader:include -- added by ~/autoloader/install.sh; `install.sh --uninstall` removes it
[include autoloader/autoloader.cfg]
# <<< autoloader:include
```

## What keeps your printer safe

- **Checks first.** Nothing changes until every check passes.
- **Never while printing.** It refuses while a print is running or paused.
- **Never overwrites another add-on.** If one of its file names is taken, it stops.
- **No include without an address.** `printer.cfg` is not touched until the
  board's address is set, so the printer keeps starting.
- **A restore point.** Exact copies of `printer.cfg`, `moonraker.conf`,
  `KlipperScreen.conf` and KlipperScreen's `screen.py` go into
  `~/autoloader-restore/` before anything changes.
- **Undoes a failed install.** If any step fails, it puts everything back.
- **Undoes an install that stops Klipper.** If Klipper ran before and does not
  start after, the install is undone and Klipper restarted on your old config.
- **No restart with a hot nozzle.** A toolhead board shuts itself down if
  Klipper goes away while its heater is on.

## Finish setup

1. **Board address.** If the installer said *ONE STEP LEFT*, find the address
   (see [Before you start](#before-you-start)), then run the installer again
   with it. It keeps your answers:

   ```
   SA_MCU_UUID=1a2b3c4d5e6f ~/autoloader/install.sh
   ```

   A USB board takes its `/dev/serial/by-id/` path instead:

   ```
   SA_MCU_SERIAL=/dev/serial/by-id/usb-Klipper_stm32g0b1xx_123456-if00 ~/autoloader/install.sh
   ```

2. **Calibrate.** On the touchscreen: **Autoloader, Calibration**. In Mainsail
   or Fluidd: run the `AUTOLOADER_GUIDE` macro, and each page shows as a
   dialog. With the Mainsail panel installed, its **Calibration Guide** button
   opens it there. The guide walks every step in order, and every screen
   follows it. [The setup guide](SETUP.md#5-calibrate) shows every step on
   both screens.

   ![Calibration guide](images/ks_guide.png)

3. **First load.** `SA_LOAD TOOL=0`. When it finishes, the nozzle has purged.

## Update

In Mainsail or Fluidd: **Machine, Update Manager, autoloader, Update**.
Moonraker then finishes the update by itself: it copies the new screens,
rebuilds the config with your values kept, restarts KlipperScreen and, if the
config changed, restarts Klipper. If a heater is on or a nozzle is still hot,
it leaves Klipper alone and shows a warning instead: restart Klipper once the
printer is free.

By hand:

```
git -C ~/autoloader pull
```

```
~/autoloader/post_update.sh
```

Then restart Klipper.

## Uninstall

```
~/autoloader/install.sh --uninstall
```

This removes everything in [What it changes](#what-it-changes) and restarts.
Anything else you changed in your files since stays.

Your calibration, settings, setup answers, `hardware.cfg`, LED config and
filament profiles are kept in `~/autoloader-config-backup-<date>/`. Installing
again puts back the calibration (`variables.cfg`), `user.cfg` and the LED
config; copy anything else back by hand if you want it.

To remove the download as well:

```
rm -rf ~/autoloader
```

## If your printer will not start

Run the uninstall first. If Klipper still does not start:

```
~/autoloader/install.sh --restore
```

This puts `printer.cfg`, `moonraker.conf` and `KlipperScreen.conf` back
**exactly** as they were before the install, from the restore point. Changes
you made to them since are lost. The files it replaces are kept beside them as
`<file>.<date>.bkp`, so even this can be undone.

If `~/autoloader` is gone, copy the files back by hand from
`~/autoloader-restore/<date>/files/`. The folders inside match where each
file belongs.

## Where your things live

All in `~/printer_data/config/autoloader/`:

| File | What it holds | Updates |
|---|---|---|
| `user.cfg` | Your changes to settings | never touched |
| `variables.cfg` | Calibration. If your printer already had a `[save_variables]`, the calibration goes in that file instead | never touched |
| `leds/` | Your LED config, if you turned LEDs on | never touched |
| `.autoloader-config` | Your setup answers | kept; answers are added for new questions only |
| `hardware.cfg`, `parameters.cfg`, `pin_aliases.cfg` | Built from your answers | rebuilt, your values kept |
| `filament_profiles/` | Filament brand files | shipped ones replaced, ones you added kept |
| everything else | Shipped files | replaced |

To change a setting, see [Configuration](CONFIGURATION.md).

## Next

- [Troubleshooting](TROUBLESHOOTING.md)
- [Commands](COMMANDS.md)
- [Configuration](CONFIGURATION.md)
- [Status LEDs](LEDS.md)
