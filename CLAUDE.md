# Autoloader — Claude Code Project Instructions

## What This Project Is
A filament auto-load and auto-unload system for a Voron StealthChanger 3D printer
with 6 independent toolheads. Each toolhead has its own filament path; this system
automates loading when a roll runs out and swapping filament color between prints.

This is a NEW original project. It is NOT a port or fork of any existing project.

**Use case:** Multi-toolhead printer. Tool changes are handled by the toolchanger
(mechanical head swap). This system only acts when:
- A roll runs out → auto-load new filament to that toolhead
- Manual swap between prints → unload old, load new filament

**NOT an MMU — today:** Filament never leaves the path during a tool change. No
gate selector that moves to filament. No color changes mid-print on a single
toolhead.

**Planned later, not built (Mike, 2026-10-12):** more than one channel per
toolhead — channels joined by a splitter after their encoders, presented to the
slicer as extra tools (T6, T7...), up to the 4-16 lanes per toolhead Happy Hare
offers. "We are building a multitool head system then adding in happy hares
features." The single-channel scope above stands until that is built, and the
Happy Hare rule below still holds: reference it, never copy it. Design notes are
in TODO.md under "Requested, not built".

---

## Printer Access
- SSH:         pi@192.168.1.214
- Config path: ~/printer_data/config/autoloader/
- Repo path:   ~/autoloader/

## GitHub
- Repo: https://github.com/Cstm3DBldr/autoloader.git
- Branch: main
- Commit and push after any change that works on the printer

## One-Time Manual Edits Made Outside the Repo

These printer-side edits live OUTSIDE `~/autoloader/` and are not
synced by `post_update.sh`. They're documented here so a fresh install
on a new printer (or a `git stash` / restore of `~/printer_data/config/`)
knows what manual hooks to reapply.

- **`~/printer_data/config/KlipperScreen.conf`** — carries the live
  autoloader menu entries:
  ```
  [menu __main autoloader]
  name: Autoloader
  panel: sa_home
  icon: autoloader

  [menu __print autoloader]
  name: Autoloader
  panel: sa_home
  icon: autoloader
  ```
  Note `KlipperScreen/sa_klipperscreen.conf` in this repo declares the same
  menus and is copied to `~/printer_data/config/` by `post_update.sh`, but
  **nothing includes it** — KlipperScreen.conf does not `[include]` it, so it
  is inert on this printer. The repo copy is kept in step for a fresh install;
  the file above is what actually renders. Change both, or the change appears
  to do nothing.

- **`~/printer_data/config/Toolchanger/Tool-Heads/T5.cfg`** — line 71's
  commented `detection_pin` read `et4:PB6`, T4's pin. Corrected to `et5:PB6`
  (2026-09-03). Still commented, so no functional change — but if tool
  detection is ever enabled, the uncorrected line would have pointed T5 at
  T4's board. Pre-edit file preserved as `T5.cfg.2026-09-03-215151.bkp`.

  Note the pins cannot simply be uncommented: `detection_pin` and
  `[tool_probe TN] pin:` are both `etN:PB6`, and Tap already owns it, so
  enabling detection needs a different free input plus a physical dock
  switch. It is not a second Z endstop — `detection_pin` registers a button —
  but it is a pin conflict. The software route avoids the question entirely:
  `tool_probe_endstop` already identifies the mounted tool as the one probe
  not triggered.

- **`~/printer_data/config/macros.cfg`** — two empty macros, `M632` and
  `M633`, appended 2026-12-02. Bambu Studio writes them into the prime
  tower's nozzle-change block; Klipper answered "Unknown command" and
  KlipperScreen raised an error popup twice per tool change. Pre-edit file
  preserved as `macros.cfg.2026-12-02-*.bkp`. Printer config, not the
  autoloader's -- a fresh install on a printer sliced in Bambu Studio wants
  the same two lines.

  **`[gcode_arcs]` in the same file, after M633**, 2026-12-04. Bambu Studio
  ends every print with a spiral lift, `G17` then `G3 Z.. I.. J0 P1`. Klipper
  answered "Unknown command" to both and skipped the lift. The text is in
  `tests/update_compat/lib/printer_edits.py`. Pre-edit file:
  `macros.cfg.2026-12-04-012519.bkp`. Restarted 01:25, and `G17` is now
  accepted. The lift itself has not yet been seen at the end of a print.

  **`CANCEL_PRINT` in the same file**, 2026-12-03 (Mike: "fix the macro and
  add cancel"). Its retract (`G1 E-1.0`) refused a cold nozzle with "Extrude
  below minimum temp". That stopped the macro before `CANCEL_PRINT_BASE`, so
  the print stayed paused. That is every material-check pause, which comes
  before line 1 with nothing heated. Now the retract runs only when the
  nozzle can extrude. `T0`, the safe move and `PARK_ON_COOLING_PAD` run only
  when the printer is homed, and `T0` also needs the toolchanger `ready`.
  - The text lives in `tests/update_compat/lib/printer_edits.py`. The
    emulator tests it from there, and running that file against the config
    directory made the edit on the printer.
  - Pre-edit file: `macros.cfg.2026-12-03-*.bkp`.
  - A fresh install wants the same guards in its own cancel macro, if the
    autoloader's material check is on.

- **`~/printer_data/config/Toolchanger/calibrate-offsets.cfg`** —
  `CALIBRATE_TOOL_OFFSETS` rewritten, installed 2026-12-04 23:25 (Mike: "there
  should be a custom single command that runs them all automaticlly").
  - One command does T0 first, then every other tool, then T0 again to
    check for drift.
  - Each nozzle is held at 150C while it is cleaned and measured.
  - Nothing is staged until every check passes; `SAVE=0` only reports.
  - It also sets `samples_tolerance_retries: 3` under `[tools_calibrate]`.
  - The text lives in `tests/update_compat/lib/printer_edits.py`. It is
    tested by `tests/test_calibrate_tool_offsets.py` and the emulator's
    `tool_offsets*` scenarios.
  - Pre-edit file: `calibrate-offsets.cfg.2026-12-04-232556.bkp`.
  - Later edits from the same file, each with its own `.bkp`:
    - the bed is heated and soaked before G28/QGL (2026-12-04);
    - `TEMP` below 40 is refused, and there is a 3s pause before
      SAVE_CONFIG (2026-12-05). Without the pause, the save shut down the
      Manta while it was still driving the bed.
  - **Run it cold:** `CALIBRATE_TOOL_OFFSETS TEMP=40 REPEAT=2`. At 150C the
    pin touches crept by up to 0.31mm. Cold, with brushed nozzles, they
    repeat within 0.0125. First saved this way 2026-12-05 02:45; TODO.md
    has the table.

- **`~/printer_data/config/autoloader/leds/leds.cfg`** (the user's own LED
  copy, which updates never touch) — `_SA_LED_ACTIVE` now lights the mounted
  nozzle white while `print_stats` reads `printing`, 2026-12-02. The same
  edit is in `autoloader/examples/leds_core.cfg`; an install that copied the
  example before that date keeps the old "nozzle off" until its copy is
  edited too. Pre-edit file preserved as `leds.cfg.2026-12-02-*.bkp`.

- **`~/printer_data/config/Toolchanger/toolchanger.cfg`** — at the end
  of `[toolchanger] after_change_gcode:`, added:
  ```
  _SA_LEDS_INIT_ALL ACTIVE={tool.tool_number}
  ```
  This refreshes every toolhead's status LEDs after each toolchange.
  The macro is defined in the LED config, which is **opt-in** — only add
  this hook on a printer that enabled LEDs, or every toolchange errors on
  an unknown command. The pre-edit file
  is preserved on the printer as `toolchanger.cfg.2026-05-05-215614.bkp`.

- **Pickup wipe, 2026-12-03** (Mike: "include a nozzle cleaning when it
  picks up a new tool head"). Backups of the files before any wipe:
  `*.2026-12-03-010356.bkp`. The current version was installed 12:54 and
  loaded (RESTART, ready); not yet run on the machine.
  - `Toolchanger/toolchanger.cfg` pickup_gcode now wipes at the brush
    whenever the nozzle it picked up is at or above min_extrude_temp. That
    replaced the commented `#_WIPE_NOZZLE`, which would have swept X along
    the row of docks.
  - Crash detection is off while it brushes.
  - **The brush and the cooling pad are on the gantry** and move with the
    toolhead in Z, so they meet the nozzle at any height up to **540, the
    highest a nozzle cleaning can be done at** (Mike). That limit is
    `_WIPE_NOZZLE`'s `variable_max_z`. A pickup leaves the toolhead at
    554.2-555.0 (park_z 550.2-551.0, plus the path's +4), so the wipe first
    drops to 540 at safe_y, clear of the docks, then brushes.
  - **Then it rides down to the print's height parked on the cooling pad**
    (`PARK_ON_COOLING_PAD`, then `G0 Z` to the restore height), so ooze on
    the way down goes into the pad (Mike: "park on the cooling pad on the
    ride down z if the cleaning finishes before it reaches the print
    height"). The wipe always finishes first. It is not spread over the
    ride: with max_z_accel 400 against XY's 20000, Z would stop at every
    stroke end. No Z to restore, no pad.
  - `macros.cfg`: the brush location is `_WIPE_NOZZLE`'s `variable_x/y`
    (80, 350), and `_CLEAN_NOZZLE` reads them. `variable_max_z: 540` sits
    beside them.
  - The first version, installed at 01:03, dropped Z to 10 at the brush on
    every hot pickup, all the way from ~554 during a print. It was based on
    the belief that the brush sat at a fixed Z10. It was replaced at 12:54,
    before it ever ran; that version is `*.2026-12-03-125455.bkp`.
    The autoloader's `SA_CLEAN_NOZZLE` needs nothing either: it wipes at
    `load_park_z`, and has always reached the brush.

- **The 2026-12-02 software update** (Mike: "merge and update all files
  needed"). Each edited file has a `<file>.2026-12-02-HHMMSS.bkp` beside it.
  Everything is in `docs/UPDATE_TEST.md`, under "On the printer".
  - **Versions are pinned by hand.** Klipper `b13ae529a` sits on `master`
    behind origin, so Update Manager offers Klipper master. **Never take it,
    and never press "Update all":** no klipper-toolchanger release starts on
    it. The toolchanger is at `94756df`, Moonraker v0.11.0-11 and
    KlipperScreen `7aeb1d46`. KlipperScreen has no Update Manager entry, so
    it only ever updates by hand.
  - **`homing.cfg`.** Since toolchanger 94756df, tool offsets are applied
    through the toolchanger's own gcode transform, not `SET_GCODE_OFFSET`.
    - `_APPLY_ACTIVE_TOOL_GCODE_OFFSETS` is now a no-op. Left as it was, it
      would apply every offset twice.
    - `_ADJUST_Z_HOME_FOR_TOOL_OFFSET` shifts the homed Z by the active Tap
      probe's `z_offset`, then runs `ADJUST_Z_AFTER_TOOL_NOZZLE_HOME` for the
      tool's own offset. That is the same frame as before; a probe at the
      homing point read -0.0025mm.
  - **`Toolchanger/toolchanger.cfg`.** `TOOL_ALIGN_*` uses
    `ENTER_DOCKING_MODE`/`EXIT_DOCKING_MODE`, which `TEST_TOOL_DOCKING` now
    requires.
  - **`macros.cfg`:**
    - `Z_OFFSET_APPLY_PROBE` is overridden. That is what Mainsail's Z-offset
      Save sends. A baby-step on T0 now goes into T0's Tap `z_offset`, and on
      any other tool into that tool's `gcode_z_offset`. Klipper's own version
      wrote `[tool_probe_endstop] z_offset`, which nothing reads.
    - `RESUME` re-initializes the toolchanger first if it reads
      `uninitialized`, and refuses to resume with no tool mounted. The new
      toolchanger drops the mounted tool's offsets on ANY gcode error (see
      TODO.md).
  - **`Toolchanger/Tool-Heads/T0.cfg` and `printer.cfg`.** T0's `z_offset`
    moved into the SAVE_CONFIG block at the end of printer.cfg, now
    **-1.225**, so a Save can write it. SAVE_CONFIG refuses an option that an
    included file also sets.
  - **`KlipperScreen.conf`.** `[main] enable_addons: True` sits ABOVE the
    `#~#` block. KlipperScreen drops any unprefixed line below that block.

## Branching and what counts as a fix

    main         what end users install. Update Manager points here
                 (install.sh writes primary_branch: main). Fast-forwarded
                 from dev at the end of a confirmed day.
    dev          one commit per CONFIRMED fix. Forked from main, so main is
                 its ancestor and a merge is a fast-forward, not a graft.
    printer-dev  what this printer runs. Messy by design: commit whatever it
                 takes to get code onto the machine and test it.
    old-dev      the 505-commit build history from before 2026-09-07.

This printer follows **printer-dev** (`primary_branch: printer-dev` in its
moonraker.conf, a manual edit). End users follow **main**.

**The cycle, per fix:**

1. Work on `printer-dev`. Commit and push as often as it takes — Update
   Manager pulls it, so pushing IS the deploy. Nobody reads this log.
2. Verify on the machine. Measured, not assumed.
3. Transpose the confirmed change onto `dev` as ONE commit, with a message
   saying what was measured. **Then prove dev's tree is the tree you tested:**
   `git fetch origin && git diff --stat origin/printer-dev dev` must print
   nothing. Transpose with `git merge --squash` or a cherry-pick of the tested
   commits, never by restoring a tree from a branch name. On 2026-09-12
   `git restore --source=printer-dev -- .` read the LOCAL `printer-dev`,
   which had never moved because the work was pushed with
   `git push origin HEAD:printer-dev`. So dev was rebuilt from an old
   snapshot, and two commits deleted exactly what their messages said they
   added: the live DRIVE SPEED, the white colour-chip labels and the whole
   `low` state. That went unnoticed for seventeen days, and `SA_SET_STATE
   STATE=low` quietly stopped existing while the TODO still described it.
   The empty diff above is the check that would have caught it in one line.
4. Reset `printer-dev` back onto `dev` so the two cannot drift:
   `git push -f origin origin/dev:refs/heads/printer-dev`, then on the
   printer `git fetch && git reset --hard origin/printer-dev`.

Step 4 is the one that gets skipped. Without it `printer-dev` accumulates
history that `dev` never sees, and the next transposed diff is taken against
the wrong baseline.

**A commit is a CONFIRMED fix, not an attempted one.** Deploy it, verify it on
the machine, and only then commit. The message says what was measured, not what
was intended.

This is not a style preference. On 2026-09-07 three separate "fixes" were
committed, deployed and reported before anyone checked:

- reversal slack in the encoder measurement — a take-up move was added and
  changed the reading by nothing at all
- a two-pulse quantisation theory — the arithmetic fitted both observations
  exactly and was still wrong; a longer pass showed the error tracked distance
- every KlipperScreen change for two days — `sudo systemctl restart` over ssh
  fails without a terminal, so the panels were copied and never loaded

Each one is a commit claiming a fix that was not one, and the last hid three
other bugs behind it.

`printer-dev` is what makes that rule practical: an untested change still needs
to reach the printer, and a commit is the delivery mechanism. Putting those
commits on a branch nobody reads means `dev` never carries an unconfirmed one.

**End of day:** `dev` fast-forwards into `main`. Every commit on it is
already a confirmed fix, so nothing needs squashing.

## One source of truth, and a check that proves it

Every place that restates something becomes a place that goes stale. This has
bitten the project four times, months apart, each found by hand by someone
counting:

- the calibration step list lived in `_GUIDE`, a KlipperScreen wizard, a
  Mainsail wizard and this file. When the chain grew to eleven steps both
  wizards went on showing nine, one of them clamping the extras onto the last
  page it knew.
- the macros panel kept a fifth copy, listing five of the eleven.
- this file's Calibration Sequence never mentioned `SA_CALIBRATE_ENCODER_SPEED`
  at all, and carried the encoder steps in an order the code had already
  changed.
- the command reference was missing four registered commands.

**The rule, in order of preference:**

1. **Derive, do not restate.** One place owns the fact and everything else asks
   it at runtime. `_GUIDE` is the model: the backend resolves the pages into
   the status object and every UI renders what it is given. Adding a step is
   one edit, and no UI can disagree because no UI describes it.
2. **When it cannot be derived, make it checkable.** Two copies a script can
   compare are survivable. Two copies only a human can compare are not. Add
   the comparison to `scripts/check_drift.py`.
3. **Only then write it twice** — and say in each place that the other exists,
   the way the KlipperScreen menu note does.

**Run `python3 scripts/check_drift.py` before any commit touching this file,
the guide, the command list or parameters.cfg.** No printer, no arguments,
exits non-zero on drift. It proves:

| Check | Compares |
|---|---|
| command reference | this file's GCode table against every `register_command` |
| guide step numbering | `_GUIDE`, `_STEP_TOTAL`, `_STEP_NAMES` and both lookup tables |
| parameters | every setting in `parameters.cfg` against what the code reads |

It also catches the prefix-ordering trap: `SA_CALIBRATE_ENCODER` listed before
`SA_CALIBRATE_ENCODER_SPEED` makes the longer one unreachable, and the symptom
is a step number reported wrong with nothing logged.

**Add a duplication, add its check.** Where that is not possible, say why here.
The known unchecked pairs:

- `autoloader/*.cfg` vs `installer/templates/*.cfg` — the templates carry
  `{{VAR}}` and `{% for path %}`, so they cannot be compared line by line:
  hardware.cfg has 31 sections against the template's 7. Change both.
- `~/printer_data/config/KlipperScreen.conf` vs the repo's
  `sa_klipperscreen.conf` — nothing includes the repo copy, so it is inert on
  this printer and kept only for a fresh install. Change both, or the change
  appears to do nothing.
- `scripts/verify.sh` covers the other direction, printer against repo, and
  needs the machine. `check_drift.py` is the half that does not.

---

## Operational Permissions (set by user)
Claude has full autonomous control of this printer and repository. No need to ask
before deploying or pushing — just do it and report the result.

- **Deploy after every code change** — SCP files, restart Klipper, verify it loads.
- **Commit and push to main** after every successful deploy.
- **This is a spare/test printer** — mechanical risk is acceptable for calibration and testing.
- **Update README.md** whenever commands, config parameters, or calibration procedures change.
- **Update CLAUDE.md** whenever the user adds new rules, preferences, or project context.
- **No confirmation prompts needed** for SCP, SSH restart, git commit, or git push.
- **Printer is authoritative for ALL deployed files. Always pull-first
  before modifying.** Before starting any task that touches files which
  are deployed to the printer (cfg, KlipperScreen panels, html), pull the
  printer's live copy and reconcile against the repo:
    - `~/printer_data/config/autoloader/*.cfg`, `*.html`
    - `~/printer_data/config/sa_klipperscreen.conf`
    - `~/KlipperScreen/panels/sa_*.py`, `~/KlipperScreen/sa_*.py`
    - `~/printer_data/config/autoloader/filament_profiles/`
  The printer's content wins on any divergence; pull it into the repo as
  the new default, commit, push, then make the requested change. This
  protects against losing user-tuned values, runtime calibrations, or
  edits made directly via the Mainsail config editor / KlipperScreen.

  Symlinked files (Klipper extras, Moonraker component) don't need this
  step — they read directly from the repo.

  `scripts/verify.sh` runs the parameters.cfg drift check on every run
  and exits non-zero if the printer has tuned values not in the repo.

---

## UI Preferences (locked — restore if disturbed)

### KlipperScreen Load/Unload path buttons (`KlipperScreen/panels/sa_load_unload.py`)

User-confirmed canonical look (commit `76b4f35`). If a future edit changes
any of this, restore it to match unless the user explicitly asks for a
different layout.

- **Layout:** each path button is a `Gtk.Grid` with `column_homogeneous=True`
  and 3 columns: `T#` (left), color swatch (middle), material (right). Each
  column is exactly 1/3 of the button width.
- **Swatch placement:** swatch widget has `halign=CENTER` inside its column,
  so it lands at the absolute geometric center of the button regardless of
  the T# or material label widths. Do NOT use a `Gtk.Box` + `pack_start`
  chain here — that lets label widths shift the swatch off-center.
- **Swatch size:** `sw_size = max(36, min(48, btn_h - 24))` — gives 36–48 px
  depending on button height. Don't shrink below 36 (too small to read at
  arm's length) and don't grow above 48 (overwhelms the row).
- **Button height:** `_path_btn_h()` returns `max(50, min(72, avail // rows))`
  with `avail = self._screen.height - 60 - 74 - 50`. The 72 cap is what
  prevents the 2×3 grid from pushing the action bar offscreen on a 480px
  display — don't raise it without testing on a real KS device.
- **Label alignment:** both labels `halign=CENTER` inside their columns.
  Material has `set_ellipsize(3)` and `set_max_width_chars(8)` so a long
  material name can't push past the column boundary.
- **Color-picker chips** (in the wizard color step): `60×70` button with
  `40 px` swatch (was `72×82` / `52 px` — too crowded on small screens).

### KlipperScreen Autoloader home menu (`KlipperScreen/panels/sa_home.py`)

User-confirmed canonical look (commit `b991e31`, "Concept B"). If a future
edit changes any of this, restore it to match unless the user explicitly
asks for a different layout.

- **Two-section layout:** top "hero row" (`vexpand=True` — absorbs leftover
  height, ends up ~65% of the panel on a 480 px display); bottom "utility
  row" with a fixed `set_size_request(-1, 110)` height. Outer Box is
  `spacing=8, margin=8`, `homogeneous=False`.
- **Hero tiles (top):** STATUS (`color1`, `spoolman` icon) on the left,
  LOAD/UNLOAD (`color3`, `load` icon) on the right. Each is a custom
  `Gtk.Button` containing a vertical Box (icon → label → preview line),
  built via `_build_hero_btn()`. Do NOT replace these with the standard
  `self._gtk.Button(icon, label, color)` — that one only supports
  icon + label and won't fit the preview.
- **Hero icon size:** `int(self._gtk.img_scale * self._gtk.button_image_scale * 2.0)`
  — 2× the standard KS button image scale. Don't reduce below 1.5× or the
  hero treatment is lost.
- **Hero label:** `<span font_size="large" weight="bold">…</span>`.
- **Hero preview line:** `<span font_size="small" foreground="#BDBDBD">…</span>`,
  `set_max_width_chars(32)`, `set_ellipsize(3)`. Content driven by
  `_build_status_text()` and `_build_load_text()`:
    - STATUS: `"N/M loaded · T<active> <material>"` where `<active>` is
      the currently-mounted extruder index (parsed from
      `toolhead.extruder` via `_extruder_to_tool_idx()` — "extruder" → 0,
      "extruderN" → N). Falls back to `"N/M loaded · T<active> active"`
      if the active path has no material set, `"N / M paths loaded"`
      if no extruder is detectable, or `"Autoloader idle"` if
      `total == 0`. Loaded count uses `_effective_state()` (sensors +
      stored state), NOT raw `path_states[i] == "loaded"` — sa_main
      uses the same logic so both panels agree on the count.
    - LOAD/UNLOAD: `"Selector at TN"` (with `" · drive engaged"` when
      `servo_engaged`), or `"Selector unhomed"` when `current_path < 0`.
  Always escape dynamic text via `xml.sax.saxutils.escape` before passing
  to `set_markup` — material names can contain `&`/`<`.
- **Utility row (bottom):** four standard KS buttons in
  `MACROS / CALIBRATION / SETTINGS / CONFIG` order, each
  `self._gtk.Button(icon, label, color)`, all `pack_start(True, True, 0)`
  for equal-width slots. Row spacing = 8 px. Don't change the order — it's
  alphabetical-ish AND matches the user's "frequency of use, low to high"
  reading.
- **No decorative colored bars** under the labels. Visual hierarchy comes
  from tile size + the standard KS color classes only.
- **Subscription:** `activate()` calls `_sasub.build_subscription(...)` and
  `_sasub.install_global_popup_watcher(...)` — same pattern as every other
  autoloader panel. `process_update` updates previews via `GLib.idle_add`.
  `activate()` also does a one-shot `apiclient.send_request("printer/objects/query?autoloader")`
  so the previews show real data instantly instead of `"…"`.

### KlipperScreen status panel (`KlipperScreen/panels/sa_main.py`)

- **A four-item status row sits above the table**, packed on `self.content`
  outside the scroller so it cannot scroll away: SELECTOR / DRIVE GEAR /
  ACTIVE TOOL / CALIBRATION. Same four readings, same order and same words as
  the Mainsail panel's header, so moving between the two screens needs no
  re-learning. Every empty case is decided in `_apply_status_row` rather than
  left to render stale: an unhomed selector has no position and a machine with
  no tool mounted has no temperature.
- The table below it is deliberately **richer** than Mainsail's — it also
  carries TEMP, the EN/EX/TH sensor dots and ENCODER. Do not trim it to match;
  the web panel is the one that is missing those.

### KlipperScreen Action panel (`KlipperScreen/panels/sa_post_load.py`)

User-specified layout, 2026-09-12, confirmed by a T0-T5 pass through it.
Restore it if a future edit changes it unless Mike asks otherwise.

- **Order is title -> heads -> verbs.** The head grid sits directly under
  the title/subtitle; six buttons sit at the bottom in two rows of three:
  `PURGE 60mm`/`LOAD SAME`, `PARK`, `CLEAN NOZZLE` on the first, then
  `LOAD`, `UNLOAD`, `EXIT`. Mike's words: "id rather move the tool heads up
  to below the title and put the 6 buttons at the bottom".
- **No confirm button.** It used to be select-a-head, pick a verb on a
  toggle, then press a confirm naming the pair -- three taps with the state
  split across two widgets, and the confirm only ever changed its label,
  never its colour. The head is a noun and every button is a verb acting on
  it immediately. Do not reintroduce the toggle or the confirm.
- **The head the panel is about arrives selected** (`cal_path`), because that
  tap had only one sensible answer.
- **No `ScrolledWindow`.** Six heads fit once the tile puts its icon BESIDE
  the T-number rather than above it. A scrollbar on a six-item grid is a
  control that exists only because the items were the wrong shape.
- **LOAD and UNLOAD stay gated on the head's state.** With the confirm gone
  they ARE the commitment, so the impossible one must not be pressable.
  Exactly one carries `sa-btn-armed`.

### KlipperScreen button states (`KlipperScreen/sa_button_style.py`)

- **`make()` adds TWO classes** -- a KlipperScreen base (`color1`, `color3`,
  ...) carrying the theme's actual colour, and an `sa-*` class contributing
  only the accent underline. **Swap a style with `restyle()`, never by
  adding/removing the `sa-*` class alone**: that changes nothing visible and
  leaves the old base behind, so classes accumulate and appearance depends on
  rule order. That bug made the load/unload toggle permanently one colour.
- **Selector specificity.** A bare `.path-selected` loses to the theme's own
  `button.colorN` (element+class), so the selection border never rendered at
  all. Every state rule here is written as `button.<class>`.
- **`:disabled` is an opacity rule.** Opacity is the one property no
  KlipperScreen theme argues over -- the same reason this module sets only
  `border-bottom-color`. Without it a `set_sensitive(False)` button still
  reads as live.

### KlipperScreen status panel sizing (`KlipperScreen/panels/sa_main.py`)

- **The table must show every head without scrolling**, up to six. `_row_h()`
  budgets against `content_height` minus the button bar, the padding, the
  status row AND the table's own header. Both of those last two have been
  forgotten once each, and each time the symptom was the last row hiding
  behind the button bar.
- **Those figures are MEASURED, not estimated.** 2026-09-12 on the 480px
  panel: `content_height` 444.4 at font 17.78, status row exactly 37px
  (= font * 2.08), table 322px in a 325px viewport. `_FIT_SLACK` exists
  because fitting by three pixels is luck. If the sizing is wrong again,
  instrument it and read the log rather than adjusting a constant by feel.
- **`column_spacing` is 0 and the gutter is `.sa-cell` padding INSIDE each
  cell**, so a highlighted row paints as one continuous band rather than a
  row of separate boxes. Every cell -- header row included -- needs that
  class, or adjacent headings touch.
- **The ENCODER column is a FIXED width** (`width_chars` AND
  `max_width_chars`), not a size request. A request is a floor, so
  "1359.8mm" grew the column and shoved MATERIAL and COLOUR sideways every
  time an encoder moved.
- **The status tiles are two lines, never three.** The third cost a whole
  data row of height. ACTIVE PROCESS (not "CALIBRATION" -- by the time
  someone is using this screen they are not calibrating) is colour-coded:
  green running or idle, orange waiting on a person, red Klipper not ready.
  "Waiting" is exactly `PROMPT_STATES` in `autoloader.py`.

### KlipperScreen Macros menu (`KlipperScreen/panels/sa_macros.py`)

User-confirmed canonical look. If a future edit changes any of this,
restore it to match unless the user explicitly asks for a different
layout. The first-render-bug history that produced these constraints
is preserved in commits `0079f41` → `d48e0f2`.

- **Three sections, top→bottom:** DAILY (4 buttons in 1 row) →
  DIAGNOSTICS (3 buttons in 1 row) → CALIBRATION (5 buttons across
  2 rows: 3 globals + 2 per-tool). Order is "frequency of use,
  highest first." Don't reorder. An earlier "QUICK RE-CAL" 4th
  section was removed because its 3 buttons (Re-cal Sel / Drive /
  Enc) were exact duplicates of the first 3 CALIBRATION buttons —
  same gcodes, just different labels. Don't add it back.
- **CALIBRATION is ONE button: `OPEN CALIBRATION GUIDE`**, which shows the
  `sa_calibration_guide` panel. It used to list five of the eleven steps, which
  made this the fourth place the calibration order was written down and the
  fourth to go stale. The guide holds every step with its live value and what
  to check when it misbehaves — a shortcut listing a subset is worse than a
  door to the whole thing, because it looks complete. Do not put step buttons
  back here.
- **DIAGNOSTICS buzzes with `SA_BUZZ_CHECK MOTOR=…`**, not the bare
  `SA_BUZZ_*`: it asks which way the motor went and flips it in software on a
  wrong answer, then buzzes again so the fix is checked. The bare commands
  remain for a console poke.
- **Button heights:** DAILY=80, DIAGNOSTICS=66, CALIBRATION one expanding row.
  DAILY keeps the larger floor so it stays the visually dominant section.
- **Outer Box:** `Gtk.Box(VERTICAL, spacing=6)`, margins
  `top=10, start=8, end=8, bottom=14`. The trailing **vexpand=True
  spacer** Box at the end of `_build_main_page` is REQUIRED — without
  at least one expanding child, the page's natural height = sum of
  fixed children, and base_panel's spanning vexpand action_bar grabs
  more vertical budget than it should on first allocation. Don't
  remove the spacer.
- **Section header:** `Gtk.Label` with markup
  `<span font="11" foreground="#9E9E9E">── %s ──</span>`. Pinned to
  fixed pt size and CSS class `.sa-section-header` (margin/padding/
  min-height all 0). NEVER use em-based `font_size="x-small"` or
  `letter_spacing` — both depend on font-metric measurement that's
  unstable across the first realize pass and produce ~4 px extra
  per header on first attach (×4 headers = the 16 px content
  overflow that stretches base_panel's left rail and clips the
  power icon off-screen).
- **CSS provider** is installed once per session by
  `_install_action_bar_css()` (module-level guard). Pins
  `.action_bar > button` margin/padding to small fixed pixel values
  AND sets `.sa-section-header` to the same. Both rules run from
  one provider at `STYLE_PROVIDER_PRIORITY_USER + 100`.
- **Page switching:** `Gtk.Notebook` with `set_show_tabs(False)` +
  `set_show_border(False)`, two pages: `main` and `tool`. Notebook
  was chosen over `Gtk.Stack` because Stack's `vhomogeneous=False`
  flag doesn't reliably take effect on the first allocation pass
  after KlipperScreen restart. Don't switch back to Stack.
- **Self.content sizing:** `vexpand=False` and
  `set_size_request(-1, _gtk.content_height)` are both pinned in
  `__init__` to override screen_panel.py's default `vexpand=True`,
  so the content widget claims exactly its slice of the grid row
  (no fight with action_bar's vexpand for leftover space).
- **Section row labels:** prefer single-line. Embedded `\n` to stack
  words is OK ONLY when the natural single-line label wouldn't fit
  the column width (the CALIBRATION row's 4 buttons are the example);
  in that case set `btn_h` larger to accommodate, and use `\n` on
  EVERY label in the row for visual consistency rather than letting
  GTK's auto-wrap pick which buttons stack.
- **Section row buttons:** `set_homogeneous(True)` for equal width;
  Pango wrap settings (`set_line_wrap(WORD_CHAR)`, `set_lines(2)`)
  let "HOME SELECTOR" stack to two lines instead of ellipsizing.
  `set_ellipsize(END)` + `set_max_width_chars(12)` is the safety
  net for any longer label that's still added in the future.
- **Subscription:** `activate()` calls
  `_sasub.build_subscription(...)` and
  `_sasub.install_global_popup_watcher(...)` — same pattern as
  every other autoloader panel.

---

## Project File Structure

| File | Purpose |
|---|---|
| `autoloader/autoloader.cfg` | Aggregator. printer.cfg pulls only this file: `[include autoloader/autoloader.cfg]`. Pulls in the others below |
| `autoloader/pin_aliases.cfg` | ONLY physical hardware pins and aliases. One [board_pins] per MCU. No polarity, no hardware config |
| `autoloader/hardware.cfg` | ONLY hardware sections: [mcu], [tmc5160], [manual_stepper], [servo], [sa_encoder], [filament_switch_sensor], [gcode_button selector_stall] |
| `autoloader/parameters.cfg` | The single `[autoloader]` section — all user-tunable values (servo angles, speeds, tip-form, park, selector cal, bowden lengths, sensor/encoder/extruder/stepper references). Klipper requires the section in one file |
| `autoloader/macros.cfg` | Thin gcode wrappers around Python backend commands |
| `autoloader/examples/leds_core.cfg` + `leds_status.cfg` | **OPT-IN, not included by default. Split in two on purpose:** `leds_core.cfg` is entirely `_sa_`/`_SA_` namespaced and cannot collide; `leds_status.cfg` holds the ten `STATUS_*` macros that share names with the stock Voron file. The installer copies core always and status only for the Full option, and refuses Full outright when it detects `stealthburner_leds.cfg`. Splitting rather than documenting a block to delete, because an instruction to delete is an instruction people skip and skipping it here means the printer will not boot. Worked example for toolhead Voron logo + nozzle LED status. The user copies it to `~/printer_data/config/autoloader/leds/` and uncomments `#[include leds/*.cfg]` in `autoloader.cfg`. See `docs/LEDS.md`. It is off by default because LED hardware is the least portable part of a build: chain names and wiring order differ per machine, and its ten `STATUS_*` macros collide with the stock Voron `stealthburner_leds.cfg` — Klipper uppercases macro aliases, so lowercase `status_ready` and `STATUS_READY` register the same command and the printer refuses to boot. State-driven (PARKED / UNLOADED / ACTIVE / LOADING / ERROR), reads filament colour from `printer["autoloader"].path_color_hexes`. **Locked filament-colour rendering pipeline in `_sa_set_logo_filament` (2026-05-06):** WS2812B/SK6812 strip — the green LED is ~1.5-2x brighter than red/blue, and human vision is roughly gamma-2.2. Pipeline: (1) parse hex → r/g/b raw 0–1; (2) if `max_ch == 0` stay off (no gamma); (3) if `max_ch < 0.15` rescale brightest channel to 0.0075 with NO gamma — at this brightness we're at the LED's quantization noise floor, gamma would crush it to zero; (4) else apply `g × 0.85` when green is not dominant, then sRGB gamma 2.2 (`channel ** 2.2`) on all three channels. The 0.85 figure was tuned with gamma in the loop — the pre-gamma 0.55 used in v5 was over-attenuating once gamma 2.2 was added, producing orange-cast browns. The test macros `_SA_LED_TEST_CASELIGHT_MAX`, `_SA_LED_TEST_CASELIGHT_BROWNS`, and `_SA_LED_TEST_CASELIGHT_GRAYSCALE` are the verification tools — keep their hardcoded values in sync if the pipeline changes. The v5 17-hue reference palette in the file header is anchor data, NOT live correction values. |
| `installer/Kconfig` + `installer/boards/` | menuconfig question set and per-board pin maps. Adding a board is one file plus one `source` line |
| `installer/detect.py` | Reads the printer and pre-fills the menu (toolhead count, extruder names, CAN UUID, LED chain family, `STATUS_*` collisions). `--check` is the hard guard that refuses an unbootable combination after the menu |
| `installer/generate.py` | `.config` + templates → `pin_aliases.cfg`, `hardware.cfg`, `parameters.cfg`. Refresh mode puts existing values back and reports dropped ones |
| `installer/templates/` | The three generated cfgs, with `{{VAR}}` / `{% for path %}` / `{% if %}` |
| `docs/INSTALL.md` | The user-facing install guide — plain language, for someone who has never seen the project. Includes the prompt flow and what is safe from updates |
| `docs/RECOVERY.md` | **Design note, nothing built.** How a path with the entry sensor clear but filament still in the head should be recovered: the new roll is the only thing that can push the remnant out, since the extruder can only move what its gears grip. Records the settled decisions — heat to the higher of the two materials, confirm the stashed profile first, never automatic — and the failure modes the encoder cannot see |
| `docs/RUNOUT_MIDPRINT.md` | **Design note, nothing built.** What should happen when a roll runs out *during* a print: flag the path `low` and keep its profile rather than wiping it empty, spend the tail on a distance budget, pause with a reserve, then **purge until the extruder sensor clears** — which pins the tail at a known point so the reload purge is a constant instead of accumulated tracking error. Records the three things that decide whether it works: `_is_printing()` reads False while paused, so the existing wipe branch would eat the profile mid-pause; the budget reserves an unmodelled entry→gate distance on top of the intended 50mm; and `sensor_to_gear` is the margin that keeps the tail in the gears and is not a parameter |
| `docs/TIPFORM_CAL.md` | **Design note, nothing built.** The last autoloader calibration still done by hand-editing a config: form a tip, let the operator score it, and save the answer **per product line** rather than per path, because the behaviour belongs to the filament and a spool moves between paths. Records why `variables.cfg` is the only safe home for it (`post_update.sh` overwrites the tracked brand files), the four-link resolution chain it adds, and the experiment behind Mike's "3-4 materials": the shipped table applies PLA's measured forming-temperature offset to every other row, which assumes it transfers across glass transitions. Measuring PLA, PETG and one styrenic tested that, and it does not transfer (2026-10-11). Its shear rows are moot: cold shear was removed on 2026-10-09 |
| `docs/PRINTER.md` | **Project-neutral, written to be copied into another repo verbatim.** The machine itself rather than this project: access routes, reading the console out of Moonraker's `gcode_store` instead of asking for screenshots, which restart reloads what, the MCU layout, and the four edges of two projects sharing one printer — restarting under someone else's run, per-repo `[update_manager]` blocks, `printer.cfg` being the machine's not a project's, and symlinked-vs-copied deciding whether a change actually arrived. Says up front that it is a map and not a snapshot: re-read the machine before trusting any inventory claim in it |
| `docs/MATERIAL_PLAN.md` | **The plan for every material in the database, from research (2026-10-13), before more testing.** What the research changed (nobody else forms as cold as we do; Prusa's ASA cooling moves are one slow move at 3->2mm/s, ours accelerate; stamping replaced skinnydip; forming temp ~ Tg + 100 fits PLA/PETG/ASA), a per-material table with sources (load temp, forming start, support level: TPU and PA-CF not for auto-load), the ASA experiment ladder, the heat-soak test, the test order, and the code changes it implies -- awaiting Mike's go. Mike: "so we arent testing blind" |
| `docs/TIMER_TOO_CLOSE.md` | **The running record of every `Timer too close` MCU shutdown** -- Mike, 2026-10-13: "start making notes of the timer too close logs and what you find". Machine baseline (CAN, host, governor), one row per event with board, activity, load, CAN errors and garbage-collection timing, what each turned out to be, and the open threads. Klipper rotates its logs away within days, so **when one happens, run `scripts/timer_too_close_report.sh` on the printer and add the row the same session** |
| `scripts/timer_too_close_report.sh` | Read-only. One block per `Timer too close` event still in the Klipper logs: board, session, host load, CAN error counters, last garbage collection, the commands just before. Feeds `docs/TIMER_TOO_CLOSE.md` |
| `docs/LEDS.md` | How to turn LEDs on, what to change for your hardware, and the `STATUS_*` collision |
| `klipper/extras/autoloader.py` | Main controller — config parsing, GCode registration, status object |
| `klipper/extras/sa_motion.py` | Motion primitives (servo, selector, drive, idle timeouts) |
| `klipper/extras/sa_sequences.py` | Load and unload sequences |
| `klipper/extras/sa_calibration.py` | All calibration routines (drive, encoder, selector, bowden), **and `_GUIDE` — the one definition of the calibration guide.** Title, live status line, hint, buttons or a per-path grid, what to expect and what to check, per step. `guide_pages()` resolves it against the live status and it ships in the status object; every UI renders what it is given. There used to be three copies — this file's chain, a nine-page wizard in KlipperScreen and a seven-page one in Mainsail — and when the chain grew to eleven steps both wizards went on showing nine, one of them clamping the extras onto the last page it knew. Adding a step is one edit here |
| `klipper/extras/sa_encoder.py` | Encoder driver — pulse counting via Klipper buttons module |
| `klipper/extras/sa_led_animator.py` | Background LED animator for the toolhead LEDs, ~500 lines. One reactor timer drives two things: a slow white breathing pulse on the logo LED of each unloaded toolhead while idle, and a temp-aware nozzle colour on the active tool when not printing — red-orange while the hotend is still warm, otherwise the same load-state colours as the docked tools. Pauses cleanly during a print or any autoloader operation. Symlinked like the other extras. **Only does anything with the opt-in LED configs**, so a printer without them loads it and it stays quiet |
| `moonraker/sa_moonraker.py` | Moonraker component — REST endpoints + status broadcast |
| `web/mainsail-plugin/` | Autoloader panel as a runtime-loaded Mainsail plugin — one self-contained `.mjs`, no Mainsail fork required. Needs Mainsail with custom-panel support. See its README |
| `web/mainsail/AutoloaderPanel.vue` | Mainsail UI panel, compiled into a Mainsail build. **The end-user path for now** (Mike's call, 2026-09-28): it runs on stock Mainsail at the cost of a rebuild per Mainsail release, whereas the plugin needs custom-panel support that exists in no released Mainsail. Polishing it is a TODO item |
| `web/fluidd/AutoloaderPanel.vue` | Fluidd UI panel |
| `KlipperScreen/panels/sa_*.py` | KlipperScreen touchscreen panels |
| `KlipperScreen/addons/sa_autoloader.py` | Runs at KlipperScreen startup and starts watching, so a touchscreen that has opened no autoloader panel still follows a guide opened in Mainsail |
| `scripts/can_restart.py` | Answers one question: is it safe to restart Klipper right now? Exit 1 and a reason when a heater is active or a nozzle is still above 60C, or when `idle_timeout` says something is running. **A toolhead MCU shuts ITSELF down when the host disappears while one of its heaters is on** — the EBB36 doing its job — and every connect afterwards says "Can not update MCU 'etN' config as it is shutdown" until a `FIRMWARE_RESTART`. That happened to et4 and then et0 on 2026-09-12, both times from a restart fired straight after a load left a nozzle hot. `klipper_service_restart.sh` calls it; `SA_FORCE=1` overrides |
| `scripts/check_drift.py` | Fails when two places that describe the same thing disagree: the command reference against `register_command`, the guide's step numbering against itself, and `parameters.cfg` against what the code reads. No printer, no arguments. Run it before committing changes to CLAUDE.md, the guide, the command list or parameters.cfg — see **One source of truth** above |
| `scripts/patch_klipperscreen.sh` | Adds the `addons/` hook to KlipperScreen's `screen.py` **on KlipperScreen builds that do not have one**. It was what we proposed upstream, and upstream took it: KlipperScreen#1770 merged 2026-09-13 (`8abe645c`), so this is now a fallback for older installs rather than the normal path. It guards on the `_load_addons` marker, which upstream's hook also has, so it stands aside by itself — and says WHICH reason it skipped for, because those are different news. Guarded: refuses unless the exact anchor matches, idempotent, backs up, byte-compiles and restores on failure, `--revert` undoes it |
| `scripts/ks_addons_state.sh` | Is KlipperScreen's own add-on loader present, and is it switched on? Exit 0 both, 1 present-but-off, 2 no upstream hook (our patch is in charge). **Exists because upstream's hook is gated on `enable_addons` in `[main]`, default False** — review asked for that, on the grounds that it runs code KlipperScreen did not write. So on any printer that updates past the merge, our patch correctly stands aside and `sa_autoloader` silently stops loading. Nothing errors; the touchscreen just stops following a guide opened in Mainsail until a panel has been opened once. `install.sh` ASKS before setting the flag (`SA_KS_ADDONS=yes|no` unattended, and no terminal means no); `post_update.sh` only ever reports it |
| `scripts/ks_addons_flag.py` | Reads or sets `enable_addons` **the way KlipperScreen reads it**, for both `install.sh` (set) and `ks_addons_state.sh` (get). KlipperScreen keeps only `#~#`-prefixed lines below its auto-generated block, and lets them override the rest. `install.sh` used to append the flag there whenever the conf had no `[main]` of its own (the Voron's layout). That enabled nothing, and a whole-file grep still called it on (2026-12-02). `tests/test_ks_addons_flag.py` checks it against KlipperScreen's own parser |
| `KlipperScreen/sa_filament_db.py` | Filament profile DB loader (shared with Moonraker) |
| `filaments/brands/*.cfg` | Per-brand filament profile files |
| `References/hardware_pinouts/` | Board pinout images — local + GitHub only, NOT on printer |
| `HANDOFF.md` | Shared memory between local and cloud sessions, because local `~/.claude` memory is invisible to a cloud one. Carries the access routes and the commands that actually get used (reading the printer's console straight out of Moonraker's gcode store, the two different service restarts, `scp -O`), the hardware and software topology, where things stand, and the forward-looking backlog that `TODO.md` does not cover — buffer/feed-assist, spool rewind, portability to other StealthChanger builds. **No secrets: every route is key-based or unauthenticated on the LAN.** `TODO.md` is what is broken; this is how the project works and what it is for |
| `tests/test_generate_refresh.py` | `generate.py`'s refresh: a value that was only ever last run's default follows the template, a value the user chose stays, and a default that moved under a chosen value is reported. Plain `python3`, or pytest |
| `tests/test_calibrate_tool_offsets.py` | The printer's `CALIBRATE_TOOL_OFFSETS` (text in `tests/update_compat/lib/printer_edits.py`) without a printer: its macros parsed as Klipper parses config, rendered with Klipper's Jinja settings against a fake printer, and the commands played by a small interpreter, the `SET_GCODE_VARIABLE` handoff between steps included. Covers the sequence, the held temperature, the table, every refusal, and a run stopped part way staging nothing. Needs jinja2: `~/klippy-env/bin/python tests/test_calibrate_tool_offsets.py`. The emulator's `tool_offsets*` scenarios run the same macros in real Klipper |
| `tests/install_sandbox.sh` | **A fresh install, end to end, on the printer, touching nothing of it.** A fake `$HOME` is a machine that has never seen the project: Klipper, Moonraker, KlipperScreen and the config are copied in, nothing restarts, nothing is pulled. Three installs: defaults with no terminal, Update Manager answered no, LEDs plus the toolchange hook. Run against the pre-2026-10-09 installer it fails six checks; that is the point of it. `bash ~/autoloader/tests/install_sandbox.sh` -- it installs the repo's COMMITTED state, so push first |
| `tests/update_compat/` | **The printer-software update, run off the printer.** A Debian 11 / Python 3.9 container (what the Voron runs) with the real Klipper host in file-output mode on the Voron's own config, real Moonraker with `sa_moonraker`, and real KlipperScreen on Xvfb with our panels installed by `post_update.sh`. It compares printer-dev against the working tree on the current and target versions, and on Klipper master. `run.ps1` on the PC; the only printer contact is a read-only `tar` of the config. Pinned versions in `versions.env`; what the test changes about the config is in `ADAPTATIONS` in `lib/scenarios.py`. See its README. **Stage `sim` is the emulator (2026-12-03):**
  - `lib/sa_filament_sim.py` models each path's filament, so the sensors and encoders follow real drive, selector, servo and extruder moves. It also models sensor-stopped blasts, the docked tool probes and the brush pressing Tap, and records every toolhead move.
  - `lib/sim.py` runs gcode prints and autoloader sequences against it on the Voron's current software. It checks things like "never travels through printed material" and "resumes on the tool it paused on".
  - `lib/printer_edits.py` holds edits to the printer's own config (the guarded `CANCEL_PRINT`). The emulator applies them to its copy, and `python3 printer_edits.py ~/printer_data/config` makes them on the printer, with a `.bkp`. One copy of the text, so what was tested is what was installed.
  - A fix is proven as a difference: a tree from before it must reproduce the fault, and broken copies prove each check can fail.
  - `bash tests/update_compat/run.sh --no-pull sim[:name,...]` |
| `docs/UPDATE_TEST.md` | What that test proved for the 2026-12 update: what passed on the target and current versions, what only hardware can show, and the update order with the test list for the real printer |
| `TODO.md` | Open work, and what proves each item done. Items a check already catches are listed for visibility only — `check_drift.py` goes green on its own and the file needs no edit. Anything nothing checks needs removing by hand |
| `CLAUDE.md` | This file |

On the printer, Python extras and the Moonraker component are symlinked from the repo:
- `~/klipper/klippy/extras/autoloader.py` → `~/autoloader/klipper/extras/autoloader.py`
- `~/klipper/klippy/extras/sa_motion.py` → `~/autoloader/klipper/extras/sa_motion.py`
- `~/klipper/klippy/extras/sa_sequences.py` → `~/autoloader/klipper/extras/sa_sequences.py`
- `~/klipper/klippy/extras/sa_calibration.py` → `~/autoloader/klipper/extras/sa_calibration.py`
- `~/klipper/klippy/extras/sa_encoder.py` → `~/autoloader/klipper/extras/sa_encoder.py`
- `~/klipper/klippy/extras/sa_led_animator.py` → `~/autoloader/klipper/extras/sa_led_animator.py`
- `~/moonraker/moonraker/components/sa_moonraker.py` → `~/autoloader/moonraker/sa_moonraker.py`

KlipperScreen panels are NOT symlinked — copy directly to `~/KlipperScreen/panels/` and `~/KlipperScreen/`.

---

## Motion System Architecture

ERCF V2 mechanical concept, adapted for fixed multi-toolhead use:

**Six parallel lanes, one movable gear.** Each path is a fixed lane with its
own entry sensor, its own encoder and its own tube. Nothing about a lane moves.
The only thing that travels is the drive gear on the selector carriage, which
runs up the column and engages whichever lane needs driving — so the lanes do
not converge and re-diverge, they simply sit there and the gear comes to them.

```
                          ┌── the ONLY moving part ──┐
                          │  Drive Gear on carriage  │
                          │  (Selector positions it; │
                          │   Servo grips/releases)  │
                          └─────────┬────────────────┘
                                    │ engages ONE lane at a time
     ┌──────────────────────────────┴────────────────────────────────┐
     ▼                                                               ▼
Roll 0 ─ Entry 0 ─[gear]─ Encoder 0 ─ Tube 0 ─ ExtSns 0 ─ gears ─ ThSns 0 ─ Nozzle 0
Roll 1 ─ Entry 1 ─[gear]─ Encoder 1 ─ Tube 1 ─ ExtSns 1 ─ gears ─ ThSns 1 ─ Nozzle 1
Roll 2 ─ Entry 2 ─[gear]─ Encoder 2 ─ Tube 2 ─ ExtSns 2 ─ gears ─ ThSns 2 ─ Nozzle 2
Roll 3 ─ Entry 3 ─[gear]─ Encoder 3 ─ Tube 3 ─ ExtSns 3 ─ gears ─ ThSns 3 ─ Nozzle 3
Roll 4 ─ Entry 4 ─[gear]─ Encoder 4 ─ Tube 4 ─ ExtSns 4 ─ gears ─ ThSns 4 ─ Nozzle 4
Roll 5 ─ Entry 5 ─[gear]─ Encoder 5 ─ Tube 5 ─ ExtSns 5 ─ gears ─ ThSns 5 ─ Nozzle 5
       └─ always live ─┘ └ always live ┘        └─ per toolhead, always live ─┘

  lane pitch = the selector path spacing: 24.69mm measured on this machine
               (T0 0.00, T1 24.69, T2 49.38, T3 74.07, T4 98.76, T5 123.45)
```

`[gear]` marks where the carriage engages, and the encoder sits **immediately
after it**: `SA_PARK` drives forward by `encoder_to_gear_distance` to reach the
encoder, then retracts until it goes quiet (`sa_sequences.py:302-311`).

**Why it is built this way.** A shared encoder could only ever measure the lane
the carriage happens to be parked at. A locked one measures its lane all the
time — which is what makes fast loads and unloads safe to run, and what gives
jam and break detection *during a print*, when the drive is disengaged and the
carriage is somewhere else entirely.

**What the position buys.** Sitting after the gear, each encoder sees the tail
of its own roll pass by. That edge — the encoder going quiet while the extruder
is still pulling — is a *measured* mid-tube datum, and what remains after it is
`bowden_length_N` plus the toolhead's own fixed run. Paired with the entry
sensor it also separates the two cases that look identical from the extruder's
side: entry clear means the roll ended, entry still triggered means a jam or a
break. See `docs/RUNOUT_MIDPRINT.md`.

### Components
| Component | Klipper Object | Role |
|---|---|---|
| Selector motor | `manual_stepper sa_selector` (M2) | Positions drive carriage to active path |
| Drive motor | `manual_stepper sa_drive` (M1) | Moves filament through selected path |
| Engage servo | `servo sa_engage` | Engages (driven) or releases (neutral) drive gear |
| Path encoders | `sa_encoder 0..N` | **One per path, locked to that path and never shared.** Six independent channels, each with its own pin and its own calibrated `mm_per_pulse`. They are the reason loads and unloads can run fast, and they give jam and break detection during a print -- the counting callback is registered once at init (`sa_encoder.py:46`) and is live whatever the machine is doing, including with the drive disengaged. **A single-channel optical encoder cannot sense direction:** `_pulse_callback` adds `mm_per_pulse * _direction` and `set_direction()` only *tells* it which way to count, so the pulse COUNT is always right and the accumulated SIGN is only right if something set it. See `docs/RUNOUT_MIDPRINT.md` for what that allows and what it forbids |
| Entry sensors | `filament_switch_sensor entry_sensor_N` | Per-path; fixed position at roll end |

### Engage vs Neutral
- **Engaged** (servo at `servo_engaged_angle`) — drive gear grips filament; drive motor moves it
- **Neutral** (servo at `servo_disengaged_angle`) — drive gear releases; filament flows freely
  ("neutral" like a car transmission — no force transmitted)

---

## MCU Layout

| MCU name | Board | Role | UUID |
|---|---|---|---|
| `mcu` | BTT Manta M8P | Main printer (in printer.cfg — do not redefine) | — |
| `autoloader` | BTT MMB CAN V2.0 | All 6 paths on one board | 329ce333239a |

---

## Pin Assignments — BTT MMB CAN V2.0 (`autoloader`)

| Alias | Physical Pin | Role |
|---|---|---|
| SA_DRIVE_STEP/DIR/EN | M3: PC15/PC11/PC10 | Drive motor step/dir/enable |
| SA_DRIVE_CS | PB3 | Drive motor TMC5160 SPI chip-select |
| SA_SELECTOR_STEP/DIR/EN | M1: PD4/PD3/PD5 | Selector motor step/dir/enable |
| SA_SELECTOR_CS | PB5 | Selector motor TMC5160 SPI chip-select |
| SA_SELECTOR_STOP | PA15 (STOP1) | Selector physical endstop (switch) |
| SA_SERVO | PA1 | Engage servo PWM signal |
| SA_ENCODER_0..5 | PC7,PA9,PB12,PB10,PB1,PC5 | Per-path encoders (2x7 high pins) |
| SA_ENTRY_0..5 | PC6,PA8,PB11,PB2,PB0,PC4 | Entry sensors (2x7 low pins) |
| SA_SELECTOR_DIAG | PB9 | TMC5160 stallguard DIAG (M1 selector) — required for SA_CALIBRATE_SELECTOR via `[gcode_button selector_stall]` |
| SA_DRIVE_DIAG | PB7 | TMC5160 stallguard DIAG (M3 drive) — reserved |

**TMC5160 SPI bus** (shared M1+M2): software SPI — MISO=PB14, MOSI=PB15, SCK=PB13
`sense_resistor: 0.075` — hardware SPI (spi_bus: spi1/spi2) fails on this MCU; software SPI required.

Entry sensors use `^!` (pull-up + invert) because the sensors read HIGH when empty on this hardware.

**BTT EBB36 toolhead sensor pins (per toolhead MCU `etN`):**
| Pin | Sensor | Role |
|---|---|---|
| `^etN:PB8` | `toolhead_sensor_N` | Filament past extruder gears, entering hotend (final load confirmation) |
| `^etN:PB5` | `extruder_sensor_N` | Filament at toolhead entry, before extruder gears (Bowden calibration endpoint) |

---

## Klipper Config Rules — Strict

1. `[board_pins]` block name MUST exactly match the `[mcu name]`. Wrong name → "Unknown pin chip name" error.
2. Pin polarity (`^` pull-up, `!` invert) goes in hardware.cfg on the USE line — never in pin_aliases.cfg.
3. Last alias entry in a `[board_pins]` block has NO trailing comma.
4. Include order is fixed: pin_aliases.cfg → hardware.cfg → parameters.cfg → macros.cfg. (parameters.cfg references hardware sections so it must come after hardware.cfg.)
5. Never duplicate an `[mcu]` section — main `[mcu]` lives in printer.cfg only.
6. Step pins on secondary MCU: do NOT use `^` prefix — step pins are outputs. `^chip:pin` fails; `chip:pin` works.
7. Input pins (sensors, endstops): `^!autoloader:SA_ENTRY_0` works — `^` and `!` are stripped before chip name lookup.

---

## Python Backend — autoloader.py

Single `[autoloader]` config section, single class instance, controls everything.

### Config Parameters

| Parameter | Default | Description |
|---|---|---|
| `drive_stepper` | required | manual_stepper name for drive motor |
| `selector_stepper` | required | manual_stepper name for selector |
| `servo` | required | servo object name for engage/disengage |
| `encoder_N` | `sa_encoder N` | Per-path encoder section name |
| `num_paths` | 6 | Number of filament paths (1–32) |
| `entry_sensor_N` | none | filament_switch_sensor name for entry sensor on path N |
| `extruder_sensor_N` | none | filament_switch_sensor at extruder gear entry on path N (required for SA_CALIBRATE_BOWDEN, sensor-terminated load) |
| `toolhead_sensor_N` | none | filament_switch_sensor past gears, before nozzle on path N (final load confirmation) |
| `selector_position_N` | N×21mm | Selector position in mm from home for path N (set by SA_CALIBRATE_SELECTOR) |
| `extruder_N` | extruder / extruderN | Extruder name for heating during load |
| `bowden_length_N` | 800.0 | Per-path Bowden tube length (mm); set by SA_CALIBRATE_BOWDEN. Replaces global `tube_length`. |
| `servo_engaged_angle` | 160 | Servo angle when drive gear grips filament |
| `servo_disengaged_angle` | 10 | Servo angle when path is neutral |
| `tube_length` | 800 | Legacy fallback Bowden length used if `bowden_length_N` not set |
| `nozzle_distance` | 50 | Extruder gears → nozzle tip (mm) |
| `purge_length` | 30 | Extra extrusion after nozzle loaded (mm) |
| `load_temperature` | 200 | Min hotend temp before extruding (°C) |
| `load_park_z` | 50.0 | Z height held throughout load/unload + park (mm) |
| `engage_max_distance` | 60 | Max drive travel before expecting encoder motion (mm) |
| `slip_tolerance` | 15 | Warn if encoder vs stepper differ by > this % |
| `feed_speed` | 50 | Drive motor speed (mm/s) |
| `selector_speed` | 200 | Selector motor speed (mm/s) |
| `feed_step_size` | 10 | Drive motor step per loop iteration (mm) |
| `sensor_polling_delay` | 0.2 | Seconds between sensor checks in loops |
| `servo_move_delay` | 0.3 | Seconds to wait after servo command |
| `stepper_timeout` | 120 | Idle stepper auto-disable seconds; 0 disables auto-disable |
| `runout_timeout` | 10 | Seconds the entry sensor must read clear before a loaded/partial path is declared empty and its filament profile wiped |
| `material_select_timeout` | 60 | Seconds a profile may sit on an *empty* path with no filament before it is wiped; 0 disables. A path whose entry sensor sees filament keeps its profile until removal or a manual change |
| `flow_watch_window` | 50 | Flow watch (`FlowWatch` in autoloader.py): mm of commanded extrusion per judgement of the mounted tool's encoder against its extruder, during a print only. Mike, 2026-12-03: "track run out and filament clogs" |
| `flow_watch_warn` | 0.80 | Below this fraction, a console warning and `flow_alert`. Healthy tools measured 0.94-1.01; T5's slip read 0.24 |
| `material_check` | pause | At print start, the file's per-tool materials against the loaded paths. Runs on every `SDCARD_PRINT_FILE` (Mainsail, KlipperScreen and Moonraker's queue alike), BEFORE a line of the file runs. Each tool the file uses is read from BambuStudio's `; filament:` header and `; filament_type =`, or PrusaSlicer/Orca's `; filament used [mm] =` at the end. It is compared with what its path holds by family (PLA = PLA+ = PLA Matte; ASA != ABS). Reads only the file's first 512KB and last 256KB. **`pause`** pauses before line 1, with nothing heated, and puts the reason and what to do on every screen. A wrong or empty channel never fails the print (Mike, 2026-12-03); RESUME at once prints as it is. The dialog comes 2s after the pause (`MaterialCheck.SHOW_DELAY`). When a print goes ready -> paused, KlipperScreen switches to its print screen with `remove_all`, and that removes every open dialog. On the machine it took this one down 0.27s after showing it. The dialog also offers CANCEL, which runs `CANCEL_PRINT`; nothing has printed yet, so one tap is safe. The flow watch's dialogs, which come up mid-print, have no CANCEL. Cancelling from a cold pause needs the guarded cancel macro (see One-Time Manual Edits). A resume after anything moved in that pause does not drive back to the position saved before homing. `warn` prints with a console warning; `off`. The old `stop` reads as `pause`. Mike, 2026-12-02: an ASA file started on PLA "should have flagged that" |
| `flow_watch_pause` | 0.50 | Below this twice running, PAUSE, with a dialog on every screen -- "roll ran out" (entry clear, offering PURGE TAIL) or "not feeding" (grip, clog, drag, offering RESUME). 0 never pauses. Net-retracting samples count on neither side: the encoder has no direction |
| `cooling_pad_enabled` | True | Call `PARK_ON_COOLING_PAD` after load/unload |
| `clean_nozzle_enabled` | True | Call `SA_CLEAN_NOZZLE` before parking |
| `selector_max_travel` | 200.0 | Max sweep distance (mm) for SA_CALIBRATE_SELECTOR auto-cal |
| `selector_homing_speed` | 50.0 | Selector home approach speed (mm/s) |
| `selector_homing_backoff` | 5.0 | Back-off mm before slow re-approach in double-touch home |
| `selector_stall_current` | 0.4 | Reduced motor current (A) during stallguard sweep — bumping hard stop is harmless |
| `selector_stall_threshold` | 3 | TMC5160 SGT value for stallguard sensitivity (raise to reduce false triggers) |
| `selector_stall_speed` | 50.0 | Sweep speed (mm/s) during stallguard cal |

### GCode Commands (all registered by Python)

| Command | Description |
|---|---|
| `SA_HOME` | Home selector to physical endstop (double-touch), zero position |
| `SA_SELECT TOOL=N` | Move selector to path N (servo stays neutral) |
| `SA_ENGAGE` | Engage drive servo (grip filament) |
| `SA_DISENGAGE` | Disengage drive servo (neutral) |
| `SA_LOAD TOOL=N` | Full load sequence for path N. **A load that fails at the nozzle -- the fill check, or a push that stalls short of the toolhead sensor -- recovers itself and tries again, slower each time:** it unloads to the gate, waits, and retries at 50% and then 25% of the nozzle-stage speed (the sync push and the fill + purge); after the third failure it stops and says so, and a load that only went in slowed down is reported as a speed limit at that head (Mike, 2026-10-14: "try 3 times but slow down progressivly on each retry to see if its a speed problem"). The fill is checked every 10mm, so a filament that stops is caught after 20mm rather than at the end. Every failed load turns its heater off |
| `SA_UNLOAD TOOL=N` | Full unload sequence for path N |
| `SA_STATUS` | Print state for all paths |
| `SA_BUZZ_DRIVE` | Test drive motor |
| `SA_BUZZ_SELECTOR` | Test selector motor |
| `SA_BUZZ_CHECK MOTOR=drive\|selector` | Buzz, then ask which way it went. Answering "wrong way" runs `SA_SET_DIRECTION`, saves it, and buzzes again so the fix is checked rather than taken on trust. This is what the guides call; the bare `SA_BUZZ_*` commands still exist for a quick manual poke |
| `SA_SET_DIRECTION MOTOR=drive\|selector [INVERT=0\|1]` | Flip (or set) that motor's direction and persist it to variables.cfg. Effective immediately — the sign is applied per move, not baked into the stepper config, so no restart and no rewiring |
| `SA_TEST_ENTRY_SENSORS [TOOL=N]` | Prove a path's entry sensor by hand: empty reads CLEAR, filament reads FILAMENT, and it clears again. Drives nothing. The empty check is **confirmed by the operator, not read** — every later stage needs the sensor to change, which a dead one cannot fake, but CLEAR looks identical whether the sensor works, is unplugged or is inverted. A pass is saved per path and shown in the guide's grid |
| `SA_TEST_TOOLHEAD_SENSORS [TOOL=N]` | Prove the extruder and toolhead sensors with the Bowden off and a scrap of filament. Checks all three things that matter: empty reads CLEAR, the extruder sensor sees it BEFORE the toolhead one, and both clear on the way out. The middle check is the point — crossed sensors make the Bowden blast stop on one the filament has not reached, at the gears |
| `SA_TEST_ENDSTOP [DURATION=30] [INTERVAL=0.3]` | Watch the selector endstop and report every change for DURATION seconds. Drives nothing — the operator moves the carriage by hand. Ends with ENDSTOP OK only after seeing BOTH states, so a switch stuck in either one fails rather than passing quietly |
| `SA_CALIBRATE_SERVO` | Find the engage angle. Ordered to protect the servo: arm off first, then move to the rest angle, then the arm goes back on at the end that is safe by definition (resting on the selector body, away from the drive gear), and only the far angle is searched. A `WRONG WAY` button mirrors both angles for a reversed servo — and takes the arm off again before crossing the travel |
| `SA_CALIBRATE_SELECTOR` | Auto sweep + measure total travel → calculate path positions |
| `SA_CALIBRATE_DRIVE` | Interactive drive motor rotation_distance calibration |
| `SA_CALIBRATE_ENCODER TOOL=N` | Measure mm_per_pulse for encoder N. Feeds at a fixed `feed_speed × 0.5`, which is below any aliasing threshold, so it needs nothing from the speed sweep — the sweep needs this |
| `SA_CALIBRATE_ENCODER_SPEED [TOOL=N]` | Find the fastest feed the encoder still counts reliably and save it as `encoder_max_speed`. Reports in mm/s, which is counts × mm_per_pulse, so run `SA_CALIBRATE_ENCODER` first. The saved global is the MINIMUM of the per-path ceilings — the fastest speed the slowest channel can hold — so a low value means a bad path, not a stale number |
| `SA_VERIFY_FEED [TOOL=N] [SPEED=mm/s] [DIST=mm]` | Drive one pass and check it against a ruler. The referee for a disputed encoder reading: the encoder and the stepper are the machine's only two references, and a motor losing steps looks exactly like an encoder missing counts |
| `SA_PARK TOOL=N` | Park filament at the drive encoder — load phases 0–2 only, no heat and no extruder |
| `SA_SET_CONFIG PARAM=name VALUE=val` | Stage a config value for `SAVE_CONFIG` |
| `SA_CALIBRATE_BOWDEN TOOL=N` | Measure Bowden tube length for path N |
| `SA_CALIBRATE_TOOLHEAD TOOL=N` | Measure the toolhead's own geometry with that path's encoder — guide step 12. Three measured (extruder sensor to toolhead sensor, toolhead sensor to nozzle tip, extruder sensor to gear nip) and two derived from them (`nozzle_to_sensor_dist`, `nozzle_distance`). Starts from an EMPTY toolhead, measures the first two cold, then heats and asks the operator to say when filament appears — nothing but an eye can see the tip. **Finds the gear nip by pulling, never pushing:** feeding a tip into stationary gears would locate them too and buckles filament in the tube on overshoot. Saved per path, because a toolhead can differ from its neighbour |
| `SA_ENCODER_QUERY [TOOL=N] [RESET=1]` | Snapshot encoder distances |
| `SA_ENCODER_WATCH [TOOL=N] [DURATION=30] [INTERVAL=0.5]` | Live encoder delta stream |
| `SA_GUIDE [OPEN=0\|1] [STEP=n]` | Open, close or page the calibration guide on every UI at once. The printer holds `guide_open` / `guide_step` and both UIs mirror them, the same way prompts already worked — so opening the guide in Mainsail opens it on the touchscreen and either one can page it |
| `SA_RESPOND VALUE=x` | Advance active calibration to next phase |
| `SA_SET_STATE TOOL=N STATE=<state>` | Override path state (loaded/empty/partial/unknown/**low**). `low` means the roll ended while the path was loaded: the tube still holds a full bowden length the print is consuming, so the profile is KEPT rather than wiped. It is the first stage of `docs/RUNOUT_MIDPRINT.md`, and it is settable here so the state can be exercised without waiting for a real runout under a real print. **`low` is refused unless it is physically true** -- the path must be `loaded` and its entry sensor CLEAR. Forced onto a path with filament at the entry, the monitor read "a spool went back on a low path" and set `loaded`, which on 2026-09-12 claimed a loaded T1 whose tube was empty |
| `SA_FORM_TIP TOOL=N [MATERIAL=] [PUSH=] [PURGE=] [PURGE_TEMP=] [PURGE_SPEED=] [SEVER=] [DWELL=] [COOL_POS=] [COOL_LEN=] [COOL_MOVES=] [COOL_IN=] [COOL_OUT=] [TEMP=] [EASE=] [DIP=] [DIP_SPEED=] [DIP_PAUSE=] [UNLOAD=0]` | Run only the tip-forming sequence, for tuning. Overrides are inline so no SAVE_CONFIG or restart is needed between attempts. `MATERIAL=` applies a material's row from the per-material tip table without that spool being loaded, so a material can be tuned with whatever filament is to hand. **Runs the whole loop: loads the path if the toolhead is empty, forms the tip, then retracts to the gate so the tip can actually be reached.** It used to stop after forming and say "wind the filament out from the entry side" — with a full Bowden loaded, 1390mm by hand on this machine. The retract reuses `SA_UNLOAD`, which after forming takes Branch B and does NOT re-form the tip, so the one just made is the one that arrives. `UNLOAD=0` keeps the old ending. Loads itself when the toolhead is empty and the entry sensor has filament, because forming leaves the tip past the gears and so every rung of a tuning ladder starts empty; refusing made each rung two commands with a wait between them. Only refuses when there is nothing on the path at all. **`PURGE=` is the ram done at a rate the nozzle can actually pass.** The ram runs at `tip_form_push_speed` 25mm/s, which asks 60mm3/s of a head this config caps at 10 and far less at forming temperature, so the surplus cannot leave and swells the tip: measured 2026-09-12 at +11% cross-section on T4 and +18% on T0 with identical settings, which is what ruled the toolhead out and the setting in. A purge pushes the same fresh filament in at the melt rate and lets it OUT, at `PURGE_TEMP` (200 default, hotter than the forming temperature on purpose — the flow has to be real or it is just a slow ram). Off by default, and tested 2026-10-09 without beating the baseline: 1.85 x 1.95 against 1.9 x 1.8, ~25s slower, and it strung unless the cut came at 165C or below. `PURGE_SPEED=` sets its rate (1.5mm/s default) and the path's encoder measures it, warning under 80% |
| `SA_TIP_CYCLE TOOL=N [COUNT=5] [BACK=100] [HOLD=20] [RECOVER=0\|1] [any SA_FORM_TIP override]` | Does a formed tip load and unload well, repeatedly? Every real reload sends an UNSNIPPED formed tip back through the extruder, and on 2026-10-10 one wedged a PETG reload. COUNT times: feed in (the extruder sensor stops the drive, wherever the tip starts -- so cycle 1 from the gate is a full-length load), load with the fill check, form a tip with the configured standard, pull back past the sensor and BACK mm more, where the tip can be seen in the tube, hold HOLD seconds to look. Takes SA_FORM_TIP's inline overrides (TEMP=, SEVER=, DIP=, ...) so a candidate is proved over repeated reloads before it goes in the config. A failed load recovers to the gate and the test CARRIES ON -- the next cycle is the retry -- so a run ends with a failure rate; two failures in a row stop it. `RECOVER=0` instead stops at the first failed load with the filament left exactly where it failed, so the next step can be tried on that state. About 100mm each way instead of the whole Bowden. A failure it cannot recover from (a feed that never reaches the sensor, a pull-back that cannot clear it) stops it with the tip where it stopped. Ends with the tip in the tube and the path `unknown`; `SA_UNLOAD` parks it |
| `SA_PURGE_TAIL TOOL=N` | After a roll runs out mid-print: push what is left of it out through the nozzle until the extruder sensor clears, which leaves the tail in the gears at a measured point. The next `SA_LOAD` then reads entry + toolhead without the extruder sensor and force-clears the column with the new roll. Needed because once the tail is past the drive gear the old filament can only leave through the nozzle -- a load over it purged the old piece, which the encoder upstream cannot see, called it 0% and failed (emulator, 2026-12-03). The flow watch's run-out pause offers it as a PURGE TAIL button, and it ends with a LOAD button for the new roll. Operator-started, never automatic; bounded at the Bowden length + 150mm |
| `SA_RECOVER TOOL=N [TEMP=]` | Force-feed a remnant out of the head with the roll behind it. For the state no load branch handles: the entry sensor reads filament but something is still in the toolhead, so the extruder has nothing to grip and cannot move it. The new filament IS the mechanism — it arrives behind the remnant and pushes it through. Refuses without filament at the entry sensor, and refuses to guess a temperature: it heats to the HIGHEST of `TEMP=`, the path's profile and the profile last cleared from the path (the stash, which is usually what the remnant is -- 2026-12-02), and refuses only when none of the three exists. **`SA_LOAD` runs this itself** when the toolhead sensor reads filament and the extruder sensor does not (Mike, 2026-12-02: "this is a use case for the force clear code"), then ends like any load with the purge dialog; and a park no longer refuses in that state, because the filament at the gate is upstream of the extruder sensor. Feeds past the gears by distance rather than to the toolhead sensor when that sensor is already reading the remnant. Reaches the extruder sensor with the sensor-stopped blast **in 50mm pieces, the encoder checked after each** (2026-10-14; it crept in 10mm steps before). Pieces, not one move, because a single sensor-stopped move is blind between its ends: against a piece wedged in the tube nothing reaches the sensor and the drive would grind for the whole tube (Mike's catch). Every early stop turns the heater off. **A load that finds the toolhead sensor already reading filament, when its own tip has only reached the extruder sensor, stops and names this command** rather than skipping the push -- that reading can only be a piece left behind or a stuck sensor, and an unload that parks with the toolhead sensor still reading says so too. See `docs/RECOVERY.md` |
| `SA_RESTORE_PROFILE TOOL=N` | Put back the filament profile a wipe removed. Deliberately manual — a profile is a claim about what is physically in the path, and only the operator can confirm the same spool went back in. Refuses if the path already carries a profile |
| `SA_HIGH_SPEED [ENABLE=0\|1]` | Blast at the encoder's measured top speed (on) or at `feed_speed` (off), for every load, unload, park and recover blast -- one helper, `blast_speed()`, decides it. Stored as `sa_high_speed_moves` in variables.cfg, OFF until set: a fresh install's first loads are watchable, and the guide's last page (13, "Full speed") turns it on. Mike, 2026-10-12: "a mode ... for first time users ... but otherwise we run full speed". No ENABLE reports it |
| `SA_SET_MATERIAL TOOL=N MATERIAL=… BRAND=… LINE=… COLOR_NAME=… COLOR_HEX=… LOAD_TEMP=… UNLOAD_TEMP=… PURGE_SPEED=… PURGE_LENGTH=…` | Store filament profile for a path; consumed by load sequence and exposed via web/touchscreen UIs |

### Load Sequence

```
SA_LOAD TOOL=N
↓ Check entry_sensor_N — filament present?
↓ _select_path(N) → servo disengage → selector move → (update current_path)
↓ _servo_engage()
↓ encoder.set_direction(forward=True), encoder.reset_distance()
↓ Phase 1: feed +step until encoder moves (engage_max_distance limit)
↓ Phase 2: feed until encoder >= tube_length (slip check each step)
↓ _servo_disengage()
↓ TEMPERATURE_WAIT extruder_N >= load_temperature
↓ G1 E{nozzle_distance} F300 (extruder drives filament to nozzle)
↓ G1 E{purge_length} F300
↓ _CLEAN_NOZZLE → PARK_ON_COOLING_PAD
↓ path_states[N] = 'loaded'
```

### Unload Sequence

```
SA_UNLOAD TOOL=N
↓ G1 E-{nozzle_distance + purge_length} F300 (retract from nozzle)
↓ _select_path(N) → selector move
↓ _servo_engage()
↓ encoder.set_direction(forward=False), encoder.reset_distance()
↓ Drive -step until entry_sensor_N == False
↓ _servo_disengage()
↓ path_states[N] = 'empty'
```

---

## Deploy Workflow

**Routine deploys** (after committing + pushing to `origin/main`):

The printer auto-syncs through Moonraker Update Manager. Click "Update" on
the autoloader entry in Mainsail's Update Manager, OR run on the printer:

```bash
ssh pi@192.168.1.214 "cd ~/autoloader && git pull && ./post_update.sh && \
    sudo systemctl restart klipper && sudo systemctl restart moonraker && \
    sudo systemctl restart KlipperScreen"
```

`post_update.sh` is the canonical "sync everything that's not symlinked" step.
It runs automatically after every Update Manager pull and copies the .cfg/.html,
KlipperScreen panels, and `sa_klipperscreen.conf` into their live locations.

**Important — `FIRMWARE_RESTART` does NOT reload Python extras.** It only
re-parses `printer.cfg` (and any `[include]`'d cfgs) and resets the MCU.
The running klippy process keeps the in-memory copy of every Python module
it imported at startup. So a change to `klipper/extras/*.py` only takes
effect after an actual service restart:

- `sudo systemctl restart klipper` (needs sudo password), OR
- `bash ~/autoloader/scripts/klipper_service_restart.sh` — uses
  Moonraker's `/machine/services/restart` endpoint, which is wired
  to passwordless `sudo systemctl restart klipper` via PolicyKit on
  this build. **Use this for every change to `klipper/extras/*.py`
  or `moonraker/sa_moonraker.py`.**

For .cfg-only changes, `FIRMWARE_RESTART` is fine and faster.

**First-time install** on a new printer:

```bash
[ -d ~/autoloader ] || git clone https://github.com/Cstm3DBldr/autoloader.git ~/autoloader; ~/autoloader/install.sh
```

`install.sh` creates the 7 symlinks (6 Klipper extras + Moonraker component),
runs `post_update.sh` for the initial file sync, registers the repo with the
Update Manager, and restarts services.

**Restarting KlipperScreen after changing a panel:**

```bash
bash ~/autoloader/scripts/service_restart.sh KlipperScreen
```

`sudo systemctl restart KlipperScreen` over a non-interactive ssh fails with
"a terminal is required to read the password" and returns 1 — and paired with
the `2>/dev/null` that usually follows, it is a restart that reports nothing
and does nothing. KlipperScreen ran for two days on two-day-old code while
every deploy claimed to have restarted it; the symptom was a touchscreen
showing a guide that had been rewritten twice, with the old step numbering.

`service_restart.sh` goes through Moonraker like the Klipper one does, and
then **checks the process actually changed PID** — matching the real Python
process, not the unit, because KlipperScreen's MainPID is a launcher and the
process holding the imported panels is a grandchild under xinit. "The unit is
active" is true even when nothing reloaded.

**Verification** (always run after a deploy or when something feels off):

```bash
./scripts/verify.sh
```

Checks symlink state, service health, recent log errors, and scans every
on-printer location for forbidden patterns. Default scan looks for stale
`stealth_autoloader` references; pass custom patterns as args after a future
rename: `./scripts/verify.sh OLD_NAME OldName`.

### Project Surface — every place code lives on the printer

If you add a new file to the project, add its destination here AND update
`post_update.sh` (if not symlinked) or `install.sh` (if symlinked).

| Repo path | On-printer destination | Sync mechanism |
|---|---|---|
| `klipper/extras/autoloader.py` + 5 `sa_*.py` | `~/klipper/klippy/extras/` | symlink (install.sh) |
| `moonraker/sa_moonraker.py` | `~/moonraker/moonraker/components/sa_moonraker.py` | symlink (install.sh) |
| `autoloader/*.cfg` | `~/printer_data/config/autoloader/` | direct copy (post_update.sh) |
| `autoloader/examples/*.cfg` | `~/printer_data/config/autoloader/examples/` | direct copy (post_update.sh) |
| `filaments/brands/*.cfg` | `~/printer_data/config/autoloader/filament_profiles/` | direct copy (post_update.sh). KlipperScreen reads brand files from here; copied without deleting, so a user-added brand file survives |
| — (user-owned) | `~/printer_data/config/autoloader/leds/` | **created empty, never written.** The user's adapted LED config lives here so updates cannot discard it. `post_update.sh` must never copy into or delete from this directory |
| — (user-owned, untracked) | `~/printer_data/config/autoloader/user.cfg` | Written **once** by `install.sh`, never by `post_update.sh`. `autoloader.cfg` includes it **last**, and Klipper parses with `strict=False`, so any value here overrides `parameters.cfg` without editing a tracked file. Carries the `#[include leds/*.cfg]` opt-in switch. Re-running `install.sh` prompts keep / upgrade / overwrite; `SA_USER_CFG=keep\|upgrade\|overwrite` answers it unattended, and no terminal means keep |
| — (user-owned, untracked) | `~/printer_data/config/autoloader/sa_ui_prefs.json` | KlipperScreen accent colours, written by `sa_ui_prefs.py`. It used to be written INSIDE the repo checkout, where it showed as dirt in every `git status` and a `git clean` would have taken it; `load()` moves an old copy here once |
| — (generated, untracked) | `~/printer_data/config/autoloader/.autoloader-defaults.json` | What the templates said each default was, the last time `generate.py` wrote the config. The next refresh uses it to tell a value nobody chose (it follows a new default) from one the user set (it stays). Deleting it is safe: the next refresh keeps every value, as before, and rewrites it |
| — (user-owned, untracked) | `~/printer_data/config/autoloader/variables.cfg` | `[save_variables]` — every calibrated bowden length, encoder mm/pulse and selector position. Not in the repo, so nothing else holds a copy |
| `autoloader/*.html` | `~/printer_data/config/autoloader/` | direct copy (post_update.sh) |
| `KlipperScreen/panels/sa_*.py` | `~/KlipperScreen/panels/` | direct copy (post_update.sh) |
| `KlipperScreen/sa_*.py` | `~/KlipperScreen/` | direct copy (post_update.sh) |
| `KlipperScreen/addons/*.py` | `~/KlipperScreen/addons/` | direct copy (post_update.sh) |
| `scripts/patch_klipperscreen.sh` | edits `~/KlipperScreen/screen.py` | **re-applied by post_update.sh on every update.** A KlipperScreen update replaces screen.py and takes the hook with it silently, so this runs every time rather than once — and on a build that has upstream's own hook it detects that and does nothing. `install.sh --uninstall` reverts it, but only when no other add-on is left using it |
| `scripts/ks_addons_state.sh` | read-only; called by install.sh and post_update.sh | not copied — run from the repo |
| `scripts/ks_addons_flag.py` | read by ks_addons_state.sh; writes KlipperScreen.conf only when install.sh is told yes | not copied — run from the repo |
| `KlipperScreen/sa_klipperscreen.conf` | `~/printer_data/config/sa_klipperscreen.conf` | direct copy (post_update.sh) |
| `web/mainsail/AutoloaderPanel.vue` | compiled into `~/mainsail/assets/*.js` | manual rebuild from VS source — not auto-synced |
| `web/mainsail-plugin/dist/*.js` | `~/mainsail/plugins/autoloader-panel-plugin.js`; registered in the Moonraker DB | `bash scripts/deploy_mainsail_plugin.sh` — builds, copies, and rewrites the registration's `entryUrl` to carry the built file's hash. The URL was fixed, so browsers cached it forever and every update needed a manual Ctrl+Shift+R; without one a shipped change looks like a failed deploy. Runs from the dev machine (needs npm); `SA_HOST=` to retarget |
| `web/fluidd/AutoloaderPanel.vue` | depends on Fluidd host setup | user-managed |

### Rename-class changes — extra steps beyond the routine deploy

A project-wide rename (like `stealth_autoloader` → `autoloader`) needs all of
the routine sync PLUS these one-time fixups, because the routine deploy
doesn't cover compiled bundles, persistent caches, or auto-generated config
blocks:

1. **Compiled Mainsail bundle** in `~/mainsail/assets/*.js` has the old
   identifier baked in. Either rebuild from the VS source (proper) or
   sed-rewrite in place (fast — make a backup first):
   ```bash
   ssh pi@192.168.1.214 "cp -r ~/mainsail/assets ~/mainsail/_pre_rename_$(date +%s)/ && \
       for f in \$(grep -rlE 'OLD_PATTERN' ~/mainsail/assets/ ~/mainsail/index.html); do \
           sed -i 's/OLD_PATTERN/NEW_PATTERN/g' \$f; done"
   ```
2. **Moonraker SQLite cache** (`~/printer_data/database/moonraker-sql.db`)
   stores repo metadata under `namespace_store / update_manager / <name>`.
   Renames need: stop moonraker → DELETE the cached row → start moonraker.
3. **`printer.cfg` SAVE_CONFIG block** at the bottom (lines starting with
   `#*#`) contains the old section name. Rename `#*# [OLD_SECTION]` →
   `#*# [NEW_SECTION]` directly with sed.
4. **`moonraker.conf` `[update_manager …]` block** has both a section name
   and `path:` field referencing the old name — both need updating.
5. **stale `__pycache__` directories** under `~/KlipperScreen/panels/` and
   `~/KlipperScreen/`. `rm -rf` them; Python rebuilds on next start.
6. **Browser cache** — hard-refresh (Ctrl+Shift+R) Mainsail/Fluidd. JS
   bundle filenames don't change in a sed-rewrite, so the browser will keep
   serving the cached old code without an explicit refresh.

After all of the above, run `./scripts/verify.sh OLD_PATTERN` to confirm
nothing was missed.

---

## Calibration Sequence (first-time setup)

**The guide is the sequence.** `_GUIDE` in `klipper/extras/sa_calibration.py`
holds every step in order, each with its live value, what to expect and
what to check when it misbehaves, and both UIs render exactly that. Open it
with `SA_GUIDE OPEN=1`, or Autoloader → Calibration on the touchscreen.

This section used to repeat the list. That made it a fourth place the order
was written down, and it went stale like the other three: it never mentioned
`SA_CALIBRATE_ENCODER_SPEED` at all, and still had the encoder steps in the
order the guide itself had wrong until 2026-09-10. **Do not list the steps
here again.** If the order needs to change, change `_GUIDE` — every UI follows
it, and nothing else describes it.

What belongs here is only what the guide cannot cover, because it happens
before the guide or outside it:

- **Flash and connect the board**, and put its `canbus_uuid` in
  `hardware.cfg`. Find it with
  `~/klippy-env/bin/python ~/klipper/scripts/canbus_query.py can0`.
- **On a NEW build, run `SA_CALIBRATE_SERVO` before ever sending `SA_ENGAGE`.**
  An arm fitted at the wrong angle turns `SA_ENGAGE` into a hard stop, and the
  calibration is the routine that takes the arm off before anything moves.
- **Load filament on path 0, past the drive gear, before the servo step.**
  The engage-angle search is the only part that needs filament, so that step
  can be started earlier and finished once filament is in.
- **The Bowden step needs the extruder sensors**, and the toolhead sensor test
  must pass first — the guide orders those correctly, but the Bowden step also
  needs the tube physically attached, which nothing can check for you.
- **Finish with `SA_LOAD TOOL=0`.** The guide proves each step in isolation;
  a full load is the only thing that proves the sequence.

---

## Licence

GPL-3.0-or-later (LICENSE, added 2026-09-10). The repo had no licence until
then, which meant all rights reserved by default -- nobody could legally use
or redistribute it, despite `main` being what end users install.

GPL-3.0 because the whole stack already is: Klipper, Moonraker and Mainsail
are GPL-3.0, and KlipperScreen is AGPL-3.0. A Klipper extra is imported into
and runs inside Klipper's process using its internal APIs, so a permissive
licence here would have been a claim the project could not really make.

This is what makes reading Happy Hare (GPL-3.0) for reference safe. It does
NOT change the rule below -- reusing its code would still make this a
derivative of a 1000-star project rather than its own thing, and the
architectures differ. Reference, do not copy.

## Happy Hare — Reference Rules

Happy Hare (https://github.com/moggieuk/Happy-Hare) is referenced for:
- ERCF V2 mechanical topology (selector + drive gear + servo)
- Encoder calibration concept (mm_per_pulse, single encoder for all paths)
- Config file style and Python extra class patterns

Do NOT copy Happy Hare code. This project does not need:
- Gate/selector that moves encoder position
- Tip forming, spoolman, LED, servo retract sequences
- Multi-color on single toolhead (it's a multi-toolhead printer)
- Any MMU-specific logic

If code resembles Happy Hare too closely, simplify it for single-path-per-tool architecture.

---

## What Not To Do

- Do not modify printer.cfg, klipper-toolchanger, or core klipper files
- Do not put load/unload sequences in macros — they live in autoloader.py
- Do not add per-path feed motors — there is ONE drive motor for all paths
- Do not use `^` before a chip name on output pins (step pins) — only valid on input pins
- Do not define `[mcu autoloader]` in printer.cfg — it's in hardware.cfg
- Do not add trailing comma to last alias in `[board_pins]`
- Do not SCP `References/` folder to printer
- Do not create separate `[filament_feed toolN]` sections — replaced by `[autoloader]`
- Do not use blocking `reactor.pause()` poll loops to wait for SA_RESPOND — the GCode mutex blocks it. Use the state machine in SACalibration instead.
- Do not add "are you ready?" confirmation prompts — user initiated the command, that is confirmation enough.
- Do not add `insert_gcode` to the entry sensors. Auto-park is owned by the
  `[autoloader]` state monitor's park queue. Klipper's `RunoutHelper` only
  fires `insert_gcode` when `idle_timeout.state != "Printing"`, and
  `idle_timeout` reads "Printing" during *any* gcode — including an
  auto-park already running for another path. It also sets
  `filament_present` before that check returns, so the edge is consumed
  and never re-fires: two spools inserted in quick succession lost the
  second park outright.
- Do not let a UI decide when a profile is cleared. The printer owns that:
  the monitor wipes a profile once the entry sensor has read empty for
  `runout_timeout`, keeps it while the entry sees filament, and stashes what
  it wipes for `SA_RESTORE_PROFILE`. KlipperScreen used to run its own copy —
  a 5-minute "not loaded yet" timer and an instant filament-gone clear, both
  sending a blank `SA_SET_MATERIAL` that skips the stash — and on 2026-10-09
  the timer wiped three profiles on paths with filament parked at the gate.
  A UI may offer a CLEAR button; it may not clear on a schedule.
- Do not make `SA_RESTORE_PROFILE` automatic. Restoring a stashed profile on
  re-insertion is right when the same spool goes back in and dangerous when a
  different one does — the machine would report red PLA while holding blue PETG
  and heat to PLA's temperatures for it. The monitor announces that a stash
  exists; the operator confirms.
- Do not treat the untuned rows in the per-material tip table as calibrated.
  PLA, PETG and ASA are measured. Every other row is that material's typical
  print temperature offset by PLA's measured delta -- and the two measured
  since show the delta does NOT transfer: PETG formed best 7C below its
  derived value, ASA 12C below and only with a 38mm sever instead of 15
  (2026-10-10/11). The table is labelled accordingly; keep it so.
- Do not bring cold shear back on PLA's evidence. It was removed on 2026-10-09
  after it never beat the cooling moves: 2.02 x 1.50 squashed and stringy
  while its branch skipped them, 1.9mm with a string once it ran them, against
  1.90 x 1.76 with no string from the cooling moves alone, and a 10-180s
  cooldown on top. The deciding pair was same path, same day (T0, PLA,
  2026-10-09): shear then cooling moves gave 1.9mm WITH a string; cooling
  moves alone gave 1.9mm with NO string, and the 1.9mm section itself much
  shorter. The code is in 066fd08 if a material with a very different glass
  transition ever needs it.
- Do not name a backup `<file>.bak.<epoch>`. Mainsail's "Hide backup files"
  hides only Klipper's `printer-YYYYMMDD_HHMMSS.cfg`, crowsnest's dated name and
  anything ending `.bkp`, so that name sits in every user's config list -- 29
  did on this printer by 2026-10-13. Use `<file>.<YYYY-MM-DD-HHMMSS>.bkp`, or
  Klipper's own name for a printer.cfg backup. meteyou's position is that
  add-ons conform rather than Mainsail adding filters, and he is right.
- Do not run `scripts/klipper_service_restart.sh` from a dev machine without
  `SA_HOST` set. It posts to `localhost:7125`, which is the printer only when
  the script runs there.
- Do not put the LED switch, or any user-editable setting, in a tracked file.
  `post_update.sh` overwrites everything it copies. The switch lives in
  `user.cfg`, which only `install.sh` writes and only after asking.
- Do not `rm -rf` `~/printer_data/config/autoloader/` in `install.sh --uninstall`.
  It holds `variables.cfg` — hours of calibration that exists nowhere else —
  plus `user.cfg` and any adapted `leds/`. Uninstall copies those aside first.
- Do not re-enable LEDs by default, and do not move the example into
  `autoloader/leds/`. That directory is the user's; `post_update.sh` overwrites
  everything it copies, so anything shipped there would discard their tuning on
  the next update.
- Do not replace KlipperScreen's subscription. Moonraker keeps one per
  connection, unions them when asking Klipper, and filters delivery back per
  connection — so a client that subscribes again with a smaller set silently
  loses everything it left out, and the symptom is the host's temperatures
  quietly ceasing to change. `install_subscription_merge` wraps
  `MoonrakerApi.object_subscription` on the class so every call sends the
  accumulated union, which also keeps `autoloader` alive when KlipperScreen
  re-subscribes after a Klippy restart. If that wrap cannot be installed we
  poll instead and never touch the subscription: our data a second late beats
  the host's data not arriving.
- Do not assume a subscription delivers a value. Moonraker sends CHANGED
  fields only, so a field that never changes again is never delivered: the
  KlipperScreen guide read a status object containing one key and silently
  fell back to step 1. `_ensure_subscription` seeds with a one-shot query
  after subscribing. The same mistake in a different shape — a watcher
  installed with nothing subscribed to — cost the previous hour. Wiring the
  pipe is not priming it, and both versions log success while doing nothing.
- Do not read a KlipperScreen panel's own state out of `printer.data` without
  seeding it. Moonraker delivers CHANGED fields only, so a field that has not
  moved since KlipperScreen subscribed has never been sent and is simply absent
  — `guide_step` sits at 1 all session until someone pages the guide, so the
  guide panel had no step number, could not follow the printer, and sat on one
  page while Mainsail walked the chain. Every autoloader panel does a one-shot
  `printer/objects/query?autoloader` in `activate()` for this reason; the guide
  was the one that did not. This is the same trap as the subscription seeding,
  one layer up, and it looks like the panel ignoring the printer.

- Do not populate a KlipperScreen panel only in `activate()`. `attach_panel`
  adds the content, calls `process_update`, THEN `activate()`, and only then
  `show_all()` — so the first construction of a panel can end up built but not
  shown, with every later activation reusing the cached object and looking
  fine. Re-render on `GLib.idle_add` after activate. Same class as the
  sa_macros first-attach history and the carousel centring fix.
- Do not reset an encoder before calling `servo_engage()`. It jitters the drive
  ±0.8mm three times to seat the gear teeth — 4.8mm of travel — and the encoder
  adds `mm_per_pulse × direction` per pulse regardless of which way the
  filament actually went, so with the direction already set forward the whole
  4.8mm counts as feed. `SA_CALIBRATE_ENCODER` did exactly this and read 1.6%
  low: its +2.0% was really +3.7%, which is what the speed sweep independently
  measured. Seat first, reset second. And `servo_engage()` on an already-engaged
  gear seats nothing — it just walks the filament ±0.8mm off whatever datum the
  operator has set by hand, so it now returns early unless `force_seat=True`.

- Do not fold repeated calibration passes into each other. Three passes are
  three samples of one quantity, so run them all at the SAME starting value and
  average the ratios. `SA_CALIBRATE_ENCODER` used to feed each pass the
  previous pass's answer, which makes a chain rather than a set: measuring 100,
  107, 95 gave 0.931 because the last pass sets the result and the 95 was 5%
  low. Show the spread as well as the mean, and refuse to save when the passes
  disagree by more than a few percent — that is measurement scatter, and
  averaging it produces a confident-looking number that is still wrong.
  Size the datum against the human error too: eyeballing a tip flush and
  reading a rule is a fixed few mm, which is 3% of a 100mm feed and 1% of a
  300mm one.

- Do not ask the operator to move filament by hand without releasing the drive
  motor first. The gear holds the filament and the motor holds the gear, so
  `servo_engage()` alone locks it solid — engage, then `drive_disable()`, and
  the knob feeds it. This has now been wrong twice in the same way, in
  `calibrate_drive` and `calibrate_encoder`. While anything is being measured,
  re-energise so nothing creeps; release again before the next reposition.
  Use the gate exit as the datum rather than a mark on the filament: it is
  already there, it needs no tape or marker, and both calibrations now share
  it — set the tip flush, feed, measure what is sticking out.

- Do not measure an encoder against the stepper when the question is about
  speed. They are the machine's only two references, so a fault present at
  every speed gets charged to whichever speed is on screen. On T0 a constant
  3.8% survived two wrong diagnoses — reversal slack (a take-up move changed
  nothing) and count quantisation (two counts fitted the numbers exactly) —
  before doubling the pass length settled it: the percent held while the
  millimetres went 3.8 → 7.0, tracking distance. A count loss does not do that.
  It was `mm_per_pulse` 3.7% low. Reference the sweep to its own slowest pass
  instead: at 25mm/s a state spans about seven 2ms samples so aliasing cannot
  happen, which makes that pass a pure measure of scale, and everything above
  it a measure of the encoder falling behind. Report the scale separately —
  it is real and wants recalibrating — but never inside the speed figure.
  Report mm alongside percent: varying the distance is what tells a fixed
  offset from a proportional one, and neither column alone can.

- Do not read a short encoder count as a drive fault without checking it
  against something outside the loop. The encoder and the stepper are the only
  two references the machine has, and a motor losing steps looks exactly like
  an encoder missing counts. `SA_VERIFY_FEED` is the referee: gate-exit datum,
  one pass at a chosen speed, operator measures what came out. There is a real
  encoder ceiling to find — Klipper's `buttons` module samples the pin every
  2ms (`QUERY_TIME` in `klippy/extras/buttons.py`) and these encoders change
  state about every 1.9mm, so above roughly 235mm/s there are fewer than four
  samples per state and counts start being missed while the filament moves
  perfectly well.

- Do not let a hand test pass on a reading alone when the reading is the thing
  under test. `SA_TEST_ENTRY_SENSORS` waits for CLEAR, then FILAMENT, then
  CLEAR again — the last two need the sensor to actually change and so cannot
  be faked by a dead or unplugged one, but the first is satisfied by anything
  reading CLEAR, including a sensor that is not connected and a path that was
  never emptied. It would then run the remaining stages on filament that was
  already there and save the result. The operator's answer is the only thing in
  the loop that is not the sensor, so the empty check asks and compares. Same
  reason `SA_TEST_ENDSTOP` confirms rather than infers.

- Do not report homed without evidence. `selector_home` set the flag at the end
  of the routine whatever had happened, and startup set it too whenever a
  position was restored from save_variables — so after any Klipper restart the
  guide said "Homed" although nothing had homed. Two checks now gate it: an
  endstop that already reads TRIGGERED is backed off first (STOP_ON_ENDSTOP
  stops the first move instantly, so Klipper reports success and zero lands
  wherever the carriage was standing), and the switch must read TRIGGERED at
  the end or homing raises instead of setting the flag. A restored position is
  kept but is NOT homed — it is a guess that nothing moved while the power was
  off, and the guide says so in those words.

- Do not add sensorless/stallguard homing — homing is physical endstop only (SA_SELECTOR_STOP / PA15). The endstop pin ships as `^autoloader:SA_SELECTOR_STOP`. This file used to claim `^!` was mandatory; it is not, and following that would have broken homing. Measured on the machine with the carriage off the switch: `^` reads open (correct), `^!` reads TRIGGERED, which makes homing stop instantly and call that zero. Which polarity is right depends on the switch wiring, so `SA_TEST_ENDSTOP` settles it per printer and writes the answer to user.cfg.

## Prompt Wording Rules

The guide explains; the prompt asks. A prompt is read standing at the machine
on a 480px screen, where the buttons leave room for three or four lines — so
anything above that is invisible, and what survives is whichever paragraph
happens to be last. That is how a yes/no question came to show only its
footnote about what to do when the answer is no.

- **Send the body as ONE `prompt_text` — unless you pass `ks_line`.**
  KlipperScreen's `prompts.py` does
  `self.text = data.replace('prompt_text ', '')` — an ASSIGNMENT — so it keeps
  only the LAST line and throws the rest away. Mainsail renders **one
  paragraph per `prompt_text`**: `MacroPromptText.vue` is instantiated per
  event and emits its own `<p>`. So sending a line each looks right on the web
  and shows one sentence on the touchscreen — a yes/no question arrived as
  "Is it?" with nothing above it.
- **`_emit_ui_prompt(..., ks_line=…)` uses that disagreement instead of
  working around it.** The body goes out a line at a time, which Mainsail
  renders as a table, and `ks_line` goes LAST — which is precisely what
  KlipperScreen keeps. One emission, both screens served, nothing to keep in
  step. The encoder speed sweep is the worked example: a row per rung on the
  web, the current pass on the touchscreen.
  **`ks_line` must stand entirely on its own.** Anything whose meaning depends
  on the lines above it must use the single-line form — that dependency is the
  bug the rule was written for.
- **Lead with the instruction**, not the reading and not the diagnosis. Nothing
  has gone wrong yet, and text about what to check when it does reads as though
  something has.
- **Budget roughly 150 characters** with two buttons, and less with four. The
  measured offenders were 483, 431, 362 and 299 — eight or nine lines each.
- **Put the reasoning on the guide page** for that step. It scrolls, it has
  room, the operator is returned to it between steps, and it says the same
  thing on both screens.
- **One line for the consequence** where it is the point of the check — "Left
  alone, this path would be recorded as proved" earns its place; three
  paragraphs explaining the mechanism do not.
- **Say what the reading means**, not just what it is. "It now reads TRIGGERED.
  That means the carriage is ON the switch." — a yes/no question needs its
  answer visible or it cannot be answered.
- **Never describe behaviour the machine no longer has.** The endstop confirm
  advertised "answering NO writes the correction" for weeks after that was
  changed to explaining the fix instead.

## Console Output Rules

- **Every command must be in its own individual code block** — never combine multiple commands in one block.
- This applies to all responses: GCode commands, bash commands, test steps, calibration sequences, deploy instructions.
- All SA_RESPOND prompts must be on their own clearly separated lines so the user can copy-paste without typos.
- Use `_prompt(gcmd, message, *commands)` helper in SACalibration — it formats commands with leading spaces on their own lines.
- Print calibration phase progress as plain text (no extra decoration needed).

## Calibration Architecture

Calibration uses a non-blocking phase state machine:
- `owner._cal_state` (str | None): current phase key, e.g. `'sel_confirm'`, cleared on Klipper restart
- `owner._cal_data` (dict): data bag passed between phases (positions, measurements, attempt counts, etc.)
- `SA_RESPOND VALUE=x` calls `calibration.respond(gcmd, value)` which dispatches to the correct `_*_respond()` handler
- Each phase runs to completion (no blocking waits) and either finishes or sets the next state + prompts
- `SA_RESPOND VALUE=abort` always cancels and clears state
- State is automatically cleared on Klipper restart — no risk of waking up mid-calibration after a power cycle

## Giving me commands to run (hard rule, every command, every session)
Assume I am NOT a developer and may paste from any shell, any window, any current
directory. Treat every command as if it will be pasted blind:
- **Paste-once.** Give ONE block I paste a single time and press Enter — never a
  sequence of "run this, then that, then check where you are."
- **Location-independent.** Never assume my current directory or which window is open.
  Use absolute paths, or make the command find things itself. Never tell me "make sure
  you're in folder X" — put the full path in the command.
- **No fragile multi-line pastes.** Multi-line pastes into PowerShell get mangled by the
  `>>` continuation. Use one physical line (joined with `;`), or have me save a script
  file and run it. Never hand me a loose multi-line block to paste line-by-line.
- **Self-checking.** Detect what you depend on instead of assuming it, and stop at the
  FIRST real failure with a clear message instead of cascading.
- **Tell me what to send back.** End with what success looks like and exactly which
  output to copy if it fails.
- **Assume non-expert.** No unstated setup steps, no jargon-only instructions.

If a command can't meet this, fix the command — don't hand me something that needs me to
already be in the right place.
