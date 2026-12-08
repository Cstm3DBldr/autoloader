#!/usr/bin/env python3
# Check whether it is safe to restart Klipper right now
#
# Exit 0 = safe, 1 = refuse with the reason on stdout. Refuses while a heater
# is on or a nozzle is hot (a toolhead MCU shuts itself down when the host
# goes away under an active heater, and only FIRMWARE_RESTART clears that),
# and while something is running (a restart loses the operator's prompt).
#
# Usage:  python3 can_restart.py [host]        (default localhost)
import json
import sys
import urllib.request

HOST = sys.argv[1] if len(sys.argv) > 1 else "localhost"
BASE = "http://%s:7125" % HOST

# Degrees C. A heater just switched off is still one the firmware manages, so
# a nozzle above this counts as hot even with its target at zero.
HOT_C = 60.0


def query(objects):
    url = "%s/printer/objects/query?%s" % (
        BASE, "&".join(o.replace(" ", "%20") for o in objects))
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.load(r)["result"]["status"]


def main():
    try:
        st = query(["idle_timeout", "heaters"])
    except Exception as e:
        print("cannot reach Moonraker at %s (%s)" % (BASE, e))
        return 1

    state = (st.get("idle_timeout") or {}).get("state", "unknown")
    if state not in ("Ready", "Idle"):
        print("idle_timeout is '%s' - something is running" % state)
        return 1

    names = (st.get("heaters") or {}).get("available_heaters") or []
    if names:
        try:
            h = query(names)
        except Exception:
            h = {}
        hot = []
        for n in names:
            d = h.get(n) or {}
            t = d.get("temperature") or 0.0
            if (d.get("target") or 0.0) > 0.0:
                hot.append("%s target %.0fC" % (n, d["target"]))
            elif t > HOT_C:
                hot.append("%s at %.0fC" % (n, t))
        if hot:
            print("a heater is active or still hot - " + ", ".join(hot))
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
