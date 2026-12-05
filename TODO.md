# TODO

Open work, and what proves each item done.

**If a check already catches it, the check is the tracker — not this file.**
`scripts/check_drift.py` goes green on its own when those items are fixed, so
they are listed here for visibility only and need no edit when they close.
Anything nothing checks needs a line here, and needs removing by hand.

---

## Blocked on hardware

The rebuild is done and measured — see `docs/SYSTEMS_TEST_2026-09-10.md`.
Ceilings went from 50–175 (3.5x spread) to 200–215 (1.075x), and the shared
speed from 40 to 160mm/s. Both diagnosed faults were real and both fixes held.

- [ ] **Two advice fixes are in `main` but have never printed on the machine.**
      Both landed in 4e48d38, whose message describes only the HTML deletion
      they rode along with — recorded here because a commit message nobody
      re-reads is not a record.
      `SA_VERIFY_FEED` now names SCALE rather than a sampling ceiling below
      ~4 samples per encoder state. The arithmetic is verified (the threshold
      lands on 235mm/s, exactly the boundary CLAUDE.md documents) and the
      branch parses, but it has not EXECUTED: it fires only inside a failure
      the machine has to actually be in. (The second fix, the shear warning,
      went with cold shear on 2026-10-09.)
      *Done when:* a short `SA_VERIFY_FEED` pass prints the scale verdict.

- [ ] **`drive_rotation_distance` unchanged at 5.6911** through the rebuild,
      and the verify's ruler read 198.0 against a commanded 200.0.
      *Done when:* the same check on two more paths says whether that 1% is
      the drive (one fix) or per-path scatter (nothing to fix).

## Confirmed bugs, not yet fixed

- [ ] **Mainsail's Z-offset Save -- FIXED on the printer 2026-12-02, waiting
      on a print.** Every print needed a +0.10-0.15 baby-step. The Save wrote
      `[tool_probe_endstop] z_offset`, which nothing reads; the first layer
      comes from T0's Tap `z_offset` (PRINT_START homes Z with T0).
      **Done (printer config; CLAUDE.md, One-Time Manual Edits):**
      - T0's `z_offset` moved into the SAVE_CONFIG block, and the dead entry
        is gone.
      - A `Z_OFFSET_APPLY_PROBE` override sends a T0 baby-step to T0's Tap
        offset and any other tool's to its `gcode_z_offset`.
      - **-1.125 -> -1.225 went in through the Save path itself**:
        `SET_GCODE_OFFSET Z_ADJUST=0.100`, `Z_OFFSET_APPLY_PROBE`,
        `SAVE_CONFIG`. The restart read -1.225 live.
      - With T1 mounted, a +0.050 Save staged `[tool T1] gcode_z_offset`
        0.365 -> 0.415, and nothing else. That was a test, never saved.
      - A probe at the homing point read -0.0025mm, so the frame and the
        offset agree.

      The bulge when a color returns is not settled. It may be the
      pause/resume path, since the first T0 return in that print followed a
      paused T1 load. Test with a two-color print and no pause.
      *Done when:* the next print needs no baby-step, and the two-color print
      says whether the bulge is a tool's `gcode_z_offset`.

      **2026-12-04 Mouse Ear, first layer by T0 at -1.225:** "still a little
      smooshed to the plate", with elephant's foot (Mike). That means the
      nozzle is still a bit low, so -1.225 is closer but not there. Next
      print: baby-step T0 up during the first layer until it looks right
      (likely +0.025 to +0.05), then Save. The Save now writes T0's Tap
      `z_offset`. T0 is the Z reference every other tool's offset sits on,
      so settle it before the full calibration below.

- [ ] **A complete tool offset calibration, Z and X/Y, every tool. Not
      started.** Mike, 2026-12-04, after the 3-tool Mouse Ear: "i think we
      still have z off set issue for the tools, we should do a complete tool
      z offset and x/y calibration. not right now but log it".
      What is there to do it with (printer config, not this repo):
      - `Toolchanger/calibrate-offsets.cfg`: `[tools_calibrate]` on
        `^PF2` (5 samples, median, 0.05 tolerance), and the macros
        `CALIBRATE_TOOL_OFFSETS`, `CALIBRATE_NOZZLE_PROBE_OFFSET` and
        `CALIBRATE_MOVE_OVER_PROBE`. Its `probe:` / `trigger_to_bottom_z`
        lines are commented out.
      - The live offsets are in printer.cfg's SAVE_CONFIG block (T1
        X0.575 Y-1.481 Z0.365, T2 X0.906 Y-0.763 Z0.4175, ...). Each
        `Tool-Heads/TN.cfg` keeps older values commented beside them. T0 is
        the reference at 0/0/0, and its Z is its Tap `z_offset` (-1.225).
      - Related, not settled: the T1/T3 gap-then-bulge (the Mouse Ear item
        below) and the bulge when a color returns (the item above).
      - **What the 2026-12-04 Mouse Ear showed (T5, T0, T1, T0; Mike: "the
        best sample yet"):**
        - T0 and T5 almost perfect.
        - X/Y between T0 and T1 is off.
        - T0 -> T1: no mushroom.
        - T1 -> T0: T0 mushrooms onto the top of T1.
        That is what a T1 `gcode_z_offset` that is too large gives. T1 lays
        its layers a little high, so its top ends up above where the gcode
        thinks it is, and T0 comes back at the gcode height, into it. The
        T5 -> T0 boundary was fine, so it is T1's offset, not T0's return.
        The calibration should settle it. Do not adjust T1's offset by hand
        first.
      - **Review of the existing calibration, 2026-12-04 (read, not run):**
        a single command already exists, `CALIBRATE_TOOL_OFFSETS`. It homes,
        runs QGL, finds the sensor with T0, then measures T1-T5 and runs
        SAVE_CONFIG. The measuring code is sound: klipper-toolchanger's
        `tools_calibrate.py` takes 5 samples per axis, uses the median and
        has a 0.05mm tolerance. The macro around it has problems:
        1. **It probes a cooling nozzle, not one held at 150C.** Its
           `M109 S150` is undone by `_CLEAN_NOZZLE`, which turns the heater
           off and waits on the pad until the nozzle is under 120. Each tool
           is probed while it cools, starting at a different temperature.
        2. **Nothing checks for drift:** the sensor is located once, with T0,
           at the start. Measuring T0 again at the end would show whether
           the frame, the bed or the sensor moved during the run. The bed
           temperature is not set, so a run after a print measures a
           cooling bed.
        3. **One bad sample aborts the run and leaves half of it applied.**
           There are no retries (`samples_tolerance_retries` is 0). Tools
           already measured have their new offsets applied live and staged,
           but the closing SAVE_CONFIG never runs. A later Save (Mainsail's
           Z-offset Save is one) would then write them.
        4. **It saves blindly.** There is no old -> new table and no sanity
           limit, and the SAVE_CONFIG restart comes straight after.
        5. **Each tool is measured on one pickup only,** so how well a tool
           reseats is never measured. The old values left commented in each
           `TN.cfg` vary most for T1: X 0.48 to -0.08, Y -0.92 to -1.55
           (dates unknown, possibly before a rebuild). T1 is also the tool
           whose X/Y Mike sees as off.
        6. **T0's own Z, the first layer, is outside it.**
           `CALIBRATE_NOZZLE_PROBE_OFFSET` could cover it, but its `probe:`
           and `trigger_to_bottom_z` are commented out. The baby-step and
           Save stay the way to set it.
        **Proposed:** rewrite `CALIBRATE_TOOL_OFFSETS` in place, through
        `printer_edits.py` like CANCEL_PRINT:
        - hold each nozzle at 150 through cleaning and probing;
        - set the bed temperature (BED=, default the print's 60);
        - measure T0 again at the end and report the drift;
        - add `samples_tolerance_retries: 3`;
        - stage nothing until every tool has passed;
        - print an old -> new table, and save only when the drift is small
          and no tool moved more than a limit;
        - `REPEAT=2` picks each tool up twice and reports the spread.
        About 20 minutes for six tools, double with REPEAT=2.
      - **WRITTEN 2026-12-04 (Mike: "yes write it, we'll run it later").
        NOT installed on the printer.** Mike left the machine for the day
        ("dont run any motion commands"), so nothing touched it. The text is
        `CAL_NEW` / `CAL_RETRY_NEW` in `tests/update_compat/lib/printer_edits.py`:
        the same command name, plus `_TOC_STATE/_RESET/_STEP/_RECORD/_FINISH`
        and `samples_tolerance_retries: 3`. `printer_edits.apply()` now
        checks every edit before writing anything, and backs a file up
        once, not once per edit (two edits to one file used to leave a
        backup that already held the first edit).
        **Proven without the printer:**
        - `tests/test_calibrate_tool_offsets.py`, in the printer's own
          Python and Jinja (read-only, no Klipper contact): 12 checks.
          Sequence, held temperature, the table, each refusal, and a stop
          part way staging nothing. Three broken copies are each caught.
        - The emulator (`sim:tool_offsets*`), which now models the
          calibration pin (`SIM_NOZZLE`, `SIM_CALPIN`). Real Klipper and the
          real toolchanger run the whole command. It recovers the nozzle
          offsets it was given to within a motor step. The order is right,
          every tool is brushed with crash detection off, nothing goes below
          Z25 except over the pin, and the heaters are off at the end. A
          drifting pin is refused. A stop at T3 stages nothing, while the
          old macro, given the same failure, left T1 and T2 staged.
        **To run it:** `python3 ~/autoloader/tests/update_compat/lib/printer_edits.py ~/printer_data/config`
        (backs up first), RESTART, then `CALIBRATE_TOOL_OFFSETS SAVE=0`
        once to read the table, then the real run. Clear the bed.
      - **INSTALLED 2026-12-04 23:25, first run `SAVE=0` 23:26 (Mike: "install
        it and run SAVE=0").** Pre-edit file:
        `calibrate-offsets.cfg.2026-12-04-232556.bkp`. Stopped at step 5 of
        7, T4, on "Probe samples exceed samples_tolerance". **Nothing was
        staged** and T1's live offsets were unchanged (checked after), so the
        stop worked as designed.
        - **QGL took 6 of its 8 retries** (range 0.4575, 0.0825, 0.0125,
          0.010, 0.010, 0.0375, then 0.0075). The bed had only been switched
          on, and the gantry was leveled while it warmed from 26C; the
          M190 and the soak came after. **Fixed in the repo the same
          evening:** the bed now reaches temperature and soaks before
          G28/G32. This is `CAL_BED_FIRST` in printer_edits.py, plus an
          upgrade edit for the copy already on the printer. The new render
          test `test_bed_is_hot_and_soaked_before_leveling` catches the
          first version.
        - **T1-T3 measured (mm), against the saved values:**

          | tool | X | Y | Z |
          |---|---|---|---|
          | T1 saved | +0.5750 | -1.4813 | +0.3650 |
          | T1 now | +0.5312 | -1.3062 | +0.2425 |
          | T2 saved | +0.9062 | -0.7625 | +0.4175 |
          | T2 now | +0.8750 | -0.7188 | +0.4125 |
          | T3 saved | +0.3687 | -0.4625 | +0.0700 |
          | T3 now | +0.3438 | -0.4313 | +0.0125 |

          - **T1 is what Mike saw in the print:** Z 0.12 lower and Y
            0.175 more.
          - T2 and T3 share an X -0.03 / Y +0.03-0.04 shift, which
            suggests T0, the reference, has moved by about that much.
        - **T4 creeps under repeated touches.** On the -Y face the contact
          moved about +0.025mm per touch (336.72 to 336.87), so every
          5-touch set spread more than 0.05, through all 3 retries. Its -X
          face crept too: 227.4375 to 227.55, passing on a retry. Its +X
          face was steady. T2 and T3 creep a little on the same faces, but
          inside the tolerance; T0 and T1 are steady.
          - Each push in +X/+Y needs a little more travel, as if T4 gives
            way under it: a nozzle or hotend not tight, T4 not seated
            firmly on the shuttle, or plastic on the tip being squashed.
          - In one set the creep went back to 336.72 after the retry move,
            which points to something elastic rather than plastic.
          - **Needs a look at T4 before the next run.**
        - Left the machine homed, T4 mounted, every heater off, Z lifted to
          27 clear of the pin.
      - **Second run, 2026-12-05 00:07, `TOOLS=4,5 SAVE=0`**, after Mike
        adjusted T4's toolhead attachment (its nozzle was tight). It ran to
        the end and stopped at the drift check: "T0 drifted 0.0437mm (limit
        0.030)", NOTHING SAVED, heaters off.
        - **The bed-first order worked on the machine:** soak 300s, then QGL
          passed on retry 3 at 0.005. It took 6 retries the night before.
        - **T4 after the adjustment:** X+0.9500 Y-1.2375 Z+0.0925. The saved
          values are X+0.8625 Y-1.4688 Z+0.2500. Raw touches against the
          night before: the nozzle moved about +0.19 in Y and is 0.075
          higher.
        - **T5:** X+1.0375 Y-0.6875 Z-0.0575, within 0.06 of its saved
          values. It printed well.
        - **The creep is at the calibration pin, not T4.** In T0's closing
          check, the pin's -X face went 226.525 to 226.700 over 15 touches,
          rising each time. Its +X face held at 233.70-233.725. Every tool
          shows this on the -X face (T0, T4, T5; T2 and T3 the night
          before), and retries add touches. That face is what made T0 read
          0.044 X of "drift". **Check the pin for plastic, especially its
          -X side, and that its mount is tight, before the next run.**
          Until then, X measurements carry about +-0.05.
        - **Mike asked whether to adjust T0 to match.** Every other nozzle
          sits -X and +Y of T0 (X +0.34..+1.04, Y -0.43..-1.31), so T0 is
          the outlier. In Z the others range from 0.06 above T0 to 0.41
          below it.
          - Moving T0's nozzle about 0.7 -X, 0.87 +Y and 0.18 down would put
            it in the middle of the group. Every tool would then be within
            +-0.35 X, +-0.44 Y and +-0.24 Z, against 1.04 / 1.31 / 0.41
            today. That is one adjustment instead of five.
          - The first layer should hold, because Tap homes with T0's own
            nozzle, but a print has to confirm it.
          - Offsets do not need to be near zero for print quality; stale
            ones were the problem.
          - Any mechanical change means a full run afterwards.
      - **Third run, 2026-12-05 00:47, full `SAVE=0`**, after Mike adjusted
        T0-T5. QGL started 1.0 out of level (the gantry was handled with the
        motors off) and passed on retry 2. It **stopped at T5** on the
        pin's Y- face. Nothing staged, heaters off, Z lifted to 27.
        - **The -X face creep is gone:** spread 0.0375-0.05 for every tool,
          where it reached 0.175 before.
        - **New: T3's and T5's Y- touches jump around** rather than creep.
          T5 flips between ~337.60 and ~337.76; T3 spread 0.24. Every other
          tool is under 0.04 on that face. That points to something soft
          on the back side of those two nozzles: a string, ooze or a sock
          edge.
        - **Offsets now (before):**
          - T1 +0.513 -1.506 +0.470 (+0.531 -1.306 +0.243)
          - T2 +0.913 -0.806 +0.255 (+0.875 -0.719 +0.413)
          - T3 +0.263 -0.463 +0.018 (+0.344 -0.431 +0.013)
          - T4 +0.869 -1.325 +0.128 (+0.950 -1.238 +0.093)
          - T5 failed (-0.058 in Z before)
          The spread did not shrink, and T1 is worse. The pin, read in the
          carriage's own X/Y, puts T0's nozzle about 0.17 toward -Y, where
          centering wanted about 0.87 toward +Y. On T4 and T0, the
          attachment adjustment moves the nozzle up and toward -Y together.
        - **The pin top in a T0-homed frame read 7.8575, against 8.0425 on
          12-04.** Either the pin moved, or T0's adjustment changed where its
          Tap triggers. If it was Tap, T0's first layer now prints about
          0.18 higher. Asked Mike; watch the next first layer.
        - **Recommended:** stop adjusting mechanically, look at T3 and T5's
          nozzles, then run SAVE=0, then the real run.
        - **CORRECTION, from the fourth run:** pin Z cannot be compared
          across runs homed with different tools. Homing sets Z with the
          mounted tool plus its saved offset. Run 4 homed with T5 and read
          8.067. The "T0 first layer 0.18 higher" was not evidence.
      - **Fourth run, 2026-12-05 01:23, full `SAVE=0`, nothing changed
        (Mike: "is it more consistent now?"). No.** QGL passed on retry 1
        (0.030 -> 0.0075). **Stopped at T1** on the Y- face. Nothing staged,
        heaters off, Z lifted to 27.5.
        - **The pin walks in +Y.** Its Y center as T0 reads it, per run:
          341.769, 341.794, 341.963, 342.181. That is +0.22 between runs 3
          and 4 with nothing changed, against 0.025 between runs 1 and 2.
          X stays within 0.04 (230.144-230.188).
        - Within run 4, T0's Y- face stepped 338.538 -> 338.688 between
          two touches. T1's Y- face walked 336.94 -> 337.25 over 11
          touches. Its other faces were steady (X- 0.04, X+ 0.012, Z
          0.003).
        - T0's apparent Y diameter went 7.19 (run 2) -> 6.96 (run 4).
        - **Revised the same night: more likely the TOOLS are not fully
          seated, not the pin.** Mike: the backplate's two angled M3 screws,
          screwed out too far, lift the tool off the shuttle. The face data
          alone cannot tell the two apart, but three things fit a tool
          shifting on its seat better than a pin:
          - The creep starts over at every pickup: each tool's first touch
            is back at the low value.
          - It keeps building across retries when there is no pickup in
            between: T0's check went +0.175 over 15 touches.
          - T5's Y- touches flipped between two values 0.15 apart, the way
            a tool rocks between two resting positions.
        - T0 was hand-mounted for run 3 and machine-picked for run 4,
          which can explain its 0.22 Y.
        - **Next:** Mike seats every tool fully, no lift and no wobble,
          then `CALIBRATE_TOOL_OFFSETS REPEAT=2 SAVE=0`. Clean touches and a
          small pickup-to-pickup spread mean the seats were the cause. Creep
          on fully seated tools points back at the pin.
        - **SETTLED by the fifth run, 2026-12-05 01:50: `TOOLS=1,5 TEMP=40
          SAVE=0`, cold nozzles, every nozzle brass-brushed by Mike first.**
          Every face of T0, T1 and T5 repeated within 0-0.0125 (one or two
          motor steps), with no retries anywhere. The T0 check, after a
          dock and re-pickup, read X+0.0125 Y0 Z-0.005. Every check passed.
          - The same tools crept up to 0.31 when hot, so **the creep was
            heat or plastic on the nozzles, not the seats or the pin**.
            Brushing and going cold happened together, so this run cannot
            tell which.
          - T1 cold, against run 3 hot: X +0.0125, Y +0.0375, Z -0.0175.
            Relative offsets barely move with temperature on these
            identical hotends.
          - T1 +0.525 -1.4688 +0.4525; T5 +1.0813 -0.7625 -0.005.
          - The bed was off for the measurements. Mike lifted T1 off the
            shuttle during the soak, which tripped crash detection, and its
            handler (M84 + TURN_OFF_HEATERS, Toolchanger/tool_detection.cfg)
            runs from a timer alongside the macro. Crash detection staying
            armed after a tool change is this printer's normal state
            (toolchanger.cfg arms it on every change), not a macro bug.
          - **Still to fix in the macro:** refuse `TEMP` below 40.
            TEMPERATURE_WAIT's MAXIMUM is TEMP+2, so a target below the
            nozzle's resting temperature would wait forever. DONE below.
      - **SAVED 2026-12-05 02:45: `CALIBRATE_TOOL_OFFSETS TEMP=40 REPEAT=2`
        (Mike: "run it").** It ran all 13 measurements and every check
        passed.
        - T0 drift: X-0.006 Y-0.006 after pass 1, X-0.006 Y+0.025 after
          pass 2.
        - Pickup-to-pickup spread was at most 0.019, except T3 X at 0.0375.
          T3's pass 2 needed the run's only other retry: its -X face crept
          +0.11 cold, so the creep is reduced but not gone.
        - Saved, with Klipper's backup `printer-20261205_024520.cfg`:

          | tool | X | Y | Z | was |
          |---|---|---|---|---|
          | T1 | +0.503125 | -1.459375 | +0.453750 | +0.575 / -1.481 / +0.365 |
          | T2 | +0.943750 | -0.825000 | +0.261250 | +0.906 / -0.763 / +0.418 |
          | T3 | +0.312500 | -0.534375 | +0.017500 | +0.369 / -0.463 / +0.070 |
          | T4 | +0.918750 | -1.446875 | +0.130000 | +0.863 / -1.469 / +0.250 |
          | T5 | +1.068750 | -0.753125 | -0.010000 | +1.094 / -0.675 / -0.025 |

        - **The save shut the Manta down.** SAVE_CONFIG came milliseconds
          after TURN_OFF_HEATERS. That only sets targets, and each heater
          sends its 0 on its next tick. The host restarted first, and the
          board, still driving the bed at 60C with no host, shut itself
          down: "Can not update MCU 'mcu' config as it is shutdown". The
          save itself had already completed.
          - Recovered with FIRMWARE_RESTART; the new offsets loaded.
          - **Fixed:** `G4 P3000` + `M400` before SAVE_CONFIG (CAL_SAVE_NEW,
            plus an upgrade edit). The render test now requires 2s or more
            of real time between heaters off and the save. The no-pause
            version is caught.
        - **`TEMP` below 40 now refused** (CAL_TEMP_NEW, plus an upgrade
          edit).
        - A marker for one of those upgrade edits first spanned a line
          break, so apply() would have refused on every printer, with
          nothing written. A new test checks every edit's marker is in its
          own new text and not its old one.
        - **Still to do:** a print with the new offsets, watching
          T1 -> T0 (the mushroom), T0/T1 X/Y, and T0's first layer. Then
          decide whether TEMP=40 becomes the default.
        - **The adjust screws, from the shuttle STL (DragonBurner.stl):**
          the bores are at X +-17.4 (34.8 apart), axes 30 degrees from
          horizontal. M3 x 0.5: per turn the tip moves 0.25 vertical and
          0.43 horizontal.
      *Done when:* every tool has been calibrated in one session and the
      values saved, then a multi-tool print shows each tool's first layer and
      its boundaries without a baby-step.

- [ ] **UPDATED on the printer 2026-12-02. Motion tests DONE the same
      evening; only the paused-load fix (85abd99) still wants its print.**
      Versions now:
      - Klipper `b13ae529a`, pinned. It is behind master on purpose, so
        **never take Update Manager's Klipper update.**
      - toolchanger `94756df`.
      - Moonraker v0.11.0-11.
      - KlipperScreen v0.4.7-240 `7aeb1d46`.

      Printer config migrated: see CLAUDE.md, One-Time Manual Edits.
      Measured on the machine, under "On the printer" in
      docs/UPDATE_TEST.md:
      - No warnings, and all 8 boards connected on their old firmware.
      - 8/8 touchscreen panels open, and the guide follows Mainsail.
      - G28, then a probe at the homing point reading -0.0025mm.
      - QGL.
      - T1-T5-T0 changes with every offset exact, and the baby-step kept
        across each one.
      - SA_HOME with no deprecation warning, and SA_SELECT on all six lanes.
      - CAN error counters at zero, with no Timer too close.

      **Evening, after Mike returned:**
      - SA_ENGAGE / SA_DISENGAGE.
      - SA_UNLOAD, SA_PARK and SA_LOAD on path 0. The load's blast is the
        `drive_to_sensor` move: 1501.5mm at 160mm/s, with no Timer too
        close.
      - Mouse Ear printed to completion: all six tools, 12 changes.
      - Paused on T2, with a refused command, a load, then RESUME, on the
        right offsets.

      **Left:** prove 85abd99 in a pause, which needs the bed cleared:
      - a load on the paused tool keeps it mounted, at the print's
        temperature;
      - a load on another path remounts the paused tool.

      **Attempt 2026-12-04, did not run.** The watcher
      (`scratchpad test4_pause_load.py`) was armed at 01:19:03, during the
      Mouse Ear's last change (T1 -> T0 at 01:18:54). T0 printed to the end,
      so there was no second tool left to pause on. Next time, start the
      watcher BEFORE the print starts. It waits 40 minutes for one.

      Before the update:
      Klipper v0.13.0-411 (426 behind), Moonraker v0.9.3-128 (66),
      klipper-toolchanger a85befe (40), KlipperScreen v0.4.6-11 (357).
      KlipperScreen backed up first: `~/printer-backups/` and the PC's
      `Claude Project Files\printer-backups\`.
      - **Do not press "Update all".** Klipper master stops the printer
        starting: klipper-toolchanger calls `probe.HomingViaProbeHelper`
        with 3 args where master needs 4, and master renamed
        `ProbeSessionHelper` -> `SampleAveragingHelper` (verified with git
        grep). No toolchanger release supports master yet; the newest Klipper
        that fits is b13ae529a, with the toolchanger at 94756df and the
        tool-offset macros migrated (homing.cfg `SET_GCODE_OFFSET`,
        `_ADJUST_Z_HOME_FOR_TOOL_OFFSET`, `_APPLY_ACTIVE_TOOL_GCODE_OFFSETS`).
      - **KlipperScreen master kills every autoloader panel:** `_ws.klippy`
        is renamed `_ws.api` (17 calls in our panels) and `screen.apiclient`
        is gone (11 one-shot queries, all inside try blocks, so they fail
        silently). Fix the panels to work on both, then revert our screen.py
        hook, set `enable_addons: True` under `[main]`, update.
      - **Moonraker is safe**, and its new BambuStudio parser is what the
        material check wants.
      - **Past Klipper 332fbf23** save_variables writes from a thread, and
        `_persist_variables` writing variables.cfg directly could race it --
        fix before ever going to master. `STOP_ON_ENDSTOP=1` becomes a
        deprecation warning there (`=home` is rejected by today's Klipper).
      **Run off the printer 2026-12-02 -- see [docs/UPDATE_TEST.md](docs/UPDATE_TEST.md)**
      (harness: `tests/update_compat/`, branch `update-test`). The branch fixes
      all of the above and passes on the current versions and on the target.
      The runs settled the order:
      - **Autoloader branch first**, on today's software.
      - **Moonraker next.** Master installs and runs on the Voron's Python 3.9.
      - **Klipper `b13ae529a` and toolchanger `94756df` together**, with
        one restart. Either alone does not start, and no reflash is needed.
      - **KlipperScreen by hand** (it has no Update Manager entry):
        `patch_klipperscreen.sh --revert` first, because git refuses the
        pull while our patch is in screen.py.

      The report lists what only the machine can show, with a test list for
      each step.
      *Done when:* all four are current or deliberately pinned (done), and the
      autoloader passes its load/unload/park/home/guide tests on them (home and
      guide pass; load, unload and park passed 2026-12-02 evening on path 0:
      unload blast 1441mm at 160mm/s, load blast stopped at the extruder
      sensor after 1501.5mm against 1509.8 calibrated, no Timer too close,
      0 CAN errors).

- [ ] **The new toolchanger forgets the mounted tool's offsets after ANY gcode
      error.** In 94756df, `gcode:command_error` sets the toolchanger to
      `uninitialized` and clears the transform that applies the tool's X/Y/Z
      offset. Reproduced 2026-12-02: a `G1 X10` while unhomed did it.
      The old version cleared the tool too, but the offsets lived in
      `homing_origin` and survived.
      - **During a pause** that meant a refused command (a load that
        declines, a typo) resumed the print without the offsets. Up to
        1.1mm in X and 0.47mm in Z on this machine. `RESUME` now
        re-initializes first, and refuses with no tool. **Seen working in
        a real paused print 2026-12-02:** paused on T2, `G1 X9999` left the
        toolchanger uninitialized, RESUME re-detected T2 and the print
        went on at T2's Z offset (toolhead − gcode Z +0.44 before and
        after).
      - **Between prints** it still applies. After any error, moves on a
        non-T0 tool are off by its offsets until the next T command or
        `INITIALIZE_TOOLCHANGER`.
      - **Prints are safe:** PRINT_START initializes, and an error
        mid-print ends the print.

      *Done when:* a paused print with a refused command resumes on the right
      offsets (done), and nothing between prints moves on a stale tool. That
      second part waits until upstream keeps the transform through errors.

- [ ] **Mouse Ear 2026-12-02 evening, as Mike saw it.**
      - **T5:** only wispy strings.
      - **T1 and T3:** a gap or thin start where they meet T0's top.
      - **All tools:** strings everywhere; nozzles go into the dock dirty.

      From klippy.log Stats, per tool window (`scratchpad print_stats.py`):
      - **Motor commands were normal for T5:** its board's traffic matched
        every tool, about 720 B/s.
      - **T5 melted much less.** Heater power printing minus parked at 220:
        T0-T4 +0.11 to +0.12, T5 only +0.07. Extruder config is
        identical on all six, so this is physical: nozzle, gear grip or
        drag.
      - **The encoder record is gone.** The 18:52 restart reset its counts.

      From the gcode:
      - The outgoing tool stays at 220. Bambu emits
        `M104 T<old> S220 N0 W` after each change.
      - It retracts only ~1mm before docking.
      - It primes ~1mm plus ~24mm on the tower after pickup.

      Two more things:
      - **`SA_CLEAN_NOZZLE` wipes at the current Z** (load_park_z, 50).
        Answered 2026-12-03: that is right. The brush is on the gantry and
        moves with the toolhead in Z, so it meets the nozzle at any height
        (Mike). `_CLEAN_NOZZLE`'s Z10 is only a travel height.
      - **The T1 and T3 boundaries fit a gcode_z_offset that is too large:**
        a gap when the tool starts, and a bulge when T0 returns (this
        morning's report). The update did not change the offsets, and the
        old and new toolchangers compute the same Z.

      **Flow test, 2026-12-03 (`scratchpad flow_test.py`):** heat to 220
      at X175 Y10 Z50, extrude 50mm at 2mm/s, 50 at 4, 40 at 6, and read
      the path's encoder. Fraction of the commanded length the encoder saw:

      | tool | 4.8 mm3/s | 9.6 | 14.4 |
      |---|---|---|---|
      | T0 | 0.946 | 0.985 | 0.990 |
      | T1 | 0.977 | 0.958 | 0.982 |
      | T2 | 0.942 | 0.981 | 0.938 |
      | T3 | 0.967 | 0.986 | 0.991 |
      | T4 | 0.969 | 1.008 | 0.969 |
      | **T5** | 0.940 | **0.882** | **0.240** |

      - T5 alone loses grip as flow rises. At 14.4mm3/s it moved under a
        quarter of what it was told. That is the wispy section.
      - T1 and T3 extrude normally, so their boundaries are not a flow
        problem. Offset, or the start-of-use state of the nozzle.
      - The first pass reads ~0.95 on every tool: slack in the Bowden taken up.
      - **The encoder is not the limit.** Mike: the blast reads correctly at
        160mm/s, but there the feed motor pushes right at the encoder. When
        printing, the extruder PULLS ~1.4m of path: spool, entry, gear
        area, encoder wheel, tube. Mike says T5's tension has plenty of
        grip. So the suspect is drag somewhere upstream on top of the
        nozzle's back-pressure.
      - T5's config matches T0's line for line (current, rotation_distance,
        microsteps, sensor), and its Bowden is the shortest (1359mm). So the
        cause is physical.
      - **Next, split it (Mike: motion tests tomorrow):**
        1. Spool turns freely? Pull ~150mm of slack off T5's spool, then
           rerun `flow_test.py 5 220 50:2 50:4 40:6`. Fast near 0.98 means
           the spool side.
        2. Still low: rerun at 240C. Better with heat means a partial clog.
           No better means drag between the entry and the extruder. Look at
           encoder 5's wheel next.
      - **SETTLED 2026-12-03 22:58: the spool side.** T5's roll is nearly
        empty and light. Mike: "maybe it was skipping on the rollers in the
        dryer and jambed". He pulled the slack off, and the same test at
        220C then read:

        | pass | 4.8 mm3/s | 9.6 | 14.4 | 14.4 again |
        |---|---|---|---|---|
        | before | 0.940 | 0.882 | 0.240 | -- |
        | after | 0.997 | 0.978 | 0.959 | 1.007 |

        - That is in line with T0-T4. Heater power now rises with flow,
          +0.034 to +0.090 over idle: it is melting what it is told to.
        - No clog, so the 240C step was not needed.
        - A nearly empty roll on dryer rollers can stall again. The flow
          watch is what catches it in a print: two windows below 0.50
          pause with "T5 is not feeding".

      **Pickup wipe installed 2026-12-03. Not yet run.** Test it with hot T
      changes before a print: no crash_gcode, and the nozzle is brushed.
      `Toolchanger/toolchanger.cfg` pickup_gcode wipes at the brush when the
      picked-up nozzle is at or above min_extrude_temp. The brush location
      moved into `_WIPE_NOZZLE`'s variables (x 80, y 350), and
      `_CLEAN_NOZZLE` now reads them too. The brush and the pad are on the
      gantry and move with the toolhead (Mike, 2026-12-03), so they reach
      the nozzle at any height up to 540, the highest a cleaning can be done
      at (`_WIPE_NOZZLE` `variable_max_z`). A pickup leaves the toolhead at
      554.2-555.0, so it drops to 540 at safe_y, then wipes. **Then it rides
      down to the print's height parked on the cooling pad** (Mike: "park on
      the cooling pad on the ride down z"), so ooze on the way down lands in
      the pad. The first version dropped to Z10 at the brush on the belief
      the brush was fixed there; it was replaced the same day, before it
      ever ran.
      **Proven in the emulator (tests/update_compat stage `sim`, branch
      `emulator`, `pickup_wipe`):**
      - It wipes every hot pickup at Z540 with no Z move during the wipe,
        and no cold one.
      - It then rides down on the pad and stops exactly where the print
        left off. A pickup with no Z to restore wipes and skips the pad.
      - Crash detection is off while it brushes and on the pad.
      - Nothing travels through the printed part.
      - Four broken copies (the Z10 descent; brushing at 554 without the
        drop; no pad; crash detection on) are each caught.
      **Machine test 2, 2026-12-03 22:52.** Homed, parked at X175 Y150 Z30,
      T0 and T1 at 200C, then `T1` and `T0`. The mounted tool after G28 was
      T4, so the first change dropped T4. Live position sampled at 5Hz:
      - Both pickups: up to 554.8 at the dock, wiped at the brush (Y350,
        X42-80) at exactly Z540, then on the pad from 540 down to 30. Each
        ended back at X175 Y150 Z30.
      - No error and no crash: the toolchanger read `ready` after each.
        Each change took 19s in all.
      - Not yet seen by eye: whether the strokes reach the bristles and the
        nozzle sits on the pad.
      **First real print, 2026-12-04 Mouse Ear (T5, T0, T1, T0):** both T0
      pickups were hot (T0 sat at 220 in its dock). Each took 12-13s from
      "Picking up" to "Selected", and the print completed with no crash stop.
      Mike called it the best sample yet. T1 was picked up at 80C and heated
      for ~35s during the pickup. Whether its wipe ran is not in the console.
      **CONFIRMED by eye on that print (Mike): "nozzle cleaning worked well no
      stringing".** All three done-when parts are now met for the wipe.
      What the machine still has to show: the strokes reach the bristles,
      the nozzle sits on the pad, and neither trips Tap. Cost: the pad trip
      is ~174mm at F5000, about 2s per hot pickup (estimated from the macro,
      not measured). The second is likely: every saved Klipper
      log shows crash_gcode never fired, across ~130 loads that ended in the
      autoloader's own brush wipe.
      `SA_CLEAN_NOZZLE` needs no change: it wipes at `load_park_z` and has
      always reached the gantry brush.

      **Why the docked nozzles ooze:** the slicer profile is set up as ONE
      nozzle fed six filaments (`single_extruder_multi_material = 1`,
      `ooze_prevention = 0`). So the gcode never turns a used tool down.
      Every tool used stays at 220 in its dock until the print ends, and
      the `M104 T0 S220 N0 W` "wipe tower reheat" after every change keeps
      T0 hot too.

      *Done when:*
      - ~~an encoder flow test on T5 against commanded settles slip or clog;~~
        slip is settled (above); grip vs restriction is not yet;
      - a tools_calibrate run confirms or replaces T1 and T3's offsets;
      - the pickup wipe runs in a real print without a crash stop.

- [ ] **Watch flow during a print with the encoders (Mike, 2026-12-03:
      "we should be able to track run out and filament clogs based on these
      findings").** **BUILT 2026-12-03 (6a00837, branch `emulator`),
      proven in the emulator, deployed on printer-dev 17:36, not yet seen
      on the machine.**
      - What it is: `FlowWatch` in autoloader.py, `flow_watch_window`, `_warn`
        and `_pause`.
      - **Its pause puts the reason on every screen** (Mike, 2026-12-03:
        "runout/clog/slipage should do the same thing", i.e. pause with the
        error on screen). "Not feeding" offers RESUME. "Roll ran out" offers
        PURGE TAIL, and SA_PURGE_TAIL ends with a LOAD button for the new
        roll. The emulator's run-out reload is driven through those buttons.
      - In the emulator:
        - a healthy T1 was judged at 1.008 with no warning;
        - T1 at 30% grip paused "T1 is not feeding" (printer-dev printed on
          with no alarm);
        - T1's roll running out flagged the path low, kept its profile, and
          paused "roll has run out".
      - The retraction unknown below is now measured on every load: the
        toolhead wiggle reports what the encoder saw of a 5mm pull.
      - *Done when:* a real print shows healthy tools judged near 1 with no
        false warning, then one real slip or runout caught.
      - **First real print, 2026-12-04 (Mouse Ear, PLA 220C, 871s):** T5
        01:11-01:13, T0, T1 01:16-01:18, T0 to the end.
        - No pause. Last window per tool: T0 1.027, T1 1.002, T5 0.897. T5
          printed clean after its slack was pulled (Mike: "t5 did fine").
        - **One warning, T1's first window after pickup:** "saw 80% of the
          52mm its extruder fed", at 01:16:56, 20s after T1 was selected.
          Just under `flow_watch_warn` 0.80. Its later windows were fine,
          ending at 1.002. Likely the first window counts filament that
          does not reach the encoder: priming back what a retraction pulled
          (the encoder never saw that retraction), or the nozzle filling.
          T1 was at 80C when picked up and heated for ~35s during the
          pickup.
          Not proven. A fix to try: start judging only after the first
          window on a new tool, or count only E past the highest E reached
          on that path.
        - **Only the last ratio per tool survives** (`flow_ratio` in the
          status). A klippy.log line per judged window would let a print
          be read back afterwards. Add it before the next real print.
      - **The numbers make it feasible.** A healthy tool's encoder sees 0.94
        to 1.01 of the extruder's commanded length. T5's failure read 0.24.
        Compare each mounted tool's encoder with its extruder's forward
        travel over a window of ~50mm. Warn under ~0.8; pause when it stays
        low. That would have caught T5 within its first minute.
      - **Read together with the entry sensor:**
        - encoder quiet and entry clear: the roll ended (the tail);
        - encoder short or quiet and entry still sees filament: a clog,
          a jam, slip or a break.
        `docs/RUNOUT_MIDPRINT.md` already designs the runout half; the
        clog half is new.
      - **Unknown, so measure it first:** whether a 1-2mm retraction even
        reaches an encoder 1.4m up the tube, or is absorbed as tube slack.
        The encoder cannot sense direction. If retractions do arrive, each
        one counts twice. Log encoder against extruder position through one
        real print before choosing the window and threshold.

- [ ] **The sequences never know a print is running.** `sa_sequences.py`'s
      `_is_printing()` reads `PRINT_START`'s `printing` variable, and this
      printer's macros.cfg only ever sets it False (lines 96, 148, 178) --
      read False with print_stats 'printing', 2026-12-02. (autoloader.py's
      own `_is_printing` uses print_stats and is fine.) So a load during a
      paused print runs the IDLE flow: `G0 Z50` absolute, cooling pad, and
      its exit turns the heater off. Mike's mid-print T1 load (2026-12-02,
      02:01, paused at Z 4.2) survived it -- RESUME restored the position and
      he reheated T1 by hand before resuming -- but **on a print paused above
      Z 50 that move goes DOWN into the part.**
      **Made safe 2026-12-02 (4441011), not yet seen:** the idle flow's park
      never goes below current Z + 2 (`_z_park`), and EXIT / the post-load
      park leave the heater on while print_stats reads 'paused'.
      `_is_printing` itself is left alone on purpose -- switching it on
      would enable mid-print branches (side park at load_print_park_x/y,
      RESUME from the park response) that have never run on this machine;
      that wants its own test.
      **A load in a pause docked the print's tool (seen 2026-12-02
      evening).**
      - What happened: a load on T2, paused mid-print, purged, cleaned,
        then ran `_restore_state`'s trailing `T0`, which docked T2 and
        picked up T0. It also heated T2 from the print's 220 to its 205
        profile. RESUME would have printed T2's part of the file with a
        cold T0.
      - The fix, 85abd99 (untested): the first operation in a pause notes
        the tool and the heater targets, and the end remounts that tool at
        the print's temperature.
      - Still open: the EXIT answers leave whatever is mounted, by design.
      - Also seen: Branch A's toolhead wiggle warns "still active after 5mm
        retract" on every loaded path. Continuous filament never clears that
        sensor on a 5mm pull, so the warning is noise.
      **It creeps when idle (seen 2026-12-02 evening; fixed 85abd99,
      untested):** `cur + 2 > z` is
      true at the park height itself, so every operation lifts 2mm from where
      the last one stopped -- unload, park, load and the purge response went
      Z 50 -> 52 -> 54 -> 56. Harmless until it reaches the top, but the rule
      wanted is `max(load_park_z, cur)`: never below the nozzle, never
      creeping. PAUSE already lifts 10mm off the part, so the +2 buys nothing.
      *Done when:* a load during a paused print above Z 50 rises instead of
      dropping, EXIT says "heater left on", and the print resumes without a
      manual reheat.
      **In the emulator (tests/update_compat stage `sim`, branch `emulator`), 2026-12-03:**
      - 85abd99 holds: T1 stays mounted at 220, no creep, resumes on T1. The
        tree before it reproduces all four faults (`pause_load`).
      - **New bug found and fixed (4462ff6):** a reload through the dialogs
        (unload, "load", then "load:3") left the print's T1 at 0, and RESUME
        refused, cold. T3 was left at 205. Now every heater goes back to the
        print's value and the tool waits until hot, since RESUME does not
        wait. Paused at Z72, nothing went below that height except at the
        brush (`pause_dialogs`).
      - The Branch A wiggle no longer says "Possible jam"; it reports what
        the encoder saw of its 5mm pull.

- [ ] **Mounted nozzle dark during multi-tool prints (fixed 4441011, not
      yet seen).** `_SA_LED_ACTIVE` set it off, and every tool change runs
      it; STATUS_PRINTING only fires at PRINT_START and RESUME. Now white
      while printing, in the example and the printer's own leds/leds.cfg.
      *Done when:* a multi-tool print shows the mounted nozzle white after
      its tool changes.

- [ ] **No material check before a print.** Mike, 2026-12-02: an ASA file
      (`3dbenchy_ASA`, BambuStudio, 260C) was started with PLA loaded on T0
      "it should have flagged that as filament wrong but didnt" -- he
      emergency-stopped it (01:46, "Shutdown due to webhooks request"). It
      was never built. The file says what it wants: `; filament_type =
      ASA;ASA;...` per slicer slot in its config block (line 227 of 6MB), and
      `PRINT_START ... TOOL=0`; Moonraker's metadata for it has no material
      at all. Same scan as the unknown-T-number check under "More than one
      channel per toolhead". Not designed yet: warn or pause, how strict a
      match (PLA vs PLA+, ASA vs ABS), and where it runs (Klipper's process
      must not scan 6MB -- this machine has a Timer too close history).
      *Done when:* that file, started with PLA on T0, stops before heating
      and says ASA was asked for and PLA is loaded.

      **BUILT 2026-12-03 (bdcee1a, branch `emulator`), proven in the
      emulator, not on the machine.**
      - Design, as decided overnight (change it if it's wrong):
        - It wraps `SDCARD_PRINT_FILE`, so every start is checked before a
          line runs and nothing heats. No PRINT_START edit.
        - It reads only the first 512KB and last 256KB.
        - It compares by family: PLA = PLA+ = PLA Matte; ASA != ABS.
      - **It PAUSES, it does not refuse** (Mike, 2026-12-03: "a mismatch or
        empty channel should pause the print with the error on screen, i
        don't want it to fail the print").
        - `material_check: pause|warn|off`, default pause. The first
          version's `stop` refused the print, and it now reads as pause.
        - It pauses before line 1 with a dialog on every screen, e.g. "Swap
          T0 to ASA, then RESUME. Or RESUME now to print as it is."
        - `SA_SKIP_MATERIAL_CHECK` is gone: RESUME is the override.
        - A pause before line 1 needed one fix. PAUSE saves the toolhead's
          position, unhomed that is 0,0,0, and a load in the pause homes the
          printer. RESUME would then have driven the nozzle to X0 Y0 Z0: the
          negative control shows that move.
        - So after a pause from here, pause_resume's RESUME first makes the
          saved position the current one. The file's own start gcode
          positions everything.
      - Emulator `material_check`, every check passes:
        - begun unhomed, the ASA file on PLA pauses with nothing heated and
          the reason on screen;
        - the swap in the pause (unload, which homes, ASA, load) resumes to
          a finished print with no move below Z5 before line 1;
        - RESUME at once prints as it is;
        - an empty used tool pauses, saying "Load PLA on T3";
        - b8fdaf4, the refusing version, fails it.
      - *Done when* is unchanged: the real 3dbenchy_ASA file, on the
        machine. It should pause, show the dialog, and resume after a swap.
      - Not covered: RESUME's toolchanger guard refuses when no tool is on
        the shuttle. At line 1 the file has not yet picked one up, so a
        material-check pause with every tool docked cannot be resumed;
        cancel and start it again. This printer always ends with T0 mounted.
      - **CANCEL, 2026-12-03** (Mike: "fix the macro and add cancel"):
        - The dialog offers CANCEL (`CANCEL_PRINT`). The flow watch's
          dialogs don't: one tap mid-print would end hours of work.
        - Cancelling from this pause never worked. The printer's
          `CANCEL_PRINT` retracted first, the nozzle is cold, and Klipper
          refused: "Extrude below minimum temp", print still paused. This
          applied from Mainsail's and the touchscreen's cancel buttons too.
        - The macro is now guarded (CLAUDE.md, One-Time Manual Edits).
        - Emulator `cancel_paused`, every check passes:
          - unhomed and cold: ends the print with no retract, dialog closed;
          - homed and cold: ends it and parks on the pad;
          - hot mid-print: ends it, retracts 1mm, heaters off, parks.
          - The negative control, with the retract unguarded, reproduces the
            error.
        - *Done when:* on the machine, press CANCEL in the 3dbenchy_ASA
          pause and the print reads cancelled.
      - **Machine test 1, 2026-12-03 21:51:** paused before line 1 with
        nothing heated. Mainsail showed the dialog; the touchscreen did not.
        - KlipperScreen showed it, then its switch to the print screen
          (`show_panel(..., remove_all=True)`) removed every dialog 0.27s
          later.
        - Fix: the dialog now comes 2s after the pause (`SHOW_DELAY`).
          Mid-print dialogs are unaffected: with the print screen already
          open, KlipperScreen goes back to it instead of removing dialogs.
        - **CONFIRMED on the machine, 2026-12-03:**
          - 22:48: KlipperScreen switched screens at 46.2, showed the dialog
            at 48.1, and kept it. Mike: "it shows on the touchscreen now".
          - The guarded cancel macro, from a cold, unhomed pause, both
            times: print `cancelled`, no error, nothing moved, dialog
            closed. Mainsail's CANCEL at 22:48:04; the touchscreen's at
            22:49:40.
        - Still unseen: the swap in the pause, then RESUME (needs an ASA
          roll), and CANCEL from a homed pause, which parks on the pad.
- [ ] **Re-measure all six toolheads on one method.** Step 12 works and the
      code now uses its per-path figures, so the stale 50.0 defaults no longer
      decide anything. But the six stored sets were taken three different ways:
      T0-T3 and T5 with 5-10mm coarse overshoot, T4 after the midpoint
      correction, and none with the hot-shear change. That is why the guide
      flags T2 as the outlier — T2 did not move, T4 moved under it.
      *Done when:* all six are measured on the current build finishing on
      +1mm, and the gear-to-tip spread is a property of the hardware rather
      than of how each was taken.

- [ ] **`SA_CALIBRATE_BOWDEN`'s own blast at 160 is still untested.** That
      routine measures the lengths everything else is referenced against, so
      it wants its own run rather than inheriting confidence from the load's.
      The other two changes that sat beside it here are resolved: the hot-pull
      shear drop was tested on 2026-09-11 and disabled because it made the tip
      worse, and the retract stopping at the encoder ran on 2026-09-12
      ("Encoder quiet 2x after 93mm retract — filament cleared").
      *Done when:* it has run on the machine.

- [ ] **The tip is 1.9 x 1.8mm, not 1.75.** No string, the swell a short
      section, and the same from run to run -- it is the sequence, not
      leftovers (Mike ran it twice back to back to check). Measured
      2026-10-09 on T0, PLA, and it is the shipped baseline in
      parameters.cfg. Mike: "plenty usable".
      Ruled out, all the same day unless dated: cold shear (removed: 1.9mm
      with a string); COOL_POS 35 -> 45 and TEMP 165 -> 155 (no change,
      2026-09-12); a purge, PURGE=15 (1.85 x 1.95 when cut at 165C, so no
      smaller, ~25s slower, and it strung when cut at 170C).
      Learned: **the cut temperature is the string lever** -- 165 clean,
      170 strings -- read back from Moonraker's temperature history, not
      estimated.
      Cooling moves: 8 measured 1.9 x 1.8, no string -- identical to 4
      (cut 166.1C, same as the baseline's 166.0). Doubling them bought
      nothing. 2 measured 1.93 x 1.78, no string (cut 165.6C) -- the same
      tip again within caliper scatter, in 3.1s of moves instead of ~6s. So
      anywhere from 2 to 8 the moves do not change the tip. 0 measured
      2.0 x 1.75, no string (cut 166.1C): same area, but more oval, and the
      long axis is what has to pass back through the tube and gears. So
      the moves do round the tip, and 2 is enough -- the fastest setting
      that matches 4 (one sample each, PLA only). Not yet the default:
      PETG and ASA are being tested at 2 first, since what holds for PLA
      may not hold for the two that string more.
      (Zero was the routine before 2026-09-01 and made 2.25mm balls, but
      with a 48mm hot pull that was fixed in the same commit, so that is not
      the same test.) Each pair of moves costs about 3s, so fewer is a small
      speed gain.
      **PETG** (T1, Polymaker PETG, loaded at its profile's 250C), 2 moves,
      table TEMP 192 -- cut measured at 193.0C, clear 94%: **1.9 x 2.0,
      swell 3.3mm long, no string.** ~24% over round in cross-section
      against PLA's ~12%, and the same 2.0mm long axis as PLA with zero
      moves.
      Mike: the swell is ROUND, "like it's the cold side's shape" -- melt that
      set in the cold-side bore, a casting rather than a gear squeeze. So the
      bore sets the diameter and only the volume of excess melt, i.e. the
      LENGTH, can change. Cooling moves cannot change that (they add and
      remove nothing), so PETG at 4 moves was dropped as a test.
      PETG TEMP=185 (cut measured 186.2C, clear 94%): **1.9 x 2.0, swell
      2.75mm long, no string** -- 17% shorter than at 193C, same diameter.
      The cut temperature is the length lever.
      PETG TEMP=180 (cut 181.3C; the extrude floor was lowered, 180 -> 150):
      **the clear move got 20.1 of 34.7mm (58%)**, against 94% at 193 and at
      185, and Mike heard the extruder skipping. Either 180 is too cold to
      draw the stiffer swell out of the cold-side bore, or the load was bad.
      Mike does not snip the old tip between runs; it is purged out (84mm
      through the nozzle at 250C), but it still travels back through the
      gears and the cold side on the load. Mike: it was a BAD LOAD -- the
      stepper slipped, the tip never reached the melt -- so that run formed
      nothing at 180. Snipped and re-run: clear 94%, **1.9 x 2.0, swell
      3.0mm, less string, and SHEARED rather than pulled clean.** Too stiff.
      **PETG's value is 185** -- now the table's, in parameters.cfg, with
      the ladder beside it. coPETG follows it.
      What the bad load exposed is fixed separately: a load now proves its
      fill went in (encoder), and a park cannot report "parked" for a
      filament pushed further in than it retracted.
      **ASA** (T2, PolyLite ASA, loaded at the profile's 250C, snipped start,
      fill 95%), 2 moves, table TEMP 207 -- cut measured at 208.0C, clear
      86% (lowest yet): **1.9 x 1.85, swell 2.2mm, and a 1.1mm-thick STRING
      28mm long.** Shape better than PETG's; the cut is too hot. A strand
      that size can fold or break off and jam the next load, so it is not
      cosmetic.
      ASA TEMP=200 (2026-10-11; the first try wedged short of the melt, fill
      24%, and was recovered by SA_FORM_TIP's new recovery branch; the end came
      back clean, then the same spool loaded at 93%): cut 199.5C, clear 89%,
      **1.85 x 2.0, swell 3.5mm, and a 0.33mm string 25mm long.** Colder
      thinned the string from 1.1 to 0.33mm but barely shortened it, and the
      swell grew 2.2 -> 3.5mm -- the opposite of PETG, where colder shortened
      it until it sheared.
      ASA TEMP=195 (cut 195.1C, fill 93%, clear 89%): **1.9 x 2.0, swell
      3.0mm, and a 0.2mm string 62mm long.** Thinner again, but more than
      twice as long -- about the whole distance the tip travels after the
      sever (ease 20mm + 2 cooling moves + 36.9mm clear), so at 195 the thread
      no longer breaks at all and is drawn the length of the retract. Colder
      trades a thick short string for a fine long one rather than removing
      it.
      ASA TEMP=195 SEVER=38 (Mike's proposal: pull fast as far as the
      toolhead allows, then back down and cool; 5746a07 lets the sever pass
      the cooling zone, capped 10mm short of the toolhead sensor): cut
      195.3C, back down 3mm, clear 89%: **1.95 x 1.85, swell 3.5mm, NO
      STRING.**
      **Standardised 2026-10-11 (Mike: "id rather standardize the unload then
      need a bunch of settings"):** the 38mm sever and 2 cooling moves are now
      the default for every material; per material only the temperature
      varies (PLA 165, PETG 185, ASA 195). *Next:* plain `SA_FORM_TIP TOOL=N`
      with no overrides on T0 PLA, T1 PETG and T2 ASA, measured against their
      15mm-sever results. A material that gets worse is the evidence for a
      per-material override -- not before.
      **Done 2026-10-11, all three string-free on the standard:** T0 PLA
      1.85 x 1.95 with no swell section (better than 15mm's 1.93 x 1.78 with
      one); T1 PETG 1.85 x 2.0, swell 3.0mm (2.75 before -- held); T2 ASA
      1.75 x 2.0, swell 3.5mm (repeats). No material needs its own move.
      **Repeatability (Mike: no promote until a formed tip loads and unloads
      well repeatedly).** `SA_TIP_CYCLE` (c827c67) reloads one UNSNIPPED tip
      over ~100mm instead of the Bowden. T0 PLA, 5 cycles, 2026-10-11: in at
      98.6 / 109.7 / 109.3 / 108.9 / 109.8mm (100 back + the ~10mm the pull
      overshoots the sensor), fill 93 / 91 / 91 / 93 / 93%, clear 93 / 93 /
      90 / 93 / 93%, extruder sensor clear after 30mm every time. No failure.
      Then recovery with the standard calls on that tip (left 'unknown',
      ~1400mm in, 100mm behind the sensor): `SA_LOAD TOOL=0` skipped the park
      (271050c -- the park would have pulled 800mm, said PARK FAILED and
      refused), blasted until the sensor stopped it after 100.6mm, filled 91%;
      then `SA_RESPOND VALUE=unload:0` formed a tip (clear 95%), retracted
      the Bowden and parked 5.0mm before the encoder.
      T1 PETG, 5 cycles: in 110-111mm, fill 94/94/95/94/94%, clear
      91/91/88/91/91%, sensor clear after 30mm each time; Mike: "tips looked
      good". The standard SA_UNLOAD from there then called a false jam
      ("encoder stopped after 1371.3mm") -- the loop only knew "past the
      encoder" beyond a full Bowden. Fixed (a0c3ebe): re-run, it said "Tip is
      past the encoder after 1390mm" and parked, but crawled 10mm at a time for
      114s. Mike: far too slow. a80d5c5 makes an unload from 'unknown' find the
      extruder sensor first (fast, sensor-stopped) and then unload normally;
      the crawl is only the fallback. (A first attempt was emergency-stopped
      during its G28 when Mike had to leave, 2026-10-11 23:35; no filament had
      moved.) **Run 2026-10-12:** one more cycle (in 98.5mm, fill 94%, clear
      91%), then `SA_UNLOAD TOOL=1` from 'unknown': found the extruder sensor
      after 110.4mm in 2.6s, blasted back 1413mm in 9.6s, parked (quiet after
      83mm, re-acquired after 16mm -- clear of the 4mm snag check). 27s from
      "position unknown" to parked, against ~130s for the crawl. Saved
      'partial'.
      T2 ASA, 2026-10-12: cycles 1-3 clean (in 98.5/109.9/110.2mm, toolhead
      sensor after 50mm each, fill 93/93/94%, clear 89% each). **Cycle 4
      wedged: toolhead sensor after 40mm -- 10mm early -- then fill 34%.**
      Something sat ahead of the tip: tripped the sensor first, then blocked
      the melt. Fill check failed it, heater off, test stopped, unload not
      run. Leading guess: a piece of cycle 3's tip (ASA's swell is the
      longest, 3.5mm) broke off and stayed in the toolhead -- but T2 also
      wedged on 10-10 from a clean snipped end, and Mike notes these are the
      OLD extruders. Separating them: the cycle test with ASA on a head that
      passed, or PLA on T2 -- Mike is swapping the T0 and T2 rolls for that.
      Recovered with `SA_FORM_TIP TOOL=2`: recovery branch, unload (clear 60%,
      expected -- the wedged tip sat ~20mm above where the clear move assumes),
      sync retract, blast back, parked (re-acquired after 20mm), saved
      'partial', and **cal_state empty afterwards -- 6da7e2a's dialog close
      seen working.**
      **Swap test (Mike swapped the T0 and T2 rolls, ends snipped, looked
      fine).** ASA on T0, 195C + 38mm sever: fills 97/96/96/95%, clears
      101/95/95/95%, but Mike saw a "decent length string" on cycles 1, 3 and
      4 -- and **cycle 5 wedged: fill 16%** (toolhead sensor at the normal
      50mm this time, so the tip itself, not something ahead of it). ASA has
      now failed a reload on two different heads, so it follows the material,
      not T2's extruder; 195C is on the edge -- clean twice on T2, strings on
      T0. Next: 190C (SA_TIP_CYCLE TEMP=, 1dcd44d), watching for strings and
      for shear, which PETG hit 5C under its best.
      PLA on T2: cycles 1-4 clean (fill 91/92/91/92%, clear 86/86/83/86%),
      **cycle 5 stopped before the toolhead sensor**: the encoder says the tip
      went ~41mm past the extruder sensor (the toolhead sensor is 49mm on)
      and no further, while the sync feed drove its full 200mm and left T2 at
      205C (both fixed in def47ed). So T2 also
      fails with PLA, in a different place -- the zone between its gears and
      its toolhead sensor, where T2's ASA wedge tripped that sensor 10mm early.
      Reading: T2 likely has debris or a fault in that zone (Mike then said
      the extruders are probably already his new printed ones, so debris is
      the stronger suspect), AND ASA strings/wedges on its own (T0).
      T2 recovered with a plain `SA_UNLOAD TOOL=2` -- **the first run of
      c89d00b's fast Branch B ending:** wiggle 4.81mm, extruder sensor clear
      after 40mm, sensor-stopped zero 8.0mm, blast 1381mm, park (re-acquired
      after 16mm). 28s from "filament confirmed" to parked, against 63-66s for
      the stepped retract. The tip came back freely, so whatever stopped it
      is ahead of it, not holding it. Mike: the T2 PLA tips were "perfect no
      string on any test", so **stringing is ASA's alone**.
      T0's ASA recovered with `SA_FORM_TIP TOOL=0` -- **the first run of
      c89d00b's fast Branch A ending:** pull-out 3.5s (sensor clear after
      30mm) instead of 8.3s, sensor-stopped zero 0.5s (9.7mm) instead of
      10.9s; heater off to parked 31s against 46s on T2's recovery that
      morning. Clear 61% (the stuck tip sat high, as on T2).
      **ASA at 190C on T0, snipped end, 5 cycles: all clean.** Cycle 1 came
      straight from the gate in one sensor-stopped move (1508.1mm against
      1516.6 calibrated -- d546565's single sensor hit, seen); fills 94 / 94
      / 94 / 95 / 94%, clears 93 / 95 / 95 / 98 / 98% (195C gave 95%),
      toolhead sensor at 50mm every time. Then the fast unload from the tube:
      found at 116.0mm, blast, parked. **But it strung every cycle (Mike):**
      cycle 1 a tiny string; 2 worse, "a blob on a string"; 3 the same; 4
      and 5 "long skinny string" -- getting worse as the run went on, which
      fits heat soak building over back-to-back cycles. So colder does not
      cure ASA either: 208, 200, 195 and 190C all string with the standard
      pull. Mike: "maybe asa is to elastic and needs a tip melt" -- the
      skinny dip, built 2026-10-12 (tip_form_dip_len, DIP=).
      **Dip test 1, 2026-10-13, T0, snipped: TEMP=190 DIP=20** (tip from the
      35mm cooling zone to 15mm above the nozzle, at 30mm/s, out at 70):
      strings on cycles 1, 3, 4 and 5, none on 2 (Mike). All five loaded,
      none failed: fills 96 / 95 / 96 / 95 / **86%**, clears 95 / 98 / 98 /
      98 / 95%. 20mm is not enough -- probably short of the heat. Cycle 5's
      fill fell to 86% after four at 95-96, the fifth cycle again: more
      weight on heat soak.
      **Dip test 2, same day, T0 snipped: TEMP=190 DIP=28 DIP_PAUSE=0.5**
      (7mm above the nozzle for half a second): strings on 1 and 3, NONE on
      2, 4 and 5 (Mike). Fills 95 / 95 / 94 / 94 / 97% (cycle 5 back up),
      clears 98 / 98 / 101 / 98 / 95% -- no sign of a re-melted tip. So far:
      no dip 0/5 clean, DIP=20 1/5, DIP=28 + 0.5s 3/5. Better, not cured.
      Both dip runs alternated string / none at first, which suggests each
      cycle inherits something from the one before. Next: the exit speed --
      the clear move leaves the melt at 8mm/s, slow enough to draw a string;
      `EASE=` now sets only that exit and the 3mm back-down, so
      `SA_TIP_CYCLE TOOL=0 TEMP=190 EASE=50` tests it with no code change.
      **Prusa's ASA cooling moves (docs/MATERIAL_PLAN.md), 2026-10-14, T0,
      snipped: TEMP=195 COOL_MOVES=3 COOL_LEN=15 COOL_IN=5 COOL_OUT=2.5** --
      three slow moves instead of two fast ones, nothing else changed. All 5
      loaded (fills 94 / 91 / 84 / 94 / 95%, clears 95 / 101 / 95 / 95 / 95%),
      no failures, fast unload parked it. **Mike: cycles 3, 4 and 5 NO string**
      (1-2 not seen) -- the first ASA run clean on every cycle observed. One
      reload (cycle 3, the 84%) skipped a couple of times and pushed through.
      ~30s more per cycle. Next: repeat on T0 with every cycle watched, then
      T2; if it holds, ASA's own rows: tip_form_cooling_moves_asa 3,
      tip_form_cooling_len_asa 15, tip_form_cool_speed_in_asa 5,
      tip_form_cool_speed_out_asa 2.5 (Mike: per material, "temp and cooling
      moves unless ... they need more work").
      **Second Prusa run, 2026-10-14 23:08 (T0, from a Prusa tip at the gate):**
      cycles 1-4 loaded at 94% with clears of 95%, at only 13-16s at 250C
      before each fill -- the same gap as the 20% failures earlier that
      night, so a short soak alone is NOT what failed those. Mike: cycles
      1-3 no string, **cycle 4 a string**. Cycle 5 then found the toolhead
      sensor "already active", skipped the push, and the fill read 0.0mm:
      **the string had left a piece in the toolhead sensor** (Mike saw it).
      SA_RECOVER pushed it out (70mm at 101%, then a 103mm purge). The next
      Prusa tip formed cleanly (clear 98%) and **left another piece in the
      sensor**. So a string is not cosmetic: when it snaps it can lodge in
      the toolhead sensor and block the next load. 2 of the last 7 Prusa
      tips did it. Both are now caught (9cf788e: the load stops and names
      SA_RECOVER; the unload warns), but the cause -- the string -- is not.
      **Mike found the mechanism (2026-10-14):** the toolhead sensor is a
      ball type, and tiny string debris lodged in the BALL passage held the
      ball triggered -- the filament path was clear. He also pulled a
      decent string out of the filament passage, not enough to trip the
      sensor: the likely wedge behind the 20% fills (a ~2mm tip plus a
      string in a 2mm bore).
      **Run 2, cold, 2026-10-14 23:58 (the decider):** after a 25min pause,
      nozzle 25.7C, passage and sensor cleaned, RECOVER=0. Cycle 1 loaded
      at 94% with only 14s at 250C -- the conditions of the 22:09 failure
      -- then cycles 2-3 at 94% / 95% (clears 101 / 95 / 93%), no strings
      seen. **So it was never the cold nozzle or the soak: it was string
      debris.** Heat soak and the slowed fill are dropped; loads stay full
      speed. Cycle 4 stopped BEFORE the fill on the new check -- the ball
      stuck again, after tips with no visible string. Third stuck ball of
      the night, all T0 on ASA, in about 12 tips.
      *Open:* (1) the ball sensor is now the weakest link -- a hardware
      question for Mike (a passage debris cannot settle in, or another
      sensor type); (2) check the toolhead sensor reads clear right after
      every pull-back, so a stuck ball is reported then, not at the next
      load; (3) SA_FORM_TIP's retract re-formed a second tip when the stuck
      sensor said "loaded" -- after an encoder-confirmed clear it should
      believe the encoder.
      **EASE=50, same day: ruled out, and worse.** Strings on 2, 3 and 5 (1
      not seen); cycle 4 a bad load (fill 62%) -- **the first real failure
      the auto-recovery met, and it worked:** recovered to the gate, cycle 5
      reloaded from there (1509.4mm in one sensor-stopped move, fill 94%).
      Then cycle 5's pull-back moved the filament 120mm by the encoder with
      the extruder sensor still reading: most likely the tip, pulled out of
      the melt at 50mm/s still soft, snapped at the gears and left a piece
      at the sensor. (That stop left T0 'loaded'; fixed to 'unknown'.)
      Next: DIP=30 DIP_PAUSE=1, the deepest dip, held a second.
      *Done when:* a tip under 1.75mm, or Mike calls 1.9 x 1.8 good enough
      and this line goes.

- [ ] **The filament database is behind Polymaker's catalogue.** Mike,
      2026-10-09: the Panchroma Matte line has new colours -- Seafoam Green
      among them, and more -- other lines have new colours, and there are
      whole new product lines. The database has 38 Matte colours and no
      Seafoam anywhere; `polymaker.cfg` and `polymaker_panchroma.cfg` have not
      changed since 2026-09-07 and carry 35 product lines between them.
      Where it lives: `filaments/brands/*.cfg`, copied by `post_update.sh` to
      `~/printer_data/config/autoloader/filament_profiles/` WITHOUT deleting,
      so a brand file a user added survives. The printer's copies were
      identical to the repo's on 2026-10-09; pull-first again before editing.
      HANDOFF.md's backlog item 2 and its "Research brief -- filament colour
      database refresh" already describe the job for a research pass. New
      colours need real hex codes from the product pages, same as the
      existing rows ("hex codes verified from product pages"), not guesses.
      *Done when:* every current Polymaker line and colour is in the
      database, the KlipperScreen and Mainsail pickers show Seafoam Green
      under Panchroma Matte, and the files on the printer match the repo.

- [ ] **A profile's UNLOAD temperature is stored and shown, and nothing uses
      it.** SA_SET_MATERIAL takes UNLOAD_TEMP, every UI shows "230C unload",
      and no sequence reads `path_unload_temps`: an unload forms its tip at
      the per-material `tip_form_temp_<material>` instead (PETG 192, ASA 207).
      Its sibling, LOAD_TEMP, was ignored the same way until 2026-10-09.
      Decide which is right -- the tip table (measured for PLA, derived for
      the rest) or the profile's figure -- then either use it or stop showing
      it. "Never describe behaviour the machine no longer has."
      *Done when:* the unload temperature on screen is the one the machine
      actually forms at.

- [ ] **`wget ... | bash`, the install line in the README, never shows the
      setup menu.** stdin is the pipe, so `[ -t 0 ]` is false and every
      question takes its default. That is now at least CORRECT -- before
      2026-10-09 an unattended install read every unanswered question as "no"
      -- but the person following the README is never asked anything, and the
      KlipperScreen add-on question in docs/INSTALL.md is never put to them.
      `bash <(wget -qO- URL)` or clone-then-run would keep the terminal.
      Not changed without Mike: it is the first command every user types.
      *Done when:* the README's install line reaches the menu, or the README
      says plainly that it does not and how to get it.

## Requested, not built

- [ ] **A high-speed switch, and a last guide page that turns it on.** Mike,
      2026-10-12, after the 27s unload: "we should have a mode for testing
      for slow loads and unloads for first time users to ensure everything
      works, but otherwise we run full speed". Shape agreed:
      - a setting, `high_speed_moves`, OFF on a fresh install and stored in
        variables.cfg (a user setting, so never in a tracked file). Off, the
        blast and the unload blast run at `feed_speed` instead of
        `encoder_max_speed`; nothing else changes, so a first load is the
        same sequence, only watchable.
      - a final guide page in `_GUIDE`: load and unload every channel at the
        slow speed; when all of them work, flip the switch on that page --
        which finishes the guide. The page says the switch also lives in
        Settings, for troubleshooting.
      - the switch in both UIs' settings. The guide page renders itself on
        both (it is derived), but the settings screens are not.
      This machine is already proven, so it would ship ON here.
      *Done when:* a fresh install loads slowly, the last guide page turns
      on full speed, and Settings can turn it back off.

      **BUILT 2026-12-03 on branch `emulator`, not on the machine.**
      - What it is:
        - `SA_HIGH_SPEED [ENABLE=0|1]` and `sa_high_speed_moves` in
          variables.cfg, absent meaning OFF;
        - one `blast_speed()` replaces the five places that read
          `encoder_max_speed`;
        - guide page 13 "Full speed", with the ON/SLOW buttons. It renders
          on both screens, so in Mainsail the guide page IS the switch: the
          plugin has no settings section;
        - a LOAD SPEED toggle in the touchscreen's Settings.
      - **On deploy, this printer needs `SA_HIGH_SPEED ENABLE=1` once**,
        or its loads drop to feed_speed. It ships ON here, by the agreed
        shape.
- [ ] **Recover a failed load automatically, and retry -- three tries,
      slower each time.** Mike approved "one retry then stop" (2026-10-12),
      then 2026-10-14: "try 3 times but slow down progressivly on each retry
      to see if its a speed problem and we monitor length so we know to abort
      when it doesnt sense movement". SA_LOAD: a failure at the nozzle unloads
      to the gate, waits 5s, and retries at 50% then 25% of the nozzle-stage
      speed (sync push + fill + purge; the blast is sensor-stopped and keeps
      its speed); a load that only went in slowed down is reported as a speed
      limit at that head. The fill is now checked every 10mm and stops after
      two pieces with almost no encoder motion, instead of extruding all of
      it and checking at the end. **3-try version BUILT 2026-10-14, not yet
      deployed or seen.** The Branch A purge-only check now counts as a
      nozzle failure too, so it retries like the others.
      **Seen 2026-10-14, T0 ASA at 250C:** three full-speed fills failed in a
      row at 19-22%, the third with a fresh snipped end -- so not the tip. The
      new 10mm check stopped the third after 40mm instead of 88. Try 2 at 50%
      (sync 25mm/s, fill 124mm/min = ~5mm3/s) loaded at 94%, and the console
      said so. Then, loaded and hot, 30mm at the FULL rate (249mm/min): drive
      motor off 97%, drive motor on and holding 93%; at half rate 97%. So it
      is not the drive gear holding the filament and not the nozzle's
      steady-state flow: **it is the first ~20mm into a just-reheated
      nozzle at full rate** (the fills began 6-14s after the thermistor read
      250). *Proposed, awaiting Mike:* fill (toolhead sensor -> tip) at half
      rate, purge at full, sync at 25mm/s -- about +13s a load; or a soak
      before the fill. Not separated yet: whether the sync speed or the fill
      rate is the one that matters -- one load each way would say.
      **Soak test, same night (Mike: Rapido 2 Plus UHF, PT1000, big heater --
      "the heater absolutly could heat fast then reach temp quick and the
      plastic still not be fully melted"):** unload, cool T0 below 120C, heat
      to 250 and hold, then a FULL-speed SA_LOAD: 93s at 250 before the fill
      -> **94%, first try.** Against 8-15s -> 19-22% on the three failures.
      Our wait is already Klipper's M109 rule (SET_TOOL_TEMPERATURE WAIT=1:
      within 1C and < 0.1C/s), releasing ~4-5s after first touching target;
      PRINT_START differs in time, not rule (M109 150, then target-30 and a
      clean, G28, mesh, then target). *Catch:* heating at load start alone
      adds no soak -- 100->250C is ~34s, park + blast ~24s. *Proposed:* heat
      at load start + the first ~20mm of the fill at half rate (~19s faster
      than today, untested), fallback a hold-at-temperature timer.
      *Found on the way:* the profile's PURGE_SPEED is stored and shown but
      the load never reads it -- same as UNLOAD_TEMP.
      *Fixed on the way (8c26f4a):* a load from `unknown` whose grip check
      put the filament on the extruder sensor refused with "will not blast
      blind"; the sensor reading IS the datum, so it now carries on. SA_TIP_CYCLE: recovers
      and carries on, two in a row stop it. *Done when:* a real failure is
      seen recovering and retrying -- the original request follows. Mike,
      2026-10-12, after T0 and T2 both failed their 5th reload: "shouldn't we
      build in an auto recover when we sense an error so we don't fail a print
      and or make sure testing finishes (forward thinking for mmu use)".
      The recovery is proven: the unload brought a wedged load back to the
      gate every time it was asked (T2 on 10-11 and twice on 10-12, T0 once).
      As proposed and approved:
      - a load that fails the fill check or stalls short of the toolhead
        sensor unloads itself to the gate, waits, and tries once more;
      - a second failure stops and asks (a pause, under a print) instead of
        retrying into a grind;
      - `SA_TIP_CYCLE` recovers and CONTINUES, counting failures, so a test
        always finishes with a rate ("5 cycles, 1 recovered").
      This is the mechanism an in-print colour swap (multi-channel heads)
      will need, which is why it is worth building before that.
      *Also open -- why the 4th/5th cycle:* **every SA_TIP_CYCLE load
      failure to 2026-10-13 came on cycle 4 or 5, none on 1-3, across ~10
      runs (~50 cycles):** T2 ASA c4 (34%), T0 ASA c5 (16%), T2 PLA c5 (stall
      short of the toolhead sensor), T0 ASA EASE=50 c4 (62%). ASA is in 5 of
      the 7 filament failures to date; the failures follow the material,
      not the head. Leading theory: heat soak into the cold side over
      back-to-back heating with 20s holds. Test: `SA_TIP_CYCLE TOOL=2
      HOLD=120` with PLA, which keeps ASA's strings out of it.
      **Seen 2026-10-13:** the auto-recovery on a real failure (T0 c4, 62% ->
      recovered -> c5 loaded 94%).

      **Emulator, 2026-12-03:** a nozzle that passes 6mm3/s against the
      fill's 10 fails try 1, recovers to the gate and loads on try 2 at 50%,
      reporting a speed limit (`load_retry`). At 1.5mm3/s all three tries
      fail, the heater ends off and the path reads `unknown`
      (`load_retry_gives_up`). Seen on the way, not changed: the recovery
      unload after a failed fill forms a tip and warns "check the toolhead
      geometry", though the tip never reached the melt. It still parks.
- [ ] **Toolhead LEDs: dark colours breathe to black, and half the heads
      sometimes do nothing.** Mike, 2026-10-12. Two separate things:
      1. *Dark colours go fully dark.* Why, in the code: the pulse is the
         filament colour times an envelope that runs from `min_brightness`
         (0.0) to `max_brightness` (0.40). A colour whose brightest channel is
         under 0.15 is first rescaled to 0.0075 (`_hex_to_logo_rgb`, mirroring
         the LOCKED pipeline in `_sa_set_logo_filament` -- see CLAUDE.md's
         LED row). Black #0D0D0D therefore peaks at 0.0075 x 0.40 = 0.003,
         under one 8-bit step, and the trough is exactly off. Mike's fix:
         an absolute floor just above off; the colour's own brightness as the
         top of its pulse; and the SAME period for every head, so a dark
         colour takes proportionally smaller steps (his example: 25 levels
         against 255, so each step is 25/255 of the others') -- it fades in
         time with its neighbours and never switches off when they do not.
         This changes the locked pipeline, by Mike's request; change the
         macro and the animator together, and re-run the
         `_SA_LED_TEST_CASELIGHT_*` checks.
      2. *Sometimes only T0-T2 light, T3-T5 not.* Not seen recently -- all six
         were breathing correctly at the time of the report -- so it may be
         intermittent or already gone. Worth checking first whether it lines
         up with a restart, a toolchange or one MCU group.
      *Done when:* black and other dark filaments visibly breathe on the
      same beat as the rest without ever going dark, and the half-dark case
      is either reproduced and fixed or seen not to happen over a few days.

- [ ] **More than one channel per toolhead (MMU-style, later).** Mike,
      2026-10-12: "not something i need now but people are crazy and i know
      it will get asked for" -- Happy Hare runs 4-16 lanes into one toolhead.
      First step he described: 6 toolheads, 7 channels, the 7th tied to a
      chosen toolhead during calibration.
      - *Hardware:* a splitter in the PTFE AFTER both channels' encoders, so
        each channel keeps its own entry sensor, encoder and park; the
        extruder and toolhead sensors are per toolhead and become shared.
      - *Gating:* never load a channel while another channel on the same
        toolhead is past the splitter -- the two would meet in it. A load
        requires every sibling channel parked; an unload parks behind the
        splitter, not just at the gate.
      - *Calibration:* a channel -> toolhead map, set in the guide, and a
        Bowden length per channel (each one's route to the shared extruder
        sensor differs). Splitter position per channel, to know "parked
        behind the splitter".
      - *Slicer:* virtual tools (T6...) mapped to (toolhead, channel). A
        virtual tool change on the mounted head is an in-print swap: form a
        tip, unload to behind the splitter, load the other channel, purge.
        That is where today's tip work stops being about spool changes and
        becomes per-colour-change, so its reliability numbers matter.
      - *State:* per toolhead, which channel is loaded.
      - *Then:* generalise from 2 to 3-4 channels per toolhead, with the
        hardware and calibration each needs.
      CLAUDE.md's "NOT an MMU" now says this is planned. Reference Happy Hare
      for the ideas; do not copy it.
      **Second use of the same hardware: auto-refill (Mike, 2026-10-14).**
      Group channels on one toolhead with the SAME profile and the group is
      one slicer tool that never runs out -- "the roll could be completely
      used". Shape:
      - *Grouping* set in the guide, any channels the user's tubing joins:
        pairs (T0+T1, T2+T3, ...), fours on a 4-way splitter, or whatever
        stacked units line up.
      - *Two modes per group.* Multi-colour: each channel its own slicer tool
        (T0 = T0A, T6 = T0B, T7 = T0C, ...). Auto-refill: one tool; switch
        channels automatically ONLY when the profiles match exactly
        (material, brand, line, colour -- all logged). A separate opt-in
        "use-up" mode relaxes that to the same chemistry, for emptying
        part rolls into prints where colour does not matter.
      - *Detection chain* (most of it designed in docs/RUNOUT_MIDPRINT.md):
        entry sensor clears -> `low`, profile kept; the encoder going quiet
        while the extruder still pulls confirms it (a measured datum); the
        extruder sensor clearing is the runout trigger -> pause -> load the
        matching channel, whose filament pushes the old tail through (the
        SA_RECOVER mechanism) -> purge, fill check, resume.
      - What already exists for it: the sensor-stopped blast (a splitter
        cannot be overrun), the fill check with retries, `low`, recovery.
      - *Mike, 2026-10-14:* the splitter layout is fixed hardware, but the
        mapping is software -- set in the guide or Settings and changeable
        there. The slicer only ever says T0, T1, T2 ..., so the extra
        channels are emulated as tool numbers, and **a T number with no
        channel behind it must pause or error** (T9 on a machine set up for
        T0-T6). This matters because **Klipper does not stop on it by
        itself**: an undefined command goes to `cmd_default`, which ends in
        `respond_info('Unknown command:"%s"')` -- an info line -- and the
        print carries on with whatever tool is mounted
        (klippy/gcode.py L221, L316 at 9cb9975; virtual_sdcard only stops
        on a gcode.error). Best caught before the print starts: Happy Hare's
        Moonraker component scans the file for T<n> and its start check
        pauses on an empty gate (presence only; material/colour checks are
        listed there as "Future").
      - *Research, 2026-10-14 (sources in the session; summary):*
        - **Toolhead fallback ships today on toolchangers and needs no
          splitter**: Prusa XL Tools Mapping ("If Tool 1 runs out of
          filament, then Tool 4 will be used"), Snapmaker U1 auto-refill
          (same brand, material, colour; ascending tool order), AFC's runout
          lane on another extruder. klipper-toolchanger already remaps at
          runtime (`ASSIGN_TOOL TOOL=<name> N=<n>`; the vacated number is
          left unassigned). Prusa's join: heat the new head while the old
          one unloads, park, purge, return in nozzle coordinates, resync E.
          Reported weak spot: an oozy layer at the join.
        - **Runout vs jam by the upstream sensor** -- entry clear = runout,
          entry still full = jam/break -- is what AFC, Happy Hare and Bambu
          AMS Lite all do. Our chain matches.
        - **Pushing the old tail through the nozzle is the risky step.**
          Happy Hare, AFC and MMU3 pull the tail back and eject it instead;
          Bambu flushes it only when the tail has already left the feeder;
          U1 owners report jams from exactly the butt-to-butt push. Our
          drive can still grip the tail only until it passes the gear, so
          "pull back" means acting at the entry sensor and wasting what is
          in the tube (~1.5m, ~4-5g); "consume" means the push. A choice
          for when this is built, not now.
        - Matching rules elsewhere: Bambu brand + type + colour + temp
          "exactly the same"; Anycubic refuses same colour, other material.
        - Staging the next lane DURING a print is likely out: a
          manual_stepper move with SYNC dwells the toolhead for its length
          (a reading of manual_stepper.py, not measured).

## Never verified

- [ ] **SA_LOAD force-clears a piece in the toolhead (cfcd705, 2026-12-02).**
      T0 after a bad ASA unload: entry Y, extruder N, toolhead Y. Two PLA
      loads from KlipperScreen heated to 205C, seated the gear and stopped on
      the remnant check with the filament still at the gate; the auto-park
      had refused the insert. Now the load runs SA_RECOVER's push-through at
      the hotter of the profile and the stashed one (250C here, ASA over
      PLA's 205), then the normal purge dialog; the park no longer refuses.
      **Seen 2026-12-02 ~01:25-01:35 (klippy.log):** the park ran in that
      state ("parked 5.0mm before encoder", then the toolhead note); SA_LOAD
      took the force clear, heated to 250C ("the hotter of 205C for this
      path's PLA and 250C for Polymaker polylite_asa -- Black"), the 50mm
      watched blast reached the extruder sensor after 1503mm driven (encoder
      1522.7), pushed 70mm by distance at 1.6mm/s (encoder 49.2mm, 70%),
      purged 103mm, and read **loaded on all three sensors**; then the purge
      dialog (60mm more) and park. Still open: whether the purge ran clean
      (Mike's eye), and the real-piece vs stuck-ball question -- it loaded
      either way, as designed.
      *Done when:* Mike confirms the purge colour, then this goes to dev.

      **Emulator, 2026-12-03 (`force_clear`):** with a piece from just
      above the toolhead sensor to the nozzle, the load names it, pushes it
      out with the new strand, and ends loaded. The purge colour is still
      the machine's to show.
- [ ] **Recovery from a stopped load, unload or park (54b88a6).** Four power
      losses on 2026-10-10 brought every path back as whatever the monitor
      last wrote, because the sequences only set states in memory; T2 came
      back 'partial' (parked at the gate) with its filament wedged past the
      toolhead sensor from a failed fill. *Verified 2026-10-11:* the boot
      turned that 'partial' into 'unknown' on disk and in memory, named
      SA_UNLOAD once, and queued no park. Then `SA_FORM_TIP TOOL=2` on it took
      the recovery branch: homed, toolchanger found T2 by its probe, unloaded
      (clear move 91%, extruder sensor cleared at 60.6mm), parked at the gate,
      formed nothing, and variables.cfg read 'partial' afterwards. The
      unload's own "what next?" dialog appeared at the end, and its LOAD would
      reload the end that jammed before it is snipped; the recovery now closes
      it (not yet seen). *Not yet run:* a load or park
      interrupted by a Klipper restart (the path
      should come back 'unknown', not 'partial'); `SA_PARK` with filament
      past the extruder sensor (should refuse). *Done when:* each has been
      seen on the machine.

      **Emulator, 2026-12-03 (`park_refuses_past_sensor`):** `SA_PARK`
      with the tip past the extruder sensor refuses and moves nothing. The
      restart-mid-operation case is not emulated; the model does not
      survive a Klipper restart.
- [ ] **The load blast stops on the extruder sensor (a1f186c).** Each
      extruder sensor pin is shared with an endstop on the drive motor, and
      the blast is a homing move capped at 110% of bowden_length_N, reporting
      fed length against calibrated. *Verified 2026-10-11, no motion:* Klipper
      came up with endstops on all six paths after its own automated MCU
      restart (CRC mismatch, expected -- the boards' config changed), and the
      filament sensors still report. First load (T2, 2026-10-11, after
      ea85c12 fixed an import that shut Klipper down before the first blast
      moved): **stopped at the sensor after 1440.6mm against 1448.4mm
      calibrated (-7.8mm), encoder 1453.9mm, no homing timeout.** The sync
      feed to the toolhead sensor then took 50mm instead of 40, because the
      polled approach used to overshoot the sensor by up to one 10mm step.
      The same load started from 'unknown' and parked first, as intended.
      Then T0-T2 back to back (2026-10-11): **T1 -2.7mm, T2 -8.3mm, and T0
      stopped 333mm EARLY** -- 1174.0mm against 1506.9mm calibrated, encoder
      1189.6. T0's own 10-09 loads blasted to ~1505mm on the encoder, so the
      calibration is right and the filament was 333mm further in than its
      park said. T0 had not moved since an auto-park on 10-09 -- the old park,
      before ba6400c, that could report "parked" with the filament still on
      the encoder. The polled blast would have driven those 333mm into T0's
      gears at 160mm/s, as it did to T1 on 10-10; this one stopped at the
      sensor and said why. No homing timeouts on any of the three boards.
      *Done when:* a
      load stops at the sensor and its fed length sits within a few mm of
      calibrated, on more than one path -- and the multi-board stop has not
      raised "Communication timeout during homing".

      Seen in passing 2026-10-11 (ba6400c, the park that escalates): T2's
      filament went back in further than a fresh insert, the auto-park said
      "still at the encoder after 50mm of retract -- further in than a fresh
      insert", retracted it back past the encoder and parked it 5.0mm before.

- [ ] **The status table fits by measurement, not by construction.** `_row_h`
      predicts the status row, the table header, the button bar and the
      padding before any of them exists, and each prediction has been wrong
      once. It is now set from a real allocation log and carries `_FIT_SLACK`,
      which is a margin rather than a fix. A panel that measured itself after
      the first allocation and sized the rows from that would not need either.
      *Done when:* the table fits any head count and font size without a
      constant that had to be tuned by looking at it.

- [ ] **Walk the twelve-step CALIBRATION GUIDE on KLIPPERSCREEN.** The
      load/unload side of the touchscreen IS now proved: Mike ran T0-T5
      through the panels on 2026-09-12, which is what shook out the selection
      border that never rendered, the toggle that could not change colour, the
      duplicated swatch and the sizing. The GUIDE is the part still unwalked.
      Mainsail is done --
      Mike ran every step through it on 2026-09-11, which is what the whole
      day's measurements came out of, so the web side of the chain is proven
      by a full pass rather than by inspection.

      The touchscreen has not been walked since the guide grew to twelve, and
      it is the side with the history: KlipperScreen keeps only the LAST
      prompt_text, its guide panel once sat on step 1 all session because it
      read a status field Moonraker had never sent, and its panels are copied
      rather than symlinked so they can silently run old code.

      Checked in the code, so it does not need discovering at the machine:
      `_emit_ui_prompt` collapses the body into one prompt_text unless
      `ks_line` is passed, and step 12 does not pass it -- so its prompts,
      including the three-button nozzle hunt, should arrive whole.

      *Done when:* one pass from step 1 to step 12 on the touchscreen without
      dropping out of the guide, with step 12's grid showing millimetres and
      its three-button prompt readable.

      **Emulator, 2026-12-03 (stage `ks`, the printer's KlipperScreen at
      800x480):** opened from outside, the touchscreen follows. Paged from
      the printer side, it shows every page, 13 with the new "Full speed",
      and never drops out. Step 12's grid shows millimetres (96.6mm, 97.7mm,
      100.0mm from this printer's data). There is a screenshot per page in
      `results/ks/target__candidate/screens/guide_NN.png`.
      Not covered: step 12's three-button nozzle-hunt prompt, which needs
      the calibration itself running. That and a real pass are still the
      machine's.
- [ ] **Mid-print runout stage 1 is built but the `low` branch is UNVERIFIED.**
      *Note, 2026-09-29:* from 2026-09-12 to 2026-09-29 this code was not on
      any branch at all — 91f15b2 deleted it while its message described
      adding it (see CLAUDE.md, the cycle, step 3). Restored and re-checked:
      `SA_SET_STATE TOOL=1 STATE=low` is accepted and the monitor returns it
      to `loaded`. That is the same half as before; the creating branch is
      still the unverified one.
      What has been exercised is only the recovery half: `SA_SET_STATE TOOL=1
      STATE=low` was accepted and the monitor returned the path to `loaded`
      within a second because its entry sensor still read FILAMENT. The branch
      that CREATES the state has never run, because it needs
      `print_stats.state == 'printing'` -- a real print job, not
      `idle_timeout`, which reads "Printing" for any gcode and is the bug this
      path works around. Commit 91f15b2 said "verified on the machine"; that
      claim covered the recovery branch only and Mike caught it.
      *Done when:* a print is running, the filament is pulled clear of a
      loaded path's entry sensor, and after the debounce the path reads `low`
      with its profile intact -- then feeding it back returns it to `loaded`.
      **The creating branch has now run, in the emulator (tests/update_compat stage `sim`, branch `emulator`), 2026-12-03:** T1's roll ran
      out under a print, the path read `low` with its PLA profile intact,
      and the flow watch paused once the tail passed the encoder
      (`flow_runout`). The machine run above is still what closes it.

- [ ] **Mid-print runout is designed but not built** — `docs/RUNOUT_MIDPRINT.md`.
      Today a roll running out mid-print sets the path `empty` and wipes the
      profile after 10s (`autoloader.py:636-645`) while the print carries on
      consuming the ~1400mm still in the tube. Designed: a `low` flag that
      keeps the profile, a budget clocked off **the encoder going quiet** (the
      tail passing it is measured, not estimated), a pause with a reserve, a
      purge to the extruder sensor to pin the tail, then reload and
      `purge = remaining + runout_purge_extra`.
      **This is what stops runouts producing the state `RECOVERY.md` exists
      for.** Two traps written up: the profile wipe fires while paused because
      `_is_printing()` reads False, so `low` must be excluded unconditionally;
      and net consumption must come from the extruder, never the encoder —
      direction is told, not sensed, so every retraction would count as feed.
      *`sensor_to_gear` is now bounded below 40mm* by the 2026-09-11 T1 load
      (sync feed ran 40.0mm from the extruder sensor to the toolhead sensor,
      and the gears are between them), so the reserve after the purge-to-clear
      is 50-90mm. An exact figure still wants a ruler on one toolhead.
      *Done when:* a real mid-print runout warns, pauses with the tail still
      short of the gears, swaps and resumes with no colour carry-over.

      **Partly built 2026-12-03 (branch `emulator`); see the status at
      the top of the doc.** The flow watch pauses when the tail passes the
      encoder. `SA_PURGE_TAIL` pushes the old filament out until the
      extruder sensor clears, and the existing force-clear load does the
      rest. The emulator ran the whole chain to a finished print. What is
      left:
      - the budget: spend the tube before pausing. It purged 1390mm in the
        emulator.
      - the doc's three open questions, which are Mike's.
- [ ] **Tip-forming calibration is designed but not built** —
      `docs/TIPFORM_CAL.md`. The last autoloader calibration still done by
      hand-editing a config. Form a tip, let the operator score it, save it
      **per product line** in `variables.cfg` — the tracked brand files are
      overwritten by `post_update.sh`, so a measured value written there is
      lost on the next update. Adds one link to the chain `cfg()` already
      resolves. One panel carrying the knobs, FORM TIP, and LOAD/UNLOAD, so a
      tuning session does not need a second screen.
      *Worth it because:* the shipped table has ONE measured row. PETG, ABS
      and ASA all carry PLA's -15C shear delta applied to a different print
      temperature, which assumes the delta transfers across glass
      transitions. Measuring PLA, PETG and one styrenic settles whether the
      table can honestly keep deriving.
      *Done when:* three materials are measured through it, saved to their
      product lines, and survive a reload — and the table either keeps
      deriving with evidence or stops claiming to.

- [ ] **Try a lower drive current for the wiggle check.** Mike's read from
      watching it: the drive is strong enough to rip filament out of the
      extruder gears rather than ease it. `selector_stall_current` already
      shows the pattern for a temporarily reduced current.
      *Done when:* a Branch B unload eases the tip out rather than snatching
      it, judged by watching the idler.

- [ ] **Make the Vue panel the end-user path, and polish it.** Mike's call
      2026-09-28, after checking what upstream is actually doing: the plugin
      needs Mainsail with custom-panel support, that support lives only in
      Lyx52's abandoned #2602 (bot-closed 2026-07-24, author never returned),
      and meteyou's system-panel refactor -- the likeliest route to a merged
      mechanism -- has **no branch, no issue and no timeline**. The repo has
      exactly three branches and none of them is it.
      So `main` currently ships a Mainsail panel that loads on this printer
      and nowhere else. `web/mainsail/AutoloaderPanel.vue` works on stock
      Mainsail at the cost of a rebuild per release, which is a real cost
      paid by us rather than a silent failure paid by the user.
      Keep `web/mainsail-plugin/` -- it is strictly better the day a
      mechanism lands, and it is the artifact that makes the case upstream.
      *Done when:* a fresh install on stock Mainsail shows a working panel,
      the rebuild step is documented or scripted, and the plugin is labelled
      as needing custom-panel support rather than presented as the default.

## Repo hygiene

None of this changes behaviour. It is what makes the repo followable.

- [ ] **17 remote branches for a project with three.** Delete what is spent:
      - `backup/pre-history-rewrite-2026-09-07` is the SAME COMMIT as
        `old-dev` (`f9eecd8a`). One of the two is pure duplication — keep
        `old-dev`, which CLAUDE.md documents, and drop the other.
      - five `claude/*` session branches, all five months old
      - six `printer-backup/known-good-*` snapshots, the newest six days old
      - `backup/2026-05-04-stable`, four months old
      *Done when:* `git ls-remote --heads origin` lists `main`, `dev`,
      `printer-dev`, `old-dev` and whichever backups you consciously keep.
## Deferred by decision

*(nothing deferred right now)*

---

*Add an item when something is left undone. Delete it when the thing it names
proves itself — not when it feels finished.*
