# Troubleshooting

Find the message you see, or your symptom, and work through its fix in order.

- **Messages.** Every autoloader message starts with `SA:` (`SA CAL:` during
  calibration). Read them in the Mainsail console. The full record is
  `~/printer_data/logs/klippy.log`, also on Mainsail's Machine page under `logs`.
- **Sensors.** `SA_STATUS` lists each path's entry, extruder (`Ext`) and
  toolhead (`TH`) sensor: `FIL` means filament, `---` means clear. The
  touchscreen's Autoloader → Status page shows the same.
- **`<n>`** is the tool number: `0` for T0. Path `<n>` feeds tool T`<n>`.

## Install and startup

### Klipper will not start after installing

**Cause:** A config error. Klipper names it in red in Mainsail; find it below. The installer checks Klipper after it restarts it, and if Klipper ran before the install and not after, it undoes the install by itself.\
**Fix:**
1. Take the autoloader out. Everything it added is removed, and your calibration is kept:
   ```
   ~/autoloader/install.sh --uninstall
   ```
2. Still not starting? Put your config files back exactly as they were before the install:
   ```
   ~/autoloader/install.sh --restore
   ```

### `mcu 'autoloader': Invalid CAN uuid`

Also: `mcu 'autoloader': Unable to connect`, or the installer said *ONE STEP LEFT*.\
**Cause:** The board's address is not set, or is wrong. The installer leaves `printer.cfg` alone until it is set, so the printer keeps starting. "Unable to connect" means it is set but wrong, or the board has no power or CAN connection.\
**Fix:**
1. Check the board's power and CAN cable. Then power the printer off and on: a board Klipper already uses does not answer a scan.
2. Scan the bus. Take the UUID that is not already in your config.
   ```
   ~/klippy-env/bin/python ~/klipper/scripts/canbus_query.py can0
   ```
3. Run the installer again with it. It keeps your answers and adds the `printer.cfg` line:
   ```
   SA_MCU_UUID=1a2b3c4d5e6f ~/autoloader/install.sh
   ```
4. If the board never shows in a scan, flash it again.

### `gcode command STATUS_READY already registered`

**Cause:** The Full LED option adds ten `STATUS_*` macros, and your printer already has them, usually from `stealthburner_leds.cfg`. Klipper upper-cases macro names, so they clash. The installer refuses this (`STOP — that combination will prevent Klipper from starting.`), but a hand edit can still cause it.\
**Fix:**
1. Keep your own LEDs and switch off the autoloader's status macros:
   ```
   mv ~/printer_data/config/autoloader/leds/leds_status.cfg ~/printer_data/config/autoloader/leds/leds_status.cfg.off
   ```
2. Run `FIRMWARE_RESTART`. To use the autoloader's macros instead, remove your old LED include. See [LEDS.md](LEDS.md).

### `Unknown pin chip name 'autoloader'`

**Cause:** A pin names a board Klipper does not know.\
**Fix:**
1. `[board_pins autoloader]` in `pin_aliases.cfg` must match `[mcu autoloader]` exactly.
2. Do not define `[mcu autoloader]` in `printer.cfg`. It lives in `hardware.cfg`.
3. Seeing `'^autoloader'`? A `^` is on an output pin. Use `^` and `!` only on sensor and endstop pins.

### `Section 'autoloader' is not a valid config section`

**Cause:** Klipper cannot find the autoloader's Python files, for example after Klipper was reinstalled. It may name `sa_encoder 0` instead.\
**Fix:** Run the installer again. It links the files back and keeps your settings and calibration.
```
~/autoloader/install.sh
```

## Loading and unloading

Chasing a load fault? Run `SA_HIGH_SPEED ENABLE=0` first. The blasts slow down, so you can watch each step.

### `SA: ERROR — encoder <n> not responding after ...mm`

**Cause:** The drive fed filament and the encoder counted nothing. The filament is not past the drive gear, the gear does not grip, or the encoder does not count.\
**Fix:**
1. Push the filament in until it is past the drive gear, and load again.
2. Still fails? See [An encoder does not count](#an-encoder-does-not-count-or-one-path-reads-unlike-the-others) and [The drive gear does not grip](#the-drive-gear-does-not-grip-or-the-servo-strains).

### `SA: ERROR — no encoder motion on path <n>`

Also: `path <n>'s extruder sensor reads filament, but this path's filament is parked at the gate`, `SA: WARNING — path <n> is parked, but its extruder sensor still reads filament`, `SA: ERROR — the toolhead sensor on path <n> already reads filament`.\
**Cause:** The extruder or toolhead sensor reads filament that is not there. Usually dust holds a ball sensor's ball down. Or a piece (an old tip, a string) is left in the toolhead.\
**Fix:**
1. Run `SA_STATUS` to see which sensor reads `FIL`. With the roll parked at the gate, `Ext` and `TH` should read `---`.
2. Push a scrap of filament through that sensor and pull it out. That frees a stuck ball. Clean the sensor if it sticks again.
3. `TH` still reads `FIL`? Push the piece out with the new roll behind it. Otherwise, just load again.
   ```
   SA_RECOVER TOOL=<n>
   ```

### `SA: ERROR — extruder/toolhead sensor active without entry on path <n>`

**Cause:** Filament is in the toolhead, but none is at the entry: a broken piece, or the end of a roll.\
**Fix:**
1. Put a roll into the path's entry, then push the remnant out with it:
   ```
   SA_RECOVER TOOL=<n>
   ```
2. It says `has no filament profile and no cleared one`? Run it as `SA_RECOVER TOOL=<n> TEMP=250`, with the higher of the old and new materials' temperatures.
3. It says `STOPPED` or `never reached the extruder sensor`? Clear it by hand: take the tube off at the toolhead and pull the piece. A blocked nozzle needs a cold pull. See [RECOVERY.md](RECOVERY.md).

### `SA: ERROR — extruder sensor path <n> not triggered`

Also: `SA: ERROR — toolhead sensor path <n> not triggered after ...mm`, and during calibration `SA CAL: Extruder sensor path <n> not triggered within ...mm of your estimate`.\
**Cause:** The filament did not reach the sensor. The tube came off, the stored length is wrong, or the sensor does not work.\
**Fix:**
1. Check the tube is attached at both ends. Test the sensors with `SA_TEST_TOOLHEAD_SENSORS TOOL=<n>`.
2. Measure the tube again. Give a larger estimate when it asks.
   ```
   SA_CALIBRATE_BOWDEN TOOL=<n>
   ```

### `SA: ERROR — load FAILED on path <n>: the extruder pushed only ...`

Also: `SA: ERROR — path <n> failed to load 3 times`, `SA: ERROR — the filament stopped on path <n>`.\
**Cause:** The extruder could not push filament into the hot end. Usually an old tip swollen wider than the bore, or something stuck between the gears and the nozzle. The load retries twice by itself, slower each time.\
**Fix:**
1. Bring the filament back to the gate:
   ```
   SA_UNLOAD TOOL=<n>
   ```
2. Snip the filament end square, above any blob, and load again. Still fails? Check the nozzle for a clog.

### `SA: T<n> — run SA_UNLOAD TOOL=<n> before loading it`

Also: `the sensor-stopped blast did not run, and path <n>'s position is unknown`, `SA: Not parking path <n> — its filament is past the extruder sensor`.\
**Cause:** A load, unload or park stopped part way (an error or a power cut). The printer does not know where the filament is, so it will not blast it blind.\
**Fix:** Unload. It works from the sensors and parks the filament at the gate. Then load as usual.
```
SA_UNLOAD TOOL=<n>
```

### `SA: ERROR — could not clear extruder sensor after ...mm on path <n>`

Also: `encoder not moving for 3 steps on path <n>`, `extruder sensor path <n> still reads filament after ...mm of pull`.\
**Cause:** The unload cannot pull the filament out. The tip is caught in the extruder gears, or the drive gear lost its grip.\
**Fix:**
1. Run `SA_DISENGAGE`, so the drive gear lets go.
2. Heat the tool for your material. Open its extruder idler, pull the filament out of the toolhead by hand, and close the idler.
   ```
   M109 T<n> S230
   ```
3. Park what is left at the gate with `SA_UNLOAD TOOL=<n>`. If this keeps happening, run `SA_CALIBRATE_SERVO` for a firmer grip.

### The filament's material and color are gone

Message: `SA: T<n> has filament but no profile. The last one (...) was cleared because ...`\
**Cause:** The entry sensor read empty for 10 seconds (`runout_timeout`), or a profile was set on an empty path and nothing was loaded within 60 seconds (`material_select_timeout`). The profile was cleared and saved aside; the message says which.\
**Fix:** Same spool? Put it back. A different one? Set its profile on the touchscreen.
```
SA_RESTORE_PROFILE TOOL=<n>
```

### `Unknown command:"PARK_ON_COOLING_PAD"`

**Cause:** `cooling_pad_enabled` is on, so loads and unloads park with your printer's `PARK_ON_COOLING_PAD` macro, and your printer has none.\
**Fix:** Turn it off in `user.cfg`, then run `FIRMWARE_RESTART`. Loads then park at `load_park_x` / `load_park_y`.
```
[autoloader]
cooling_pad_enabled: False
```

### The nozzle wipes in the wrong place after a load

**Cause:** `SA_CLEAN_NOZZLE` ships with an example brush position (X40-70, Y348-350).\
**Fix:** Put the section header and the variables you change into `user.cfg`, with your brush's position, then run `FIRMWARE_RESTART`:
```
[gcode_macro SA_CLEAN_NOZZLE]
variable_brush_x_min: 40
variable_brush_x_max: 70
variable_brush_y: 350
```
No brush? Put this in `user.cfg` instead:
```
[autoloader]
clean_nozzle_enabled: False
```

### `MCU 'autoloader' shutdown: Timer too close`

**Cause:** A command reached the board too late. The Pi was busy, or the CAN bus delayed it. The board stops to stay safe.\
**Fix:** Run `FIRMWARE_RESTART`. Avoid heavy jobs on the Pi (updates, compiling, tests) while printing or homing. If it happens again, attach `~/printer_data/logs/klippy.log` to an issue.

## During a print (flow watch pauses)

While printing, each tool's encoder is compared with what its extruder feeds. A healthy tool reads 94-101%.

### `Print paused: T<n> is not feeding`

**Cause:** The encoder stopped, or saw under half the feed, while filament was still at the entry. Usually a snagged spool, a dryer roller holding the spool, loose extruder tension, or a partial clog.\
**Fix:**
1. Free the spool. It should turn easily by hand. Check T`<n>`'s extruder tension.
2. Press **PURGE**, or run the command below. It refills the nozzle and checks the encoder sees the filament move.
   ```
   SA_PURGE TOOL=<n>
   ```
3. It says `T<n> is still not feeding`? The snag is still there: fix it and PURGE again. Then press **RESUME**.
4. Nothing was wrong? Press **LESS SENSITIVE**. It lowers T`<n>` one level and resumes.

### `Print paused: T<n>'s roll ran out`

**Cause:** The entry sensor is clear: the roll ended. (`SA: LOW FILAMENT — path <n>` appeared earlier, while the tube still held filament.) The old filament left in the path can only leave through the nozzle, so loading over it does not work.\
**Fix:**
1. Press **PURGE TAIL**, or run:
   ```
   SA_PURGE_TAIL TOOL=<n>
   ```
2. Put the new roll into T`<n>`'s entry. Press **LOAD**, or run `SA_LOAD TOOL=<n>`.
3. Press **RESUME**. If the purge says `The extruder sensor still reads filament`, see [no encoder motion](#sa-error--no-encoder-motion-on-path-n).

### Flow readings are low, or a tool pauses with nothing wrong

**Cause:** Low on every tool: the encoder calibration is off. One tool: a dirty encoder wheel, loose extruder tension, drag in the path, or a slippery filament skidding on the wheel.\
**Fix:**
1. See each tool's last reading, longest stall (`still`) and worst this print:
   ```
   SA_FLOW_SENSITIVITY
   ```
2. Not printing? Check the encoder against a ruler with `SA_VERIFY_FEED TOOL=<n>`. If the ruler disagrees, run `SA_CALIBRATE_ENCODER TOOL=<n>`.
3. Clean the encoder wheel. It must spin freely and not rub. Check the extruder tension.
4. Healthy tool, unusual filament? Lower that tool's sensitivity (`high`, `normal`, `low` or `off`) with `SA_FLOW_SENSITIVITY TOOL=<n> LEVEL=low`.

### `Print paused: material check`

**Cause:** Before its first line, the print asked for a material a tool does not hold, or a tool it uses is not loaded or has no material set. Nothing has heated.\
**Fix:**
1. Swap the filament with `SA_UNLOAD` and `SA_LOAD`, set its material, then press **RESUME**. Or press **RESUME** at once to print with what is loaded, or **CANCEL**.
2. To only warn, set `material_check: warn` under `[autoloader]` in `user.cfg`. `off` turns it off.

### Cancel stops with `Extrude below minimum temp`

**Cause:** Your `CANCEL_PRINT` retracts first. In a pause before the first line the nozzle is cold, so Klipper refuses and the print stays paused.\
**Fix:** In your `CANCEL_PRINT`, retract only when the nozzle is hot, and park only when homed:
```
{% if printer[printer.toolhead.extruder].can_extrude %}
  G1 E-1.0 F1500   ; your retract line
{% endif %}
```

### Moves are off after an error, or the screens show T0 after a restart

**Cause:** klipper-toolchanger reports T0 until it initializes. After any gcode error it forgets the mounted tool and its offsets.\
**Fix:** Re-detect the tool. `G28` and most `PRINT_START` macros do this too.
```
INITIALIZE_TOOLCHANGER
```

## Calibration

The calibration guide is on the touchscreen under Autoloader → CALIBRATION, and in Mainsail or Fluidd as the `AUTOLOADER_GUIDE` macro. Each step lists what to check when it misbehaves. A prompt went away? Run the same command again to reopen it, or cancel with `SA_RESPOND VALUE=abort`.

### A motor moves the wrong way

**Fix:** Buzz the motor (or `MOTOR=selector`) and answer. **WRONG WAY** flips it in software, saves it and buzzes again. No rewiring. After a selector change, run `SA_HOME`.
```
SA_BUZZ_CHECK MOTOR=drive
```

### The selector will not home

Messages: `SA: the selector endstop still reads TRIGGERED after backing off`, `SA: homing finished but the selector endstop does not read TRIGGERED`.\
**Cause:** The switch is stuck, wired to the other contact, or its polarity is inverted. Or the carriage is jammed short of the switch. If the carriage moves away from the switch, the motor direction is wrong (see above).\
**Fix:**
1. Clear anything blocking the carriage. Run the test, then move the carriage by hand onto the switch and off again:
   ```
   SA_TEST_ENDSTOP DURATION=30
   ```
2. It says `reads backwards`? Put the pin it shows into `user.cfg`, for example:
   ```
   [manual_stepper sa_selector]
   endstop_pin: ^!autoloader:SA_SELECTOR_STOP
   ```
3. Run `FIRMWARE_RESTART` and test again until it says `ENDSTOP OK`. Then run `SA_HOME`.

### The drive gear does not grip, or the servo strains

**Cause:** The engage angle does not suit your servo and arm. On a new build, calibrate before ever sending `SA_ENGAGE`.\
**Fix:**
1. Start the calibration. Take the arm off when it asks.
   ```
   SA_CALIBRATE_SERVO
   ```
2. If the arm moves away from the gear as the angle rises, press **WRONG WAY**. Near the grip point, step 1° at a time. It saves at once.

### `SA_CALIBRATE_SELECTOR` stops partway, or hits the far end hard

**Cause:** The calibration drives the carriage into the far end at a reduced current, `selector_cal_current` (default `0.4` A), and the rail is longer than the `selector_max_travel` it allows (default `200` mm), or the current is wrong for your motor.\
**Fix:** Stops short: raise `selector_cal_current`, or `selector_max_travel` if your rail is longer. Hits hard: lower `selector_cal_current`. Set them in `user.cfg`, run `FIRMWARE_RESTART`, and calibrate again.
```
[autoloader]
selector_cal_current: 0.5
```

### A sensor reads FILAMENT when empty, or never changes

**Fix:**
1. Prove the entry sensor by hand. For the extruder and toolhead sensors, use `SA_TEST_TOOLHEAD_SENSORS TOOL=<n>`.
   ```
   SA_TEST_ENTRY_SENSORS TOOL=<n>
   ```
2. Reads FILAMENT when empty: add or remove the `!` on that sensor's `switch_pin`, in `user.cfg`:
   ```
   [filament_switch_sensor entry_sensor_0]
   switch_pin: ^autoloader:SA_ENTRY_0
   ```
3. Never changes: check the connector, and that the lever or ball moves.
4. Says `These two are crossed`: swap the extruder and toolhead sensor plugs. Do this before the Bowden step.

### An encoder does not count, or one path reads unlike the others

Also: `SA CAL: Encoder <n> not responding`.\
**Cause:** Bad wiring, a dirty or stuck encoder wheel, a wheel that rubs and sheds dust, a tight tube, or a gear that does not grip. The same causes make calibration passes disagree.\
**Fix:**
1. Run `SA_DISENGAGE`. Then push filament through by hand while this watches:
   ```
   SA_ENCODER_WATCH TOOL=<n> DURATION=30
   ```
2. No counts: check the wiring. Clean the wheel and make sure it turns freely.
3. Counts by hand but not when driven: the gear does not grip. Run `SA_CALIBRATE_SERVO`.
4. Then calibrate the path again with `SA_CALIBRATE_ENCODER TOOL=<n>` and `SA_CALIBRATE_ENCODER_SPEED TOOL=<n>`. Bowden lengths are in encoder millimeters, so run `SA_CALIBRATE_BOWDEN TOOL=<n>` too.

## Touchscreen and Mainsail

### The touchscreen has no Autoloader menu

**Cause:** `KlipperScreen.conf` does not include the autoloader's menu file, or the panels were not copied.\
**Fix:**
1. Check `~/KlipperScreen/panels/` holds `sa_*.py` files. If not, run `~/autoloader/post_update.sh`.
2. Check `~/printer_data/config/KlipperScreen.conf` has this line, above the lines that start with `#~#`. If not, run the installer again; it adds it.
   ```
   [include sa_klipperscreen.conf]
   ```
3. Restart KlipperScreen.

### The touchscreen does not follow a guide opened in Mainsail

**Cause:** KlipperScreen's add-on loader is off. It ships off.\
**Fix:** Turn on Settings → Enable Add-ons on the touchscreen, or add `enable_addons: True` under `[main]` in `KlipperScreen.conf`, above the `#~#` lines. Restart KlipperScreen. Without it, the touchscreen follows once you open any autoloader panel.

### Mainsail has no Autoloader panel

**Cause:** The panel needs a Mainsail build with custom-panel support, which no released Mainsail has yet. The installer adds it only where it is supported.\
**Fix:** You do not need it. Every autoloader dialog appears in Mainsail, every command works from the console, and the touchscreen has every screen. For the calibration guide, run the `AUTOLOADER_GUIDE` macro: each page shows as a dialog. If you run a Mainsail build with custom-panel support, see `web/mainsail-plugin/README.md`.

After a Mainsail update the panel shows a load error instead: the update deletes the panel's file. Put it back:
```
~/autoloader/post_update.sh
```

## Updating and uninstalling

### An update did not change anything

**Cause:** Moonraker finishes an update about 15 seconds after it restarts: it copies the new screens, rebuilds the config, restarts KlipperScreen and, if the config changed, restarts Klipper. If a heater is on or a nozzle is still hot, it does not restart Klipper and shows a warning in Mainsail instead. `FIRMWARE_RESTART` does not reload Python files.\
**Fix:**
1. Wait until every nozzle is below 60°C. Then refresh the copies by hand:
   ```
   ~/autoloader/post_update.sh
   ```
2. Restart Klipper, then KlipperScreen, from Mainsail's power menu, or:
   ```
   sudo systemctl restart klipper
   ```

### `Can not update MCU '...' config as it is shutdown`

**Cause:** Klipper restarted while a toolhead heater was on or a nozzle was hot. The toolhead board shuts itself down when the host goes away. That is a safety feature.\
**Fix:** Run `FIRMWARE_RESTART`. Before the next restart, check it is safe; if not, this says why.
```
python3 ~/autoloader/scripts/can_restart.py
```

### Update Manager shows the autoloader as dirty or invalid

**Cause:** Dirty: a file inside `~/autoloader` was edited. Invalid: the checkout is on another branch, detached, or cloned from another address.\
**Fix:**
1. See what changed with `git -C ~/autoloader status`.
2. Dirty: move your edits to `user.cfg`, then set the changed files aside:
   ```
   git -C ~/autoloader stash
   ```
3. Invalid: run `git -C ~/autoloader checkout main`, then refresh the Update Manager.
4. KlipperScreen shows dirty instead? On older KlipperScreen the installer adds a startup hook to its `screen.py`. Take it out, update KlipperScreen, then run `~/autoloader/post_update.sh`. That re-adds the hook only if the new KlipperScreen lacks its own.
   ```
   bash ~/autoloader/scripts/patch_klipperscreen.sh --revert
   ```

### The autoloader is missing from Update Manager

**Cause:** It was turned off in the installer, or `moonraker.conf` lost the autoloader's section.\
**Fix:** Run the installer again and say yes to the Update Manager. It adds this to `moonraker.conf` between marker lines, and restarts Moonraker:
```
[update_manager autoloader]
type: git_repo
path: ~/autoloader
origin: https://github.com/Cstm3DBldr/autoloader.git
primary_branch: main
managed_services: klipper moonraker
```

### Uninstall without losing your calibration

**Fix:** Run the uninstaller. It removes only what the installer added, restarts, and keeps your calibration, `user.cfg`, `hardware.cfg`, setup answers, LED config and filament profiles in `~/autoloader-config-backup-<date>`. Installing again puts back the calibration, `user.cfg` and the LED config.
```
~/autoloader/install.sh --uninstall
```
If you added the `_SA_LEDS_INIT_ALL` line to your toolchanger config for the LEDs, remove it too; the uninstaller lists the file. To delete the code as well, run `rm -rf ~/autoloader`.

## Still stuck?

Open an issue at <https://github.com/Cstm3DBldr/autoloader/issues>. Include what you ran and what you expected, the `SA:` console lines around the problem, the output of `SA_STATUS`, and `~/printer_data/logs/klippy.log` attached as a file.
