# Setup guide

From parts on the bench to the first load, in order. [Install](INSTALL.md)
covers the software alone in more detail, including how to undo it.

1. [Check what you need](#1-check-what-you-need)
2. [Wire it](#2-wire-it)
3. [Flash the autoloader board](#3-flash-the-autoloader-board)
4. [Install the software](#4-install-the-software)
5. [Calibrate](#5-calibrate)
6. [First load and first print](#6-first-load-and-first-print)

## 1. Check what you need

The parts and the software versions are listed in
[Install: Before you start](INSTALL.md#before-you-start). In short: a Klipper
toolchanger, a BTT MMB CAN V2.0 with two EZ5160 Pro drivers, a drive motor, a
selector motor, a servo, an encoder and an entry sensor for each lane, and two
filament sensors on each toolhead.

![One lane, from the roll to the nozzle](images/filament_path.svg)

Each toolhead has its own lane: its own roll, entry sensor, encoder and tube.
Nothing in a lane moves. One drive gear rides a carriage along the lanes, and
the servo presses it onto whichever lane needs driving. Each encoder sits just
after the drive gear on its own lane, so it measures that lane all the time,
during a print too.

The distances above the drawing are what calibration measures. Each one is
saved for each lane separately, so toolheads that differ from each other are
fine.

## 2. Wire it

![Wiring for the BTT MMB CAN V2.0](images/wiring_mmb_2_0.svg)

- **Motors.** An EZ5160 Pro driver in slots M1 and M3. The selector motor
  plugs into M1 and the drive motor into M3. A motor that turns the wrong way
  is fixed in software at calibration step 1, so there is no need to swap its
  wires.
- **Selector endstop.** STOP1. The switch rides on the selector carriage and
  homes against the housing over lane 0. Either switch wiring works:
  calibration step 2 finds which way round it reads.
- **Servo.** MOT1.
- **Lanes.** Every encoder and entry sensor plugs into the 2x7 header, for
  power and signal both. The header's first column is 3.3V (top) and GND
  (bottom), and all twelve sensors share those two pins. Each lane's encoder
  signal goes on the top row and its entry sensor signal on the bottom row.
  Lane T0 is the column next to the 3.3V and GND pins. The build this was
  proven on uses Binky encoders, which read the wheel with a TCRT5000 optical
  sensor, at 3.3V.
- **Toolhead sensors.** On each toolhead's own board: the extruder sensor
  before the extruder gears and the toolhead sensor after them. The build this
  was proven on uses a BTT EBB36 per toolhead, with the sensors on PB5 and PB8.
  Those are the installer's defaults; it asks, so other pins and boards work
  too.
- **CAN.** Power and the CAN bus come from the printer. The board's CAN speed
  must match the rest of the bus. If the autoloader board is at the end of the
  bus, fit its terminal-resistor jumper.

## 3. Flash the autoloader board

The board runs Klipper firmware, with Katapult as its bootloader so later
updates go over CAN. The community CAN bus guide covers this board, with
pictures of each screen:
[Esoterical's CAN bus guide: BTT MMB CAN v2.0](https://canbus.esoterical.online/toolhead_flashing/common_hardware/BigTreeTech%20MMB%20CAN%20v2.0/README.html).
Set up the printer's CAN network first, as its
[Getting Started](https://canbus.esoterical.online/Getting_Started.html) page
describes.

The settings below are this board's: an STM32G0B1 with an 8 MHz crystal and
CAN on PD0/PD1. Use your bus's CAN speed where it says 1000000.

### Katapult, once, over USB

```
make -C ~/katapult menuconfig
```

| Setting | Value |
|---|---|
| Micro-controller Architecture | STMicroelectronics STM32 |
| Processor model | STM32G0B1 |
| Build Katapult deployment application | Do not build |
| Clock Reference | 8 MHz crystal |
| Communication interface | CAN bus (on PD0/PD1) |
| Application start offset | 8KiB offset |
| CAN bus speed | 1000000 |

Press `Q`, then `Y` to save.

```
make -C ~/katapult clean
```

```
make -C ~/katapult
```

Fit the jumper on the **VUSB** pins so the board can run on USB power, and
connect it to the printer's computer by USB. Hold **BOOT**, press and release
**RESET**, then release **BOOT**. The board is now waiting to be flashed:

```
lsusb
```

A line with `0483:df11` and `DFU` means it is ready. Flash it:

```
sudo dfu-util -R -a 0 -s 0x08000000:mass-erase:force:leave -D ~/katapult/out/katapult.bin -d 0483:df11
```

Unplug the USB cable, take the VUSB jumper off, and connect the board to the
CAN bus.

### Klipper, over CAN

Build it from the same Klipper the printer runs.

```
make -C ~/klipper menuconfig
```

| Setting | Value |
|---|---|
| Enable extra low-level configuration options | on |
| Micro-controller Architecture | STMicroelectronics STM32 |
| Processor model | STM32G0B1 |
| Bootloader offset | 8KiB bootloader |
| Clock Reference | 8 MHz crystal |
| Communication interface | CAN bus (on PD0/PD1) |
| CAN bus speed | 1000000 |

```
make -C ~/klipper clean
```

```
make -C ~/klipper
```

Find the board on the bus:

```
python3 ~/katapult/scripts/flashtool.py -i can0 -q
```

It lists each board waiting in Katapult as `UUID: 1a2b3c4d5e6f, Application:
Katapult`. Note the autoloader's UUID. Stop Klipper, then flash Klipper to the
board:

```
sudo service klipper stop
```


```
python3 ~/katapult/scripts/flashtool.py -i can0 -u 1a2b3c4d5e6f -f ~/klipper/out/klipper.bin
```

```
sudo service klipper start
```

Run the query again: the same UUID now shows `Application: Klipper`.

```
python3 ~/katapult/scripts/flashtool.py -i can0 -q
```

### Over USB instead

The board can also run over USB, with no CAN wiring. Build Klipper as above
but choose **USB (on PA11/PA12)** as the communication interface and
**No bootloader** as the bootloader offset, and flash it in DFU mode the same
way as Katapult, with `~/klipper/out/klipper.bin` in place of
`~/katapult/out/katapult.bin`. The installer asks CAN or USB; for USB it wants
the board's path from `ls /dev/serial/by-id/`. CAN is what this was built and
tested on.

## 4. Install the software

Over SSH, with the UUID from step 3:

```
git clone https://github.com/Cstm3DBldr/autoloader.git ~/autoloader
```

```
SA_MCU_UUID=1a2b3c4d5e6f ~/autoloader/install.sh
```

The installer reads your printer and fills in most answers. A menu opens to
check them: arrow keys move, Enter opens a section or switches an answer, `?`
explains the line, and `Q` saves and continues. It then installs, restarts
Klipper, Moonraker and KlipperScreen, and checks that Klipper came back. If
Klipper does not come back, it puts everything back as it was.

[Install](INSTALL.md) has what it changes, how to update, and how to uninstall.

When it is done, the touchscreen's main menu has an **Autoloader** button.

<img src="images/ks_menu.png" width="480" alt="The touchscreen's main menu with the Autoloader button">

## 5. Calibrate

Open the guide:

- **Touchscreen:** Autoloader, then **CALIBRATION**.
- **Mainsail or Fluidd:** run the `AUTOLOADER_GUIDE` macro. Each page opens
  as a dialog with BACK, NEXT and CLOSE.
- **Mainsail with the autoloader panel:** the panel's **Calibration Guide**
  button. The panel needs a Mainsail build with custom panels; see
  [the plugin's README](../web/mainsail-plugin/README.md).

The printer holds the guide, so every screen shows the same page: turn the
page on one and the others follow.

Work through the steps in order. Every calibration shows what it measured and
asks **SAVE** or **DON'T SAVE**, with the value saved now beside the new one.
Running a step again to check a part never replaces a good value unless you
say so.

The pictures come from a calibrated printer, so the values under its buttons
are that printer's. Yours fill in as you go.

<!-- guide:start -->
### Step 1: Motor direction check

Buzz each motor and answer which way it moved. Answering 'wrong way' flips that motor in software, saves it, and buzzes again so you can check the fix.

- **BUZZ DRIVE** runs `SA_BUZZ_CHECK MOTOR=drive`.
- **BUZZ SELECTOR** runs `SA_BUZZ_CHECK MOTOR=selector`.

<img src="images/guide/ks_step_01.png" width="480" alt="Step 1 on the touchscreen"> <img src="images/guide/ms_dialog_step_01.png" width="280" alt="Step 1 as a Mainsail dialog">

**What to expect**

- Drive: first move pushes filament toward the toolhead.
- Selector: first move travels away from the endstop, toward higher path numbers.
- Both buzz, return to where they started, then ask which way they went.

**If it goes wrong**

- No movement — check motor wiring and driver power.
- Wrong direction — answer WRONG WAY; no rewiring needed.
- Very weak — raise that motor's run_current, in user.cfg.

### Step 2: Test the selector endstop

Move the selector carriage by hand onto the endstop and off again while this watches. Nothing is driven.

- **TEST ENDSTOP** runs `SA_TEST_ENDSTOP DURATION=30`.

<img src="images/guide/ks_step_02.png" width="480" alt="Step 2 on the touchscreen"> <img src="images/guide/ms_dialog_step_02.png" width="280" alt="Step 2 as a Mainsail dialog">

**What to expect**

- Reads open off the switch and TRIGGERED on it, reporting every change.
- It ends with ENDSTOP OK only after seeing BOTH states, so a switch stuck either way fails rather than passing.

**If it goes wrong**

- Never triggers — check wiring and the SA_SELECTOR_STOP pin.
- Always triggered — polarity is inverted; check the '^' or '^!' on the endstop pin.
- Do not run HOME until this passes: homing is the first thing that trusts the switch, and it finds out by driving the carriage at it.

### Step 3: Entry sensor check (per tool)

Per path. Push filament into the entry by hand and pull it out again. Nothing is driven.

- A button for each path runs `SA_TEST_ENTRY_SENSORS TOOL=n`, where n is the path.

<img src="images/guide/ks_step_03.png" width="480" alt="Step 3 on the touchscreen"> <img src="images/guide/ms_dialog_step_03.png" width="280" alt="Step 3 as a Mainsail dialog">

**What to expect**

- Empty reads CLEAR, filament reads FILAMENT, and it clears again when you pull it out.
- All three have to happen — a sensor stuck on is as bad as one that never triggers.

**If it goes wrong**

- Reads FILAMENT while empty — the pin is inverted; add or remove the '!' on that sensor's switch_pin.
- Never changes — check the connector, and that the lever actually moves when filament passes.
- A load waits on this sensor and a runout is declared by it, so a bad one means a path that never starts or never stops.

### Step 4: Home the selector

Moves the selector to the physical endstop and zeros its position. Required before any selector movement.

- **HOME SELECTOR** runs `SA_HOME`.

<img src="images/guide/ks_step_04.png" width="480" alt="Step 4 on the touchscreen"> <img src="images/guide/ms_dialog_step_04.png" width="280" alt="Step 4 as a Mainsail dialog">

**What to expect**

- Moves toward the endstop, slows, touches, backs off and touches again to confirm.

**If it goes wrong**

- Moves away from the endstop — go back to step 1 and answer WRONG WAY for the selector.
- Never triggers — check the endstop wiring and pin.
- Slams hard — reduce selector_homing_speed.

### Step 5: Calibrate selector positions

Drives the carriage into the far end of the rail at reduced current, homes back to measure the total travel, and divides it into even path positions. You confirm each one before it saves. The far end must be at the last path: without a stop there, press ADJUST, then END OFFSET, until the last path lines up.

- **CAL SELECTOR** runs `SA_CALIBRATE_SELECTOR`.

<img src="images/guide/ks_step_05.png" width="480" alt="Step 5 on the touchscreen"> <img src="images/guide/ms_dialog_step_05.png" width="280" alt="Step 5 as a Mainsail dialog">

**What to expect**

- Homes, runs out to the far end and grinds there briefly, then homes back.
- Then offers a button per path so you can see each one centered before saving, and adjust gate width or end offset with the carriage following as you dial.

**If it goes wrong**

- Stops short of the far end — raise selector_cal_current, or selector_max_travel if the rail is longer.
- Hits the far end hard — lower selector_cal_current.
- Spacing wrong — check the rail is unobstructed and re-run.

### Step 6: Calibrate the engage servo

Load filament to the drive gear first. You will be asked to REMOVE the servo arm before anything moves, refit it at the rest position, then step toward the gear until it grips.

- **CAL SERVO** runs `SA_CALIBRATE_SERVO`.

<img src="images/guide/ks_step_06.png" width="480" alt="Step 6 on the touchscreen"> <img src="images/guide/ms_dialog_step_06.png" width="280" alt="Step 6 as a Mainsail dialog">

**What to expect**

- Arm off, servo moves to rest, refit the arm resting against the servo body and away from the drive gear.
- Then step in 1/5/10° until the gear just grips, and save. Effective immediately, no restart.

**If it goes wrong**

- Take the arm OFF when asked. Fitted at the wrong angle its whole travel is a hard stop and the gears strip in seconds.
- Arm moves away from the gear as the angle rises — the servo is reversed; press WRONG WAY.
- Near the grip point move in 1° steps.

### Step 7: Calibrate drive rotation distance

Filament must reach the drive gear. The gear holds it and the motor is released, so the knob feeds it: set the tip flush with the gate exit, it feeds, and you measure what is sticking out. No tape or marker.

- **CAL DRIVE** runs `SA_CALIBRATE_DRIVE`.

<img src="images/guide/ks_step_07.png" width="480" alt="Step 7 on the touchscreen"> <img src="images/guide/ms_dialog_step_07.png" width="280" alt="Step 7 as a Mainsail dialog">

**What to expect**

- Three passes, averaged. Measure from the gate exit to the tip each time and enter what you read.

**If it goes wrong**

- No movement — check the gear grips and the servo is engaged.
- Filament slips — tighten the idler, or re-run the servo step for a firmer engage angle.
- Passes disagree by more than a few percent — that is measurement scatter, not the machine; re-seat and repeat.

### Step 8: Encoder mm/pulse (per tool)

Per path. Sets how far one encoder count means. Feeds until the encoder reads the datum, you measure what came out of the gate, three times, averaged.

- A button for each path runs `SA_CALIBRATE_ENCODER TOOL=n`, where n is the path.

<img src="images/guide/ks_step_08.png" width="480" alt="Step 8 on the touchscreen"> <img src="images/guide/ms_dialog_step_08.png" width="280" alt="Step 8 as a Mainsail dialog">

**What to expect**

- Most of the datum is fed in one continuous move, then the last 50mm in small steps.
- Three passes at the same starting value, so they are three samples rather than a chain.
- The path is parked once its value is saved, so it ends ready rather than with the tip at the gate.
- The spread is shown next to the mean; passes disagreeing by more than a few percent are refused rather than averaged into a confident wrong answer.

**If it goes wrong**

- Value near zero — the encoder is not counting; check the wiring and pin.
- Paths differ by more than about 1% — the odd one out is worth looking at rather than accepting.
- Every distance downstream is measured in these units, so Bowden lengths must be re-measured after this changes.

### Step 9: Encoder max speed

Finds the fastest feed each encoder still counts accurately. Test one path, or every path parked at its gate in turn. The filament must be parked, not loaded: each pass feeds forward from the gate.

- **TEST ALL PATHS** runs `SA_CALIBRATE_ENCODER_SPEED`.
- A button for each path runs `SA_CALIBRATE_ENCODER_SPEED TOOL=n`, where n is the path.

<img src="images/guide/ks_step_09.png" width="480" alt="Step 9 on the touchscreen"> <img src="images/guide/ms_dialog_step_09.png" width="280" alt="Step 9 as a Mainsail dialog">

**What to expect**

- The slowest pass is the reference: at that speed the encoder cannot alias, so what it reads is this path's scale. Every later pass is measured against it, which is why the figures start at zero -- a mm_per_pulse a few percent out would otherwise be charged to whichever speed is on screen.
- Speed climbs until the encoder falls behind, then stops and shows the result for that path.
- Testing all paths lists them side by side so a slow one stands out, and any of them can be retested alone. A loaded or empty path is skipped and listed.
- The results screen asks before saving anything. The shared speed it saves is the slowest path's, counting paths tested before as well as this run's.

**If it goes wrong**

- A path loaded to its toolhead is refused: unload it first. Each pass feeds up to 70% of the Bowden forward from the gate, which a loaded path has no room for.
- One path far below the others — usually mechanical: a tight tube, a dirty or slipping encoder wheel.
- Fails at the slowest speed too — that is the channel, not the speed. Check the wheel and its wiring.
- The shared speed is the slowest path's, so fix a bad path rather than accepting the number it produces.

### Step 10: Toolhead sensor check (per tool)

Per path. It changes to that toolhead and brings it to the middle of the bed first, so pick a path only when the printer is clear. Then, with the Bowden off: push a scrap of filament into the inlet, feed it past the gears by hand, and pull it out. Last, feed it down until it stops in the hotend and press MEASURE.

- A button for each path runs `SA_TEST_TOOLHEAD_SENSORS TOOL=n`, where n is the path.

<img src="images/guide/ks_step_10.png" width="480" alt="Step 10 on the touchscreen"> <img src="images/guide/ms_dialog_step_10.png" width="280" alt="Step 10 as a Mainsail dialog">

**What to expect**

- It asks before the toolchange, and does nothing until you say the printer is clear.
- Both read CLEAR when empty.
- The extruder sensor sees the filament BEFORE the toolhead one — that ordering is the point of the test.
- Both clear again on the way out.
- Last, the extruder motor turns off so its knob turns. Feed filament down until it stops, cold, at the bottom of the hotend, and press MEASURE. The extruder pulls it back until the toolhead sensor clears and asks before saving that distance: toolhead sensor to the melt, how far every load fills past the sensor.

**If it goes wrong**

- The far sensor triggers first — they are crossed. Swap the two connectors or the two pins.
- Reads FILAMENT while empty — that pin is inverted.
- Do this before the Bowden step: that one blasts filament most of a meter at speed and stops on the extruder sensor. Crossed, it stops on a sensor the filament has not reached, at the gears.
- MEASURE says the sensor still reads filament after the whole pull: the extruder is not gripping. Close its latch and press MEASURE again.
- Straight after an unload the nozzle is near 100°C. The screen shows it cooling and asks for the filament once it is under 50°C, a few minutes.
- One head far off the others — the filament stopped on something above the hotend, or that nozzle holds old plastic higher up. Measure it again after a load and unload.

### Step 11: Bowden tube length (per tool)

Per path. Feeds from the drive gear until the extruder sensor triggers and records the distance. Needs the encoder calibrated and the toolhead sensors proven first.

- A button for each path runs `SA_CALIBRATE_BOWDEN TOOL=n`, where n is the path.

<img src="images/guide/ks_step_11.png" width="480" alt="Step 11 on the touchscreen"> <img src="images/guide/ms_dialog_step_11.png" width="280" alt="Step 11 as a Mainsail dialog">

**What to expect**

- Filament loads until the extruder sensor triggers; the distance is saved per path.
- Paths should agree to within about 10mm unless the tubes are genuinely different lengths.

**If it goes wrong**

- Sensor never triggers — go back and run the toolhead sensor test.
- Distance too short — the filament may have buckled; check the tube routing.
- This is stored in encoder millimeters, so re-measure it whenever mm/pulse changes.

### Step 12: Toolhead geometry (per tool)

Per path. Measures the two distances between the toolhead sensors and the gears with this path's own encoder, cold, then parks the filament back at the gate. Needs the Bowden step done and the toolhead EMPTY. The third, toolhead sensor to the melt, is the last part of the toolhead sensor check.

- A button for each path runs `SA_CALIBRATE_TOOLHEAD TOOL=n`, where n is the path.

<img src="images/guide/ks_step_12.png" width="480" alt="Step 12 on the touchscreen"> <img src="images/guide/ms_dialog_step_12.png" width="280" alt="Step 12 as a Mainsail dialog">

**What to expect**

- Two run on their own and cold: the span between the two toolhead sensors, then the gear nip — found by retracting until the extruder stops moving filament, which the encoder can see because it is fixed on this lane.
- It feeds to the toolhead sensor twice and prints both readings. They should agree within a millimeter or two.
- Nothing heats. It parks the filament back at the gate, then asks before saving the two distances.

**If it goes wrong**

- "The extruder never lost grip" — the encoder is not counting on this lane, or the drive did not release. Nothing was measured; no value is saved.
- The two repeat readings disagree by more than a couple of millimeters — a slipping encoder wheel or a tight tube.
- Measure it again after any toolhead change — a different hotend or extruder moves every one of these.

### Step 13: Full speed

Test each path with its button below: a parked path loads and a loaded one unloads. Do each once at slow speed and watch it work, then turn on full speed and do them again -- that finishes the guide. The same switch is in Settings, for troubleshooting later.

- **FULL SPEED ON** runs `SA_HIGH_SPEED ENABLE=1`.
- **SLOW** runs `SA_HIGH_SPEED ENABLE=0`.
- A button for each path loads it when it is parked (`SA_LOAD TOOL=n`) and unloads it when it is loaded (`SA_UNLOAD TOOL=n`).

<img src="images/guide/ks_step_13.png" width="480" alt="Step 13 on the touchscreen"> <img src="images/guide/ms_dialog_step_13.png" width="280" alt="Step 13 as a Mainsail dialog">

**What to expect**

- Slow, every blast and unload blast runs at feed_speed, so a first load is the whole sequence at a pace you can follow. Nothing else about it changes.
- Full speed, they run at the encoder's measured top speed (step 9), which is what makes a load take seconds rather than most of a minute.

**If it goes wrong**

- Turn it back to slow before chasing a load fault: the same sequence, slow enough to see where it goes wrong.
- Never measured the encoder's speed? Full speed then means 75mm/s, a guess -- run step 9 first.
<!-- guide:end -->

## 6. First load and first print

1. **Park the filament.** Push the end of a roll's filament into a lane's
   entry. The autoloader takes it and parks it at the gate, ready to load.
2. **Load.** On the touchscreen, **LOAD/UNLOAD**, then the toolhead. From a
   console:

   ```
   SA_LOAD TOOL=0
   ```

   When it finishes, the nozzle has purged and the toolhead is ready to print.
3. **Print.** Before the first line runs, the autoloader checks that each
   tool the file uses holds the material the file was sliced for. If one does
   not, the print pauses before anything heats and says what to swap. See
   [the material check](HOW_IT_WORKS.md#when-a-print-starts-the-material-check).

During a print, each tool's encoder is compared with how far its extruder
feeds. A stuck roll or a roll that runs out pauses the print with a dialog
that says which it is and offers the fix. See
[during a print](HOW_IT_WORKS.md#during-a-print-the-flow-watch-and-a-roll-that-runs-out).

## If something goes wrong

- [Troubleshooting](TROUBLESHOOTING.md)
- [Recovery](RECOVERY.md): a path stuck half loaded, or a state that does not
  match the filament
- [Commands](COMMANDS.md)
