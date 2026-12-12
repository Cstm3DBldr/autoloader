# Working on the autoloader

This file is for anyone changing this repository, people and AI coding agents
alike. It says what the project is, where things live, and the rules that keep
it working. Read it before changing anything. Documentation for people using the
autoloader is in [docs/](docs/); the [README](README.md) links to all of it.

## What this is

An automatic filament loader for a Klipper toolchanger. It was built on a Voron
StealthChanger with six toolheads, and the number of paths is a setting. Each
toolhead has its own filament path, and the autoloader acts in two cases only:

- a roll runs out, and the path is loaded again from a new roll
- between prints, one filament is unloaded and another loaded

**It is not an MMU.** A tool change is a mechanical head swap done by the
toolchanger, and the filament never leaves its path during one. There is no gate
feeding a shared toolhead and no color change on one toolhead mid-print. Keep
changes inside that scope.

Planned and not built: more than one channel per toolhead, joined by a splitter
after their encoders and offered to the slicer as extra tools. See
[ROADMAP.md](ROADMAP.md). Until that is built, every path feeds exactly one
toolhead.

### The machine

The lanes sit side by side. Each has its own entry sensor, its own encoder and
its own tube to its toolhead, and nothing about a lane moves. One drive gear
rides a selector carriage along the lanes, and a servo presses it onto whichever
lane needs driving. At the toolhead, an extruder sensor sits before the extruder
gears and a toolhead sensor after them.

Each encoder sits just after the drive gear on its own lane and is never
shared, so it measures that lane all the time. That is what makes fast loads
safe, and what gives jam and run-out detection during a print, when the drive
gear is somewhere else. [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md) has the
full picture.

Two facts to know before touching motion code:

- **The encoders cannot sense direction.** They are single-channel.
  `sa_encoder.py` adds `mm_per_pulse × direction` per pulse, so the count is
  always right and the sign is right only if something called `set_direction()`.
- **Klipper samples an encoder pin every 2ms** (`QUERY_TIME` in Klipper's
  `buttons.py`). These encoders change state about every 1.9mm, so above
  roughly 235mm/s counts are missed while the filament moves perfectly well.
  `SA_CALIBRATE_ENCODER_SPEED` measures the real ceiling per path.

### Happy Hare

[Happy Hare](https://github.com/moggieuk/Happy-Hare) is a fair reference for the
ERCF-style mechanics (selector, drive gear, servo), the encoder calibration idea
and the style of a Klipper extra. **Do not copy its code.** Both projects are
GPL-3.0, so reading it is fine, but reusing it would make this a derivative of a
design built for a different job. If something you write resembles it closely,
simplify it for one path per toolhead.

## Where things are

| Path | What it is |
|---|---|
| `klipper/extras/autoloader.py` | The `[autoloader]` section: settings, every G-code command, the status object, the path-state monitor, the flow watch and the material check |
| `klipper/extras/sa_motion.py` | Motion primitives: servo, selector, drive, idle timeouts |
| `klipper/extras/sa_sequences.py` | Load, unload, park, recover, tip forming |
| `klipper/extras/sa_calibration.py` | Every calibration, and `_GUIDE`, the one definition of the calibration guide |
| `klipper/extras/sa_encoder.py` | `[sa_encoder]`: pulse counting through Klipper's buttons module |
| `klipper/extras/sa_led_animator.py` | Idle toolhead LED effects. Does nothing unless the opt-in LED config is installed, and takes its chains from `_sa_led_vars` there |
| `moonraker/sa_moonraker.py` | Moonraker component: REST endpoints, and running `post_update.sh` after an update |
| `autoloader/*.cfg` | The config the printer includes. `autoloader.cfg` pulls in `pin_aliases.cfg`, `hardware.cfg`, `parameters.cfg`, `macros.cfg` and, last, the user's `user.cfg` |
| `autoloader/examples/` | The opt-in LED config, in two files so the macros that share names with the stock Voron LED file stay separate. See [docs/LEDS.md](docs/LEDS.md) |
| `installer/` | The install menu: `Kconfig`, a pin map per board in `boards/`, `detect.py` (reads the printer, pre-fills answers, refuses an unbootable combination), `generate.py` (answers plus `templates/` give the three generated cfgs), `conf_edit.py` (marked blocks in files the user owns), `upgrade_answers.py`, `confirmed_versions.env` |
| `install.sh`, `post_update.sh` | Install, uninstall and restore; the sync run after every update |
| `KlipperScreen/` | Touchscreen panels (`panels/`), their shared modules (`sa_*.py`), the startup add-on (`addons/`) and the menu file |
| `web/mainsail-plugin/` | The Mainsail panel, loaded at runtime as a plugin. Its README says which Mainsail it needs; stock Mainsail and Fluidd show the guide as dialogs instead |
| `filaments/brands/*.cfg` | Filament profiles, one file per brand |
| `scripts/` | Drift and docs checks, `verify.sh`, restart helpers, the Mainsail plugin and KlipperScreen hook helpers, and `shoot_guide.py`, which photographs every guide page on both screens for `docs/SETUP.md` (runs on a PC) |
| `tests/` | Tests that run without a printer, and `install_sandbox.sh`, which runs on one and changes nothing on it |
| `docs/` | User documentation: `SETUP.md` is the whole route from parts to the first load, and how it works inside is in `HOW_IT_WORKS.md` and `RECOVERY.md`. Planned work is in [ROADMAP.md](ROADMAP.md) |
| `References/hardware_pinouts/` | Board pinout images. Never copied to a printer |

## Where each file goes on a printer

| Repo | On the printer | How |
|---|---|---|
| `klipper/extras/*.py` | `~/klipper/klippy/extras/` | symlink, made by `install.sh` |
| `moonraker/sa_moonraker.py` | `~/moonraker/moonraker/components/` | symlink, made by `install.sh` |
| `autoloader/*.cfg` | `~/printer_data/config/autoloader/` | copied by `post_update.sh` |
| `autoloader/examples/*.cfg` | `~/printer_data/config/autoloader/examples/` | copied |
| `filaments/brands/*.cfg` | `~/printer_data/config/autoloader/filament_profiles/` | copied without deleting, so a brand file the user added survives |
| `KlipperScreen/panels/sa_*.py` | `~/KlipperScreen/panels/` | copied |
| `KlipperScreen/sa_*.py` | `~/KlipperScreen/` | copied |
| `KlipperScreen/addons/*.py` | `~/KlipperScreen/addons/` | copied |
| `KlipperScreen/sa_klipperscreen.conf` | `~/printer_data/config/` | copied, and included from `KlipperScreen.conf` unless that file defines the autoloader menu itself |
| `web/mainsail-plugin/dist/` | `~/mainsail/plugins/`, registered in Moonraker's database | `scripts/mainsail_plugin.py` |
| `scripts/patch_klipperscreen.sh` | edits `~/KlipperScreen/screen.py` | run on every update, because a KlipperScreen update replaces `screen.py`. Stands aside where KlipperScreen has its own add-on hook |

**Files the user owns.** These live in `~/printer_data/config/autoloader/`, are
never in the repo, and no update writes them:

- `variables.cfg`: every calibration result. Nothing else holds a copy.
- `user.cfg`: written once by `install.sh` and included last, so its values
  override `parameters.cfg`. `SA_SET_CONFIG` edits it one line at a time. It
  holds the LED switch.
- `leds/`: the user's adapted LED config. Created empty; nothing ever copies
  into it or deletes from it.
- `sa_ui_prefs.json`: touchscreen accent colors.
- `.autoloader-defaults.json`: what each template default was at the last
  generate, so a refresh can tell a value nobody chose from one the user set.
  Safe to delete.

**Adding a file?** Add it to the table above, and to `post_update.sh` if it is
copied or `install.sh` if it is linked.

### How a change reaches a printer

- Moonraker's Update Manager pulls the branch. `sa_moonraker` then runs
  `post_update.sh` whenever the checkout differs from the last synced revision,
  at Moonraker start and again when Klipper comes back ready.
  `[sa_moonraker] auto_sync: False` turns that off.
- **`FIRMWARE_RESTART` does not reload Python.** It re-reads the config, but
  Klipper keeps every module it already imported. A change to `klipper/extras/`
  or the Moonraker component needs the service restarted:
  `scripts/klipper_service_restart.sh`. It posts to Moonraker on localhost, so
  set `SA_HOST` when running it from another machine.
- `sudo systemctl restart` over a non-interactive ssh fails asking for a
  password, and with `2>/dev/null` after it, it reports nothing and does
  nothing. Use `scripts/service_restart.sh KlipperScreen`, which checks that the
  process really changed.
- `scripts/can_restart.py` refuses a Klipper restart while a heater is on or a
  nozzle is above 60C. A toolhead board shuts itself down when the host goes
  away with its heater on, and stays down until a `FIRMWARE_RESTART`.
- Run `scripts/verify.sh` after a deploy. It checks generated-config drift,
  links, services and recent log errors.

## One source of truth

Every place that restates a fact is a place that goes stale. Here it happened
to the calibration step list (four copies, all different), to a menu that
listed five of eleven steps, and to the command reference. Each was found by
hand, months later.

1. **Derive, do not restate.** One place owns the fact and everything else asks
   it at runtime. `_GUIDE` is the model: the backend resolves its pages into the
   status object and every UI renders what it is given, so no UI can disagree
   with it because no UI describes it.
2. **When it cannot be derived, make it checkable.** Two copies a script
   compares are survivable; two copies only a person compares are not. Add the
   comparison to `scripts/check_drift.py`.
3. **Only then write it twice,** and say in each place that the other exists.

Generated, never edited by hand (run `python3 scripts/gen_docs.py`):
`docs/COMMANDS.md` from the command descriptions and `macros.cfg`,
`docs/CONFIGURATION.md` from `parameters.cfg`, the version table in
`docs/INSTALL.md` from `installer/confirmed_versions.env`, the calibration
steps in `docs/SETUP.md` from `_GUIDE`, and `docs/images/wiring_<board>.svg`
from each board's pin map in `installer/boards/` (plus `CONNECTORS` in
`gen_docs.py`, which says which printed connector each pin is on). A command's
description is its documentation, so write it for the person reading the
reference.

`python3 scripts/check_drift.py` needs no printer and exits non-zero on drift:

| Check | Compares |
|---|---|
| commands | every registered command against `docs/COMMANDS.md`. Commands whose description starts `Internal:` are left out on purpose |
| guide numbering | `_GUIDE`, `_STEP_TOTAL`, `_STEP_NAMES` and both lookup tables, including the prefix trap: `SA_CALIBRATE_ENCODER` listed before `SA_CALIBRATE_ENCODER_SPEED` makes the longer one unreachable |
| parameters | every setting in `parameters.cfg` against what the code reads |
| extras | every `klipper/extras/*.py` is linked by `install.sh` and named in this file |
| installer | every Kconfig question changes something |
| generated docs | the generated pages and wiring diagrams are current |
| CONFIG page | the touchscreen CONFIG page offers exactly what `SA_SET_CONFIG` accepts |
| guide screenshots | every `_GUIDE` step has its touchscreen and Mainsail picture in `docs/images/guide/`. It cannot tell a stale picture from a current one: re-take a page's pictures with `scripts/shoot_guide.py` when you change it |

**Known pairs nothing checks.** Change both halves:

- `autoloader/*.cfg` and `installer/templates/*.cfg`. The templates carry
  `{{VAR}}` and loops, so a line-by-line comparison is not possible.
- `KlipperScreen/sa_klipperscreen.conf` and a `KlipperScreen.conf` that defines
  the autoloader menu itself. On such a printer the shipped file is inert.
- `KlipperScreen/sa_path_state.py` and `saEffectiveState` in
  `web/mainsail-plugin/src/mixin.ts`: how a path's state is read from its
  sensors and its stored state, on the touchscreen and on the web.

## A change is confirmed on a machine

A commit is a confirmed change, not an attempted one. Run it on a printer,
measure it, then commit, and say in the message what was measured rather than
what was intended. Work in progress can go on a branch a test printer follows;
nothing reaches `main`, which is what users install, until it has run.

This rule exists because three "fixes" once went in on one day before anyone
checked. One added a move that changed the reading by nothing. One was a theory
whose arithmetic fitted both observations exactly and was still wrong. The third
was two days of touchscreen changes that never loaded, because the restart had
failed silently, and it hid three other bugs behind it.

When a size or a timing is wrong, instrument it and read the log rather than
adjusting a constant by feel.

What runs without a printer: `scripts/check_drift.py`,
`scripts/check_owner_attrs.py` (finds `owner.<attr>` references nothing
defines, which would shut Klipper down only when that one command runs), and
every `tests/test_*.py`, each with plain `python3`. `tests/install_sandbox.sh`
runs a fresh install on a printer inside a fake home directory, touching
nothing; it installs the committed state, so push first.

## Klipper config rules

1. A `[board_pins]` block's name must match its `[mcu name]` exactly, or Klipper
   reports "Unknown pin chip name".
2. Pin polarity (`^` pull-up, `!` invert) goes on the line that uses the pin in
   `hardware.cfg`, never in `pin_aliases.cfg`.
3. The last alias in a `[board_pins]` block has no trailing comma.
4. Include order is fixed: `pin_aliases.cfg`, `hardware.cfg`, `parameters.cfg`,
   `macros.cfg`. `parameters.cfg` refers to hardware sections, so it comes
   after them.
5. Never define a second `[mcu]`. The main one is the user's, in `printer.cfg`;
   the autoloader board's is in `hardware.cfg`.
6. No `^` on an output pin such as a step pin: `^chip:pin` fails, `chip:pin`
   works. On input pins `^!chip:PIN` is fine.
7. The selector endstop's polarity depends on how the switch is wired.
   `SA_TEST_ENDSTOP` settles it per printer and writes the answer to `user.cfg`.
   An inverted endstop reads TRIGGERED off the switch, so homing stops at once
   and calls that zero.

## Code rules

Each of these was learned on a machine. The reason is given so the rule can be
judged rather than followed blindly.

### Scope and structure

- Load and unload sequences live in Python (`sa_sequences.py`), not in macros.
  `macros.cfg` holds thin wrappers.
- One drive motor serves every path. Do not add per-path feed motors.
- Do not modify `printer.cfg`, klipper-toolchanger or Klipper's own files. The
  installer adds exactly one marked include to `printer.cfg`, and only once the
  board address is known.
- When a Kconfig question is added, add its old behavior to
  `installer/upgrade_answers.py`. Otherwise an update gives an existing printer
  an answer it never chose: a missing toolhead board name once came out as
  `CHANGE_ME` in every sensor pin, which stops Klipper.

### During a print

- **A problem during a print pauses it with a dialog. It never fails the
  print.** The operator can fix most things in a pause; nobody can fix a
  cancelled print.
- Do not add `insert_gcode` to the entry sensors. Klipper's runout helper fires
  it only when `idle_timeout` does not read "Printing", which it does during any
  G-code, including another path's auto-park. It also consumes the edge, so
  the second of two spools inserted quickly was never parked. Auto-park belongs
  to the `[autoloader]` state monitor's queue.
- `_is_printing()` reads False while a print is paused. Anything that must hold
  through a pause has to ask `_print_state()` for `'paused'` as well: a path
  whose roll ran out inside a pause was once emptied, and its profile wiped,
  with a tube of filament still in it.

### Filament profiles

- The printer decides when a profile is cleared, never a UI. The monitor wipes
  a profile once the entry sensor has read empty for `runout_timeout`, keeps it
  while the entry sees filament, and stashes what it wipes. A UI may offer a
  CLEAR button; it may not clear on a schedule. A touchscreen timer that did
  once wiped three profiles on paths with filament at the gate.
- `SA_RESTORE_PROFILE` is never automatic. Restoring on re-insertion is right
  when the same spool goes back and dangerous when a different one does: the
  machine would report one material while holding another and heat to the wrong
  temperature. The monitor says a stash exists; the operator confirms.

### Motion, homing and the operator

- Do not wait for `SA_RESPOND` with a blocking `reactor.pause()` loop: the
  G-code mutex blocks it. Use the calibration state machine (below).
- Do not add "are you ready?" prompts. Starting the command was the
  confirmation.
- Homing is on the physical endstop only. No sensorless or stallguard homing.
- Do not report homed without evidence. An endstop that already reads TRIGGERED
  is backed off first, because a stop-on-endstop move stops at once and Klipper
  calls that success; and the switch must read TRIGGERED at the end, or homing
  raises. A position restored after a restart is kept but is not homed: it
  assumes nothing moved while the power was off.
- Before asking the operator to move filament by hand, release the drive motor.
  The gear holds the filament and the motor holds the gear, so engaging the
  servo alone locks it solid: engage, then `drive_disable()`. Re-energize while
  anything is measured, and release again before the next reposition.
- Feed into an extruder only with the head at the purge position, where a load
  does it. On the Voron one toolhead's tip jammed just past its gears every
  time the head was on the cooling pad, and never at the purge position.
- Use the gate exit as the hand-measurement datum: set the tip flush, feed,
  measure what sticks out. It needs no tape or marker.
- A hand test cannot pass on a reading alone when the reading is what is under
  test. A dead or unplugged sensor reads CLEAR, so `SA_TEST_ENTRY_SENSORS` asks
  the operator to confirm the empty state instead of reading it, and
  `SA_TEST_ENDSTOP` passes only after seeing both states.

### Encoders and measurement

- Do not reset an encoder before `servo_engage()`. Engaging jitters the drive
  ±0.8mm three times to seat the gear, and with the direction already set
  forward all 4.8mm counts as feed. Seat first, reset second. Engaging a gear
  that is already engaged seats nothing, so it returns early unless
  `force_seat=True`.
- Repeated calibration passes are samples of one quantity. Run them all from
  the same starting value, average the ratios, show the spread, and refuse to
  save when they disagree by more than a few percent. Feeding each pass the last
  one's answer makes a chain where the last pass decides. Size the pass against
  human error: a few millimeters of eyeballing is 3% of 100mm and 1% of 300mm.
- When the question is speed, do not measure the encoder against the stepper.
  They are the machine's only two references, so a fault present at every speed
  is charged to whichever speed is on screen. Reference a speed sweep to its own
  slowest pass, which cannot alias, and report the scale error separately.
  Report millimeters next to percent: changing the distance is what tells a
  fixed offset from a proportional one.
- A short encoder count is not proof of a drive fault, because a motor losing
  steps looks exactly like an encoder missing counts. `SA_VERIFY_FEED` is the
  referee: one pass, measured with a ruler.

### Tip forming

- In the per-material tip table, only PLA, PETG and ASA are measured. The other
  rows are typical print temperatures offset by PLA's measured difference, and
  the materials measured since show that difference does not carry over. Keep
  the table labelled that way.
- Cold shear was removed: on the same path, same day, it never beat the cooling
  moves alone. It is in the project's history if a material with a very
  different glass transition ever needs it.

### Files on the printer

- Never delete `~/printer_data/config/autoloader/` as a whole. It holds
  `variables.cfg`, which exists nowhere else, plus `user.cfg` and `leds/`.
  Uninstall copies those aside first.
- Never put a user-editable setting in a tracked file. `post_update.sh`
  overwrites everything it copies. Settings go in `user.cfg`.
- LEDs stay off by default, and nothing ships into `autoloader/leds/`. LED
  hardware is the least portable part of a build, and the status macros collide
  with the stock Voron file (Klipper uppercases macro names, so a collision
  stops Klipper from starting).
- Name a backup `<file>.<YYYY-MM-DD-HHMMSS>.bkp`, or Klipper's own
  `printer-YYYYMMDD_HHMMSS.cfg` for `printer.cfg`. Mainsail hides those and
  shows anything else in the user's config list.

## Touchscreen and web

### Data from Moonraker

- **Do not replace KlipperScreen's subscription.** Moonraker keeps one per
  connection and delivers only what that connection asked for, so subscribing
  again with a smaller set silently drops the rest: the host's temperatures
  stop changing. `install_subscription_merge` wraps the subscription call so
  every call sends the union. If the wrap cannot be installed, poll instead.
- **A subscription delivers changed fields only.** A field that has not changed
  since subscribing has never been sent and is simply absent. Seed with a
  one-shot query after subscribing, and in every panel's `activate()`:
  `printer/objects/query?autoloader`.
- **Do not populate a panel only in `activate()`.** KlipperScreen adds the
  content, calls `process_update`, then `activate()`, and only then
  `show_all()`, so a panel's first construction can be built but not shown.
  Re-render on `GLib.idle_add` after activating.
- Every panel reads a path's state through `KlipperScreen/sa_path_state.py`, so
  no two screens disagree on what is loaded. The web panel's copy is in
  `mixin.ts`; change both.
- Escape dynamic text before `set_markup`: material names can contain `&` and
  `<`.

### Button styles (`KlipperScreen/sa_button_style.py`)

- `make()` adds two classes: a KlipperScreen color class that carries the
  theme's color, and an `sa-*` class that adds only an accent underline.
  Change a style with `restyle()`, never by swapping the `sa-*` class alone,
  which changes nothing visible and leaves the old color class behind.
- State rules are written `button.<class>`, because a bare class loses to the
  theme's own `button.colorN`.
- Disabled is an opacity rule, the one property no theme argues over.

### Settled layouts

These were settled on an 800x480 screen. Restore them if a change disturbs them,
unless the change is to the layout itself.

- **Home (`sa_home.py`).** Two large tiles on top, STATUS and LOAD/UNLOAD, each
  with an icon at twice the standard scale, a label and one preview line, built
  by `_build_hero_btn()` because the stock button cannot hold a preview. Below
  them a fixed 110px row: MACROS, CALIBRATION, SETTINGS, CONFIG, in that order.
  No decorative bars.
- **Status (`sa_main.py`).** A status row (SELECTOR, DRIVE GEAR, DRIVE SPEED,
  ACTIVE PROCESS) that cannot scroll away, over a table that shows every head,
  up to six, without scrolling. `_row_h()` budgets the button bar, the padding,
  the status row and the table header; those figures were measured, and
  `_FIT_SLACK` exists because fitting by three pixels is luck. Column spacing
  is 0 with `.sa-cell` padding inside each cell, so a selected row paints as one
  band. The ENCODER column has a fixed width, or a long reading pushes the other
  columns sideways. Status tiles have two lines, never three. The FLOW tab swaps
  the same rows to the flow watch's columns.
- **Load and unload (`sa_load_unload.py`).** Each path button is a 3-column
  homogeneous `Gtk.Grid` (tool, swatch, material), so the swatch sits at the
  exact center whatever the label widths. Swatch 36 to 48px. Button height is
  capped at 72px so a 2x3 grid leaves the action bar on screen.
- **Action (`sa_post_load.py`).** Title, then the head grid, then six buttons
  in two rows: PURGE 60mm or LOAD SAME, PARK, CLEAN NOZZLE; LOAD, UNLOAD, EXIT.
  The head the panel is about arrives selected. No confirm button and no
  toggle: the head is a noun and each button a verb that acts at once. No
  scrolled window. LOAD and UNLOAD are gated on the head's state, and exactly
  one is armed.
- **Macros (`sa_macros.py`).** DAILY, then DIAGNOSTICS, then one OPEN
  CALIBRATION GUIDE button. Never a list of calibration steps: a shortcut
  listing a subset looks complete. Section headers use a fixed point size, never
  an em-based size or letter spacing, which measure differently on the first
  render and push the screen off its edge. The trailing `vexpand` spacer, the
  `Gtk.Notebook` (not `Gtk.Stack`) and the pinned content height each fix a
  first-render bug; keep them.
- Color-picker chips are 60x70 with a 40px swatch.

## Prompts

A prompt is read standing at the machine on a 480px screen, where the buttons
leave room for three or four lines. The guide page explains; the prompt asks.

- **Send the body as one `prompt_text`, unless you pass `ks_line`.**
  KlipperScreen keeps only the last `prompt_text` line; Mainsail renders one
  paragraph per line. `_emit_ui_prompt(..., ks_line=…)` uses that: the body goes
  out a line at a time for the web, and `ks_line` goes last for the
  touchscreen. `ks_line` must make sense on its own.
- **Lead with the instruction**, not the reading or the diagnosis.
- **Budget about 150 characters** with two buttons, less with four.
- **Put the reasoning on the guide page** for that step. It scrolls, and it says
  the same thing on both screens.
- **Say what a reading means**, not just what it is: "It now reads TRIGGERED.
  That means the carriage is on the switch."
- **Never describe behavior the machine no longer has.**

## Calibration

The calibration guide is the sequence. `_GUIDE` in `sa_calibration.py` holds
every step in order, with its live value, what to expect and what to check, and
every UI renders exactly that. To change the order, change `_GUIDE`; nothing
else describes it, so do not write the step list anywhere else. The steps in
`docs/SETUP.md` are generated from it.

Calibrations run as a non-blocking state machine:

- `owner._cal_state` is the current phase, such as `'sel_confirm'`.
  `owner._cal_data` carries data between phases.
- `SA_RESPOND VALUE=x` calls `calibration.respond()`, which dispatches to that
  phase's handler. `SA_RESPOND VALUE=abort` always cancels.
- Each phase runs to completion, then finishes or sets the next state and
  prompts.
- State is cleared on a Klipper restart, so nothing wakes up mid-calibration.

Results go to `variables.cfg` through `save_variables` and apply at once: no
`SAVE_CONFIG` and no restart.

Every calibration asks before it writes: `SAVE <value>` / `DON'T SAVE`, with
the value saved now beside the new one. People run a calibration to see what a
suspect part reads, and a bad reading saved over a good one breaks a path that
was working. The only exceptions are the hand tests, which record nothing but a
pass.

## Writing

- US English.
- Write for the person at the printer: plain words, the instruction first.
- The README stays short and links. Depth goes in `docs/HOW_IT_WORKS.md`.
- Nothing personal in the repository: no names, addresses, host names, or
  anything about one person's printer that is not the autoloader.
- Absolute dates, never "yesterday" or "last week".
- In documentation, every command gets its own code block, so it can be copied
  without picking it out of a group.

## Before you commit

Run each of these; every one exits non-zero on failure.

```
python3 scripts/check_drift.py
```

```
python3 scripts/check_owner_attrs.py
```

```
for t in tests/test_*.py; do python3 "$t" || echo "FAILED: $t"; done
```

If you changed the Mainsail plugin, build it and commit `dist/` with the source:

```
cd web/mainsail-plugin && npm run build
```

## License

GPL-3.0-or-later. Klipper, Moonraker and Mainsail are GPL-3.0 and KlipperScreen
is AGPL-3.0, and a Klipper extra runs inside Klipper's own process using its
internal interfaces.
