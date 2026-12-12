# How it works

The detail behind the autoloader: the hardware, how each path's state
changes, what happens during a print, and every command in depth.
For the short list of commands see [COMMANDS.md](COMMANDS.md).

## Hardware overview

| Component | Hardware | Notes |
|---|---|---|
| MCU | BTT MMB CAN V2.0 | STM32G0B1, CAN bus |
| Drive motor | M3 — TMC5160 | Single gear, shared across all paths |
| Selector motor | M1 — TMC5160 | Moves carriage to active path, endstop homing |
| Engage servo | BTT servo header | Spring-return: the signal is held while engaged and cut once released |
| Path encoders | One per path, fixed optical | Never move; each counts its own path all the time |
| Entry sensors | One per path, switch sensors | At roll end of each path |
| Toolhead sensors | One per toolhead, required for now (PB8 on a BTT EBB36) | Past extruder gears, entering hotend (final load confirmation) |
| Extruder sensors | One per toolhead, required for now (PB5 on a BTT EBB36) | At toolhead entry, before extruder gears (where the Bowden feed stops) |

The code can run without the extruder and toolhead sensors, but that has not
been tested on a printer yet, so both are required until it has. See the
[roadmap](../ROADMAP.md).

## Path states

Each path has a state. It is saved, so it survives a restart; a path with no
saved state gets one from its sensors at startup.

| State | Meaning |
|---|---|
| `unknown` | The filament's position is not known: a load, unload or park did not finish. `SA_UNLOAD` works from the sensors and parks it at the gate |
| `empty` | No filament in path |
| `partial` | Filament at the entry, parked at the gate (or about to be), not loaded to the nozzle |
| `loaded` | Filament loaded all the way to nozzle tip |
| `low` | The roll ended during a print while the path was loaded. The tube still holds filament the print is using, and the profile is kept |

### How a path changes state

The `[autoloader]` state monitor polls every entry sensor once per second
and owns these transitions:

- **Filament reaches the entry sensor** → the path is promoted to
  `partial` immediately and holds there, and an auto-park is queued.
  Only a load promotes further, to `loaded`.
- **Entry sensor reads clear on a `loaded`/`partial` path** for
  `runout_timeout` seconds (default 10) → the path drops to `empty` and
  its stored filament profile is wiped (and set aside for
  `SA_RESTORE_PROFILE`), so the next load cannot inherit the old brand,
  color and temperatures.
- **The same on a `loaded` path while a print is running or paused** → the
  path goes `low` instead, keeps its profile, and the console says
  `SA: LOW FILAMENT`. Filament back at the entry sensor of a `low` path
  returns it to `loaded`.
- **A profile is selected on an `empty` path** and nothing is loaded
  within `material_select_timeout` seconds (default 60) → the profile is
  wiped. A path whose entry sensor sees filament keeps its profile until
  the filament is removed or the profile is changed by hand.

A path with a load, unload or park in flight is skipped entirely: its
sensor goes clear and back mid-sequence, and a load can run longer than
`material_select_timeout`.

### Auto-park

Inserting filament queues `SA_PARK` for that path. Parks run one at a
time, oldest first, and a request that arrives while another is running
is held and run next rather than dropped. Each is re-checked against the
sensor immediately before it runs, held while a calibration is running,
and skipped during a print.

This is driven by the state monitor, **not** by the entry sensors'
`insert_gcode` — see the note in `autoloader/hardware.cfg` for why that
hook silently loses insertions. Trigger latency is up to 1 second.

## During a print: the flow watch, and a roll that runs out

While a print runs, each mounted tool's encoder is compared with how far its
extruder actually feeds (`flow_watch_*` settings). A healthy tool sees
94-101% of it. If the encoder does not move at all while the extruder feeds
8mm (a stuck roll), the print pauses at once. Over each 20mm, below 80% you
get a warning, and below 50% straight after a window under 80% the print
pauses (partial slip).
A dialog on the touchscreen and in Mainsail says which it is and offers the
next step:

- **not feeding**: filament is still at the entry. Free the spool (a snag,
  the extruder tension, the nozzle), then press **PURGE**: it refills the
  nozzle the snag left short, at the print park position
  (`load_print_park_x` / `load_print_park_y`) clear of the part, and its
  encoder says whether the filament feeds again. Then `RESUME`. From a
  console, `SA_PURGE TOOL=N [LENGTH=mm]` (`LENGTH` defaults to
  `purge_length`).
- **the roll has run out**: the entry sensor is clear. What is left of the
  old filament is past the drive gear and can only leave through the
  nozzle. The dialog's **PURGE TAIL** button starts the chain, and the next
  dialog's **LOAD** button continues it. From a console, in order:

```
SA_PURGE_TAIL TOOL=1
```

  pushes it out until the extruder sensor clears. Put the new roll in, then

```
SA_LOAD TOOL=1
```

  pushes the rest out with the new filament. Then `RESUME`. Loading straight
  over the old filament does not work.

**Sensitivity, per tool.** Some filaments read differently: a slippery one
can skid on the encoder wheel. If a tool pauses when nothing is wrong, the
"not feeding" dialog's **LESS SENSITIVE** button sets that tool one level
down and resumes. The levels, at the default settings
(`SA_FLOW_SENSITIVITY` prints the live numbers):

| Level | Pauses after the encoder is still for | Pauses below (after a window under the warn line) | Warns below |
|---|---|---|---|
| High | 4mm | 65% | 86% |
| Normal | 8mm | 50% | 80% |
| Low | 16mm | 30% | 72% |
| Off | never: measured and shown only | never | never |

Normal is the four `flow_watch_*` settings; the others are scaled from them.
Set every tool, or one, at any time, mid-print included:

```
SA_FLOW_SENSITIVITY LEVEL=normal
```

```
SA_FLOW_SENSITIVITY TOOL=3 LEVEL=low
```

On the touchscreen it is Autoloader -> Settings -> Flow watch. That page also
shows, for each tool, what the encoder saw. **LAST** is the share of the
extruder's feed in the last 20mm. **STILL** is the longest the encoder went
without moving there, and **WORST** is the longest this print. A healthy
tool reads 94-101% and stays well under its pause distance; a tool whose
WORST creeps toward it is the one to look at. `SA_FLOW_SENSITIVITY` with no
LEVEL prints the same in the console.

## When a print starts: the material check

Before the first line of a print runs, each tool the file uses is compared
with what its path holds (`material_check`). PLA, PLA+ and PLA Matte count
as one material; ASA and ABS do not. A tool the print needs with the wrong
material, with nothing loaded, or with no material set, **pauses the print
before anything heats**. A dialog on every screen says what is wrong and what to do, for
example "Swap T0 to ASA, then RESUME". Swap the filament and `RESUME`, or
`RESUME` at once to print with what is loaded, or press CANCEL to stop it
there. The print is never failed for it.

CANCEL runs the printer's own `CANCEL_PRINT`. Nothing is hot at this point
and, after a restart, nothing is homed, so that macro must skip its retract
when the nozzle is cold and its moves when the printer is not homed.
Otherwise the cancel stops on "Extrude below minimum temp" and the print
stays paused. Many stock cancel macros retract unconditionally. Guard the
retract with `{% if printer[printer.toolhead.extruder].can_extrude %}` and the
moves with `{% if 'xyz' in printer.toolhead.homed_axes %}`.

## Klipper status object

The autoloader state is accessible in macros as `printer['autoloader']`:

```jinja
{% set sa = printer['autoloader'] %}
{% if sa.filament_loaded[0] %}
  { action_respond_info("Path 0 is loaded") }
{% endif %}
```

The main keys:

| Key | Type | Description |
|---|---|---|
| `num_paths` | int | Number of configured paths |
| `current_path` | int | Selected path index, -1 when no path is selected (after homing, or not homed) |
| `servo_engaged` | bool | True if drive servo is engaged |
| `path_states` | list[str] | State string per path |
| `encoder_dist` | list[float] | Current encoder distance per path (mm) |
| `entry_filament` | list[bool] | Filament at roll end per path |
| `toolhead_filament` | list[bool] | Filament at toolhead per path |
| `extruder_filament` | list[bool] | Filament at extruder gears per path |
| `filament_loaded` | list[bool] | True if path state is `loaded` |
| `selector_position` | float | The selected path's position in mm, -1 when no path is selected |
| `path_materials` | list[str] | Material per path, empty when no profile is set |
| `path_color_hexes` | list[str] | Filament color per path |
| `flow_ratio` | list | Each tool's share of its extruder's feed in the last flow-watch window |
| `flow_sensitivity` | list[str] | Each tool's flow-watch level: `high`, `normal`, `low` or `off` |

## Sensor wiring

### Entry sensors (`^!autoloader:SA_ENTRY_N`)
Pull-up + invert — on the MMB the sensors read HIGH (active) when empty. If your sensors read the opposite, remove the `!` from `switch_pin` in `user.cfg` (see [Troubleshooting](TROUBLESHOOTING.md#a-sensor-reads-filament-when-empty-or-never-changes)).

### Toolhead sensors (`^<board>:PB8`)
One per toolhead board, on that toolhead's own board (PB8 on a BTT EBB36 by default). Pull-up only (not inverted). Detects filament past the extruder gears, entering the hotend. Used as final load confirmation.

### Extruder entry sensors (`^<board>:PB5`)
One per toolhead board (PB5 on a BTT EBB36 by default). Detects filament arriving at the extruder gears (toolhead entry, before the gears). The Bowden feed stops on it, which is more reliable than a fixed tube length. Required for `SA_CALIBRATE_BOWDEN`, `SA_CALIBRATE_TOOLHEAD`, `SA_TIP_CYCLE`, `SA_RECOVER` and `SA_PURGE_TAIL`.

## Stepper idle timeout

The drive and selector motors are turned off `stepper_timeout` seconds (default 120s) after their last move. This prevents heat build-up and motor noise. Every move restarts the timer. When the selector turns off, its position is no longer trusted, and the next load, unload or park homes it again.

To keep them powered longer, raise `stepper_timeout` under `[autoloader]` in `user.cfg`; `0` keeps them on. This timeout is the autoloader's own, independent of Klipper's main `[idle_timeout]`.

## GCode commands reference

### Motion commands

#### `SA_HOME`
Homes the selector carriage to the endstop using a double-touch sequence (fast approach, back-off, slow re-approach). An endstop that already reads triggered is backed off first, and the homing fails unless the switch reads triggered at the end. Loads, unloads, parks and `SA_SELECT` home the selector themselves when its position is not trusted, so run this by hand only to check the endstop or re-zero the carriage.

```
SA_HOME
```

#### `SA_SELECT TOOL=N`
Disengages the servo and moves the selector carriage to path N (neutral, no filament gripped), homing it first if its position is not trusted.

```
SA_SELECT TOOL=2
```

#### `SA_ENGAGE`
Engages the drive servo — grips filament in the currently selected path. Run `SA_SELECT TOOL=N` first.

```
SA_ENGAGE
```

#### `SA_DISENGAGE`
Disengages the drive servo — path returns to neutral.

```
SA_DISENGAGE
```

### Load / unload

#### `SA_LOAD TOOL=N`
Full automated load sequence for path N. The path's sensors decide where it
starts: filament already at the extruder sensor skips the Bowden feed, and
filament already at the nozzle only heats and purges.
1. Check the sensors. No filament at the entry: stop.
2. Home the printer if needed, raise Z and park the toolhead (on the cooling
   pad when `cooling_pad_enabled`), pick up the tool, and move the selector
   to the path, homing it first if its position is not trusted.
3. Fresh filament at the entry is first parked at the encoder, so every load
   starts from the same point. Filament already parked there skips this.
4. Engage the drive gear and feed until the encoder confirms grip, within
   `engage_max_distance`.
5. Feed through the Bowden tube until the extruder sensor triggers (without
   one: 98% of `bowden_length_N`, then a slower approach), watching the
   encoder for a jam.
6. Heat to the profile's load temperature, never below `load_temperature`
   (and in a paused print never below the print's temperature), then move to
   the purge position.
7. Drive and extruder together until the toolhead sensor sees the filament
   (without one: a set distance past the extruder sensor), then release the
   drive gear.
8. Fill the nozzle and purge: the toolhead-sensor-to-melt distance measured
   by `SA_TEST_TOOLHEAD_SENSORS` (`fill_nozzle_length` until then), plus the
   profile's purge length. The melt is where plastic starts to flow in a
   loaded nozzle, short of the tip. After a color change it purges at least
   the gear-to-melt column.
9. Check it went in: the path's encoder must see at least 80% of the fill +
   purge, checked every 10mm. A load that fails here (or stalls before the
   toolhead sensor) turns its heater off, unloads itself to the gate and
   tries again at 50%, then 25%, of the toolhead speed; after three failures
   it stops and says so.
10. It waits for what next: purge more, clean and park, load or unload
    another path, or exit. The touchscreen shows these as buttons; the
    console lists the `SA_RESPOND VALUE=` answer for each.

**When something is already in the toolhead, the load clears it.** If the
toolhead sensor reads filament but the extruder sensor (upstream of it) does
not, the toolhead holds a broken piece, an old tip or a string, or the
sensor is stuck. The load then runs the same push-through as `SA_RECOVER`:
the new filament goes to the gears and pushes the piece out through the
nozzle, heated to the hotter of the new profile and the one last cleared
from that path, so an ASA piece ahead of PLA gets ASA's temperature.
[Recovery](RECOVERY.md) explains how, and what it cannot see.

```
SA_LOAD TOOL=0
```

#### `SA_UNLOAD TOOL=N`
Full automated unload sequence for path N:
1. Check the sensors. An empty path has nothing to unload.
2. Home the printer if needed, park the toolhead, pick up the tool, and move
   the selector to the path.
3. Filament at the nozzle: form a tip (the `tip_form_*` settings, per
   material where the table has a row), then turn the heater off.
4. Drive and extruder together pull the tip out past the extruder sensor.
5. Blast back 95% of `bowden_length_N`, then park the tip just short of the
   encoder (`park_offset`).
6. Release the drive gear. The path is `partial`: the filament waits at the
   gate, profile kept, until it is loaded again or the roll is pulled out.
7. It waits for what next, as after a load: buttons on the touchscreen,
   `SA_RESPOND VALUE=` answers listed in the console.

```
SA_UNLOAD TOOL=3
```

The flow watch and the material check are described [above](#during-a-print-the-flow-watch-and-a-roll-that-runs-out).

### Status and diagnostics

#### `SA_STATUS`
Prints a full status table showing all paths — entry/toolhead/extruder sensor states, path state, encoder distance, and mm_per_pulse.

```
SA_STATUS
```

#### `SA_ENCODER_QUERY [TOOL=N] [RESET=1]`
Snapshot of encoder distances and sensor states. Optional `RESET=1` zeros counters before reading.

```
SA_ENCODER_QUERY
```

```
SA_ENCODER_QUERY TOOL=2
```

```
SA_ENCODER_QUERY RESET=1
```

```
SA_ENCODER_QUERY TOOL=2 RESET=1
```

#### `SA_ENCODER_WATCH [TOOL=N] [DURATION=30] [INTERVAL=0.5]`
Live encoder delta stream. Prints one line per interval showing movement on each encoder since the previous tick, then each encoder's total. Useful for confirming which encoder responds to which path.

- Paths with any movement are marked with `*`.
- It holds the console for the whole `DURATION` (at most 300 seconds); only an emergency stop ends it early, so keep it short.

```
SA_ENCODER_WATCH
```

```
SA_ENCODER_WATCH TOOL=2
```

```
SA_ENCODER_WATCH DURATION=60 INTERVAL=1.0
```

### Motor tests

`SA_BUZZ_CHECK MOTOR=drive` (or `MOTOR=selector`) buzzes a motor and asks which way it went; a wrong answer flips that motor's direction and saves it. The plain buzzes below only move it.

#### `SA_BUZZ_DRIVE [DISTANCE=5] [SPEED=10] [REPS=3]`
Oscillates the drive motor back and forth to confirm it moves. Safe to run without filament loaded. The motor is disabled after the test.

```
SA_BUZZ_DRIVE
```

```
SA_BUZZ_DRIVE DISTANCE=10 SPEED=20 REPS=5
```

#### `SA_BUZZ_SELECTOR [DISTANCE=10] [SPEED=50] [REPS=3]`
Oscillates the selector motor back and forth, then disables it. The selector's position is then no longer known: the next load, unload, park or `SA_SELECT` homes it again.

```
SA_BUZZ_SELECTOR
```

```
SA_BUZZ_SELECTOR DISTANCE=20 SPEED=100
```

### State management

#### `SA_SET_STATE TOOL=N STATE=x`
Manually override the path state. Valid states: `unknown`, `empty`, `partial`, `loaded`, `low`.

`low` means a loaded path's roll has ended while its tube is still full. It is
refused unless that is physically true: the path must be `loaded` and its entry
sensor must read clear. To rehearse a runout, pull the roll back past the entry
sensor first, then set it.

```
SA_SET_STATE TOOL=0 STATE=empty
```

```
SA_SET_STATE TOOL=2 STATE=loaded
```

## Calibration

**The calibration guide is the procedure.** Its thirteen steps, in order,
each with its live value, what to expect and what to check when it
misbehaves, are defined once in `_GUIDE` in `klipper/extras/sa_calibration.py`.
Every screen renders that definition, so this page does not repeat it.
[The setup guide](SETUP.md#5-calibrate) shows every step, generated from the
same definition, with pictures of both screens.

Open the guide from:

- **The touchscreen:** Autoloader → CALIBRATION.
- **Mainsail with the autoloader plugin:** the panel's Calibration button.
- **Stock Mainsail or Fluidd:** run the `AUTOLOADER_GUIDE` macro. Each page
  shows as a dialog with its buttons and BACK / NEXT / CLOSE.
- **The console:** `SA_GUIDE OPEN=1 DIALOG=1`, or `SA_GUIDE STEP=n` for a
  given page.

The guide is held by the printer, so it is the same on every screen: page it
on one and the others follow.

### How a calibration runs

A calibration does its automatic part, then asks a question and waits. The
question is a dialog on every screen; answer it with its buttons or with
`SA_RESPOND VALUE=<answer>`:

```
SA_RESPOND VALUE=yes
```

```
SA_RESPOND VALUE=103.5
```

```
SA_RESPOND VALUE=abort
```

Nothing blocks while it waits: each answer runs the next phase as an ordinary
G-code command. `abort` cancels at any prompt, and a Klipper restart clears a
calibration in progress. When one finishes, the guide opens on the next step.

### Where the results go

Every result is saved to `variables.cfg` (Klipper's `[save_variables]` file,
in `~/printer_data/config/autoloader/`) and is in effect at once. **No
calibration needs `SAVE_CONFIG` or a restart.** That file is the only copy of
hours of measurement, so back it up; `install.sh --uninstall` keeps it.

The settings a person chooses rather than a calibration measures (speeds,
purge length, load temperature) live in `parameters.cfg`, overridden by
`user.cfg`. The touchscreen's CONFIG page and `SA_SET_CONFIG` change the
common ones in `user.cfg`, also without a restart.
