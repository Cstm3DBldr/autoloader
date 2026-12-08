#!/usr/bin/env python3
# Read the printer's config and pre-fill the setup menu's answers
#
#   detect.py --answers FILE [--config-dir DIR] [--check]
#
# Detection only ever sets a default: anything already answered is kept. A
# detection that fails says so and never guesses a value. --check runs after
# the menu and refuses combinations that would stop Klipper from starting.
#
# The LED layout is the exception. Its four answers live in _sa_led_vars in
# the user's copy of leds_core.cfg, which is what Klipper runs and what the
# user edits, so when that copy exists its values replace the saved answers
# and the menu starts from them. install.sh writes the menu's answers back.

import argparse
import glob
import os
import re
import subprocess
import sys

NL = chr(10)


# reading the user's existing config


def config_text(config_dir):
    """Every .cfg under the config directory, as (path, text) pairs.

    Includes are not resolved: a section in a file nobody includes can still
    collide with a name we propose."""
    out = []
    for path in glob.glob(os.path.join(config_dir, "**", "*.cfg"), recursive=True):
        # Skip backups (*.bak*, *.bkp, Klipper's printer-YYYYMMDD_HHMMSS.cfg)
        # and the autoloader's own directory.
        base = os.path.basename(path)
        if (".bak" in path or path.endswith(".bkp")
                or re.match(r"^printer-\d{8}_\d{6}\.cfg$", base)
                or os.sep + "autoloader" + os.sep in path):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                out.append((path, f.read()))
        except OSError:
            continue
    return out


def detect_extruders(files):
    """Return (prefix, count) from [extruder] / [extruderN] sections."""
    nums = set()
    prefix = None
    for _path, text in files:
        for m in re.finditer(r"^\[([a-zA-Z_]+?)(\d*)\]\s*$", text, re.M):
            name, num = m.group(1), m.group(2)
            if name != "extruder":
                continue
            prefix = "extruder"
            nums.add(int(num) if num else 0)
    if not nums:
        return None, None
    return prefix, max(nums) + 1


def _sections(files):
    """{section name: body text}; a section defined twice keeps the later body."""
    out = {}
    for _path, text in files:
        for m in re.finditer(r"^\[([^\]]+)\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S):
            out[m.group(1).strip()] = m.group(2)
    return out


def detect_toolhead_mcus(files, count):
    """The toolhead board of each extruder, T0 first, from the MCU prefix of
    its step_pin (`step_pin: et0:PD0` -> et0). None when any extruder is on
    the main board or cannot be read: the sensors then default to off."""
    secs = _sections(files)
    names = []
    for i in range(count or 0):
        body = secs.get("extruder" if i == 0 else "extruder%d" % i)
        if body is None:
            return None
        m = re.search(r"^\s*step_pin\s*[:=]\s*[\^!~]*([A-Za-z0-9_]+):", body, re.M)
        if not m or m.group(1) == "mcu":
            return None
        names.append(m.group(1))
    return names or None


def mcu_names(files):
    """Every [mcu NAME] defined (the main board is 'mcu')."""
    out = set()
    for _path, text in files:
        for m in re.finditer(r"^\[mcu(?:\s+([^\]]+))?\]\s*$", text, re.M):
            out.add((m.group(1) or "mcu").strip())
    return out


def has_section(files, name):
    rx = re.compile(r"^\[%s\]\s*$" % re.escape(name), re.M)
    return any(rx.search(text) for _p, text in files)


def has_macro(files, name):
    rx = re.compile(r"^\[gcode_macro\s+%s\]\s*$" % re.escape(name), re.M | re.I)
    return any(rx.search(text) for _p, text in files)


def detect_toolchanger(files):
    """(present, tool_count)."""
    present = False
    tools = set()
    for _path, text in files:
        if re.search(r"^\[toolchanger\]", text, re.M):
            present = True
        for m in re.finditer(r"^\[tool\s+\S+\]", text, re.M):
            present = True
        for m in re.finditer(r"^\s*tool_number\s*:\s*(\d+)", text, re.M):
            tools.add(int(m.group(1)))
    return present, (max(tools) + 1 if tools else None)


def detect_led_chains(files):
    """Every LED object name, plus a (prefix, suffix) if they are numbered."""
    names = []
    for _path, text in files:
        for m in re.finditer(
            r"^\[(?:neopixel|dotstar|led|pca9533|pca9632)\s+(\S+?)\]\s*$", text, re.M
        ):
            names.append(m.group(1))
    names = sorted(set(names))

    # Look for a family like et0_leds..et5_leds: same text either side of a
    # digit, appearing at least twice.
    families = {}
    for n in names:
        m = re.match(r"^(.*?)(\d+)(.*)$", n)
        if m:
            families.setdefault((m.group(1), m.group(3)), []).append(n)
    best = None
    for (pre, suf), members in families.items():
        if len(members) >= 2 and (best is None or len(members) > len(best[2])):
            best = (pre, suf, members)
    return names, best


# The installer's LED answers and the _sa_led_vars variables they set.
LED_ANSWERS = (
    ("LED_CHAIN_PREFIX", "led_prefix"),
    ("LED_CHAIN_SUFFIX", "led_suffix"),
    ("LED_LOGO_INDEX", "logo_idx"),
    ("LED_NOZZLE_INDEXES", "nozzle_idx"),
)


def read_led_vars(config_dir):
    """{answer: value} from _sa_led_vars in the user's LED config: leds/
    leds_core.cfg, or leds/leds.cfg, the single file older installs copied.
    Empty when there is no copy. A chain prefix or suffix may be empty; an
    index may not."""
    for name in ("leds_core.cfg", "leds.cfg"):
        path = os.path.join(config_dir, "autoloader", "leds", name)
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        found = {}
        for answer, var in LED_ANSWERS:
            m = re.search(r"^variable_%s\s*:(.*)$" % var, text, re.M)
            if not m:
                continue
            # Klipper's inline comments start with # or ; after whitespace.
            val = re.split(r"\s[#;]", m.group(1))[0].strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                val = val[1:-1]
            if '"' in val or (not val and var.endswith("_idx")):
                continue
            found[answer] = val
        return found
    return {}


def detect_status_collision(files):
    """Files defining the STATUS_* macros our LED example also defines.

    Klipper uppercases macro names, so the stock `status_ready` and our
    `STATUS_READY` collide and Klipper refuses to start."""
    ours = (
        "status_ready", "status_printing", "status_heating", "status_busy",
        "status_homing", "status_leveling", "status_meshing", "status_cleaning",
        "status_calibrating_z", "status_off",
    )
    hits = {}
    for path, text in files:
        found = set()
        for m in re.finditer(r"^\[gcode_macro\s+(\S+?)\]\s*$", text, re.M):
            if m.group(1).lower() in ours:
                found.add(m.group(1))
        if found:
            hits[path] = sorted(found)
    return hits


def detect_can_uuid(files, config_dir):
    """(uuids_found, note, from_scan). Never guesses which one is ours.

    A configured CAN board does not answer a scan, so the existing autoloader
    config is read first. `files` excludes that directory, so it is read here."""
    # user.cfg first: a hand-typed UUID may live only there while hardware.cfg
    # still says CHANGE_ME. The next regeneration then bakes it into hardware.cfg.
    for name in ("user.cfg", "hardware.cfg"):
        path = os.path.join(config_dir, "autoloader", name)
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                for m in re.finditer(r"^\s*canbus_uuid\s*:\s*(\S+)",
                                     f.read(), re.M):
                    val = m.group(1).strip()
                    if re.fullmatch(r"[0-9a-fA-F]{6,}", val):
                        return [val], "from your existing %s" % name, False
        except OSError:
            pass

    # Then the newest uninstall backup: after an uninstall the live config is
    # gone, and a board still configured in printer.cfg does not answer a scan.
    backups = sorted(glob.glob(os.path.expanduser("~/autoloader-config-backup-*")))
    for b in reversed(backups):
        hw = os.path.join(b, "hardware.cfg")
        if not os.path.exists(hw):
            continue
        try:
            with open(hw, "r", encoding="utf-8", errors="replace") as f:
                m = re.search(r"^\s*canbus_uuid\s*:\s*([0-9a-fA-F]{6,})",
                              f.read(), re.M)
            if m:
                return [m.group(1)], "recovered from %s" % os.path.basename(b), False
        except OSError:
            pass

    script = os.path.expanduser("~/klipper/scripts/canbus_query.py")
    if not os.path.exists(script):
        return [], "canbus_query.py not found — is Klipper installed?", False

    # canbus_query needs python-can, which is in Klipper's virtualenv and not
    # in system python3. Under the wrong interpreter it fails with
    # ModuleNotFoundError, which would read as an empty scan.
    interp = None
    for cand in (os.path.expanduser("~/klippy-env/bin/python"),
                 os.path.expanduser("~/klippy-env/bin/python3")):
        if os.path.exists(cand):
            interp = cand
            break
    if interp is None:
        return [], ("Klipper's python environment (~/klippy-env) not found, so "
                    "the CAN scan cannot run"), False

    # Check the interfaces exist first: with no CAN bus the scan fails with
    # "No such device", which would read as a normal empty result.
    ifaces = [i for i in ("can0", "can1")
              if os.path.exists("/sys/class/net/%s" % i)]
    if not ifaces:
        return [], ("no CAN interface found on this machine (looked for can0 "
                    "and can1). The bus has to be up before any board can "
                    "answer -- see Klipper's CAN bus documentation."), False

    down = []
    for iface in ifaces:
        try:
            with open("/sys/class/net/%s/operstate" % iface) as f:
                if f.read().strip() not in ("up", "unknown"):
                    down.append(iface)
                    continue
        except OSError:
            pass
        try:
            r = subprocess.run(
                [interp, script, iface],
                capture_output=True, text=True, timeout=25,
            )
        except Exception as e:
            return [], "CAN scan failed: %s" % e, False
        uuids = re.findall(r"canbus_uuid=([0-9a-f]+)", r.stdout)
        if uuids:
            return uuids, "found on %s" % iface, True

    if down and len(down) == len(ifaces):
        return [], ("%s exists but is DOWN, so nothing can answer. Bring the "
                    "bus up before looking for the board." % ", ".join(down)), False

    return [], ("no unassigned board answered on %s. That is normal if yours is "
                "already in printer.cfg -- but if this is a NEW board, check it "
                "is powered, flashed, and wired to the bus."
                % ", ".join(i for i in ifaces if i not in down)), False


def detect_assigned_uuids(files):
    """{uuid: mcu name} for every board already named in the config.

    A scan reports only unassigned boards; this lists the ones already taken."""
    out = {}
    for _path, text in files:
        section = None
        for line in text.split(NL):
            st = line.strip()
            m = re.match(r"^\[mcu\s*([^\]]*)\]$", st)
            if m:
                section = m.group(1).strip() or "mcu"
                continue
            if st.startswith("["):
                section = None
                continue
            m = re.match(r"^canbus_uuid\s*:\s*([0-9a-fA-F]{6,})", st)
            if m and section:
                out[m.group(1).lower()] = section
    return out


def write_uuid_menu(path, found, assigned):
    """Write the CAN boards into a Kconfig fragment pulled in with `osource`.

    Boards in use become `comment` rows, because help attached to MCU_UUID from
    a fragment is never shown; only boards a live scan found become a `choice`."""
    if not found and not assigned:
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass
        return False

    L = ["# Generated by installer/detect.py. Rewritten on every run, ignored",
         "# by git. Do not edit.", ""]

    if assigned:
        L.append('comment "---- CAN boards already in use on this printer ----"')
        for u, name in sorted(assigned.items(), key=lambda kv: kv[1])[:12]:
            L.append('comment "    %s  is  %s"' % (u, name))
        if not found:
            L.append('comment "    your autoloader is the one NOT listed above"')
        L.append("")

    if found:
        L.append("choice")
        L.append('    prompt "Which board is the autoloader?"')
        L.append("    help")
        L.append("      These answered a CAN scan, so they are powered and not")
        L.append("      yet claimed by any config -- one of them is your new")
        L.append("      autoloader board.")
        L.append("")
        for i, u in enumerate(found):
            L.append("config UUID_PICK_%d" % i)
            L.append('    bool "%s"' % u)
        L.append("config UUID_PICK_MANUAL")
        L.append('    bool "Type it in myself"')
        L.append("endchoice")
        L.append("")
        for i, u in enumerate(found):
            L.append("if UUID_PICK_%d" % i)
            L.append("config MCU_UUID")
            L.append('    default "%s"' % u)
            L.append("endif")
        L.append("")

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline=NL) as f:
        f.write(NL.join(L))
    return True


# writing defaults into the answer file


def load_answers(path):
    vals = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r"^CONFIG_([A-Z0-9_]+)=(.*)$", line.strip())
                if m:
                    vals[m.group(1)] = m.group(2)
                m = re.match(r"^# CONFIG_([A-Z0-9_]+) is not set", line.strip())
                if m:
                    vals[m.group(1)] = "n"
    return vals


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config-dir", default=os.path.expanduser("~/printer_data/config"))
    ap.add_argument("--answers", required=True)
    # Relative to this file, not the working directory, so the generated menu
    # fragment lands where Kconfig sources it.
    _HERE = os.path.dirname(os.path.abspath(__file__))
    ap.add_argument("--kconfig", default=os.path.join(_HERE, "Kconfig"))
    ap.add_argument("--check", action="store_true",
                    help="verify the answers are safe to install; exit 1 if not")
    args = ap.parse_args()

    if not os.path.isdir(args.config_dir):
        print("  ! %s does not exist — skipping detection." % args.config_dir)
        return 0

    files = config_text(args.config_dir)
    existing = load_answers(args.answers)
    proposed = {}

    if args.check:
        # Runs after the menu: a warning during detection still lets the user
        # pick an option that stops Klipper from starting. Report every stop
        # in one pass.
        stops = 0
        collisions = detect_status_collision(files)
        if existing.get("LEDS_FULL") == "y" and collisions:
            print("")
            print("STOP — that combination will prevent Klipper from starting.")
            print("")
            print("You chose the FULL LED option, but these files already define")
            print("the same STATUS_* macros:")
            for path, macros in collisions.items():
                print("    %s" % path.replace(os.path.expanduser("~"), "~"))
                print("      %s" % ", ".join(macros))
            print("")
            print("Klipper uppercases macro names, so both would register the")
            print("same command and the second raises:")
            print('    "gcode command STATUS_READY already registered"')
            print("")
            print("Re-run the installer and choose either:")
            print("  * Filament color on the logo only — keeps your LEDs, or")
            print("  * Full, AFTER removing the include for the file above.")
            stops += 1
        # Sensors on toolhead boards that do not exist stop Klipper with
        # "Unknown pin chip name".
        want_sensors = (existing.get("HAS_EXTRUDER_SENSOR") == "y"
                        or existing.get("HAS_TOOLHEAD_SENSOR") == "y")
        if want_sensors:
            listed = [n.strip() for n in existing.get("TOOLHEAD_MCU_NAMES", "").strip('"').split(",") if n.strip()]
            known = mcu_names(files)
            try:
                need = int(existing.get("NUM_PATHS", "6"))
            except ValueError:
                need = 6
            missing = [n for n in listed if n not in known]
            # A board name not in the config and a list shorter than the
            # toolhead count are different mistakes with different fixes.
            if missing:
                print("")
                print("STOP — the toolhead sensors point at boards this printer does not have.")
                print("")
                print("  Toolhead board names given: %s" % ", ".join(listed))
                print("  Boards in your config:      %s" % ", ".join(sorted(known)))
                print("  Not found:                  %s" % ", ".join(missing))
                print("")
                print("Re-run the installer and, under 3. Sensors, either:")
                print("  * give one board name per toolhead (T0 first), or")
                print("  * say no to both toolhead sensors.")
                stops += 1
            elif len(listed) < need:
                _p, ecount = detect_extruders(files)
                _tc, tc_count = detect_toolchanger(files)
                found = tc_count or ecount
                print("")
                print("STOP — %d toolhead%s, but %s."
                      % (need, "" if need == 1 else "s",
                         "%d toolhead board name%s" % (len(listed), "" if len(listed) == 1 else "s")
                         if listed else "no toolhead board names"))
                print("")
                print("  %-35s %d" % ("Toolheads (1. Your printer):", need))
                if found:
                    print("  %-35s %d" % ("Toolheads in your printer config:", found))
                print("  %-35s %s" % ("Toolhead board names (3. Sensors):", ", ".join(listed) or "(none)"))
                print("")
                print("Each toolhead's sensors are wired to its own board, so the")
                print("sensors need one board name per toolhead. Re-run the installer and:")
                if found and found != need:
                    print("  * set 1. Your printer to %d toolhead%s, or"
                          % (found, "" if found == 1 else "s"))
                print("  * under 3. Sensors, give one board name per toolhead (T0 first), or")
                print("  * say no to both toolhead sensors.")
                stops += 1
        # Without these sections the autoloader still loads, but pauses,
        # dialogs and print detection fail mid-print.
        missing_secs = [s for s in ("pause_resume", "virtual_sdcard", "respond")
                        if not has_section(files, s)]
        if missing_secs:
            print("")
            print("STOP — your config is missing what the autoloader needs:")
            for s in missing_secs:
                print("    [%s]" % s)
            print("")
            print("Mainsail's and Fluidd's own config files (mainsail.cfg, fluidd.cfg)")
            print("define all three; include yours, or add the sections to printer.cfg,")
            print("then run the installer again.")
            stops += 1
        if stops:
            print("")
            if stops > 1:
                print("%d problems above. Fix all of them, then re-run the installer." % stops)
            print("Nothing was changed.")
            return 1
        # Loads heat and select tools through klipper-toolchanger. Without it
        # Klipper still starts, so this is a warning, but every load fails.
        if not has_section(files, "toolchanger"):
            print("  ! No [toolchanger] section found. The autoloader is built for")
            print("    klipper-toolchanger (StealthChanger and similar); loads use its")
            print("    SET_TOOL_TEMPERATURE and T<n> commands and will fail without it.")
            print("    Install continues: Klipper will still start.")
        if existing.get("LEDS_FULL") == "y" or existing.get("LEDS_FILAMENT_ONLY") == "y":
            names, family = detect_led_chains(files)
            if not family:
                print("  ! You picked LEDs, but no per-toolhead LED chain family was")
                print("    found (%s)." % (", ".join(names) if names else "no LED objects at all"))
                print("    Per-toolhead filament color needs one chain per tool.")
                print("    Install continues; the LEDs will not light until the chain")
                print("    names in _sa_led_vars, in leds/leds_core.cfg, match your hardware.")
        return 0

    print("Looking at your printer...")
    print("")

    # toolheads
    prefix, ecount = detect_extruders(files)
    tc_present, tc_count = detect_toolchanger(files)
    count = tc_count or ecount
    if count:
        print("  toolheads      %d  (from %s)"
              % (count, "tool_number entries" if tc_count else "[extruder] sections"))
        proposed["NUM_PATHS"] = str(count)
    else:
        print("  toolheads      could not tell — you will be asked")
    if prefix:
        proposed["EXTRUDER_PREFIX"] = '"%s"' % prefix

    # toolhead boards, for the two optional sensors
    th = detect_toolhead_mcus(files, count)
    if th:
        print("  toolhead boards %s  (from the [extruder] step pins)" % ", ".join(th))
        proposed["TOOLHEAD_MCU_NAMES"] = '"%s"' % ",".join(th)
    else:
        print("  toolhead boards could not tell — the toolhead sensors default to off")

    # parking and the calibration store
    pad = has_macro(files, "PARK_ON_COOLING_PAD")
    print("  cooling pad    %s" % ("PARK_ON_COOLING_PAD found — will park on it"
                                   if pad else "no PARK_ON_COOLING_PAD macro — parking off"))
    proposed["HAS_COOLING_PAD"] = "y" if pad else "n"
    own_sv = not has_section(files, "save_variables")
    print("  save_variables %s" % ("none yet — the autoloader gets its own file" if own_sv
                                   else "yours exists — the autoloader's sa_* keys go in it"))
    proposed["OWN_SAVE_VARIABLES"] = "y" if own_sv else "n"

    # toolchanger
    print("  toolchanger    %s" % ("yes" if tc_present else "not found"))
    proposed["HAS_TOOLCHANGER"] = "y" if tc_present else "n"

    # Propose the touchscreen panels only when KlipperScreen is installed.
    ks_dir = os.path.expanduser(os.environ.get("SA_KS_PATH", "~/KlipperScreen"))
    ks_present = os.path.isdir(os.path.join(ks_dir, "panels"))
    proposed["KLIPPERSCREEN_PANELS"] = "y" if ks_present else "n"

    # CAN
    uuids, note, from_scan = detect_can_uuid(files, args.config_dir)
    assigned = detect_assigned_uuids(files)
    # Only a live scan proves a board is unclaimed; a UUID read from a config
    # is already in use and must not be offered as the new board.
    scanned = [u for u in uuids if u.lower() not in assigned] if from_scan else []

    if len(uuids) == 1:
        print("  CAN UUID       %s  (%s)" % (uuids[0], note))
        proposed["MCU_UUID"] = '"%s"' % uuids[0]
    elif len(uuids) > 1:
        print("  CAN UUID       %d boards answered — pick yours in the menu:" % len(uuids))
        for u in uuids:
            print("                   %s" % u)
    else:
        print("  CAN UUID       %s" % note)

    if assigned:
        print("                 already in use on this printer:")
        for u, name in sorted(assigned.items()):
            print("                   %s  ->  %s" % (u, name))

    menu = os.path.join(os.path.dirname(os.path.abspath(args.kconfig)),
                        "generated", "Kconfig.uuid")
    if write_uuid_menu(menu, scanned, assigned):
        if scanned:
            print("                 -> the menu will offer these as a choice.")
        else:
            print("                 -> the menu lists these too, so you can spot yours.")

    # LEDs
    names, family = detect_led_chains(files)
    if not names:
        print("  LED chains     none found — LEDs will stay off")
        proposed["LEDS_NONE"] = "y"
    else:
        print("  LED chains     %s" % ", ".join(names[:8]) + (" ..." if len(names) > 8 else ""))
        if family:
            pre, suf, members = family
            print("                 one per toolhead: %s (%d found)"
                  % ("%s<N>%s" % (pre, suf), len(members)))
            proposed["LED_CHAIN_PREFIX"] = '"%s"' % pre
            proposed["LED_CHAIN_SUFFIX"] = '"%s"' % suf
        else:
            print("                 no per-toolhead family — per-path color is")
            print("                 not possible with a single shared chain")

    led_vars = read_led_vars(args.config_dir)
    if led_vars:
        print("  LED settings   from your leds/ copy: chain %s<N>%s, logo %s, nozzle %s"
              % tuple(led_vars.get(a, "?") for a, _v in LED_ANSWERS))
        for answer, val in led_vars.items():
            proposed[answer] = '"%s"' % val

    collisions = detect_status_collision(files)
    if collisions:
        print("")
        print("  ! You already have STATUS_* LED macros:")
        for path, macros in collisions.items():
            print("      %s" % path.replace(os.path.expanduser("~"), "~"))
            print("        %s" % ", ".join(macros[:6]) + (" ..." if len(macros) > 6 else ""))
        print("")
        print("    Klipper uppercases macro names, so these register the SAME")
        print("    commands as the autoloader's full LED option. Choosing 'Full'")
        print("    would stop your printer from starting.")
        print("    Choose 'Filament color on the logo only' instead — it keeps")
        print("    the LEDs you already have.")
        # No answer is recorded: --check finds the collision itself, and
        # kconfiglib drops keys that are not Kconfig symbols.

    # write
    # A placeholder is not an answer: detection may replace it.
    PLACEHOLDERS = ('"CHANGE_ME"', 'CHANGE_ME', '""', '')

    def is_new(k):
        # The LED layout read back from the user's copy replaces any answer
        # that differs; an empty chain suffix there is a value, not a gap.
        if k in led_vars:
            return existing.get(k) != proposed[k]
        return k not in existing or existing.get(k) in PLACEHOLDERS

    new = [k for k in proposed if is_new(k)]
    if not new:
        print("")
        print("  (nothing new to fill in — your previous answers are kept)")
        return 0

    # Rewrite rather than append when replacing a placeholder, or the file ends
    # up with the key twice and the stale one may win.
    if os.path.exists(args.answers):
        keep = []
        with open(args.answers, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                k = re.match(r"^CONFIG_([A-Z0-9_]+)=", line.strip())
                if k and k.group(1) in new:
                    continue
                keep.append(line.rstrip(NL))
        with open(args.answers, "w", encoding="utf-8", newline=NL) as f:
            f.write(NL.join(keep) + NL)

    with open(args.answers, "a", encoding="utf-8", newline=NL) as f:
        f.write(NL + "# Filled in by installer/detect.py — change any of these in the menu." + NL)
        for k in new:
            f.write("CONFIG_%s=%s%s" % (k, proposed[k], NL))
    print("")
    print("  Pre-filled %d answer(s). Everything is still editable in the menu." % len(new))
    return 0


if __name__ == "__main__":
    sys.exit(main())
