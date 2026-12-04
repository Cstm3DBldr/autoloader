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

EDITS = [
    # CANCEL_PRINT from a material-check pause stopped on "Extrude below
    # minimum temp" and the print stayed paused (emulator, 2026-12-03).
    ("macros.cfg", CANCEL_MARKER, CANCEL_OLD, CANCEL_NEW),
    # Bambu Studio's end-of-print spiral lift (G17 + G3) was refused and
    # skipped (machine, 2026-12-04).
    ("macros.cfg", ARCS_MARKER, ARCS_OLD, ARCS_NEW),
]


def apply(cfgdir, backup=False):
    """Apply every edit not already in place; the files changed."""
    done = []
    stamp = time.strftime("%Y-%m-%d-%H%M%S")
    for rel, marker, old, new in EDITS:
        p = os.path.join(cfgdir, rel)
        cur = open(p).read() if os.path.exists(p) else ""
        if marker in cur:
            continue
        if cur.count(old) != 1:
            raise RuntimeError("printer edit for %s: the text to replace is there "
                               "%d times, not once -- the file has changed"
                               % (rel, cur.count(old)))
        if backup:
            shutil.copy2(p, "%s.%s.bkp" % (p, stamp))
        with open(p, "w") as f:
            f.write(cur.replace(old, new, 1))
        done.append(rel)
    return done


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isdir(sys.argv[1]):
        sys.exit("usage: printer_edits.py CONFIG_DIR")
    changed = apply(sys.argv[1], backup=True)
    print("changed: %s" % (", ".join(changed) or "nothing (already in place)"))
