"""Print one line per MCU dictionary: version, MCU, clock, command count.

The command count is compared against the "Loaded MCU 'x' N commands" lines
in the Voron's klippy.log, which is the check that the build config used here
produces the firmware the printer actually runs.
"""
import json
import os
import sys
import zlib


def load(path):
    raw = open(path, "rb").read()
    try:
        raw = zlib.decompress(raw)
    except zlib.error:
        pass
    return json.loads(raw)


for p in sys.argv[1:]:
    d = load(p)
    cfg = d.get("config", {})
    print("%-40s %-28s %-14s clock=%-10s commands=%d reserve_can=%s bridge=%s" % (
        os.path.basename(p), d.get("version", "?"), cfg.get("MCU", "?"),
        cfg.get("CLOCK_FREQ", "?"), len(d.get("commands", {})),
        cfg.get("RESERVE_PINS_CAN", "-"), cfg.get("CANBUS_BRIDGE", "-")))
