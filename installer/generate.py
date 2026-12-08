#!/usr/bin/env python3
# Generate the autoloader's Klipper config files from a menuconfig .config
#
#   generate.py --out DIR [--config .config] [--mode refresh|replace] [--dry-run]
#
# A refresh re-renders each template, then puts back every value the user
# chose. A value equal to the default recorded last run (DEFAULTS_FILE) was
# never chosen, so it follows the new default. Settings the template no longer
# defines are reported, not silently dropped.
#
# No dependencies beyond Klipper's own kconfiglib: jinja2 is not in system
# python3, so templates support only {{VAR}}, {% for path %} and
# {% if COND %} / {% ifnot COND %}.

import argparse
import json
import os
import re
import sys
import time

NL = chr(10)

# reading .config


def load_kconfig(kconfig_file, config_file):
    """Read .config through Klipper's own vendored kconfiglib."""
    for candidate in (
        os.path.join(os.path.expanduser(os.environ.get("SA_KLIPPER_PATH", "~/klipper")), "lib", "kconfiglib"),
        os.path.expanduser("~/klipper/lib/kconfiglib"),
        "/home/pi/klipper/lib/kconfiglib",
    ):
        if os.path.isdir(candidate):
            sys.path.insert(0, candidate)
            break
    try:
        import kconfiglib
    except ImportError:
        sys.exit(
            "ERROR: could not find kconfiglib.\n"
            "       It ships with Klipper at ~/klipper/lib/kconfiglib -- the same\n"
            "       copy `make menuconfig` uses. Is Klipper installed?"
        )

    # Kconfig resolves `source "installer/boards/Kconfig"` against $srctree,
    # else the working directory; set it so the installer runs from anywhere.
    os.environ.setdefault(
        "srctree",
        os.path.dirname(os.path.dirname(os.path.abspath(kconfig_file))))

    kc = kconfiglib.Kconfig(kconfig_file, warn=False)
    if os.path.exists(config_file):
        kc.load_config(config_file)
    return {name: sym.str_value for name, sym in kc.syms.items()}


def truthy(v):
    return str(v).strip().lower() in ("y", "yes", "true", "1")


# context


def build_context(k):
    """Flatten .config into the values templates reference."""
    n = int(k.get("NUM_PATHS") or 6)
    prefix = k.get("EXTRUDER_PREFIX") or "extruder"

    encoder_pins = [p.strip() for p in (k.get("PINS_ENCODER") or "").split(",") if p.strip()]
    entry_pins = [p.strip() for p in (k.get("PINS_ENTRY") or "").split(",") if p.strip()]

    ctx = dict(k)
    ctx["NUM_PATHS"] = str(n)
    th_mcus = [p.strip() for p in (k.get("TOOLHEAD_MCU_NAMES") or "").split(",") if p.strip()]
    ctx["EXTRUDER_SENSOR_PIN"] = k.get("EXTRUDER_SENSOR_PIN") or "PB5"
    ctx["TOOLHEAD_SENSOR_PIN"] = k.get("TOOLHEAD_SENSOR_PIN") or "PB8"
    # Python booleans for parameters.cfg, from the parking/cleaning answers.
    ctx["COOLING_PAD_ENABLED"] = "True" if truthy(k.get("HAS_COOLING_PAD")) else "False"
    ctx["CLEAN_NOZZLE_ENABLED"] = "True" if truthy(k.get("HAS_NOZZLE_BRUSH")) else "False"

    # Klipper names the first extruder "extruder", not "extruder0".
    def extruder(i):
        return prefix if i == 0 else "%s%d" % (prefix, i)

    paths = []
    for i in range(n):
        paths.append(
            {
                "N": str(i),
                "ENCODER_PIN": encoder_pins[i] if i < len(encoder_pins) else "CHANGE_ME",
                "ENTRY_PIN": entry_pins[i] if i < len(entry_pins) else "CHANGE_ME",
                "EXTRUDER_NAME": extruder(i),
                # Never invented: a board name that does not exist stops
                # Klipper, and detect.py --check refuses it before generation.
                "TOOLHEAD_MCU": th_mcus[i] if i < len(th_mcus) else "CHANGE_ME",
            }
        )
    ctx["_paths"] = paths

    if len(encoder_pins) < n or len(entry_pins) < n:
        ctx["_short_pins"] = True
    return ctx


# the tiny template engine

_FOR = re.compile(r"\{%\s*for path\s*%\}\n?(.*?)\{%\s*endfor\s*%\}\n?", re.S)
_IF = re.compile(r"\{%\s*(if|ifnot)\s+([A-Z0-9_]+)\s*%\}\n?(.*?)\{%\s*endif\s*%\}\n?", re.S)
_VAR = re.compile(r"\{\{\s*([A-Z0-9_]+)\s*\}\}")


def _subst(text, scope):
    def one(m):
        key = m.group(1)
        if key not in scope:
            raise KeyError("template references unknown value {{%s}}" % key)
        return str(scope[key])

    return _VAR.sub(one, text)


def render(text, ctx):
    # Conditionals first, so a false branch's loops and vars never render.
    def cond(m):
        kind, name, body = m.group(1), m.group(2), m.group(3)
        on = truthy(ctx.get(name, ""))
        keep = on if kind == "if" else not on
        return render(body, ctx) if keep else ""

    while _IF.search(text):
        text = _IF.sub(cond, text, count=1)

    def loop(m):
        body = m.group(1)
        out = []
        for p in ctx["_paths"]:
            scope = dict(ctx)
            scope.update(p)
            out.append(_subst(body, scope))
        return "".join(out)

    text = _FOR.sub(loop, text)
    return fix_alias_commas(_subst(text, ctx))


def fix_alias_commas(text):
    """Strip the trailing comma from the last alias in a [board_pins] block.

    A trailing comma leaves an empty alias and Klipper rejects the section. A
    `{% for path %}` body cannot know it is the last, so templates emit one."""
    lines = text.split(NL)
    in_aliases = False
    last_alias = None
    for i, line in enumerate(lines):
        if re.match(r"^\s*aliases\s*:", line):
            in_aliases = True
            last_alias = None
            continue
        if in_aliases:
            stripped = line.strip()
            if line[:1] in (" ", "	") and stripped and not stripped.startswith("#"):
                last_alias = i
            elif stripped and line[:1] not in (" ", "	"):
                # A new top-level line ends the block.
                if last_alias is not None:
                    lines[last_alias] = lines[last_alias].rstrip().rstrip(",")
                in_aliases = False
    if in_aliases and last_alias is not None:
        lines[last_alias] = lines[last_alias].rstrip().rstrip(",")
    return NL.join(lines)


# carrying existing values forward

_SECTION = re.compile(r"^\[([^\]]+)\]\s*$")
# A setting, not a continuation: no leading whitespace, and a value on the line.
_SETTING = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*?)\s*$")

# Values that mean "not answered yet". Never carried forward over a real one.
PLACEHOLDER_VALUES = ("CHANGE_ME", "/dev/serial/by-id/CHANGE_ME", "")
# Klipper parses with inline_comment_prefixes=(';', '#'), so a value ends at
# whitespace followed by one of those.
_INLINE_COMMENT = re.compile(r"\s+[#;].*$")


def value_only(v):
    """The value with any inline comment removed.

    Otherwise re-applying it would add the template's own comment a second time."""
    return _INLINE_COMMENT.sub("", v).strip()


def parse_settings(path):
    """{(section, key): value} for single-line settings only.

    Multi-line values (`gcode:`, `aliases:`) are skipped: carrying half of a
    continuation block forward would parse but do the wrong thing."""
    out = {}
    if not os.path.exists(path):
        return out
    section = None
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if line[:1] in (" ", "\t"):
                continue
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            m = _SECTION.match(stripped)
            if m:
                section = m.group(1)
                continue
            m = _SETTING.match(line.rstrip("\n"))
            if m and section:
                key, val = m.group(1), value_only(m.group(2))
                if val == "":  # start of a multi-line block, or comment-only
                    continue
                out[(section, key)] = val
    return out


# Beside the generated files: what the templates said each default was the last
# time this ran. A dotfile, so post_update.sh's `*.cfg` copy never touches it.
DEFAULTS_FILE = ".autoloader-defaults.json"


def same_value(a, b):
    """Equal as numbers when both are numbers -- "150.0" is "150" -- else as text."""
    if a is None or b is None:
        return a is b
    try:
        return float(a) == float(b)
    except ValueError:
        return a.strip() == b.strip()


def template_defaults(rendered):
    """{(section, key): value} as the freshly rendered template states them."""
    out = {}
    section = None
    for line in rendered.split("\n"):
        stripped = line.strip()
        m = _SECTION.match(stripped)
        if m:
            section = m.group(1)
            continue
        if line[:1] in (" ", "\t") or not stripped or stripped.startswith("#"):
            continue
        m = _SETTING.match(line)
        if m and section:
            val = value_only(m.group(2))
            if val != "":
                out[(section, m.group(1))] = val
    return out


def reapply(rendered, existing, last_defaults=None):
    """Put the user's values back into freshly rendered text.

    Returns (text, changed, dropped, followed, moved).
      changed   the user's values, kept
      dropped   settings the user had that the template no longer defines
      followed  values that were only last run's default, replaced by the new one
      moved     the user's values, kept, where the shipped default changed
    `last_defaults` is {(section, key): value} from the previous run; with None
    every differing value is kept, since a default and a choice look the same.
    """
    if not existing:
        return rendered, [], [], [], []

    changed, followed, moved = [], [], []
    seen = set()
    out = []
    section = None
    for line in rendered.split("\n"):
        stripped = line.strip()
        m = _SECTION.match(stripped)
        if m:
            section = m.group(1)
            out.append(line)
            continue
        if line[:1] in (" ", "\t") or not stripped or stripped.startswith("#"):
            out.append(line)
            continue
        m = _SETTING.match(line)
        if m and section:
            key, new_val = m.group(1), value_only(m.group(2))
            seen.add((section, key))
            old_val = existing.get((section, key))
            # A placeholder is never carried forward over a new answer.
            if old_val in PLACEHOLDER_VALUES:
                old_val = None
            last = (last_defaults or {}).get((section, key))
            if (old_val is not None and last is not None
                    and same_value(old_val, last)
                    and not same_value(new_val, last)):
                # Nobody chose it: it is exactly what we wrote last time, and
                # the template has moved on. Take the new line whole.
                followed.append((section, key, old_val, new_val))
                out.append(line)
                continue
            if (old_val is not None and last is not None
                    and not same_value(old_val, last)
                    and not same_value(new_val, last)
                    and not same_value(old_val, new_val)):
                moved.append((section, key, old_val, last, new_val))
            if old_val is not None and old_val != new_val and new_val != "":
                # Replace only the value, keeping the template's alignment and
                # trailing comment, so a no-op re-install produces no diff.
                m2 = re.match(
                    r"^([A-Za-z_][A-Za-z0-9_]*\s*:\s*)(.*?)(\s*(?:#.*)?)$", line)
                if m2:
                    out.append(m2.group(1) + old_val + m2.group(3))
                    changed.append((section, key, new_val, old_val))
                    continue
        out.append(line)

    dropped = [(s, k, v) for (s, k), v in existing.items() if (s, k) not in seen]
    return "\n".join(out), changed, dropped, followed, moved


def load_defaults(out_dir):
    """{file: {(section, key): value}} from the last run, or {} if none."""
    path = os.path.join(out_dir, DEFAULTS_FILE)
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for fname, table in raw.items():
        out[fname] = {tuple(k.split("|", 1)): v for k, v in table.items()}
    return out


def save_defaults(out_dir, defaults):
    raw = {fname: {"%s|%s" % k: v for k, v in sorted(table.items())}
           for fname, table in defaults.items()}
    path = os.path.join(out_dir, DEFAULTS_FILE)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline=NL) as f:
        json.dump(raw, f, indent=1, sort_keys=True)
        f.write(NL)
    os.replace(tmp, path)


# main

TEMPLATES = [
    ("pin_aliases.cfg", "pin_aliases.cfg"),
    ("hardware.cfg", "hardware.cfg"),
    ("parameters.cfg", "parameters.cfg"),
]


def main():
    ap = argparse.ArgumentParser()
    # Relative to this file, not the working directory.
    _HERE = os.path.dirname(os.path.abspath(__file__))
    ap.add_argument("--kconfig", default=os.path.join(_HERE, "Kconfig"))
    ap.add_argument("--config", default=".config")
    ap.add_argument("--templates",
                    default=os.path.join(_HERE, "templates"))
    ap.add_argument("--out", required=True, help="destination config directory")
    ap.add_argument("--mode", choices=("refresh", "replace"), default="refresh",
                    help="refresh keeps your existing values (default); "
                         "replace writes pristine files from the template")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    # Questions newer than the answers file get the answer that keeps the
    # printer as it was, not a new printer's default. Done here so every route
    # to generation gets it.
    if not args.dry_run:
        sys.path.insert(0, _HERE)
        import upgrade_answers
        upgrade_answers.main(["upgrade_answers.py", args.config])

    k = load_kconfig(args.kconfig, args.config)
    ctx = build_context(k)

    if ctx.get("_short_pins"):
        print("  ! This board defines fewer pins than you have paths.")
        print("    The extra paths get CHANGE_ME and will not start until edited.")
    # Required for now (README, INSTALL.md): without them is untested on a
    # printer. Said on every run, an update included, until the answer is yes.
    missing = [name for key, name in (
        ("HAS_EXTRUDER_SENSOR", "extruder sensor (before the gears)"),
        ("HAS_TOOLHEAD_SENSOR", "toolhead sensor (after the gears)"))
        if not truthy(k.get(key))]
    if missing:
        two = len(missing) == 2
        print("  ! No %s." % " and no ".join(missing))
        print("    Running without %s has not been tested on a printer yet,"
              % ("them" if two else "it"))
        print("    so for now %s required. Fit %s and answer yes in the menu."
              % (("both are", "them") if two else ("it is", "it")))

    os.makedirs(args.out, exist_ok=True)
    total_changed = 0
    would_change = []
    last_defaults = load_defaults(args.out)
    new_defaults = {}

    for tpl_name, out_name in TEMPLATES:
        tpl_path = os.path.join(args.templates, tpl_name)
        if not os.path.exists(tpl_path):
            sys.exit("ERROR: missing template %s" % tpl_path)
        with open(tpl_path, "r", encoding="utf-8") as f:
            try:
                text = render(f.read(), ctx)
            except KeyError as e:
                sys.exit("ERROR in %s: %s" % (tpl_name, e))

        dest = os.path.join(args.out, out_name)
        new_defaults[out_name] = template_defaults(text)
        changed, dropped, followed, moved = [], [], [], []
        if args.mode == "refresh":
            text, changed, dropped, followed, moved = reapply(
                text, parse_settings(dest), last_defaults.get(out_name))

        if changed:
            total_changed += len(changed)
            print("  %s — kept %d of your existing values:" % (out_name, len(changed)))
            for sec, key, new, old in changed[:12]:
                print("      %s: %s  (template default was %s)" % (key, old, new))
            if len(changed) > 12:
                print("      ... and %d more" % (len(changed) - 12))
        if dropped:
            print("  %s — these settings of yours are no longer used:" % out_name)
            for sec, key, val in dropped:
                print("      [%s] %s: %s" % (sec, key, val))
        if followed:
            print("  %s — new shipped defaults, taken because you had not "
                  "changed these:" % out_name)
            for sec, key, old, new in followed:
                print("      %s: %s -> %s" % (key, old, new))
        if moved:
            print("  %s — KEPT YOUR VALUE, but the shipped default changed "
                  "underneath it." % out_name)
            print("      Read the comment beside each in the file: it now "
                  "describes the NEW default.")
            for sec, key, old, last, new in moved:
                print("      %s: yours %s  (default was %s, is now %s)"
                      % (key, old, last, new))

        # Identical output gets no write and no backup: every update runs
        # this, and most change nothing. That is also why the templates carry
        # no timestamp: an unchanged file must compare equal.
        current = None
        if os.path.exists(dest):
            with open(dest, "r", encoding="utf-8", errors="replace") as f:
                current = f.read()

        if current == text:
            print("  %s unchanged" % out_name)
            continue

        would_change.append(out_name)
        if args.dry_run:
            print("  %s WOULD CHANGE" % out_name)
            continue

        if current is not None:
            # End in .bkp: Mainsail's "Hide backup files" hides that suffix
            # (plus Klipper's and crowsnest's own names) and nothing else.
            bak = "%s.%s.bkp" % (dest, time.strftime("%Y-%m-%d-%H%M%S"))
            os.replace(dest, bak)
            print("  wrote %s  (previous kept as %s)"
                  % (dest, os.path.basename(bak)))
        else:
            print("  wrote %s" % dest)
        with open(dest, "w", encoding="utf-8", newline=NL) as f:
            f.write(text)

    if args.mode == "refresh" and total_changed == 0:
        print("  (no existing values to carry forward)")

    # Never on a dry run: verify.sh uses --dry-run as a check, and a check
    # must not move the baseline.
    if not args.dry_run:
        save_defaults(args.out, new_defaults)

    # Non-zero when the files on disk differ from what the answers and
    # templates produce, e.g. a hand edit or an unapplied update.
    if args.dry_run and would_change:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
