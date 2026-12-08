#!/usr/bin/env python3
# Answer Kconfig questions an older answers file predates, as that install behaved
"""Answer the questions an older answers file has never seen -- the way that
install already behaved.

    upgrade_answers.py ANSWERS_FILE

A question added to installer/Kconfig after printers were installed has no
answer in their .autoloader-config. Left alone, generation would use the
question's default, which is chosen for a NEW printer -- and on an update
that silently changes a working machine. The toolhead sensors are the sharp
case: older installs generated them on boards named et0..etN, and with no
answer for TOOLHEAD_MCU_NAMES they would come out as CHANGE_ME, which stops
Klipper.

So for each such question this writes the value that reproduces what the
config already was. post_update.sh runs it before every generation; it only
ever adds a missing key, so a file that already answers everything (every
install made by this installer since the questions existed) is untouched.

When a question is added to Kconfig, add its old behavior here.
"""
import os
import re
import sys

NL = chr(10)


def old_behavior(answers):
    """{KEY: value} that reproduces the config from before each question."""
    try:
        paths = int(answers.get("NUM_PATHS", "6"))
    except ValueError:
        paths = 6
    return {
        # Older configs put every toolhead sensor on a board named et<path>.
        "TOOLHEAD_MCU_NAMES": '"%s"' % ",".join("et%d" % i for i in range(paths)),
        # Older configs always set cooling_pad_enabled and clean_nozzle_enabled.
        "HAS_COOLING_PAD": "y",
        "HAS_NOZZLE_BRUSH": "y",
        # Older autoloader.cfg always declared its own [save_variables].
        "OWN_SAVE_VARIABLES": "y",
    }


def load(path):
    out = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            m = re.match(r"^CONFIG_([A-Z0-9_]+)=(.*)$", line)
            if m:
                out[m.group(1)] = m.group(2)
                continue
            m = re.match(r"^# CONFIG_([A-Z0-9_]+) is not set$", line)
            if m:
                out[m.group(1)] = "n"
    return out


def main(argv):
    if len(argv) != 2:
        print("usage: " + __doc__.strip().splitlines()[3].strip())
        return 1
    path = argv[1]
    if not os.path.isfile(path):
        return 0
    have = load(path)
    add = {k: v for k, v in old_behavior(have).items() if k not in have}
    if not add:
        return 0
    with open(path, "a", encoding="utf-8", newline=NL) as f:
        f.write(NL + "# Added by installer/upgrade_answers.py: questions this file predates," + NL)
        f.write("# answered the way this printer was already set up." + NL)
        for k, v in add.items():
            f.write("CONFIG_%s=%s%s" % (k, v, NL))
    print("  New setup question(s) answered as this printer already was: %s" % ", ".join(sorted(add)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
