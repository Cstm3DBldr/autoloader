# Toolhead status LEDs — optional

The autoloader can drive per-toolhead LEDs: the Voron logo shows the loaded
filament's actual color, the nozzle LEDs show what the printer is doing, and a
hot nozzle warns red-orange whether or not that head is mounted.

**It is off by default and the autoloader is fully functional without it.**
Nothing in the load, unload, or calibration path depends on LEDs. If your LED
setup already works and you would rather not touch it, skip this document.

It ships off because LED hardware is the least portable part of any build. The
chain names, the wiring order, and whether you already run
`stealthburner_leds.cfg` all differ machine to machine, and one of those
differences will stop Klipper from starting rather than merely look wrong.

---

## The installer does this for you

Run `install.sh` and pick an LED option in the menu. It asks four questions:
the two halves of your chain names, pre-filled from the LED sections it finds,
and which LEDs are the logo and the nozzle. Then it copies the right files,
writes your answers into the copy, and switches the include on. It also
**refuses** the option that would stop your printer from starting. The rest of
this page is what it is doing and how to change it afterwards.

## Doing it by hand

There are two example files, split on purpose:

| file | contains | collides with anything? |
|---|---|---|
| `leds_core.cfg` | your LED settings, filament color on the logo, the animator, all the `_sa_`/`_SA_` macros | **no** — every name is namespaced |
| `leds_status.cfg` | the ten `STATUS_*` macros | **yes** — same names as stock Voron |

`leds_core.cfg` works on its own. Install `leds_status.cfg` **only** if you are
not using `stealthburner_leds.cfg`.

**1. Copy what you want.**

```bash
mkdir -p ~/printer_data/config/autoloader/leds && cp ~/printer_data/config/autoloader/examples/leds_core.cfg ~/printer_data/config/autoloader/leds/
```

`leds/` is yours. `post_update.sh` creates it and then never writes to it, so
your edits survive every update — which is exactly why the example does not
live there. Edit the copy, never the example.

**2. Uncomment the include** in `~/printer_data/config/autoloader/user.cfg`:

```
#[include leds/*.cfg]      ->      [include leds/*.cfg]
```

`user.cfg` is written once by `install.sh` and is not in the repository, so no
update can reach it. Re-running the installer asks before touching it, and
defaults to keeping it when there is no terminal to ask at.

**3. Set your LED settings in the copy** — the next section. Then restart
Klipper.

---

## Your LED settings: one place

Everything about your LED hardware is in one macro in your copy,
`[gcode_macro _sa_led_vars]` in `leds/leds_core.cfg`:

```
variable_led_prefix: "et"
variable_led_suffix: "_leds"
variable_logo_idx:   "3"
variable_nozzle_idx: "1,2"
variable_caselight:  "caselight"
```

Every LED macro in both files reads them from there, and so does the LED
animator (`sa_led_animator`), which reads them once when Klipper starts. Nothing
else holds a copy. To change one:

- edit it in `leds/leds_core.cfg`, then `RESTART`, **or**
- re-run `install.sh`. Its menu starts from what your copy says, and writes
  back only what you change. The first four are its LED questions;
  `caselight` is set in the file only.

The values shown are the example's defaults. Yours are probably different.

### Chain names

Tool N's chain is `<led_prefix><N><led_suffix>`, so `"et"` and `"_leds"` give
`et0_leds`, `et1_leds` and so on. Find yours:

```bash
grep -rn "^\[neopixel" ~/printer_data/config/
```

A stock StealthBurner build has a single chain called `sb_leds`. **If you have
one shared chain rather than one per toolhead, per-toolhead filament color is
not possible** — the LEDs cannot show six different colors at once. Use the
status macros only, or leave LEDs off.

### LED indexes

`logo_idx` and `nozzle_idx` count from 1 within each chain, comma separated
when there is more than one. Stock Voron wiring puts the logo at `1` and the
nozzle at `2,3`; the example's defaults are the reverse. Do not assume — check:

```
_SA_LED_TEST_TOOL TOOL=0
```

It lights index 1 green, 2 blue and 3 red on that toolhead's chain, and prints
which indexes `_sa_led_vars` calls the logo and the nozzle. If the colors say
otherwise, change those two and `RESTART`. `TOOL=` picks any toolhead, and
`LED=<name>` tests any chain by name. The animator holds off while the test
shows, and after 30 seconds every toolhead is repainted.

### Case light

`caselight` names the chain that `STATUS_BUSY` paints with the pause pattern
and the `_SA_LED_TEST_CASELIGHT*` macros drive. Set it to `""` if you have no
case light: the pause pattern is then skipped, and the test macros need
`LED=<name>`.

---

## The one thing that will stop Klipper from starting

`leds_status.cfg` defines ten macros whose names the stock
`stealthburner_leds.cfg` also defines:

`STATUS_READY` `STATUS_PRINTING` `STATUS_HEATING` `STATUS_BUSY` `STATUS_HOMING`
`STATUS_LEVELING` `STATUS_MESHING` `STATUS_CLEANING` `STATUS_CALIBRATING_Z`
`STATUS_OFF`

The stock file writes them lowercase (`[gcode_macro status_ready]`) and this
one writes them uppercase, which looks like no conflict — but Klipper
uppercases every macro alias, so both register the same command and the second
raises `gcode command STATUS_READY already registered`. **The printer will not
boot.** Check before you restart:

```bash
grep -rli --exclude-dir=autoloader "gcode_macro status_ready" ~/printer_data/config/
```

It leaves out the autoloader's own folder, whose example files always
match. If it finds a file, pick one:

### a) Keep your existing LEDs (recommended)

Install `leds_core.cfg` only — do not copy `leds_status.cfg`. Your status
system keeps the nozzle LEDs; the autoloader keeps the logo LED and paints it
with the loaded filament's color.

This is what the installer's "Filament color on the logo only" option does,
and it is why the files are split rather than the docs simply telling you to
delete a block: an instruction to delete something is an instruction people
skip, and skipping it here means the printer will not boot.

### b) Replace them

Comment out your `stealthburner_leds.cfg` include instead. These macros cover
the same states, with a palette that follows the upstream one closely.

---

## Optional: refresh after every toolchange

Add to the **end** of `[toolchanger] after_change_gcode:` in your toolchanger
config:

```
_SA_LEDS_INIT_ALL ACTIVE={tool.tool_number}
```

This repaints every toolhead's LEDs after each change, so docked heads show
their stored filament color and the mounted one goes solid.

**Only add this if you enabled LEDs.** Without them the command does not exist
and every toolchange will fail.

One caution on where you put it. On a `klipper-toolchanger-easy` install, the
toolchanger config is a **symlink into that project's git checkout**, so editing
it changes their repository and conflicts on their next update. Use their
override file, `~/printer_data/config/toolchanger/toolchanger-config.cfg`,
which is included last — but note that overriding `after_change_gcode` there
*replaces* the whole block, so copy theirs across and append the line.

---

## Color rendering

The filament-color pipeline in `_sa_set_logo_filament` is tuned, not
arbitrary. On a WS2812B/SK6812 the green die is roughly 1.5–2× brighter than
red or blue, and human brightness perception is about gamma 2.2, so raw hex
values render as washed-out pastels with a green cast. In order:

1. Parse the hex into red, green and blue, each 0 to 1.
2. All three 0: the LED stays off.
3. Brightest channel under 0.15: rescale so the brightest is 0.0075, with no
   gamma. This is the LED's quantization floor, and gamma would crush the
   color to zero.
4. Otherwise: multiply green by 0.85 when green is not the brightest channel,
   then raise each channel to the power 2.2.

The 0.85 was tuned with the gamma step in place. An earlier 0.55, chosen
before gamma was added, over-attenuated green once it was, and turned browns
orange. The 17-hue palette in the file's header is reference data, not live
correction values.

If you change any of it, the three test macros
(`_SA_LED_TEST_CASELIGHT_MAX`, `_..._BROWNS`, `_..._GRAYSCALE`) are the
verification tools — keep their hardcoded values in step. They paint an 18-LED
chain: the one named by `caselight`, or `LED=<name>`.

---

## Turning it back off

Re-comment the include in `autoloader/user.cfg` and restart. Your copy
under `leds/` is left alone, so turning it on again is one edit. If you added
the toolchange hook, remove that line too.
