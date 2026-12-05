#!/usr/bin/env python3
"""Edits to the printer's own (untracked) config: one copy of the text, used
both by the emulator and to make the edit on the printer.

    python3 printer_edits.py CONFIG_DIR     apply what is not there yet,
                                            backing each file up first

The emulator applies these to its copy of the pulled config, so a planned
edit is tested before it reaches the printer. Once it is on the printer the
pulled config already carries its marker and it is skipped -- so an entry
can stay here as the record of what was changed, and why.

Each edit is (file relative to config/, marker, old, new). Skipped when the
marker is already in the file; otherwise *old* must be in it exactly once
and becomes *new*, or nothing is written.

History: the one entry this list held before (a brush height for
SA_CLEAN_NOZZLE in user.cfg) was withdrawn on 2026-12-03 -- the brush is on
the gantry and needs no height.
"""
import os
import shutil
import sys
import time

CANCEL_MARKER = "# A cancel can come from a cold or unhomed pause"

CANCEL_OLD = """\
    {% set z_safe = [th.position.z + 2, th.axis_maximum.z]|min %}
    # Print message on LCD
    M117 Waiting On Buffer To Clear!
    G92 E0                         ; zero the extruder
    G1 E-1.0 F3600                 ; retract filament
    T0
    STOP_TOOL_PROBE_CRASH_DETECTION
    SET_GCODE_VARIABLE MACRO=PRINT_START VARIABLE=printing VALUE=False
    M400                           ; wait for buffer to clear
    G91                            ; relative positioning
    TURN_OFF_HEATERS
    M107                           ; turn off fan
    M140                           ; turn off bed
    G90                            ; absolute positioning
    G0 X{x_safe} Y{y_safe} Z{z_safe} F20000 ; move nozzle to remove stringing
    #G0 X{th.axis_maximum.x//2} Y{th.axis_maximum.y - 2} F3600 ; park nozzle at rear
    SET_GCODE_OFFSET X=0.0 Y=0.0 Z=0.0 ; reset gcode offset
    PARK_ON_COOLING_PAD
"""

CANCEL_NEW = """\
    {% set z_safe = [th.position.z + 2, th.axis_maximum.z]|min %}
    # A cancel can come from a cold or unhomed pause: the autoloader's
    # material check pauses before the file's first line with nothing
    # heated, and after a restart nothing is homed. The retract needs a hot
    # nozzle and the moves a homed printer; an error in either stopped this
    # macro before CANCEL_PRINT_BASE and left the print paused. So each is
    # skipped when it cannot run. (2026-12-03)
    {% set homed = "xyz" in th.homed_axes %}
    {% set hot = th.extruder != "" and printer[th.extruder].can_extrude %}
    # Print message on LCD
    M117 Waiting On Buffer To Clear!
    {% if hot %}
    G92 E0                         ; zero the extruder
    G1 E-1.0 F3600                 ; retract filament
    {% endif %}
    {% if homed and printer.toolchanger.status == "ready" %}
    T0
    {% endif %}
    STOP_TOOL_PROBE_CRASH_DETECTION
    SET_GCODE_VARIABLE MACRO=PRINT_START VARIABLE=printing VALUE=False
    M400                           ; wait for buffer to clear
    G91                            ; relative positioning
    TURN_OFF_HEATERS
    M107                           ; turn off fan
    M140                           ; turn off bed
    G90                            ; absolute positioning
    {% if homed %}
    G0 X{x_safe} Y{y_safe} Z{z_safe} F20000 ; move nozzle to remove stringing
    {% endif %}
    #G0 X{th.axis_maximum.x//2} Y{th.axis_maximum.y - 2} F3600 ; park nozzle at rear
    SET_GCODE_OFFSET X=0.0 Y=0.0 Z=0.0 ; reset gcode offset
    {% if homed %}
    PARK_ON_COOLING_PAD
    {% endif %}
"""

ARCS_MARKER = "[gcode_arcs]"

ARCS_OLD = """\
[gcode_macro M633]
description: Bambu Studio nozzle-change command; does nothing on this printer.
gcode:
"""

ARCS_NEW = ARCS_OLD + """
# Bambu Studio ends a print with a spiral lift, "G17" then
# "G3 Z.. I.. J0 P1": one full circle of radius ~1.2mm while Z rises.
# Without this section Klipper answered "Unknown command" to both and
# skipped the lift (Mouse Ear print, 2026-12-04 01:21). gcode_arcs knows
# G17 and G2/G3, draws a full circle when the target is the start point,
# and ignores P. Arcs go through gcode_move, so tool offsets apply.
[gcode_arcs]
resolution: 1.0
"""

CAL_RETRY_MARKER = "samples_tolerance_retries"

CAL_RETRY_OLD = """\
samples_result: median # median, average
"""

CAL_RETRY_NEW = CAL_RETRY_OLD + """\
samples_tolerance_retries: 3  # one touch out of tolerance retries the set instead of ending the run (2026-12-04)
"""

CAL_MARKER = "[gcode_macro _TOC_STEP]"

CAL_OLD = """\
[gcode_macro CALIBRATE_TOOL_OFFSETS]
gcode:
    M117 homing
    G28 ; Home
    G32 ; Home, gantry tram
    T0
    G1 X175 Y175 Z10 F20000
    M109 S150  # Heat up as much as possible without oozing to account for any thermal deformations
    _CLEAN_NOZZLE TEMP={ 150 }
    G28 ; Home
    CALIBRATE_MOVE_OVER_PROBE
    TOOL_LOCATE_SENSOR
    M104 S0
    # Other tools
    #{% for tool in [1] %}
    {% for tool in [1,2,3,4,5] %}
        T{tool}
        G1 X175 Y175 Z10 F20000
        M109 S150
        _CLEAN_NOZZLE TEMP={ 150 }
        CALIBRATE_MOVE_OVER_PROBE
        TOOL_CALIBRATE_TOOL_OFFSET
        M104 S0
        APPLY_AND_SAVE_NEW_CALIBRATION_OFFSETS
    {% endfor %}
    SAVE_CONFIG
"""

CAL_TEMP_MARKER = "TEMP=%d is below 40"

# Each step waits for the nozzle between TEMP-1 and TEMP+2, so a TEMP under
# the nozzle's resting temperature would wait forever (2026-12-05, found
# while running TEMP=40 cold, which is safe: docked nozzles sit near 28C).
CAL_TEMP_OLD = """\
    {% if temp > 200 %}
      { action_raise_error("CALIBRATE_TOOL_OFFSETS: TEMP=%d would ooze onto the sensor. 150 is the default." % temp) }
    {% endif %}
"""

CAL_TEMP_NEW = CAL_TEMP_OLD + """\
    {% if temp < 40 %}
      { action_raise_error("CALIBRATE_TOOL_OFFSETS: TEMP=%d is below 40. Each nozzle is held between TEMP-1 and TEMP+2, so it would wait forever to cool that far. TEMP=40 measures cold." % temp) }
    {% endif %}
"""

CAL_SAVE_MARKER = "left driving a heater with no host"

# As installed until 2026-12-05: SAVE_CONFIG came milliseconds after
# TURN_OFF_HEATERS. That only sets targets; each heater sends its 0 to its
# board on its next tick. The restart came first, and the Manta, still
# driving the bed at 60C with no host, shut itself down ("Can not update MCU
# 'mcu' config as it is shutdown"; the save itself had gone through).
CAL_SAVE_OLD = """\
    {% for n in [0] + new.keys()|list %}
    TEMPERATURE_WAIT SENSOR={printer['tool T%d' % n].extruder} MAXIMUM=60
    {% endfor %}
    SAVE_CONFIG
"""

CAL_SAVE_NEW = """\
    {% for n in [0] + new.keys()|list %}
    TEMPERATURE_WAIT SENSOR={printer['tool T%d' % n].extruder} MAXIMUM=60
    {% endfor %}
    # Real time for every heater to send its 0 before the restart, or a board
    # left driving a heater with no host shuts itself down (2026-12-05).
    G4 P3000
    M400
    SAVE_CONFIG
"""

CAL_BED_MARKER = "the bed is soaked BEFORE leveling"

# As first installed (2026-12-04 23:25): the bed was only switched on, the
# gantry leveled while it warmed from 26C, and the wait came after. QGL
# took 6 of its 8 retries on the machine, the range going 0.0125 -> 0.010
# -> 0.010 -> 0.0375 -> 0.0075 as the bed moved under the probe.
CAL_BED_LATE = """\
    _TOC_RESET
    {% if bed > 0 %}
    M140 S{bed}
    {% endif %}
    G28
    G32
    G28
    G90
    G0 Z30 F3000
    SET_HEATER_TEMPERATURE HEATER={printer['tool T0'].extruder} TARGET={temp}
    {% if bed > 0 %}
    M190 S{bed}
    {% if cold_bed %}
    RESPOND MSG="CALIBRATE_TOOL_OFFSETS: the bed started cold, soaking it {bed_soak}s"
    G4 P{bed_soak * 1000}
    {% endif %}
    {% endif %}
"""

CAL_BED_FIRST = """\
    _TOC_RESET
    # Heat and soak the bed before homing: the bed is soaked BEFORE leveling,
    # because a bed still warming moves under the probe.
    {% if bed > 0 %}
    M190 S{bed}
    {% if cold_bed %}
    RESPOND MSG="CALIBRATE_TOOL_OFFSETS: the bed started cold, soaking it {bed_soak}s before leveling"
    G4 P{bed_soak * 1000}
    {% endif %}
    {% endif %}
    G28
    G32
    G28
    G90
    G0 Z30 F3000
    SET_HEATER_TEMPERATURE HEATER={printer['tool T0'].extruder} TARGET={temp}
"""

CAL_NEW = """\
# ─────────────────────────────────────────────────────────────────
# CALIBRATE_TOOL_OFFSETS, rewritten 2026-12-04 (Mike: "there should be a
# custom single command that runs them all automatically"). One command:
# home, QGL, T0 finds the sensor, every other tool is measured against it,
# T0 is measured again to show drift, then a table, and SAVE_CONFIG only
# when every check passes. CLEAR THE BED FIRST: each tool change comes
# back down to Z30 over it.
#
# What changed from the version before it (the .bkp beside this file):
#  - Each nozzle is held at TEMP through cleaning and measuring. The old
#    one called _CLEAN_NOZZLE, which turns the heater off and waits for
#    120C, so every tool was measured while it cooled.
#  - The bed is held at BED (the print's 60) and soaked if it starts cold.
#  - T0 is measured again after every pass: the drift.
#  - Nothing is applied or staged until every tool has passed. The old one
#    applied each tool as it went, so a failed touch left half a run staged
#    for the next SAVE_CONFIG -- Mainsail's Z-offset Save included.
#  - An old -> new table. No save when a tool moved more than MAX_CHANGE,
#    its passes disagree by more than MAX_SPREAD, or T0 drifted more than
#    MAX_DRIFT.
#  - REPEAT=2 measures every tool on two separate pickups.
#  - samples_tolerance_retries above: one bad touch retries.
#  - It never travels over the middle of the bed (the old one went to
#    X175 Y175 Z10, into anything printed there).
#
#   TOOLS=1,2,3,4,5   tools to measure (default: every tool but T0)
#   REPEAT=1          passes; each pass picks every tool up again
#   TEMP=150          nozzle temperature for cleaning and measuring
#   BED=60            bed temperature (0 leaves the bed off)
#   BED_SOAK=300      seconds to soak a bed that started cold
#   SOAK=30           seconds at TEMP before each measurement
#   MAX_CHANGE=0.5    mm a tool may move from its saved offset
#   MAX_SPREAD=0.05   mm the passes of one tool may disagree (REPEAT=2+)
#   MAX_DRIFT=0.03    mm T0 may move between the start and a check
#   SAVE=1            0 measures and reports only
#
# About 3 minutes a measurement: 7 with the defaults (~25 min), 13 with
# REPEAT=2. A step that fails stops the run with no offset changed; run
# TURN_OFF_HEATERS then (idle_timeout here is 30 minutes).
# The state between steps lives in _TOC_STATE, because a macro's template
# is rendered before any of its commands run: each step's result is read
# by the next macro, never by the one that measured it.
# ─────────────────────────────────────────────────────────────────
[gcode_macro CALIBRATE_TOOL_OFFSETS]
description: Measure, check and save every tool's X/Y/Z offset against T0. Clear the bed first.
gcode:
    {% set tc = printer.toolchanger %}
    {% set default_tools = tc.tool_numbers|reject('equalto', 0)|join(',') %}
    {% set tools = (params.TOOLS|default(default_tools))|string %}
    {% set tools = tools.split(',')|map('trim')|reject('equalto', '')|map('int')|list %}
    {% set repeat = params.REPEAT|default(1)|int %}
    {% set temp = params.TEMP|default(150)|float %}
    {% set bed = params.BED|default(60)|float %}
    {% set bed_soak = params.BED_SOAK|default(300)|int %}
    {% set soak = params.SOAK|default(30)|int %}
    {% set state = printer.print_stats.state %}
    {% if state in ['printing', 'paused'] %}
      { action_raise_error("CALIBRATE_TOOL_OFFSETS: a print is %s. Finish or cancel it first." % state) }
    {% endif %}
    {% if repeat < 1 or not tools %}
      { action_raise_error("CALIBRATE_TOOL_OFFSETS: nothing to measure (TOOLS is empty or REPEAT is below 1).") }
    {% endif %}
    {% for n in tools %}
      {% if n == 0 or n not in tc.tool_numbers %}
        { action_raise_error("CALIBRATE_TOOL_OFFSETS: TOOLS=%s, but T%d is %s." % (tools|join(','), n, 'the reference every tool is measured against' if n == 0 else 'not a tool on this printer')) }
      {% endif %}
    {% endfor %}
""" + CAL_TEMP_NEW + """    {% set seq = [[0, 'locate']] %}
    {% for p in range(repeat) %}
      {% for n in tools %}
        {% set _ = seq.append([n, 'offset']) %}
      {% endfor %}
      {% set _ = seq.append([0, 'check']) %}
    {% endfor %}
    {% set cold_bed = bed > 0 and printer.heater_bed.temperature < bed - 3 %}
    {% set minutes = (seq|length) * 3 + 5 + ((bed_soak / 60)|int if cold_bed else 0) %}
    RESPOND MSG="CALIBRATE_TOOL_OFFSETS: {seq|length} measurements, T0 then T{tools|join(', T')}{(' x%d' % repeat) if repeat > 1 else ''} then T0 again. About {minutes} minutes. The bed must be clear."
""" + CAL_BED_FIRST + """    {% for i in range(seq|length) %}
      {% set n = seq[i][0] %}
      {% set nxt = seq[i + 1][0] if i + 1 < seq|length else -1 %}
      {% if nxt >= 0 and nxt != n %}
    SET_HEATER_TEMPERATURE HEATER={printer['tool T%d' % nxt].extruder} TARGET={temp}
      {% endif %}
    _TOC_STEP TOOL={n} KIND={seq[i][1]} TEMP={temp} SOAK={soak} OFF={1 if nxt != n else 0} STEP={i + 1} OF={seq|length}
    {% endfor %}
    _TOC_FINISH MAX_CHANGE={params.MAX_CHANGE|default(0.5)|float} MAX_SPREAD={params.MAX_SPREAD|default(0.05)|float} MAX_DRIFT={params.MAX_DRIFT|default(0.03)|float} SAVE={params.SAVE|default(1)|int}

[gcode_macro _TOC_STATE]
description: CALIBRATE_TOOL_OFFSETS results between steps
variable_sensor: None
variable_results: None
variable_drift: []
gcode:

[gcode_macro _TOC_RESET]
gcode:
    SET_GCODE_VARIABLE MACRO=_TOC_STATE VARIABLE=sensor VALUE=None
    SET_GCODE_VARIABLE MACRO=_TOC_STATE VARIABLE=results VALUE=None
    SET_GCODE_VARIABLE MACRO=_TOC_STATE VARIABLE=drift VALUE=[]

[gcode_macro _TOC_STEP]
description: One CALIBRATE_TOOL_OFFSETS measurement
gcode:
    {% set n = params.TOOL|int %}
    {% set kind = params.KIND|lower %}
    {% set temp = params.TEMP|float %}
    {% set ext = printer['tool T%d' % n].extruder %}
    {% set brush = printer['gcode_macro _WIPE_NOZZLE'] %}
    {% set what = {'locate': 'finding the sensor', 'check': 'T0 again, for drift'}.get(kind, 'measuring its offset') %}
    RESPOND MSG="CALIBRATE_TOOL_OFFSETS {params.STEP}/{params.OF}: T{n}, {what}"
    SET_HEATER_TEMPERATURE HEATER={ext} TARGET={temp}
    T{n}
    G90
    G0 Z30 F3000
    G0 X{brush.x} Y{brush.y} F12000
    TEMPERATURE_WAIT SENSOR={ext} MINIMUM={temp - 1} MAXIMUM={temp + 2}
    M400
    # The brush can push the nozzle up into Tap, as in the pickup wipe.
    STOP_TOOL_PROBE_CRASH_DETECTION
    _WIPE_NOZZLE
    M400
    START_TOOL_PROBE_CRASH_DETECTION T={n}
    G4 P{params.SOAK|int * 1000}
    CALIBRATE_MOVE_OVER_PROBE
    M400
    {% if kind == 'locate' %}
    TOOL_LOCATE_SENSOR
    {% else %}
    TOOL_CALIBRATE_TOOL_OFFSET
    {% endif %}
    _TOC_RECORD TOOL={n} KIND={kind}
    {% if params.OFF|int %}
    SET_HEATER_TEMPERATURE HEATER={ext} TARGET=0
    {% endif %}
    G0 Z30 F3000

[gcode_macro _TOC_RECORD]
description: Keep the last tools_calibrate result in _TOC_STATE
gcode:
    {% set st = printer['gcode_macro _TOC_STATE'] %}
    {% set r = printer.tools_calibrate.last_result %}
    {% set row = [r[0]|float|round(5), r[1]|float|round(5), r[2]|float|round(5)] %}
    {% set kind = params.KIND|lower %}
    {% set n = params.TOOL|int %}
    {% set xyz = 'X%+.4f Y%+.4f Z%+.4f' % (row[0], row[1], row[2]) %}
    {% if kind == 'locate' %}
    SET_GCODE_VARIABLE MACRO=_TOC_STATE VARIABLE=sensor VALUE={row|string|replace(' ', '')}
    RESPOND MSG="CALIBRATE_TOOL_OFFSETS: sensor at {xyz}"
    {% elif kind == 'check' %}
    SET_GCODE_VARIABLE MACRO=_TOC_STATE VARIABLE=drift VALUE={(st.drift + [row])|string|replace(' ', '')}
    RESPOND MSG="CALIBRATE_TOOL_OFFSETS: T0 has moved {xyz} since the start"
    {% else %}
    {% set res = st.results if st.results else {} %}
    {% set _ = res.update({n: res.get(n, []) + [row]}) %}
    SET_GCODE_VARIABLE MACRO=_TOC_STATE VARIABLE=results VALUE={res|string|replace(' ', '')}
    RESPOND MSG="CALIBRATE_TOOL_OFFSETS: T{n} measured {xyz}"
    {% endif %}

[gcode_macro _TOC_FINISH]
description: CALIBRATE_TOOL_OFFSETS table, checks and save
gcode:
    {% set st = printer['gcode_macro _TOC_STATE'] %}
    {% set max_change = params.MAX_CHANGE|float %}
    {% set max_spread = params.MAX_SPREAD|float %}
    {% set max_drift = params.MAX_DRIFT|float %}
    {% set save = params.SAVE|int %}
    {% set res = st.results if st.results else {} %}
    {% set axes = ['X', 'Y', 'Z'] %}
    {% set opts = ['gcode_x_offset', 'gcode_y_offset', 'gcode_z_offset'] %}
    {% set problems = [] %}
    {% set lines = [] %}
    {% set new = {} %}
    {% for d in st.drift %}
      {% set worst = [d[0]|abs, d[1]|abs, d[2]|abs]|max %}
      {% set _ = lines.append('T0 check %d: drift X%+.4f Y%+.4f Z%+.4f' % (loop.index, d[0], d[1], d[2])) %}
      {% if worst > max_drift %}
        {% set _ = problems.append('T0 drifted %.4fmm by check %d (limit %.3f)' % (worst, loop.index, max_drift)) %}
      {% endif %}
    {% endfor %}
    {% if not st.drift %}
      {% set _ = problems.append('T0 was never measured again, so the drift is unknown') %}
    {% endif %}
    {% if not res %}
      {% set _ = problems.append('no tool was measured') %}
    {% endif %}
    {% for n in res.keys()|sort %}
      {% set rows = res[n] %}
      {% set t = printer['tool T%d' % n] %}
      {% set avg = [] %}
      {% set txt = [] %}
      {% for a in range(3) %}
        {% set vals = [] %}
        {% for row in rows %}
          {% set _ = vals.append(row[a]) %}
        {% endfor %}
        {% set m = (vals|sum) / (vals|length) %}
        {% set spread = (vals|max) - (vals|min) %}
        {% set old = t[opts[a]]|float %}
        {% set _ = avg.append(m) %}
        {% set _ = txt.append('%s %.4f -> %.4f (%+.4f%s)' % (axes[a], old, m, m - old, (', spread %.4f' % spread) if rows|length > 1 else '')) %}
        {% if (m - old)|abs > max_change %}
          {% set _ = problems.append('T%d %s moved %+.4f (limit %.3f)' % (n, axes[a], m - old, max_change)) %}
        {% endif %}
        {% if spread > max_spread %}
          {% set _ = problems.append('T%d %s passes disagree by %.4f (limit %.3f)' % (n, axes[a], spread, max_spread)) %}
        {% endif %}
      {% endfor %}
      {% set _ = new.update({n: avg}) %}
      {% set _ = lines.append('T%d: %s' % (n, txt|join(', '))) %}
    {% endfor %}
    {% if not problems and save %}
      {% set cfg = printer.printer.lookup_object('configfile') %}
      {% for n in new.keys()|sort %}
        {% set name = 'tool T%d' % n %}
        {% set obj = printer.printer.lookup_object(name) %}
        {% for a in range(3) %}
          {% set _ = obj.__setattr__(opts[a], new[n][a]) %}
          {% set _ = cfg.set(name, opts[a], '%.6f' % new[n][a]) %}
        {% endfor %}
      {% endfor %}
    {% endif %}
    TURN_OFF_HEATERS
    {% for l in lines %}
    RESPOND MSG="CALIBRATE_TOOL_OFFSETS {l}"
    {% endfor %}
    {% if problems %}
    {% for p in problems %}
    RESPOND TYPE=error MSG="CALIBRATE_TOOL_OFFSETS: {p}"
    {% endfor %}
    RESPOND TYPE=error MSG="CALIBRATE_TOOL_OFFSETS: NOTHING SAVED. Every offset is as it was. The table above is what was measured."
    {% elif not save %}
    RESPOND MSG="CALIBRATE_TOOL_OFFSETS: every check passed. SAVE=0, so nothing was saved."
    {% else %}
    RESPOND MSG="CALIBRATE_TOOL_OFFSETS: every check passed. Saving once the nozzles are below 60C, then SAVE_CONFIG restarts Klipper."
""" + CAL_SAVE_NEW + """    {% endif %}
"""

EDITS = [
    # CANCEL_PRINT from a material-check pause stopped on "Extrude below
    # minimum temp" and the print stayed paused (emulator, 2026-12-03).
    ("macros.cfg", CANCEL_MARKER, CANCEL_OLD, CANCEL_NEW),
    # Bambu Studio's end-of-print spiral lift (G17 + G3) was refused and
    # skipped (machine, 2026-12-04).
    ("macros.cfg", ARCS_MARKER, ARCS_OLD, ARCS_NEW),
    # CALIBRATE_TOOL_OFFSETS rewritten: held temperature, a T0 drift check,
    # nothing staged until every tool passes, a table and limits, REPEAT
    # (Mike, 2026-12-04: "yes write it, we'll run it later").
    ("Toolchanger/calibrate-offsets.cfg", CAL_RETRY_MARKER, CAL_RETRY_OLD,
     CAL_RETRY_NEW),
    ("Toolchanger/calibrate-offsets.cfg", CAL_MARKER, CAL_OLD, CAL_NEW),
    # Its first version leveled the gantry on a bed still warming up; QGL
    # took 6 of 8 retries (machine, 2026-12-04). This upgrades that copy.
    # A fresh install already has it, from CAL_NEW above.
    ("Toolchanger/calibrate-offsets.cfg", CAL_BED_MARKER, CAL_BED_LATE,
     CAL_BED_FIRST),
    # TEMP below the nozzle's resting temperature waited forever (2026-12-05).
    ("Toolchanger/calibrate-offsets.cfg", CAL_TEMP_MARKER, CAL_TEMP_OLD,
     CAL_TEMP_NEW),
    # SAVE_CONFIG straight after TURN_OFF_HEATERS shut the Manta down with
    # the bed still being driven (2026-12-05).
    ("Toolchanger/calibrate-offsets.cfg", CAL_SAVE_MARKER, CAL_SAVE_OLD,
     CAL_SAVE_NEW),
]


def apply(cfgdir, backup=False):
    """Apply every edit not already in place; the files changed.

    Every edit is checked before any file is written, so a mismatch leaves
    the config exactly as it was. Each file is backed up once, before its
    first edit: two edits to one file used to write two backups under the
    same name, the second already holding the first edit."""
    texts = {}
    changed = []
    for rel, marker, old, new in EDITS:
        p = os.path.join(cfgdir, rel)
        if rel not in texts:
            texts[rel] = open(p).read() if os.path.exists(p) else ""
        cur = texts[rel]
        if marker in cur:
            continue
        if cur.count(old) != 1:
            raise RuntimeError("printer edit for %s: the text to replace is there "
                               "%d times, not once -- the file has changed. "
                               "Nothing was written." % (rel, cur.count(old)))
        texts[rel] = cur.replace(old, new, 1)
        if rel not in changed:
            changed.append(rel)
    stamp = time.strftime("%Y-%m-%d-%H%M%S")
    for rel in changed:
        p = os.path.join(cfgdir, rel)
        if backup:
            shutil.copy2(p, "%s.%s.bkp" % (p, stamp))
        with open(p, "w") as f:
            f.write(texts[rel])
    return changed


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isdir(sys.argv[1]):
        sys.exit("usage: printer_edits.py CONFIG_DIR")
    changed = apply(sys.argv[1], backup=True)
    print("changed: %s" % (", ".join(changed) or "nothing (already in place)"))
