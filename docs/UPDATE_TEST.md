# Printer-software update — tested off the printer, 2026-12-02

The Voron's printer software is far behind (TODO.md, "The printer's software
is far behind"). Before anything on it is updated, the autoloader was run
against the updated software **off the printer**, with the changes the update
needs made on branch `update-test`. This is what those runs showed.

**Every result here comes from a run** of `tests/update_compat/`, the
repeatable harness in this repo. Its README says how to rerun it. Where
something was not run, the report says so.

## How it was tested

A Docker container running Debian 11 with Python 3.9.2, which is exactly
what the Voron runs. Nothing was written to the printer; the only contact
was a read-only `tar` of `~/printer_data/config`.

- **Klipper**: the real host process on the Voron's own config, with the
  autoloader extras and klipper-toolchanger symlinked in as on the printer.
  It runs in file-output mode: the whole host runs (planning, step
  compression, encoding to each board), but no board answers.
  - **MCU dictionaries** were compiled from source for the three board
    types. Their message counts match the "Loaded MCU" lines in the
    Voron's klippy.log exactly: 137 for the Manta M8P, 136 for the MMB CAN
    and EBB36.
  - **`lib/sa_testkit.py`**, a test-only extra, supplies the few answers the
    autoloader needs: the selector endstop, which reads TRIGGERED at
    position 0; the dock probes, so T0 reads as mounted; heaters at their
    target; and sensor flips on request. Every way the test config differs
    from the printer's is in `ADAPTATIONS` in `lib/scenarios.py`.
- **Moonraker**: the real server with `sa_moonraker`, on the Voron's
  `moonraker.conf`. Only `[update_manager*]` and `[timelapse]` are dropped.
  Its Python env is rebuilt from the Voron's own `pip freeze`, then updated
  exactly as Moonraker's update manager updates it.
- **KlipperScreen**: the real app on a virtual 800x480 display, its env
  rebuilt from the Voron's freeze. The autoloader's own `post_update.sh`
  installs the panels, as Update Manager does. A test add-on opens every
  `sa_*` panel and records what it received. Then, with the screen on the
  home panel, the guide is opened from outside as Mainsail would open it,
  and the add-on checks that the touchscreen follows.

Every scenario runs two copies of the autoloader:
- **baseline**: `origin/printer-dev` (789920d), what the Voron runs;
- **candidate**: this branch.

| | Current (the Voron today) | Target |
|---|---|---|
| Klipper | v0.13.0-411 `938300f3` | v0.13.0-664 `b13ae529a` (master v0.14.0-7 `e6c3e65f` as a forward check) |
| klipper-toolchanger | `a85befe` | `94756df` (its main) |
| Moonraker | v0.9.3-128 `960e933` | v0.11.0-10 `6a40067` (master) |
| KlipperScreen | v0.4.6-11 `6b6f63b6` | v0.4.7-240 `7aeb1d4` (master) |
| MCU firmware | v0.13.0-231 / -253 / -328 | unchanged, or reflashed to the target |

## What the branch changes

| Change | Why | Proven by |
|---|---|---|
| `STOP_ON_ENDSTOP` picks `home` or `1` at runtime (`sa_motion.stop_on_endstop()`, used by both homing moves and the selector calibration) | Klipper 5a877d72 deprecates `=1`, and it **is in `b13ae529a`**, not just master. Old Klipper rejects `=home`. Detected from `ManualStepper.do_homing_move` growing `probe_pos` (57c2e0c9, the same series) | Target: printer-dev raises Klipper's "Value 'STOP_ON_ENDSTOP=1' … is deprecated" warning, the branch raises none and SA_HOME passes. Current: the branch picks `1` and passes |
| `ms.sync_print_time()` after the homing move in `drive_to_sensor` | 57c2e0c9 moved the sync out of `drip_move` into `do_homing_move`, which `drive_to_sensor` bypasses | A sensor-stopped feed followed by two drive moves runs clean on every version. Batch mode did not reproduce a fault without the fix either (see "Not proven") |
| `_persist_variables` writes through save_variables' own worker when it has one | Past Klipper 332fbf23 (not in `b13ae529a`, is in master) SAVE_VARIABLE writes from a thread and yields, so a reactor timer can write variables.cfg in the middle of it | Reproduced deterministically on master: printer-dev **loses** the timer's value from both the file and memory; the branch keeps both. The current and target Klipper are still synchronous, and both versions pass there |
| KlipperScreen: every `_ws.klippy` goes through `sa_subscription.klippy_api()` (`_ws.api`, else `_ws.klippy`) | KlipperScreen 4afd4bef renamed it | KlipperScreen master: see below |
| KlipperScreen: every `screen.apiclient` query goes through `sa_subscription.query_objects()`: the old blocking REST call where `apiclient` exists, the websocket (`send_method`) where it does not | KlipperScreen 2554b4c3 removed `apiclient`. The 11 one-shot queries sat in try blocks, so on master they would have failed silently | Same. On today's KlipperScreen the query is unchanged (synchronous), and the panels behave identically |
| `MoonrakerApi` imported from `ks_includes.MoonrakerApi` first | It moved to its own module (57ba644). The old import path still works today, so this is future-proofing | — |
| The guide panel ignores a seed answer that arrives after it was closed | With the query now asynchronous, a late answer would have sent `SA_GUIDE OPEN=1` and reopened the guide everywhere after the operator left it | By reading the code. Not driven by the test |

`python3 scripts/check_drift.py`: no drift.

## Results

RESULTS_TABLES

## Not proven here — needs the machine

Batch mode runs the host only, so nothing here proves anything about:

- **Real-time behaviour.** No board answers, and nothing is timed against a
  real MCU clock. "Timer too close", CAN load and the MMB board's missing
  slack only show up on the printer. That includes whether the
  `drive_to_sensor` sync matters in practice: baseline and branch both run
  clean here.
- **Homing for real.** The selector endstop is a model (TRIGGERED at 0),
  and the homing moves "hit" at their end time. A real switch, real
  stallguard (SA_CALIBRATE_SELECTOR) and real Z/XY homing are untested.
- **Sensors and encoders.** Entry, extruder and toolhead sensors never
  change unless the testkit flips one, and encoders never pulse. So no load,
  park, unload, tip-form or calibration got past its first wait for
  filament or encoder movement. They were run to the point where each
  refuses or prompts, and checked to do that cleanly, with no tracebacks.
- **Heaters.** The testkit reports every heater at its target.
- **The toolchanger in motion.** Tool detection is modelled (T0 mounted).
  Tool changes, dock moves, tool offsets, crash detection, QGL and bed mesh
  never ran. **TODO.md says toolchanger 94756df needs the tool-offset macros
  migrated** (`homing.cfg` `SET_GCODE_OFFSET`,
  `_ADJUST_Z_HOME_FOR_TOOL_OFFSET`, `_APPLY_ACTIVE_TOOL_GCODE_OFFSETS`).
  Those are runtime macros: the config loads with them unchanged, which
  proves nothing about them.
- **MCU firmware itself.** Only its dictionary is used. "Starts without a
  reflash" means the target host accepts every command format the boards'
  current firmware declares. It does not prove the old firmware behaves
  identically under the new host.
- **The Mainsail panel/plugin.** No browser test was run against Moonraker
  master.
- **The touchscreen itself**: touch input, the real 480px panel, and the
  Pi's KlipperScreen service.
- **LEDs**: there is no LED hardware here, so the LED macros ran without
  any.

## Update order

Each step is chosen so the printer is never left on a combination that was
not run here.

1. **The autoloader first, on today's software.** The branch passed everything
   on the current versions: Klipper 53/53, all 8 touchscreen panels, the
   Moonraker endpoints, `post_update.sh`. Transpose it onto `printer-dev`
   as CLAUDE.md's cycle says. Run test list A. Nothing else changes yet,
   so a fault here is the branch's.
2. **Moonraker** to master, through Update Manager (its own entry). It
   upgrades pip 20.3.4 → 25.2 and then installs its requirements. On Python
   3.9 that resolved cleanly here (apprise 1.13.0, dbus-fast 2.45.1,
   paho-mqtt 2.1.0, pillow 11.3.0, tornado 6.5.8, zeroconf 0.148.0). Run
   test list B.
3. **Klipper and klipper-toolchanger together, then one restart.** Either
   one alone stops Klipper starting. Tested both ways:
   - **Toolchanger first** (current Klipper + `94756df`): `__init__() takes 4
     positional arguments but 5 were given`.
   - **Klipper first** (`b13ae529a` + `a85befe`): `missing 1 required
     positional argument: 'param_helper'`.

   **Klipper must be pinned by hand to `b13ae529a`.** Update Manager would
   take it to master, which fails with the toolchanger:
   `HomingViaProbeHelper … takes from 3 to 4 positional arguments but 5
   were given`, confirmed. After this step Update Manager will offer a
   Klipper update; **do not take it, and do not press "Update all"**.
   **No reflash needed:** `b13ae529a` started with the boards' current
   firmware dictionaries and passed its checks. The toolchanger's new
   `rounded_path.py` imports numpy at load, and the Voron's klippy-env
   already has numpy 1.23.4. Run test list C.
4. **KlipperScreen**, by hand. It has **no `[update_manager]` entry** in the
   Voron's `moonraker.conf`, so Update Manager never updates it. In order:
   1. `bash ~/autoloader/scripts/patch_klipperscreen.sh --revert`. **git
      refuses the pull while our patch is in `screen.py`**, tested. After
      the revert it fast-forwards, and the copied `sa_*` files do not
      block it.
   2. `cd ~/KlipperScreen && git pull`, then
      `~/.KlipperScreen-env/bin/pip install -U -r scripts/KlipperScreen-requirements.txt`.
      That resolved cleanly on 3.9 here: PyGObject 3.50.2, psutil 7.1.3,
      sdbus 0.14.3, websocket-client 1.9.0.
   3. Add `enable_addons: True` under `[main]` in
      `~/printer_data/config/KlipperScreen.conf`.
   4. `cd ~/autoloader && ./post_update.sh`. On the new KlipperScreen the
      patch stands aside by itself, and `ks_addons_state.sh` reads 0 once
      step 3 is done. Tested both.
   5. `bash ~/autoloader/scripts/service_restart.sh KlipperScreen`.

   Run test list D.

## Test lists for the real printer

What only hardware can show. Run each list after its step.

**A — the branch on today's software**
- SA_HOME: "Selector homed", and no warning in Mainsail.
- SA_SELECT TOOL=0..5 lands on each lane.
- A full SA_LOAD and SA_UNLOAD on one path. The load's blast is the
  `drive_to_sensor` homing move: watch the console and klippy.log for
  "Timer too close" or stepcompress errors.
- SA_SET_MATERIAL on a path, then a Klipper restart: the profile is still
  there (variables.cfg).
- Each touchscreen Autoloader panel opens and shows the six paths. The guide
  opened from Mainsail opens on the touchscreen.

**B — Moonraker**
- Mainsail connects. The autoloader plugin panel shows the paths and its
  buttons work.
- `curl http://192.168.1.214:7125/machine/autoloader/status` answers.
- Update Manager lists every repo without errors.

**C — Klipper + toolchanger**
- Klipper reaches ready, with no "MCU protocol error" and all 8 boards
  connected.
- G28 and a toolchange T0→T1→T0: offsets right. Check the macro migration
  TODO.md names, then QGL.
- SA_HOME: no STOP_ON_ENDSTOP deprecation in Mainsail's warnings.
- A full SA_LOAD / SA_UNLOAD and an SA_PARK, as in A.
- SA_SET_MATERIAL on two paths back to back: both profiles survive a
  restart.

**D — KlipperScreen**
- All 8 Autoloader panels open with data.
- The guide opened from Mainsail opens on the touchscreen.
- A load from the touchscreen shows the post-load action panel.

## Found on the way — not the update's doing

- **`/machine/autoloader/brands` and `/filaments` answer 503 "sa_filament_db
  not available"**, on the Voron itself today. `sa_moonraker.py` looks in
  `~/autoloader/klipperscreen`, but the directory is `KlipperScreen`. Same
  503 before and after the update.
- **SA_HOME reads the selector endstop through QUERY_ENDSTOPS**, which fails
  with "Cannot query endstop - no active tool probe" whenever the toolchanger
  has not detected a mounted tool. Seen in the first run here, before the
  dock probes were modelled: the endstop read failed, and SA_HOME still
  printed "Selector homed".
- `scripts/check_owner_attrs.py` flags `owner._suppress_unload_prompt`
  (`sa_sequences.py:1459`, from 77b2e81). It is an assignment and every read
  uses `getattr(..., False)`, so the checker is wrong, not the code.
