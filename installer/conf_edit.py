#!/usr/bin/env python3
# Add or remove the autoloader's marked blocks in a config file the user owns
#
#   conf_edit.py add    FILE NAME TEXT [--before REGEX]
#   conf_edit.py remove FILE NAME [--legacy-line LINE]
#   conf_edit.py has    FILE NAME
#
# Each block sits between "# >>> autoloader:NAME" and "# <<< autoloader:NAME",
# so removal restores the file byte for byte (a "+nl" flag on the start marker
# records a missing final newline). --before inserts above the first line
# matching REGEX, because Klipper's SAVE_CONFIG block and KlipperScreen's
# auto-generated block are rewritten by their owners and lose anything below
# them. --legacy-line also removes one bare line added without markers.
#
# Exit status: 0 done or nothing to do, 1 error; for `has`, 0 present, 2 absent.
# Every change first writes FILE.<YYYY-MM-DD-HHMMSS>.bkp, a suffix Mainsail's
# "Hide backup files" hides.
import argparse
import os
import re
import shutil
import sys
import time

TAG = "autoloader"


def _markers(name):
    start = "# >>> %s:%s" % (TAG, name)
    end = "# <<< %s:%s" % (TAG, name)
    return start, end


def _read(path):
    with open(path, "rb") as f:
        # surrogateescape: a byte that is not UTF-8 survives the round trip
        # unchanged instead of stopping the install.
        return f.read().decode("utf-8", "surrogateescape")


def _write(path, text):
    stamp = time.strftime("%Y-%m-%d-%H%M%S")
    shutil.copy2(path, "%s.%s.bkp" % (path, stamp))
    tmp = path + ".sa-tmp"
    with open(tmp, "wb") as f:
        f.write(text.encode("utf-8", "surrogateescape"))
    shutil.copymode(path, tmp)
    os.replace(tmp, path)


def has(path, name):
    if not os.path.exists(path):
        return False
    start, _ = _markers(name)
    return any(line.startswith(start) for line in _read(path).split("\n"))


def add(path, name, text, before=None):
    """Insert the marked block; a no-op when it is already there."""
    if has(path, name):
        return "already present"
    start, end = _markers(name)
    body = text if text.endswith("\n") else text + "\n"
    old = _read(path)
    if before:
        lines = old.split("\n")
        rx = re.compile(before)
        for i, line in enumerate(lines):
            if rx.search(line):
                # Insert as whole lines so removing them gives back exactly
                # the original join.
                tail = "\n".join(lines[i:])
                block = "%s -- added by ~/autoloader/install.sh; `install.sh --uninstall` removes it\n%s%s\n" % (
                    start, body, end)
                new = ("\n".join(lines[:i]) + "\n" if i else "") + block + tail
                _write(path, new)
                return "inserted above line %d" % (i + 1)
    flag = "" if old == "" or old.endswith("\n") else " +nl"
    lead = "\n" if flag else ""
    block = "%s%s -- added by ~/autoloader/install.sh; `install.sh --uninstall` removes it\n%s%s\n" % (
        start, flag, body, end)
    _write(path, old + lead + block)
    return "appended"


def remove(path, name, legacy_line=None):
    if not os.path.exists(path):
        return "no file"
    start, end = _markers(name)
    old = _read(path)
    lines = old.split("\n")
    out, i, removed, restore_nl = [], 0, 0, False
    while i < len(lines):
        line = lines[i]
        if line.startswith(start):
            restore_nl = restore_nl or " +nl" in line.split(" -- ")[0]
            j = i
            while j < len(lines) and not lines[j].startswith(end):
                j += 1
            i = j + 1
            removed += 1
            continue
        if legacy_line is not None and line.strip() == legacy_line.strip():
            i += 1
            removed += 1
            continue
        out.append(line)
        i += 1
    if not removed:
        return "nothing to remove"
    new = "\n".join(out)
    if restore_nl and new.endswith("\n"):
        new = new[:-1]
    _write(path, new)
    return "removed the autoloader's lines" if removed == 1 else \
        "removed the autoloader's lines (%d places)" % removed


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=("add", "remove", "has"))
    ap.add_argument("file")
    ap.add_argument("name")
    ap.add_argument("text", nargs="?")
    ap.add_argument("--before")
    ap.add_argument("--legacy-line")
    a = ap.parse_args(argv)
    path = os.path.expanduser(a.file)
    try:
        if a.action == "has":
            return 0 if has(path, a.name) else 2
        if not os.path.exists(path):
            print("conf_edit: %s does not exist" % path, file=sys.stderr)
            return 1
        if a.action == "add":
            if a.text is None:
                print("conf_edit: add needs TEXT", file=sys.stderr)
                return 1
            print(add(path, a.name, a.text.replace("\\n", "\n"), a.before))
        else:
            print(remove(path, a.name, a.legacy_line))
        return 0
    except OSError as e:
        print("conf_edit: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
