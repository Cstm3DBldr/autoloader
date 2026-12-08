#!/usr/bin/env python3
# Read or set KlipperScreen's enable_addons the way KlipperScreen reads it
# (the docstring below is printed as the usage text)
"""Read or set KlipperScreen's `enable_addons` the way KlipperScreen reads it.

KlipperScreen.conf has two parts: what the user wrote, and a block below

    #~# --- Do not edit below this line. This section is auto generated --- #~#

that its settings UI writes, every line prefixed `#~#`. KlipperScreen keeps
ONLY the prefixed lines below that marker (ks_includes/config.py,
separate_saved_config) and lets them override the user part option by option.

So a plain `enable_addons: True` appended to the end of a file that has that
block is silently dropped -- a common layout, where [main] lives only in the
saved block -- and a grep of the whole file would report the flag ON while
KlipperScreen reads it OFF. Nothing errors; the touchscreen just stops
following a guide opened in Mainsail. This reads and writes it the way
KlipperScreen does.

Usage:
    ks_addons_flag.py CONF get   exit 0 if KlipperScreen will read it on, 1 if off
    ks_addons_flag.py CONF set   make it on; prints what it changed
"""
import re
import sys

MARKER = "#~# --- Do not edit below this line. This section is auto generated --- #~#"
PREFIX = "#~#"
SECTION = re.compile(r"^\[([^\]]+)\]")
OPTION = re.compile(r"^\s*enable_addons\s*[:=]\s*(.*?)\s*$", re.IGNORECASE)
TRUE = {"1", "yes", "true", "on"}


def split(lines):
    """(user line indexes, saved line indexes with the text KlipperScreen sees)."""
    user, saved = [], []
    found = False
    for i, raw in enumerate(lines):
        line = raw.rstrip("\r\n")
        if line == MARKER:
            found = True
            saved = []
            continue
        if not found:
            user.append((i, line))
        elif line.startswith(PREFIX):
            saved.append((i, line[len(PREFIX) + 1:]))
    return user, saved


def find(part):
    """(index of the [main] header or None, [(index, value) of enable_addons in [main]])."""
    section, header, hits = None, None, []
    for i, text in part:
        m = SECTION.match(text)
        if m:
            section = m.group(1).strip()
            if section == "main" and header is None:
                header = i
            continue
        if section == "main":
            o = OPTION.match(text)
            if o:
                hits.append((i, o.group(1).split("#")[0].split(";")[0].strip()))
    return header, hits


def is_on(lines):
    user, saved = split(lines)
    _, saved_hits = find(saved)
    _, user_hits = find(user)
    hits = saved_hits or user_hits
    return bool(hits) and hits[-1][1].lower() in TRUE


def set_on(lines):
    """Return (new lines, description of the change)."""
    nl = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    user, saved = split(lines)
    _, saved_hits = find(saved)
    if saved_hits:
        out = list(lines)
        for i, _v in saved_hits:
            out[i] = "%s enable_addons = True%s" % (PREFIX, nl)
        return out, "set enable_addons = True in the saved block (it overrides the rest)"
    header, user_hits = find(user)
    out = list(lines)
    if user_hits:
        for i, _v in user_hits:
            out[i] = "enable_addons: True" + nl
        return out, "set enable_addons: True under [main]"
    if header is not None:
        out.insert(header + 1, "enable_addons: True" + nl)
        return out, "added enable_addons: True under [main]"
    block = ["[main]" + nl, "enable_addons: True" + nl, nl]
    marker_at = next((i for i, l in enumerate(lines) if l.rstrip("\r\n") == MARKER), None)
    if marker_at is not None:
        return out[:marker_at] + block + out[marker_at:], \
            "added [main] enable_addons: True above the auto-generated block"
    if out and not out[-1].endswith(("\n", "\r")):
        out[-1] += nl
    return out + [nl] + block[:2], "added [main] enable_addons: True"


def set_off(lines):
    """enable_addons back to False wherever it reads True (uninstall). Off is
    KlipperScreen's own default, so False and absent mean the same."""
    nl = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    user, saved = split(lines)
    _, saved_hits = find(saved)
    _, user_hits = find(user)
    out = list(lines)
    for i, _v in saved_hits:
        out[i] = "%s enable_addons = False%s" % (PREFIX, nl)
    for i, _v in user_hits:
        out[i] = "enable_addons: False" + nl
    return out


def main(argv):
    if len(argv) == 3 and argv[2] == "unset":
        try:
            with open(argv[1], encoding="utf-8", newline="") as f:
                lines = f.readlines()
        except FileNotFoundError:
            return 0
        if not is_on(lines):
            print("already off")
            return 0
        with open(argv[1], "w", encoding="utf-8", newline="") as f:
            f.writelines(set_off(lines))
        print("set enable_addons back to False")
        return 0
    if len(argv) != 3 or argv[2] not in ("get", "set"):
        sys.stderr.write(__doc__)
        return 2
    path, action = argv[1], argv[2]
    try:
        with open(path, encoding="utf-8", newline="") as f:
            lines = f.readlines()
    except FileNotFoundError:
        lines = []
    if action == "get":
        return 0 if is_on(lines) else 1
    if is_on(lines):
        print("already on")
        return 0
    new, what = set_on(lines)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.writelines(new)
    if not is_on(new):
        sys.stderr.write("ks_addons_flag: wrote %s but it still reads off\n" % path)
        return 1
    print(what)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
