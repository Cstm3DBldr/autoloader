#!/usr/bin/env python3
# Tests for installer/conf_edit.py: what install adds, uninstall removes byte-exact
#
#     python3 tests/test_conf_edit.py
import glob
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "installer"))
import conf_edit  # noqa: E402

FAILS = []


def check(name, ok, detail=""):
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  -- %r" % (detail,)) if not ok else ""))
    if not ok:
        FAILS.append(name)


def roundtrip(name, original, text, before=None, edit_between=None):
    d = tempfile.mkdtemp()
    p = os.path.join(d, "x.cfg")
    with open(p, "wb") as f:
        f.write(original.encode())
    conf_edit.add(p, "t", text, before)
    added = open(p, "rb").read().decode()
    if edit_between:
        with open(p, "wb") as f:
            f.write(edit_between(added).encode())
    conf_edit.remove(p, "t")
    back = open(p, "rb").read().decode()
    baks = glob.glob(p + ".*.bkp")
    return added, back, baks


def test_append_and_remove_is_exact():
    for orig in ("[printer]\nkinematics: corexy\n", "[printer]\nno newline at end", ""):
        added, back, baks = roundtrip("t", orig, "[include autoloader/autoloader.cfg]")
        check("append then remove restores %r exactly" % orig[-12:], back == orig, (orig, back))
        check("  the block is between markers", "# >>> autoloader:t" in added and "# <<< autoloader:t" in added, added)
        check("  each change left a .bkp", len(baks) >= 1, baks)


def test_insert_above_save_config():
    orig = "[printer]\nkinematics: corexy\n\n#*# <---------------------- SAVE_CONFIG ---------------------->\n#*# [probe]\n#*# z_offset = 1.0\n"
    added, back, _ = roundtrip("t", orig, "[include autoloader/autoloader.cfg]", before=r"^#\*# <-+ SAVE_CONFIG")
    check("insert lands above the SAVE_CONFIG block",
          added.index("autoloader:t") < added.index("#*# <----"), added)
    check("  and removal restores the file exactly", back == orig, back)


def test_insert_above_klipperscreen_block():
    orig = "[main]\nenable_addons: True\n\n#~# --- Do not edit below this line. This section is auto generated --- #~#\n#~#\n#~# [main]\n"
    added, back, _ = roundtrip("t", orig, "[include sa_klipperscreen.conf]", before=r"^#~# --- Do not edit below")
    check("KlipperScreen include goes above its #~# block",
          added.index("sa_klipperscreen") < added.index("#~# --- Do not"), added)
    check("  and comes back out exactly", back == orig, back)


def test_add_twice_is_one_block():
    d = tempfile.mkdtemp()
    p = os.path.join(d, "m.conf")
    open(p, "w").write("[server]\n")
    conf_edit.add(p, "um", "[sa_moonraker]\n")
    r = conf_edit.add(p, "um", "[sa_moonraker]\n")
    check("adding twice is a no-op", r == "already present" and open(p).read().count(">>> autoloader:um") == 1, r)


def test_legacy_line_removed():
    d = tempfile.mkdtemp()
    p = os.path.join(d, "printer.cfg")
    orig = "[printer]\n[include autoloader/autoloader.cfg]\n[stepper_x]\n"
    open(p, "w").write(orig)
    r = conf_edit.remove(p, "include", legacy_line="[include autoloader/autoloader.cfg]")
    check("a bare include an older install added is removed too",
          open(p).read() == "[printer]\n[stepper_x]\n", (r, open(p).read()))


def test_other_blocks_untouched():
    d = tempfile.mkdtemp()
    p = os.path.join(d, "m.conf")
    orig = "[server]\n"
    open(p, "w").write(orig)
    conf_edit.add(p, "a", "[one]\n")
    conf_edit.add(p, "b", "[two]\n")
    conf_edit.remove(p, "a")
    txt = open(p).read()
    check("removing one block leaves another", "[two]" in txt and "[one]" not in txt, txt)
    conf_edit.remove(p, "b")
    check("  and removing both restores the original", open(p).read() == orig, open(p).read())


def test_has():
    d = tempfile.mkdtemp()
    p = os.path.join(d, "m.conf")
    open(p, "w").write("[server]\n")
    check("has() is False before", not conf_edit.has(p, "x"))
    conf_edit.add(p, "x", "[y]\n")
    check("has() is True after", conf_edit.has(p, "x"))


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("\n%d failed" % len(FAILS) if FAILS else "\nall passed")
    sys.exit(1 if FAILS else 0)
