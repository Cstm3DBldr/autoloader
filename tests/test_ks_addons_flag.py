"""scripts/ks_addons_flag.py against KlipperScreen's own reading of the file.

The oracle below is KlipperScreen's separate_saved_config (ks_includes/config.py,
master 7aeb1d46) plus its option-by-option override of the user part by the
saved block. Every case checks the helper's `get` against it, before and after
`set`. Plain `python3 tests/test_ks_addons_flag.py`, or pytest.
"""
import configparser
import importlib.util
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "ks_addons_flag", os.path.join(HERE, "..", "scripts", "ks_addons_flag.py"))
flag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(flag)

MARKER = flag.MARKER


def klipperscreen_reads_on(text):
    """What KlipperScreen itself would read for [main] enable_addons."""
    user, saved, found = [], [], False
    for line in text.splitlines():
        if line == MARKER:
            found, saved = True, []
            continue
        if not found:
            user.append(line)
        elif line.startswith("#~#"):
            saved.append(line[4:])
    cfg = configparser.ConfigParser(strict=False)
    cfg.read_string("\n".join(user))
    auto = configparser.ConfigParser(strict=False)
    auto.read_string("\n".join(saved))
    if auto.has_section("main"):
        if not cfg.has_section("main"):
            cfg.add_section("main")
        for k, v in auto["main"].items():
            cfg.set("main", k, v)
    return cfg.has_section("main") and cfg.getboolean("main", "enable_addons", fallback=False)


VORON = ("[menu __main autoloader]\nname: Autoloader\npanel: sa_home\n\n"
         + MARKER + "\n#~#\n#~# [main]\n#~# theme = material-dark\n#~#\n")

CASES = {
    # The Voron's real layout: [main] only in the saved block.
    "main only in saved block": VORON,
    # What install.sh used to produce from it: the line is dropped.
    "old install.sh append": VORON + "\n[main]\nenable_addons: True\n",
    "saved block says False": VORON.replace("#~# theme = material-dark\n",
                                            "#~# theme = material-dark\n#~# enable_addons = False\n"),
    "user [main] without the option": "[main]\nlanguage: en\n\n" + MARKER + "\n#~#\n",
    "user [main] says no": "[main]\nenable_addons: no\n",
    "no file content": "",
    "no saved block, no [main]": "[menu __main x]\nname: X\n",
}


def run(text):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "KlipperScreen.conf")
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        before = flag.main(["x", p, "get"]) == 0
        assert before == klipperscreen_reads_on(text), "get disagrees with KlipperScreen before set"
        assert flag.main(["x", p, "set"]) == 0
        with open(p, encoding="utf-8", newline="") as f:
            after_text = f.read()
        assert klipperscreen_reads_on(after_text), "KlipperScreen still reads it off after set"
        assert flag.main(["x", p, "get"]) == 0
        # set is idempotent
        assert flag.main(["x", p, "set"]) == 0
        with open(p, encoding="utf-8", newline="") as f:
            assert f.read() == after_text
        return before, after_text


def test_old_append_is_read_off():
    before, _ = run(CASES["old install.sh append"])
    assert before is False


def test_voron_layout_lands_above_the_block():
    _, after = run(CASES["main only in saved block"])
    assert after.index("enable_addons: True") < after.index(MARKER)
    assert "#~# theme = material-dark" in after


def test_saved_false_is_flipped_in_place():
    _, after = run(CASES["saved block says False"])
    assert "#~# enable_addons = True" in after
    assert "enable_addons = False" not in after


def test_every_case_agrees_with_klipperscreen():
    for name, text in CASES.items():
        run(text)


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok   %s" % name)
            except AssertionError as e:
                failed += 1
                print("FAIL %s: %s" % (name, e))
    print("%d failed" % failed if failed else "all passed")
    sys.exit(1 if failed else 0)
