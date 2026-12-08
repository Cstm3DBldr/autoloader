#!/usr/bin/env python3
# Tests for set_cfg_option (klipper/extras/autoloader.py), run without a printer
#
# SA_SET_CONFIG writes the touchscreen's CONFIG page into user.cfg, a file
# the user also edits by hand, so every line it does not own must survive.
#
#     python3 tests/test_set_cfg_option.py
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "klipper", "extras"))
from autoloader import set_cfg_option  # noqa: E402

USER_CFG = """\
# My overrides
[include leds/*.cfg]

[autoloader]
feed_speed: 50          # mm/s, tuned for my tubes
#purge_length: 40
load_temperature = 210
gcode:
  continuation line

# a trailing note
[gcode_macro MINE]
gcode:
  M117 feed_speed: 1
"""


def run(text, key, value, section="autoloader"):
    fd, path = tempfile.mkstemp(suffix=".cfg")
    os.close(fd)
    try:
        if text is None:
            os.remove(path)
        else:
            with open(path, "w") as f:
                f.write(text)
        set_cfg_option(path, section, key, value)
        with open(path) as f:
            return f.read()
    finally:
        if os.path.exists(path):
            os.remove(path)


def check(name, got, want):
    ok = got == want
    print("%-4s %s" % ("ok" if ok else "FAIL", name))
    if not ok:
        print("--- want\n%s--- got\n%s---" % (want, got))
    return ok


def main():
    results = []
    results.append(check(
        "existing value replaced, its comment kept",
        run(USER_CFG, "feed_speed", "45"),
        USER_CFG.replace("feed_speed: 50 ", "feed_speed: 45 ")))
    results.append(check(
        "the '=' form is kept",
        run(USER_CFG, "load_temperature", "215"),
        USER_CFG.replace("load_temperature = 210", "load_temperature = 215")))
    results.append(check(
        "a commented-out line is left alone; the new line goes after the "
        "section's last setting",
        run(USER_CFG, "purge_length", "35"),
        USER_CFG.replace("  continuation line\n",
                         "  continuation line\npurge_length: 35\n")))
    results.append(check(
        "no [autoloader] section: one is added at the end",
        run("[include x.cfg]", "feed_speed", "60"),
        "[include x.cfg]\n\n[autoloader]\nfeed_speed: 60\n"))
    results.append(check(
        "no file: it is created",
        run(None, "feed_speed", "60"),
        "\n[autoloader]\nfeed_speed: 60\n"))
    two = "[autoloader]\nfeed_speed: 1\n\n[autoloader]\nfeed_speed: 2\n"
    results.append(check(
        "two sections: the last one, which Klipper uses, is changed",
        run(two, "feed_speed", "3"),
        "[autoloader]\nfeed_speed: 1\n\n[autoloader]\nfeed_speed: 3\n"))
    results.append(check(
        "a longer name that starts with the key is not touched",
        run("[autoloader]\nfeed_speed_max: 9\n", "feed_speed", "4"),
        "[autoloader]\nfeed_speed_max: 9\nfeed_speed: 4\n"))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
