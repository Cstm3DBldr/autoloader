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

From the final full run on 2026-12-02 (`tests/update_compat/results/summary.md`).
It used the Voron's config as copied at 03:22, byte-identical to a fresh
copy taken at 04:17.

### Klipper

Each full run is 54 steps:
- **Read and record:** `SA_STATUS`, `SA_GUIDE` open/page/close, and
  `SA_SET_MATERIAL`, checked both in the status object and in
  variables.cfg.
- **Refusals:** `SA_RESTORE_PROFILE` and `SA_SET_STATE … low` on a path
  that cannot take them.
- **Encoders and settings:** encoder query/watch, `SA_SET_CONFIG`, and
  `SA_SET_DIRECTION` (a persisted write).
- **Motion:** servo engage/disengage, both buzzes, `SA_TEST_ENDSTOP`,
  `SA_HOME`, `SA_SELECT` twice, and a sensor-stopped `drive_to_sensor`
  feed followed by two drive moves.
- **Empty-path declines:** `SA_PARK` / `SA_LOAD` / `SA_FORM_TIP` /
  `SA_RECOVER` / `SA_UNLOAD` on an empty path, each checked for its own
  decline message.
- **Calibrations:** every calibration and sensor test to its first prompt
  and then aborted (servo, buzz check, entry and toolhead sensors, drive,
  encoder, verify-feed, the full selector sweep, Bowden).
- **Sensors:** an entry sensor flipped on and off under the state monitor.
- **save_variables:** the race check.

Any traceback, shutdown or hang fails a step whatever it expected.

| Scenario | Autoloader | Starts | SA_ commands | Steps | STOP_ON_ENDSTOP deprecations | save_variables race |
|---|---|---|---|---|---|---|
| current | printer-dev | ready | 37/37 | 54/54 | 0 | OK (synchronous) |
| current | branch | ready | 37/37 | 54/54 | 0 | OK (synchronous) |
| **target** | printer-dev | ready | 37/37 | 54/54 | **1** | OK (synchronous) |
| **target** | **branch** | ready | 37/37 | **54/54** | **0** | OK (synchronous) |
| target, boards **not** reflashed | branch | ready | 37/37 | 6/6 (smoke) | 0 | — |
| toolchanger 94756df on **current** Klipper | branch | **error**: `__init__() takes 4 positional arguments but 5 were given` | | | | |
| target Klipper with **old** toolchanger a85befe | branch | **error**: `__init__() missing 1 required positional argument: 'param_helper'` | | | | |
| master + toolchanger 94756df | branch | **error**: `__init__() takes from 3 to 4 positional arguments but 5 were given` (HomingViaProbeHelper, tool_probe_endstop.py:29) | | | | |
| master, toolchanger removed | printer-dev | ready | 37/37 | 53/54 | **1** | **LOST** (threaded) |
| master, toolchanger removed | branch | ready | 37/37 | 54/54 | 0 | OK (threaded) |

The deprecation is Klipper's own config warning, the one Mainsail shows:
"Value 'STOP_ON_ENDSTOP=1' in command 'MANUAL_STEPPER' is deprecated."

"LOST" means printer-dev's `_persist_variables` value was missing from
variables.cfg **and** from save_variables' memory afterwards. On master,
`SAVE_VARIABLE` writes from a worker thread. The test holds that thread
for half a second and calls `_persist_variables` from a reactor timer
inside the window, which is how the state monitor calls it.

"Master, toolchanger removed" is the Voron's config without the toolchanger
and everything that needs it: the probe, QGL, bed mesh, the opt-in LED
macros. It exists to answer whether the autoloader itself is ready for
master once klipper-toolchanger catches up. It is.

### Moonraker

- **Current** (v0.9.3-128) and **master** (v0.11.0-10) both start with
  Klippy ready, `sa_moonraker` loaded and no failed components.
- **Every endpoint answers the same on both:**
  - `GET /machine/autoloader/status`;
  - `POST /machine/autoloader/set_material`, read back as PETG on path 2;
  - `POST /machine/autoloader/home`;
  - `/load` and `/unload` on an empty path;
  - 400 for `/load` without a tool;
  - `SA_STATUS` through `/printer/gcode/script`, visible in the gcode store.
- **8/10 checks pass on each.** The other two are `brands` and `filaments`.
  They answer 503 "sa_filament_db not available" on both versions, and on
  the Voron itself today, so they are marked KNOWN (see the end).
- **moonraker-env on master:** rebuilt from the Voron's freeze (pip 20.3.4)
  and updated as the update manager does it. pip went to 25.2 first, then
  the requirements installed cleanly on Python 3.9.

### KlipperScreen

| | KlipperScreen | Autoloader | Panels opened with data | gcode from a panel | Guide follows Mainsail | Autoloader tracebacks |
|---|---|---|---|---|---|---|
| current | v0.4.6-11 | printer-dev | 8/8 | yes | yes, 3.0 s | 0 |
| current | v0.4.6-11 | branch | 8/8 | yes | yes, 3.0 s | 0 |
| **target** | v0.4.7-240 | printer-dev | **5/8**: sa_settings, sa_config, sa_post_load never created | **no**: `'KlippyWebsocket' object has no attribute 'klippy'` | yes, 0.5 s | **25** (`_ws.klippy`) |
| **target** | v0.4.7-240 | **branch** | **8/8** | yes | yes, 2.5 s | **0** |

"With data" means:
- the panel received the autoloader's 61 status fields;
- the six-path table built (`sa_load_unload`);
- the config values loaded (`sa_config`);
- for `sa_main`, all six encoders.

On the current version the branch sends exactly the queries printer-dev
sends, the synchronous ones. Each panel received the same 61 fields, and
the guide followed in the same 3.0 s.

How the add-on ran:
- **Current KlipperScreen:** `post_update.sh` applied our `screen.py` hook,
  and `ks_addons_state.sh` returned 2.
- **Master:** the hook stood aside for upstream's own. `ks_addons_state.sh`
  returned 1 until `enable_addons: True` was set, then 0.
  KlipperScreen logged "Addon loaded: sa_autoloader".
- **KlipperScreen-env on master:** rebuilt from the Voron's freeze (pip
  24.0), then the requirements installed cleanly on 3.9.

### Hook scripts

All 9 pass:
- `ks_addons_state.sh` reads 2 on the current KlipperScreen, 1 on master
  with the flag off, and 0 once it is on.
- `patch_klipperscreen.sh` adds the hook on the current KlipperScreen. It
  is idempotent, `--revert` restores the file byte for byte, and on master
  it stands aside.
- **A `git pull` of KlipperScreen over our patched `screen.py` is
  refused.** After `--revert` the pull fast-forwards, and the copied
  `sa_*` files do not block it.

### MCU dictionaries

Built from source:
- **As flashed on the Voron** (v0.13.0-231, -253, -328): 106 commands
  each.
- **Reflashed to `b13ae529a`:** 114 commands.
- **Reflashed to master:** 118 commands.

The flashed builds match the printer's klippy.log exactly (137 messages
for the Manta, 136 for the G0B1 boards, counting Klipper's two built-in
ones). `b13ae529a` started on the 106-command dictionaries. Its config
recorded no MCU-code deprecation, so it found every command it uses in
the old firmware.

## Not proven here — needs the machine

Batch mode runs the host only, so nothing here proves anything about:

- **Real-time behaviour.** No board answers, and nothing is timed against a
  real MCU clock. "Timer too close", CAN load and the MMB board's missing
  slack only show up on the printer. That includes whether the
  `drive_to_sensor` sync matters in practice: baseline and branch both run
  clean here. In both, the drive stepper's clock reads level with the
  toolhead's after the homing move, on every Klipper version. The fix
  follows upstream's own change and costs nothing; this test cannot show
  the fault it guards against.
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
   on the current versions: Klipper 54/54, all 8 touchscreen panels, the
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

## On the printer — 2026-12-02

Done in the order above, the same morning. Nothing on the printer was printing.
Before anything changed, backups went to `~/printer-backups/*2026-12-02-081944*`
and the PC's `printer-backups\`: the config tarball, the Moonraker DB, every
repo's commit, and each env's `pip freeze`.

| Step | What changed | Measured |
|---|---|---|
| A autoloader | printer-dev = this branch (912b618) | Klipper ready, no warnings. `SA_STATUS`. A persisted write left variables.cfg byte-identical. The guide opened from outside showed on the touchscreen within 0.1s |
| B Moonraker | v0.9.3-128 → v0.11.0-11 `73e8d79` (one lint commit past the tested `6a40067`), via Update Manager | `sa_moonraker` loaded, no failed components. `/machine/autoloader/status` 200. Update Manager lists every repo with no warnings. Mainsail connects, and the autoloader panel shows all six paths |
| C Klipper + toolchanger | `938300f3` → `b13ae529a` (fast-forward on `master`), `a85befe` → `94756df`, one restart | Ready, no config warnings. All 8 boards connected on their current firmware (no reflash). T0 detected at connect |
| D KlipperScreen | `patch_klipperscreen.sh --revert`; `pip install -r` (no `-U`: only sdbus 0.14.3 and websocket-client 1.9.0 moved); fast-forward to `7aeb1d46`; `enable_addons` set; `post_update.sh` | `ks_addons_state.sh` → 0, and "Addon loaded: sa_autoloader". On the real 800x480 screen the test driver opened **8/8** panels with data, the guide followed in 2.5s, 0 tracebacks |

**The toolchanger migration this needed** (printer config; recorded in
CLAUDE.md, One-Time Manual Edits). 94756df applies tool offsets through its
own gcode transform, so:
- `_APPLY_ACTIVE_TOOL_GCODE_OFFSETS` became a no-op. It would have applied
  every offset twice.
- `_ADJUST_Z_HOME_FOR_TOOL_OFFSET` now shifts the homed Z by the Tap probe's
  `z_offset` and calls `ADJUST_Z_AFTER_TOOL_NOZZLE_HOME`.
- `TOOL_ALIGN_*` use docking mode.

Upstream's own example drops the probe `z_offset` shift entirely. That is
wrong for a Tap printer: Klipper reads the virtual endstop's position once,
at startup, as 0.

**Z offset** (TODO.md). T0's Tap `z_offset` moved to the SAVE_CONFIG block, and
`Z_OFFSET_APPLY_PROBE` is overridden. -1.125 → -1.225 went in through
Mainsail's own path: a baby-step, `Z_OFFSET_APPLY_PROBE`, `SAVE_CONFIG`.

**Motion, measured:**
- `G28` works.
- `PROBE` at the homing point estimates bed contact at **-0.0025mm**. The log
  shows the homed Z shifted by exactly the probe `z_offset`, the same
  arithmetic as the pre-update macro.
- QGL converged: 0.0075 range against a 0.008 tolerance, on the second retry.
- T1, T2, T3, T4, T5, T0 from bed center. After every change,
  toolhead − gcode position equals that tool's offsets plus the baby-step,
  exactly. A +0.050 baby-step survived all six changes.
- `SA_HOME` homed with no `STOP_ON_ENDSTOP` warning. `SA_SELECT` landed on all
  six lanes at 24.69mm pitch.
- CAN rx/tx errors and retries are 0 on all eight boards. No Timer too close,
  no stepcompress errors.

**Found on the printer.** 94756df clears the tool transform on ANY gcode error
(TODO.md); `RESUME` now guards against it. `install.sh` wrote `enable_addons`
where KlipperScreen drops it whenever the conf has no `[main]` of its own. Fixed
in 6293ebb with `scripts/ks_addons_flag.py`.

**The rest, the same evening** (after a Klipper `RESTART` discarded the
staged T1 test value: T1 back at 0.365, nothing pending):
- `SA_ENGAGE` went to 100°, `SA_DISENGAGE` to 10°.
- `SA_UNLOAD TOOL=0`:
  - formed the tip at 165°C;
  - blast-retracted 1441mm at 160mm/s;
  - parked 5.0mm before the encoder.
- `SA_PARK TOOL=0` fed forward and parked at the same 5.0mm.
- `SA_LOAD TOOL=0`:
  - the blast (the `drive_to_sensor` move) stopped at the extruder sensor
    after 1501.5mm, against 1509.8 calibrated;
  - the sync feed reached the toolhead sensor in 50mm;
  - fill + purge, with the encoder at 94%;
  - then the clean-and-park.
- **Mouse Ear (Bambu Studio, all six tools) printed to completion.**
  - 12 tool changes, each ready again within 40s.
  - T2's Z offset was live while it printed: toolhead − gcode Z = +0.44,
    which is 0.4175 plus the bed mesh.
- **Paused on T2 at Z 7.2, then a refused command (`G1 X9999`).** The
  toolchanger went `uninitialized` with no tool. `RESUME` printed its
  re-detect line, found T2 by its probe, and the print went on at the same
  +0.44.
- No Timer too close. CAN rx/tx errors and retries 0 on all eight boards.

**Found doing it:**
- **A load in a pause docks the print's tool.** The T2 load inside that pause
  purged, cleaned, then swapped to T0, because `_restore_state` always ended
  with `T0`. It also heated T2 from the print's 220 to its 205 profile. T2
  was remounted by hand for the resume. Fixed in 85abd99, untested.
- **Z creep.** Each operation lifted 2mm from where the last stopped. Fixed
  in 85abd99, untested.
- **Bambu's spiral Z-hop is skipped.** `G17` / `G3` are unknown, because
  there is no `[gcode_arcs]` on this printer. Two per Mouse Ear, 8 in the
  logs. Not the update's doing.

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
