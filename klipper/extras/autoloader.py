# Filament auto-load and auto-unload for a multi-toolhead printer
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# The single [autoloader] section. It owns the config, the path states, the
# GCode commands and the status object, and wires together:
#   sa_motion.py        motion primitives (servo, selector, drive)
#   sa_sequences.py     load and unload sequences
#   sa_calibration.py   calibration routines and the calibration guide
#
# Hardware: a selector carries one drive gear to whichever path needs
# driving, and a servo engages it (driven) or releases it (neutral). Each
# path has its own fixed encoder, always counting, and an entry sensor at
# the roll. Each toolhead has an extruder sensor before its gears and a
# toolhead sensor past them.
#
# Path states: unknown (not confirmed since boot), empty, partial (in the
# tube, not at the nozzle), loaded (to the nozzle tip), and low (the roll
# ran out while loaded, so the tube still holds filament).

import configparser
import logging
import os
import re
import sys

# The sa_* modules sit beside this file in Klipper's extras directory.
_extras_dir = os.path.dirname(os.path.abspath(__file__))
if _extras_dir not in sys.path:
    sys.path.insert(0, _extras_dir)

from sa_motion      import SAMotion
from sa_sequences   import SASequences
from sa_calibration import SACalibration

NL = chr(10)


def set_cfg_option(path, section, key, value):
    """Set `key: value` in the last [section] of a Klipper config file.

    An existing line is rewritten in place and keeps its inline comment.
    Otherwise the line goes after the section's last setting, and a file with
    no such section gets one at the end. Every other line is left as it was.
    """
    try:
        with open(path) as f:
            lines = f.read().splitlines(True)
    except FileNotFoundError:
        lines = []
    header = re.compile(r'\[\s*%s\s*\]' % re.escape(section), re.I)
    option = re.compile(r'(%s\s*[:=]\s*)([^\s#;]*)(.*)' % re.escape(key),
                        re.I | re.S)
    head = None
    for i, line in enumerate(lines):
        if header.match(line):
            head = i
    if head is None:
        if lines and not lines[-1].endswith('\n'):
            lines[-1] += '\n'
        lines += ['\n', '[%s]\n' % section, '%s: %s\n' % (key, value)]
    else:
        end = next((j for j in range(head + 1, len(lines))
                    if lines[j].startswith('[')), len(lines))
        for j in range(head + 1, end):
            m = option.match(lines[j])
            if m:
                lines[j] = m.group(1) + value + m.group(3)
                break
        else:
            last = head
            for j in range(head + 1, end):
                if lines[j].strip() and lines[j][0] not in '#;':
                    last = j
            lines.insert(last + 1, '%s: %s\n' % (key, value))
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        f.writelines(lines)
    os.replace(tmp, path)


class FlowWatch:
    """During a print, compare the mounted tool's encoder with its extruder.

    Each encoder is locked to its path and always counting, so it sees what
    the extruder actually pulls through the tube. Two checks, on a timer
    every PERIOD seconds:
      - Stall: the encoder has not moved while the extruder fed
        `flow_watch_stall` mm. A dead stop is unambiguous, so PAUSE at once,
        as Klipper's filament motion sensor does. Until the encoder first
        moves after a tool is mounted the limit is doubled, for the slack a
        pickup can leave.
      - Ratio: every `flow_watch_window` mm fed, judge the encoder's share.
        Under `flow_watch_warn`, warn. Under `flow_watch_pause`, with the
        window before it also under `flow_watch_warn`, PAUSE: for partial
        slip one short window is too noisy to stop a print on.
    The entry sensor names the cause of a pause: clear means the roll ran
    out; filament still there means grip, a clog or drag on the spool.

    Fed means the extruder's real position (find_past_position), not the
    planned E, which runs a second or more ahead of the motor. And only E
    past the highest this tool has reached since printing (re)started: a
    retraction and its prime pull no new filament, and the encoder cannot
    sense direction. A retraction that does reach the encoder makes the
    ratio read HIGH, never low: it can hide some slip, never pause a healthy
    print. Each window and each stall is logged as an "sa_flow:" line, so
    the limits can be tuned from a finished print.

    Sensitivity is per tool, because the material system is optional;
    setting every tool is the printer-wide case. `flow_watch_*` define
    Normal and the other levels are scaled from them (LEVEL_SCALE). Off
    still measures and logs. The level is stored as `sa_flow_sensitivity`
    in variables.cfg and read every tick, so a change lands mid-print.

    Readings per tool: the last window's share, the longest the encoder went
    still in it, and the longest this print (a stall's own gap excluded: it
    is the fault, not the margin). They reset when a print starts, not when
    one resumes.
    """

    JUMP = 500.   # mm of E between two ticks: a reset, not extrusion
    PERIOD = 0.25  # as Klipper's own filament motion sensor checks
    LEVELS = ('high', 'normal', 'low', 'off')
    # level -> (stall distance x, allowed shortfall x). High halves the stall
    # distance and lets the encoder fall 30% less short before warning or
    # pausing; Low doubles it and allows 40% more. With 8mm / 0.80 / 0.50:
    #   high 4mm, warn <86%, pause <65%;  low 16mm, warn <72%, pause <30%.
    LEVEL_SCALE = {'high': (0.5, 0.7), 'normal': (1., 1.), 'low': (2., 1.4)}
    # Stall floor in mm, about three encoder counts: one missed count is
    # quantization, not a stall.
    MIN_STALL = 3.

    def __init__(self, owner):
        self.owner = owner
        self.ratios = [None] * owner.num_paths
        self.gaps = [None] * owner.num_paths    # longest still, last window
        self.worst = [None] * owner.num_paths   # longest still, this print
        self._was_paused = False
        self.alert = ''
        self._path = None
        self._last_e = self._last_enc = None
        self._cmd = self._seen = 0.
        self._low_runs = 0
        self._paused_for = None
        self._hw = {}           # path -> highest real E since printing began
        self._gap = 0.          # new E fed since the encoder last moved
        self._max_gap = 0.      # longest such stretch in this window
        self._moved = False     # the encoder has moved since this tool mounted
        self._printing = False
        self._mcu = None
        owner.reactor.register_timer(
            self._timer, owner.reactor.monotonic() + 2.)

    def _timer(self, eventtime):
        try:
            self.tick(eventtime)
        except Exception:
            logging.exception("Autoloader: flow watch tick failed")
        return eventtime + self.PERIOD

    def _reset(self, path=None, e=None, enc=None):
        self._path, self._last_e, self._last_enc = path, e, enc
        self._cmd = self._seen = 0.
        self._low_runs = 0
        self._gap = self._max_gap = 0.
        self._moved = False

    def _real_e(self, toolhead, eventtime):
        """Where the mounted extruder's motor is now, not where the
        lookahead has planned it to be."""
        if self._mcu is None:
            self._mcu = self.owner.printer.lookup_object('mcu')
        print_time = self._mcu.estimated_print_time(eventtime)
        return toolhead.get_extruder().find_past_position(print_time)

    def _active_path(self, toolhead):
        try:
            name = toolhead.get_extruder().get_name()
            return self.owner._extruder_names.index(name)
        except (ValueError, AttributeError):
            return None

    def level(self, path):
        """The path's sensitivity: one of LEVELS."""
        try:
            return self.owner.flow_levels()[path]
        except (IndexError, TypeError):
            return 'normal'

    def limits(self, path):
        """(stall mm, warn, pause) at the path's sensitivity, or None when
        it is Off. A 0 from parameters.cfg stays 0: that check is off."""
        lv = self.level(path)
        if lv == 'off':
            return None
        a, b = self.LEVEL_SCALE.get(lv, (1., 1.))
        o = self.owner
        stall = o.flow_watch_stall * a
        if stall > 0.:
            stall = max(stall, min(self.MIN_STALL, o.flow_watch_stall))

        def scaled(r):
            return max(0., 1. - (1. - r) * b) if r > 0. else 0.
        return (stall, scaled(o.flow_watch_warn), scaled(o.flow_watch_pause))

    def tick(self, eventtime):
        owner = self.owner
        state = owner._print_state()
        if state != 'printing':
            if state == 'paused' and self._printing:
                # The first tick of a pause, before anything in it changes a
                # heater: what the print was using (sa_sequences).
                note = getattr(getattr(owner, 'sequences', None),
                               'note_pause_targets', None)
                if note is not None:
                    note()
            self._reset()
            self._paused_for = None
            self._printing = False
            self._was_paused = state == 'paused'
            return
        if not self._printing:
            # A print starting or resuming: anything since (an unload in a
            # pause, PRINT_END's retract) may have moved E down, and below
            # the old mark the watch would be blind until E caught up.
            self._printing = True
            self._hw = {}
            self._reset()
            if not self._was_paused:
                # A new print: the last one's readings would mislead.
                n = owner.num_paths
                self.ratios, self.gaps, self.worst = [None]*n, [None]*n, [None]*n
        toolhead = owner.printer.lookup_object('toolhead')
        path = self._active_path(toolhead)
        if path is None:
            self._reset()
            return
        enc = owner._encoder_distance(path)
        if enc is None:
            self._reset()
            return
        e = self._real_e(toolhead, eventtime)
        if path != self._path or self._last_e is None:
            self._reset(path, e, enc)
            self._hw.setdefault(path, e)
            return
        de = e - self._last_e
        denc = abs(enc - self._last_enc)
        self._last_e, self._last_enc = e, enc
        if abs(de) > self.JUMP:
            self._hw[path] = e    # E was reset under us, not extrusion
            return
        hw = self._hw.get(path, e)
        new = max(0., e - hw)
        self._hw[path] = max(hw, e)
        if denc > 0.:
            if not self._moved:
                # The first movement since this tool was mounted: whatever
                # was fed before it was slack taking up, not the roll. Start
                # the ratio's window here, or it warns on every pickup.
                self._moved = True
                self._cmd = self._seen = self._max_gap = 0.
            self._gap = 0.
        if new <= 0.:
            return            # a retraction or its prime: no new filament
        if denc <= 0.:
            self._gap += new
            self._max_gap = max(self._max_gap, self._gap)
        self._cmd += new
        self._seen += denc
        lim = self.limits(path)
        stall = lim[0] if lim else 0.
        if stall > 0. and self._paused_for is None and \
                self._gap >= stall * (1. if self._moved else 2.):
            self._stall(path)
            return
        if self._cmd >= owner.flow_watch_window:
            self._judge(path, eventtime, lim)
            self._cmd = self._seen = 0.
            self._max_gap = 0.

    def _stall(self, path):
        owner = self.owner
        gap = self._gap
        logging.info("sa_flow: T%d stalled: encoder still for %.1fmm of "
                     "extrusion (window so far %.1f of %.1fmm, %s)",
                     path, gap, self._seen, self._cmd, self.level(path))
        runout = not owner._entry_sensor_active(path)
        what = ("the roll has run out (entry sensor clear)" if runout else
                "filament is still at the entry, so grip, a clog or drag")
        self.ratios[path] = 0.
        self.alert = "T%d stopped feeding: %s" % (path, what)
        owner.gcode.respond_info(
            "SA: FLOW — T%d's encoder has not moved in the last %.0fmm its "
            "extruder fed; %s." % (path, gap, what))
        self._stop(path, runout,
                   "has not moved in the last %.0fmm its extruder fed" % gap)

    def _judge(self, path, eventtime, lim):
        owner = self.owner
        ratio = self._seen / self._cmd
        self.ratios[path] = round(ratio, 3)
        gap = round(self._max_gap, 1)
        self.gaps[path] = gap
        self.worst[path] = max(self.worst[path] or 0., gap)
        logging.info("sa_flow: T%d saw %.1f of %.1fmm = %.3f, encoder still "
                     "for at most %.1fmm, %s", path, self._seen, self._cmd,
                     ratio, self._max_gap, self.level(path))
        if lim is None:
            return            # Off: measured and logged, nothing more
        _stall, warn, pause = lim
        if ratio >= warn:
            self._low_runs = 0
            if self.alert.startswith('T%d ' % path):
                self.alert = ''
            return
        runout = not owner._entry_sensor_active(path)
        self._low_runs += 1
        what = ("the roll has run out (entry sensor clear)" if runout else
                "filament is still at the entry, so grip, a clog or drag")
        self.alert = "T%d feeding %.0f%%: %s" % (path, ratio * 100., what)
        owner.gcode.respond_info(
            "SA: FLOW — T%d's encoder saw %.0f%% of the %.0fmm its extruder "
            "fed; %s." % (path, ratio * 100., self._cmd, what))
        if (pause > 0. and ratio < pause
                and self._low_runs >= 2 and self._paused_for is None):
            self._stop(path, runout,
                       "saw %.0f%% of what its extruder pushed, after %d short "
                       "windows in a row" % (ratio * 100., self._low_runs))

    def _stop(self, path, runout, detail):
        """Pause for *path*. *detail* finishes "T<n>'s encoder ..."."""
        self._paused_for = path
        if runout:
            # Not "load a new roll": past the drive gear the old filament can
            # only leave through the nozzle, and a load over it fails, so
            # SA_PURGE_TAIL comes first. No RESUME button: resuming is not the
            # next step, and the print screen has its own.
            msg = ("T%d's roll has run out. What is left of it is past the "
                   "drive gear and can only leave through the nozzle: run "
                   "SA_PURGE_TAIL TOOL=%d, then put the new roll in, "
                   "SA_LOAD TOOL=%d, and RESUME." % (path, path, path))
            dialog = (
                "Print paused: T%d's roll ran out" % path,
                ["T%d's encoder %s, and its entry sensor is clear."
                 % (path, detail),
                 "What is left is past the drive gear and can only leave "
                 "through the nozzle."],
                "Press PURGE TAIL, then put the new roll in T%d and load "
                "it. RESUME once it is loaded." % path,
                [("PURGE TAIL", "SA_PURGE_TAIL TOOL=%d" % path, "primary")])
        else:
            msg = ("T%d is not feeding: its encoder %s. Check the spool for "
                   "a snag, the extruder tension and the nozzle, then RESUME."
                   % (path, detail))
            lines = ["T%d's encoder %s, with filament at the entry."
                     % (path, detail),
                     "PURGE refills the nozzle the snag left short, and says "
                     "whether the filament feeds again."]
            ks_line = ("Free T%d's spool, then PURGE to refill the nozzle "
                       "and RESUME." % path)
            # PURGE refills the nozzle so the print does not resume on an
            # empty one.
            buttons = [("PURGE", "SA_PURGE TOOL=%d" % path, "primary"),
                       ("RESUME", "RESUME", "secondary")]
            # A false alarm is when someone wants this: one tap, one level
            # down, and the print goes on. Never down to Off from here --
            # switching the watch off is a choice made in Settings.
            lower = self.lower_level(self.level(path))
            if lower != self.level(path):
                lines.append("Nothing wrong? LESS SENSITIVE sets T%d to %s "
                             "and resumes." % (path, lower.capitalize()))
                ks_line += " Nothing wrong? LESS SENSITIVE."
                buttons.append(
                    ("LESS SENSITIVE",
                     "SA_FLOW_SENSITIVITY TOOL=%d LEVEL=%s RESUME=1"
                     % (path, lower), "secondary"))
            dialog = ("Print paused: T%d is not feeding" % path,
                      lines, ks_line, buttons)
        self.owner.reactor.register_callback(
            lambda et, m=msg, d=dialog: self._pause(m, d))

    def _pause(self, msg, dialog):
        """Pause as Klipper's filament runout helper does: tell pause_resume
        first so the print stops at once, then run PAUSE (the printer's own
        retract, lift and park). The dialog goes up after PAUSE, so it is not
        under the park moves."""
        owner = self.owner
        try:
            owner.printer.lookup_object('pause_resume').send_pause_command()
            owner.gcode.respond_info("SA: PAUSED — " + msg)
            owner.gcode.run_script("PAUSE\nM400")
        except Exception:
            logging.exception("Autoloader: flow watch could not pause")
        owner.show_dialog(*dialog)

    @classmethod
    def lower_level(cls, level):
        """One step less sensitive, stopping at Low."""
        return {'high': 'normal', 'normal': 'low'}.get(level, level)

    def get_status(self):
        n = self.owner.num_paths
        return {'flow_ratio': list(self.ratios), 'flow_alert': self.alert,
                'flow_gap': list(self.gaps), 'flow_gap_worst': list(self.worst),
                'flow_sensitivity': [self.level(p) for p in range(n)],
                # [stall mm, warn, pause] per tool, None when Off: what the
                # level means, so no UI works it out for itself.
                'flow_limits': [list(l) if l else None
                                for l in (self.limits(p) for p in range(n))]}

# ══════════════════════════════════════════════════════════════════════════════
# Autoloader
# ══════════════════════════════════════════════════════════════════════════════


class MaterialCheck:
    """At print start, check the file's per-tool materials against what each
    path holds, before a line of the file runs, so nothing heats.

    On a mismatch, or a used tool whose path holds nothing, the print PAUSES
    before its first line with the reason on every screen. The operator swaps
    the filament and resumes the same job, or resumes at once to print as it
    is, so no command to skip the check is needed.

    SDCARD_PRINT_FILE is wrapped, since every way of starting a print uses it
    (Mainsail, KlipperScreen, Moonraker's queue). That needs no edit to
    anyone's PRINT_START, and a pause there leaves nothing heating.

    The resume needs one thing a mid-print pause does not. PAUSE saves the
    toolhead position and RESUME drives back to it, but before line 1 that
    position is wherever the toolhead stood: 0,0,0 and not homed on a freshly
    restarted printer. A load in the pause homes the printer, so RESUME would
    drive the nozzle to X0 Y0 Z0. So pause_resume's own RESUME is wrapped, and
    after a pause from here the saved position becomes the current one:
    nothing has printed, and the file's start gcode positions everything.

    Only the file's ends are read: a print can be several MB, and reading it
    all in Klipper's process risks "Timer too close". BambuStudio writes
    `; filament: 1,2` (the slots used, 1-based) in its header and
    `; filament_type = PLA;ASA;...` near the top of its config block;
    PrusaSlicer and Orca write the type and `; filament used [mm] = a, b` at
    the end. No list found means not checked, and it says so.

    Materials match by family, the leading letters: PLA, PLA+ and PLA Matte
    are one family, ASA and ABS are two. `material_check`: pause (the
    default), warn (print, with a console warning), or off.
    """

    HEAD = 512 * 1024
    TAIL = 256 * 1024
    # Seconds between the pause and the dialog. KlipperScreen answers a print
    # going ready -> paused by switching to its print screen with remove_all,
    # which removes every open dialog; that switch is done within about 0.6s.
    SHOW_DELAY = 2.0

    def __init__(self, owner):
        self.owner = owner
        # True from a pause made here until the print resumes or ends.
        self.start_pause = False
        self._orig = None

    def install(self):
        gcode = self.owner.gcode
        if self.owner.material_check == 'off' or self._orig is not None:
            return
        orig = gcode.register_command('SDCARD_PRINT_FILE', None)
        if orig is None:
            return
        self._orig = orig

        def wrapped(gcmd, orig=orig):
            bad = self.check(gcmd)
            orig(gcmd)
            if bad:
                self.pause_at_start(gcmd, *bad)
        gcode.register_command(
            'SDCARD_PRINT_FILE', wrapped,
            desc="Loads a SD file and starts the print. May include files in "
                 "subdirectories. (Autoloader: checks the file's materials "
                 "against the loaded paths first.)")
        self._wrap_resume()

    def _resume_name(self):
        """The name pause_resume's own RESUME now answers to. A RESUME macro
        renames it with rename_existing (RESUME_BASE in Mainsail's config),
        and a macro of that name could rename it again, so the chain is
        followed."""
        printer = self.owner.printer
        name, seen = 'RESUME', set()
        while name not in seen:
            seen.add(name)
            mac = (printer.lookup_object('gcode_macro %s' % name, None)
                   or printer.lookup_object('gcode_macro %s' % name.lower(),
                                            None))
            ren = getattr(mac, 'rename_existing', None) if mac else None
            if not ren:
                return name
            name = ren.strip().upper()
        return None

    def _wrap_resume(self):
        """See the class docstring: RESUME after a pause made here must not
        drive back to a position saved before anything was homed. Wrapped at
        pause_resume's own command, not the RESUME macro, because the macro
        may re-detect the tool first, which changes the position the restore
        is measured in."""
        gcode = self.owner.gcode
        name = self._resume_name()
        orig = gcode.register_command(name, None) if name else None
        if orig is None:
            logging.warning("Autoloader: pause_resume's RESUME not found; a "
                            "resume after a material-check pause will drive "
                            "back to where the print was paused")
            return

        def resumed(gcmd, orig=orig):
            self._before_resume()
            orig(gcmd)
        gcode.register_command(name, resumed)

    def _before_resume(self):
        if not self.start_pause:
            return
        self.start_pause = False
        try:
            gm = self.owner.printer.lookup_object('gcode_move')
            state = gm.saved_states.get('PAUSE_STATE')
            if state is None:
                return
            gm.reset_last_position()
            state['last_position'][:3] = list(gm.last_position[:3])
        except Exception:
            logging.exception("Autoloader: could not clear the resume move "
                              "after a material-check pause")

    def pause_at_start(self, gcmd, bad, wants):
        """Pause before the file's first line and say why on every screen.

        As the runout helper does it: tell pause_resume first, which stops
        the file before it can run a line (it waits for the command in hand,
        this one), then the printer's own PAUSE. Its park needs a homed
        printer and its retract a hot nozzle; it skips both otherwise, so at
        line 1 it parks nothing and only marks the job paused."""
        owner = self.owner
        try:
            owner.printer.lookup_object('pause_resume').send_pause_command()
            owner.gcode.run_script_from_command("PAUSE")
        except Exception:
            logging.exception("Autoloader: material check could not pause")
        self.start_pause = owner.sequences._print_paused()
        detail = ["%s." % b for b in bad]
        todo = "; ".join(wants)
        todo = todo[:1].upper() + todo[1:]
        gcmd.respond_info(
            "SA: PAUSED before the print's first line — material check: %s. "
            "%s, then RESUME, or RESUME now to print as it is, or "
            "CANCEL_PRINT." % ("; ".join(bad), todo))
        # CANCEL here and not in the flow watch's dialogs: nothing has printed
        # yet, so a mis-tap costs nothing. Mid-print, beside RESUME, it would
        # end hours of work in one tap -- a prompt button asks no questions.
        dialog = ("Print paused: material check", detail,
                  "%s, then RESUME. Or RESUME now to print as it is." % todo,
                  [("RESUME", "RESUME", "primary"),
                   ("CANCEL", "CANCEL_PRINT", "error")])

        # Later, not now: see SHOW_DELAY. Skipped if the pause is already
        # over (a quick RESUME or cancel clears start_pause).
        def show(eventtime, d=dialog):
            if self.start_pause and owner.sequences._print_paused():
                owner.show_dialog(*d)
        owner.reactor.register_callback(
            show, owner.reactor.monotonic() + self.SHOW_DELAY)

    @staticmethod
    def family(name):
        m = re.match(r'[A-Z]+', (name or '').strip().upper())
        return m.group(0) if m else ''

    def _read_ends(self, path):
        with open(path, 'rb') as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(0)
            head = f.read(min(size, self.HEAD))
            tail = b''
            if size > self.HEAD:
                f.seek(max(self.HEAD, size - self.TAIL))
                tail = f.read()
        return (head + b'\n' + tail).decode('utf-8', 'replace')

    def parse(self, text):
        """(types per slot, used slots 0-based or None)."""
        types, used = None, None
        m = re.search(r'^;\s*filament_type\s*=\s*(.+)$', text, re.M)
        if m:
            types = [t.strip().strip('"') for t in m.group(1).split(';')]
        m = re.search(r'^;\s*filament:\s*([\d,\s]+)$', text, re.M)
        if m:
            used = sorted(set(int(x) - 1 for x in re.findall(r'\d+', m.group(1))
                              if int(x) > 0))
        else:
            m = re.search(r'^;\s*filament used \[mm\]\s*=\s*(.+)$', text, re.M)
            if m:
                vals = []
                for v in m.group(1).split(','):
                    try:
                        vals.append(float(v))
                    except ValueError:
                        vals.append(0.)
                used = [i for i, v in enumerate(vals) if v > 0.]
        if used is None:
            m = re.search(r'^PRINT_START\b.*?\bTOOL=(\d+)', text, re.M)
            if m:
                used = [int(m.group(1))]
        return types, used

    def _path_for_tool(self, tool):
        owner = self.owner
        name = 'extruder' if tool == 0 else 'extruder%d' % tool
        try:
            t = owner.printer.lookup_object('tool T%d' % tool)
            name = t.extruder_name if hasattr(t, 'extruder_name') else \
                getattr(t, 'extruder', name) or name
        except Exception:
            pass
        if isinstance(name, str) and name in owner._extruder_names:
            return owner._extruder_names.index(name)
        return tool if tool < owner.num_paths else None

    def problems(self, types, used):
        """[(what is wrong, what to do about it)] per used tool."""
        owner = self.owner
        out = []
        for t in used:
            if t >= len(types):
                continue
            want = types[t]
            p = self._path_for_tool(t)
            if p is None:
                continue
            have = owner.path_materials[p] or ''
            state = owner.path_states[p]
            if state not in (owner.STATE_LOADED, owner.STATE_LOW):
                out.append(("T%d: the print asks for %s and path %d is not "
                            "loaded (%s)" % (t, want, p, state),
                            "load %s on T%d" % (want, t)))
            elif not have:
                out.append(("T%d: the print asks for %s and path %d's "
                            "material is not set" % (t, want, p),
                            "set T%d's material (%s)" % (t, want)))
            elif self.family(want) != self.family(have):
                out.append(("T%d: the print asks for %s and %s is loaded"
                            % (t, want, have),
                            "swap T%d to %s" % (t, want)))
        return out

    def check(self, gcmd):
        """None when the print may simply start; otherwise (problems,
        actions) for pause_at_start. `warn` reports and returns None."""
        owner = self.owner
        if owner.material_check == 'off':
            return None
        try:
            sd = owner.printer.lookup_object('virtual_sdcard')
            fname = gcmd.get('FILENAME', '').strip()
            if fname.startswith('/'):
                fname = fname[1:]
            path = os.path.join(sd.sdcard_dirname, fname)
            types, used = self.parse(self._read_ends(path))
        except Exception:
            logging.exception("Autoloader: material check could not read "
                              "the file -- the print goes ahead")
            return None
        if not types or not used:
            gcmd.respond_info("SA: This file has no per-tool material list, "
                              "so its materials were not checked.")
            return None
        found = self.problems(types, used)
        if not found:
            gcmd.respond_info(
                "SA: Materials match: %s." % ", ".join(
                    "T%d %s" % (t, types[t]) for t in used if t < len(types)))
            return None
        bad = [b for b, _w in found]
        if owner.material_check == 'warn':
            gcmd.respond_info("SA: WARNING — material check: %s. Printing "
                              "anyway (material_check: warn)." % "; ".join(bad))
            return None
        return bad, [w for _b, w in found]

class Autoloader:
    # The settings SA_SET_CONFIG (the touchscreen's CONFIG page) may change,
    # with their limits. Each is a plain [autoloader] option. Values that a
    # calibration measures are not here: the calibration saves them itself,
    # in variables.cfg, which would override anything written to user.cfg.
    SETTABLE = {
        'feed_speed':          (1.0, 300.0),
        'selector_speed':      (1.0, 500.0),
        'purge_length':        (0.0, 500.0),
        'engage_max_distance': (5.0, 500.0),
        'load_temperature':    (150.0, 350.0),
        'tip_form_temp':       (150.0, 350.0),
    }

    # Hard floor for SA_FORM_TIP's min_extrude_temp override. Below roughly
    # this the extruder strips the filament rather than moving it.
    TIP_FORM_TEMP_FLOOR = 150.0

    # Every tip_form_* value that may carry a per-material variant, longest
    # name first. The order matters: a base that is a prefix of another (say a
    # future 'cool' beside 'cool_speed_in') must not claim the longer one's
    # options and read the rest of the name as a material -- silently wrong
    # rather than an error.
    TIP_FORM_BASES = tuple(sorted((
        'temp', 'push_length', 'push_speed',
        'retract_speed', 'slow_speed', 'dwell',
        'sever_dist', 'cooling_pos', 'cooling_len', 'cooling_moves',
        'cool_speed_in', 'cool_speed_out', 'purge_len', 'purge_temp',
        'purge_speed', 'dip_len', 'dip_speed', 'dip_pause',
    ), key=len, reverse=True))

    # SA_FORM_TIP / SA_TIP_CYCLE inline override -> tip_form_* name. One map
    # for both, so a value that can be tried with one can be tried with the
    # other.
    TIP_ARGMAP = {
        'TEMP'       : 'temp',
        'PUSH'       : 'push_length',
        'PUSH_SPEED' : 'push_speed',
        'PURGE'      : 'purge_len',
        'PURGE_TEMP' : 'purge_temp',
        'PURGE_SPEED': 'purge_speed',
        'SEVER'      : 'sever_dist',
        'SEVER_SPEED': 'retract_speed',
        'EASE'       : 'slow_speed',
        'COOL_POS'   : 'cooling_pos',
        'COOL_LEN'   : 'cooling_len',
        'COOL_MOVES' : 'cooling_moves',
        'COOL_IN'    : 'cool_speed_in',
        'COOL_OUT'   : 'cool_speed_out',
        'DWELL'      : 'dwell',
        'DIP'        : 'dip_len',
        'DIP_SPEED'  : 'dip_speed',
        'DIP_PAUSE'  : 'dip_pause',
    }


    # Options a release stopped reading. They stay valid for one release, with
    # Klipper's deprecation warning, then go.
    RETIRED_OPTIONS = (
        'tube_length', 'slip_tolerance', 'selector_stall_threshold',
        'selector_stall_current', 'selector_stall_speed',
    )

    # ── Path states ───────────────────────────────────────────────────────────
    STATE_UNKNOWN = 'unknown'
    STATE_EMPTY   = 'empty'
    STATE_PARTIAL = 'partial'
    STATE_LOADED  = 'loaded'
    # The roll ended while the path was loaded. Not empty: the tube still
    # holds a Bowden's length of filament the print is consuming. The profile
    # is kept, because it is the only record of what is in the head and the
    # reload needs it to pick a temperature.
    STATE_LOW     = 'low' 

    def __init__(self, config):
        self.printer = config.get_printer()
        self.gcode   = self.printer.lookup_object('gcode')
        self.reactor = self.printer.get_reactor()

        # ── Shared motion hardware names ──────────────────────────────────────
        self.drive_stepper_name    = config.get('drive_stepper')
        self.selector_stepper_name = config.get('selector_stepper')
        self.servo_name            = config.get('servo')

        # ── Servo angles ──────────────────────────────────────────────────────
        # Defaults match the shipped parameters.cfg. Swapped, the drive gear
        # would grip when it is meant to release.
        self.servo_engaged_angle    = config.getfloat('servo_engaged_angle',    160.0)
        self.servo_disengaged_angle = config.getfloat('servo_disengaged_angle', 10.0)

        # The servo's own maximum, read from the [servo] section rather than
        # assumed to be 180 -- mirroring an angle for a reversed servo has to
        # land inside the range the servo actually accepts.
        self.servo_max_angle = 180.0
        try:
            sc = config.getsection(self.servo_name)
            self.servo_max_angle = sc.getfloat('maximum_servo_angle', 180.0)
        except Exception:
            logging.info("Autoloader: could not read maximum_servo_angle; "
                         "assuming 180")

        # ── Path count ────────────────────────────────────────────────────────
        self.num_paths = config.getint('num_paths', 6)
        if not 1 <= self.num_paths <= 32:
            raise config.error("num_paths must be between 1 and 32")

        # ── Per-path config ───────────────────────────────────────────────────
        self._encoder_names         = []
        # Which paths have had their sensors proved by hand. Not derived from
        # anything -- a sensor reading CLEAR is indistinguishable from one that
        # is not wired, which is exactly what the test exists to tell apart.
        self._endstop_ok            = False
        self._entry_sensor_ok       = []
        self._toolhead_sensor_ok    = []
        self._entry_sensor_names    = []
        self._toolhead_sensor_names = []
        self._extruder_sensor_names = []
        self._selector_positions    = []
        self._extruder_names        = []
        self._bowden_lengths        = []

        for i in range(self.num_paths):
            self._encoder_names.append(
                config.get('encoder_%d' % i, 'sa_encoder %d' % i))

            self._entry_sensor_ok.append(False)
            self._toolhead_sensor_ok.append(False)
            self._entry_sensor_names.append(
                config.get('entry_sensor_%d' % i, None))

            self._toolhead_sensor_names.append(
                config.get('toolhead_sensor_%d' % i, None))

            self._extruder_sensor_names.append(
                config.get('extruder_sensor_%d' % i, None))

            self._selector_positions.append(
                config.getfloat('selector_position_%d' % i, float(i) * 21.0))

            default_ext = 'extruder' if i == 0 else 'extruder%d' % i
            self._extruder_names.append(
                config.get('extruder_%d' % i, default_ext))

            self._bowden_lengths.append(
                config.getfloat('bowden_length_%d' % i, 800.0))

        # Settings that no longer do anything. Read so an older config still
        # starts, and reported as deprecated so the user can delete them.
        for opt in (self.RETIRED_OPTIONS
                    + tuple(config.get_prefix_options('tip_form_heatbreak_'))):
            config.get(opt, None)
            config.deprecate(opt)

        # ── Motion parameters ─────────────────────────────────────────────────
        self.nozzle_distance        = config.getfloat('nozzle_distance',          50.0)
        self.purge_length            = config.getfloat('purge_length',             30.0)
        self.load_temperature        = config.getfloat('load_temperature',        200.0)
        self.engage_max_distance     = config.getfloat('engage_max_distance',      60.0)
        self.feed_speed              = config.getfloat('feed_speed',               50.0)
        # Live drive speed in mm/s, written by SAMotion on every drive
        # command. Not a config value -- it is a reading, and it expires at
        # _drive_speed_until (reactor time) so a finished move stops being
        # reported. See SAMotion.note_drive_speed.
        self.drive_speed             = 0.0
        self._drive_speed_until      = 0.0
        self.feed_step_size          = config.getfloat('feed_step_size',           10.0)
        self.selector_speed          = config.getfloat('selector_speed',          200.0)
        self.sensor_delay            = config.getfloat('sensor_polling_delay',      0.2)
        self.servo_move_delay        = config.getfloat('servo_move_delay',          0.3)
        self.stepper_timeout         = config.getfloat('stepper_timeout',         120.0)
        # Seconds the entry sensor must read clear before a loaded path is
        # marked empty, to filter flicker from vibration or cable noise.
        # Filament appearing at the sensor is acted on at once.
        self.runout_timeout_seconds  = config.getfloat('runout_timeout',           10.0,
                                                       minval=0.5, maxval=120.0)
        self.material_select_timeout = config.getfloat('material_select_timeout', 60.0,
                                                       minval=0.)
        # Flow watch (FlowWatch below): during a print, each mounted tool's
        # encoder against how far its extruder was told to feed.
        self.flow_watch_window = config.getfloat('flow_watch_window', 20.0,
                                                 minval=10.)
        self.flow_watch_stall  = config.getfloat('flow_watch_stall', 8.0,
                                                 minval=0.)
        self.flow_watch_warn   = config.getfloat('flow_watch_warn', 0.80,
                                                 minval=0., maxval=1.)
        self.flow_watch_pause  = config.getfloat('flow_watch_pause', 0.50,
                                                 minval=0., maxval=1.)
        # Material check (MaterialCheck below): at print start, the file's
        # per-tool materials against what each path holds.
        self.material_check = config.getchoice(
            'material_check', {'pause': 'pause', 'warn': 'warn', 'off': 'off'},
            'pause')
        self.selector_max_travel     = config.getfloat('selector_max_travel',     200.0)
        self.selector_homing_speed   = config.getfloat('selector_homing_speed',    50.0)
        self.selector_homing_backoff = config.getfloat('selector_homing_backoff',   5.0)
        # Used by SA_CALIBRATE_SELECTOR:
        # selector_cal_current: reduced current for the one-time sweep into the
        #   far wall. A brief grind there is acceptable; the measurement comes
        #   from homing back, not from detecting the stop.
        # selector_end_offset: mm held back from total travel before dividing
        #   it between paths. 0 uses the full measured travel.
        # path_width: expected spacing, informational only: the routine
        #   reports calculated vs configured so a mechanical error is obvious.
        #   0 disables that note.
        #
        # Motor direction is a sign applied to every move rather than a `!` on
        # dir_pin, so "it went the wrong way" can be fixed from the calibration
        # guide and take effect on the next move, with no config edit or
        # restart. It is persisted in variables.cfg, so it survives an update
        # that regenerates hardware.cfg.
        self.drive_dir_invert    = config.getboolean('drive_dir_invert',    False)
        self.selector_dir_invert = config.getboolean('selector_dir_invert', False)

        self.selector_cal_current    = config.getfloat('selector_cal_current',  0.4)
        self.selector_end_offset     = config.getfloat('selector_end_offset',   0.0)
        self.path_width              = config.getfloat('path_width',            0.0)
        self.encoder_to_gear_distance    = config.getfloat('encoder_to_gear_distance',  20.0)

        # Toolhead geometry per path, measured by SA_CALIBRATE_TOOLHEAD.
        # 0.0 means never measured, and the global nozzle_to_sensor_dist,
        # fill_nozzle_length or nozzle_distance is used instead. Per path,
        # like bowden_length_N, because a toolhead can differ from its
        # neighbor.
        self._sensor_to_toolhead = [0.0] * self.num_paths  # ext sensor -> th sensor
        self._toolhead_to_nozzle = [0.0] * self.num_paths  # th sensor  -> melt
        self._sensor_to_gear     = [0.0] * self.num_paths  # ext sensor -> gear nip
        self.sensor_retry_dist           = config.getfloat('sensor_retry_dist',          20.0)

        # ── Park positions ────────────────────────────────────────────────────
        self.load_park_x           = config.getfloat('load_park_x',           175.0)
        self.load_park_y           = config.getfloat('load_park_y',            10.0)
        self.load_park_z           = config.getfloat('load_park_z',            50.0)
        self.load_print_park_x     = config.getfloat('load_print_park_x',      10.0)
        self.load_print_park_y     = config.getfloat('load_print_park_y',      10.0)
        self.cooling_pad_enabled   = config.getboolean('cooling_pad_enabled',  True)
        self.clean_nozzle_enabled  = config.getboolean('clean_nozzle_enabled', True)

        # ── Load / extrusion params ───────────────────────────────────────────
        self.fill_nozzle_length    = config.getfloat('fill_nozzle_length',     50.0)
        self.max_volumetric_flow   = config.getfloat('max_volumetric_flow',     5.0)
        self.wiggle_distance       = config.getfloat('wiggle_distance',         5.0)
        self.nozzle_to_sensor_dist = config.getfloat('nozzle_to_sensor_dist',  50.0)

        # ── Tip forming ───────────────────────────────────────────────────────
        self.tip_form_temp           = config.getfloat('tip_form_temp',           185.0)
        self.tip_form_push_length    = config.getfloat('tip_form_push_length',      8.0)
        self.tip_form_push_speed     = config.getfloat('tip_form_push_speed',      25.0)
        # Purge instead of ram. A ram at push_speed pressurizes the melt with
        # material that cannot leave through the nozzle; a purge at the melt
        # rate pushes the same fresh filament in and lets it out. Off by
        # default: in testing it did not beat the ram.
        self.tip_form_purge_len      = config.getfloat('tip_form_purge_len',        0.0)
        self.tip_form_purge_temp     = config.getfloat('tip_form_purge_temp',     200.0)
        # The tip purge's own rate, mm/s, never above the melt-flow ceiling
        # recovery uses. That ceiling can make the extruder skip, and the
        # purge is for fresh material, not throughput, so it defaults to half.
        self.tip_form_purge_speed    = config.getfloat('tip_form_purge_speed',      1.5,
                                                       above=0.)
        self.tip_form_retract_speed  = config.getfloat('tip_form_retract_speed',   70.0)
        self.tip_form_slow_speed     = config.getfloat('tip_form_slow_speed',      15.0)
        self.tip_form_dwell          = config.getfloat('tip_form_dwell',            0.5)

        # Tip forming, second stage onward. Named after the Happy Hare / ERCF
        # scheme because that is the vocabulary the technique is documented in:
        # sever the melt with one fast pull, ease back to the cooling zone, then
        # oscillate there while the plastic stiffens. The oscillation is what
        # actually shapes the tip -- without it a hot pull just necks and balls.
        self.tip_form_sever_dist     = config.getfloat('tip_form_sever_dist',      38.0)
        self.tip_form_cooling_pos    = config.getfloat('tip_form_cooling_pos',     35.0)
        self.tip_form_cooling_len    = config.getfloat('tip_form_cooling_len',     10.0)
        self.tip_form_cooling_moves  = config.getint('tip_form_cooling_moves',        2)
        self.tip_form_cool_speed_in  = config.getfloat('tip_form_cool_speed_in',   10.0)
        self.tip_form_cool_speed_out = config.getfloat('tip_form_cool_speed_out',  50.0)
        # Skinny dip: after the cooling moves, push the tip back toward the
        # melt for a moment and pull it out fast, so the heat takes off the
        # string a stretchy plastic such as ASA leaves. 0 = off.
        self.tip_form_dip_len        = config.getfloat('tip_form_dip_len',          0.0,
                                                       minval=0.)
        self.tip_form_dip_speed      = config.getfloat('tip_form_dip_speed',       30.0,
                                                       above=0.)
        self.tip_form_dip_pause      = config.getfloat('tip_form_dip_pause',        0.0,
                                                       minval=0.)
        # Retired: cold shear (see sa_sequences.py, the sever stage). An
        # option nothing reads is a startup error, so each one a config still
        # sets is read here, reported as deprecated (Mainsail shows it) and
        # otherwise ignored. Prefix matching catches the per-material rows
        # (tip_form_shear_temp_pla and friends) as well.
        _retired = (config.get_prefix_options('tip_form_shear')
                    + config.get_prefix_options('tip_form_hot_shear'))
        for _opt in _retired:
            config.get(_opt)
            if hasattr(config, 'deprecate'):
                config.deprecate(_opt)
        if _retired:
            logging.warning("Autoloader: shear mode was removed; ignoring %s",
                            ", ".join(sorted(_retired)))

        # Per-material tip forming. Any tip_form_<name> may be given a
        # <MATERIAL> variant -- tip_form_temp_asa, tip_form_cooling_pos_petg --
        # and the loaded profile's own material string selects it. The values
        # above stay the fallback.
        self.tip_form_by_material = self._parse_tip_form_materials(config)
        if self.tip_form_by_material:
            logging.info("Autoloader: per-material tip values for %s",
                         ", ".join(sorted(self.tip_form_by_material)))

        # ── Parking sequence ──────────────────────────────────────────────────
        # Common: where the filament tip ends up + the speed of the final move.
        self.park_offset                 = config.getfloat('park_offset',                  5.0)
        self.park_offset_speed           = config.getfloat('park_offset_speed',           20.0)

        # Load-path (called on fresh insert and during load Branch C).
        # Step 1 — initial feed forward to engage drive gear and push past encoder.
        self.park_load_initial_extra     = config.getfloat('park_load_initial_extra',     20.0)
        self.park_load_initial_speed     = config.getfloat('park_load_initial_speed',     20.0)
        # Step 2 — retract until encoder is quiet (filament cleared encoder).
        self.park_load_retract_chunk     = config.getfloat('park_load_retract_chunk',      5.0)
        self.park_load_retract_speed     = config.getfloat('park_load_retract_speed',     25.0)
        self.park_load_retract_pause     = config.getfloat('park_load_retract_pause',      0.15)
        self.park_load_retract_max       = config.getfloat('park_load_retract_max',      300.0)
        # Step 3 — Pass 1 (and Step 5 — Pass 2): feed forward to find encoder.
        self.park_load_find_chunk        = config.getfloat('park_load_find_chunk',         5.0)
        self.park_load_find_speed        = config.getfloat('park_load_find_speed',        15.0)
        self.park_load_find_pause        = config.getfloat('park_load_find_pause',         0.10)
        self.park_load_find_max          = config.getfloat('park_load_find_max',         200.0)
        # Step 4 — back-off retract before Pass 2.
        self.park_load_backoff_extra     = config.getfloat('park_load_backoff_extra',      6.0)
        # Step 6 — final retract uses park_offset and park_offset_speed (above).

        # Unload-path (called after long Bowden blast retract).
        # Phase 1 — retract while encoder shows motion (debounced).
        self.park_unload_chunk           = config.getfloat('park_unload_chunk',           10.0)
        self.park_unload_speed           = config.getfloat('park_unload_speed',           25.0)
        self.park_unload_pause           = config.getfloat('park_unload_pause',            0.20)
        self.park_unload_quiet_iters     = config.getint  ('park_unload_quiet_iters',      2)
        self.park_unload_max             = config.getfloat('park_unload_max',            800.0)
        # Phase 2 — feed forward to re-find the tip.
        self.park_unload_find_chunk      = config.getfloat('park_unload_find_chunk',       2.0)
        self.park_unload_find_speed      = config.getfloat('park_unload_find_speed',      15.0)
        self.park_unload_find_pause      = config.getfloat('park_unload_find_pause',       0.10)
        self.park_unload_find_max        = config.getfloat('park_unload_find_max',       120.0)
        # Phase 3 — final retract uses park_offset and park_offset_speed (above).

        # ── Runtime state ─────────────────────────────────────────────────────
        self.current_path      = -1
        self._servo_is_engaged = False
        self.path_states       = [self.STATE_UNKNOWN] * self.num_paths

        # ── Per-path material/color profiles (restored from save_variables) ────
        self.path_materials     = [''] * self.num_paths
        self.path_brands        = [''] * self.num_paths
        self.path_product_lines = [''] * self.num_paths
        self.path_color_names   = [''] * self.num_paths
        self.path_color_hexes   = [''] * self.num_paths
        self.path_color_types   = ['single'] * self.num_paths
        self.path_color_hex2s   = [''] * self.num_paths
        self.path_color_hex3s   = [''] * self.num_paths
        self.path_load_temps    = [self.load_temperature]       * self.num_paths
        self.path_purge_speeds  = [5.0]                         * self.num_paths
        self.path_purge_lengths = [self.purge_length]           * self.num_paths

        # Previous entry-sensor reading per path, for edge detection.
        # None means "no baseline yet" -- the next reading establishes one
        # without being treated as an event.
        self._entry_prev = [None] * self.num_paths

        # Profiles a wipe removed, kept so the removal is recoverable.
        self._stashed_profiles = {}
        self._stash_announced  = set()
        self._stash_ask_after  = 0.
        # [path, count]: SA_PICK_MATERIAL asks every UI to open that path's
        # material list. The count changes on each request, so a UI acts on
        # the change and not on the value.
        self._material_pick    = [-1, 0]
        # Set by sa_sequences while it holds the nozzle light white, and while
        # a recovery unloads without its what-next dialog.
        self._worklight_path = None
        self._suppress_unload_prompt = False

        # Paths whose state came back from variables.cfg, as opposed to being
        # guessed from the sensors. Only these are reconciled at boot.
        self._saved_state_paths = set()
        # 'unknown' paths already told what to run, so it is said once.
        self._unknown_announced = set()

        # A position read back from save_variables is where the carriage was
        # last believed to be, not where the endstop says it is.
        self._selector_position_restored = False
        self._cal_state        = None
        # Set True by sa_motion once the selector homes. Initialized here
        # because every calibration reads it before homing, and an
        # AttributeError out of a gcode handler shuts Klipper down.
        self._selector_homed   = False
        # Paths with a load/unload in flight. The state monitor leaves
        # these alone -- see SASequences.do_load.
        self._op_paths         = set()
        # Set while a load is a STEP of something larger (SA_FORM_TIP),
        # so its "what next?" dialog does not appear mid-sequence and
        # read as though the sequence had finished.
        self._suppress_load_prompt = False
        # Paths waiting for an auto-park, and whether the drainer is
        # already running. See _queue_park.
        self._park_queue       = []
        self._park_active      = False
        self._cal_data         = {}
        self._cal_prompt       = ''
        # Which calibration guide page the operator is on, held here rather
        # than in each UI so the touchscreen and Mainsail show the same one.
        # Not persisted: an open guide is a thing someone is doing right now,
        # and restoring one after a restart would be reopening a window nobody
        # asked for.
        self._guide_open       = False
        self._guide_step       = 1
        # Show guide pages as dialogs (SA_GUIDE DIALOG=1), for a UI with no
        # guide panel. Lasts until the guide is closed.
        self._guide_dialog     = False

        # ── Subsystems ────────────────────────────────────────────────────────
        self.motion      = SAMotion(self)
        self.sequences   = SASequences(self)
        self.calibration = SACalibration(self)

        # ── Extruder sensors as drive endstops ────────────────────────────────
        self._ext_endstops = [None] * self.num_paths
        self._setup_sensor_endstops(config)
        self.printer.register_event_handler(
            'klippy:mcu_identify', self._attach_sensor_endstops)

        # ── Startup ───────────────────────────────────────────────────────────
        self._register_commands()
        self.material_checker = MaterialCheck(self)
        # A dialog shown while a print was paused, still up (show_dialog).
        self._pause_dialog_open = False
        self.printer.register_event_handler('klippy:ready', self._on_ready)
        logging.info("Autoloader: initialized — %d paths", self.num_paths)

    # ══════════════════════════════════════════════════════════════════════════
    # Klipper lifecycle
    # ══════════════════════════════════════════════════════════════════════════

    def _on_ready(self):
        try:
            self.material_checker.install()
        except Exception:
            logging.exception("Autoloader: material check not installed")
        # Close any calibration dialog left over from before the restart.
        # _cal_state is cleared on startup, so a surviving prompt has buttons
        # that do nothing, yet still looks live. The prompt protocol has no
        # "is one open?" query and prompt_end on nothing is harmless, so this
        # is unconditional. Delayed, because klippy:ready fires before
        # Moonraker has reattached, and an immediate prompt_end reaches nobody.
        self.reactor.register_callback(
            self._clear_stale_prompt, self.reactor.monotonic() + 3.0)
        self._stash_ask_after = self.reactor.monotonic() + self.STARTUP_ASK

        self.reactor.register_callback(self._init_hardware)

    def _clear_stale_prompt(self, eventtime):
        try:
            self.gcode.respond_raw("// action:prompt_end")
            logging.info("Autoloader: cleared any stale calibration dialog")
        except Exception:
            logging.exception("Autoloader: could not clear a stale UI prompt")

    def _init_hardware(self, eventtime):
        self.motion.on_ready()
        self._restore_material_profiles()
        # Paths with no saved state get one inferred from the sensors, and
        # persisted so later boots use it rather than guessing again.
        self._initialize_states_from_sensors()
        # Start the runout monitor: it reconciles path_states with the entry
        # sensors, debounced so a brief flicker does not mark a path empty.
        self._start_state_monitor()

        # Push restored colors to the toolhead LEDs now. _SA_LEDS_STARTUP in
        # leds_core.cfg stays as a fallback for when the LED macros are not
        # loaded yet; normally this wins, so the heads are not blank for 5s
        # after every restart.
        try:
            self.gcode.run_script_from_command("_SA_LEDS_INIT_ALL")
        except Exception:
            logging.info(
                "SA: immediate LED init skipped (will retry via "
                "[delayed_gcode] _SA_LEDS_STARTUP); reason: %s",
                __import__('traceback').format_exc().splitlines()[-1])

    # ══════════════════════════════════════════════════════════════════════════
    # State-from-sensor inference + runout monitor
    # ══════════════════════════════════════════════════════════════════════════

    def _initialize_states_from_sensors(self):
        """For paths with no `sa_state_<N>` saved, infer a state from the
        sensors and persist it.

        A saved state is kept, since a sensor can disagree momentarily,
        except a 'partial' the sensors contradict, which becomes 'unknown'.
        A saved 'unknown' is never re-guessed: it is what an interrupted
        operation leaves behind (see SASequences._run_op).

        Only the toolhead sensor can say filament reached the nozzle, so it
        alone justifies 'loaded'. Filament at the entry with nothing past it
        is 'partial'. Nothing anywhere is 'empty'.

        Persisted in ONE write after the loop: each SAVE_VARIABLE rewrites
        variables.cfg synchronously, and a run of them at startup can cause
        "Timer too close".
        """
        updates = {}
        for i in range(self.num_paths):
            try:
                at_entry    = self._entry_sensor_active(i)
                at_extruder = self._extruder_sensor_active(i)
                at_toolhead = self._toolhead_sensor_active(i)
            except Exception:
                continue
            if i in self._saved_state_paths:
                # A saved state is trusted, except one the sensors disprove
                # outright: 'partial' means parked at the gate, with nothing
                # at the extruder or toolhead. A load reads 'partial' as "at
                # the datum, blast the whole Bowden from here".
                if (self.path_states[i] == self.STATE_PARTIAL
                        and (at_extruder or at_toolhead)):
                    self.path_states[i] = self.STATE_UNKNOWN
                    updates['sa_state_%d' % i] = str(self.STATE_UNKNOWN)
                    logging.info(
                        "Autoloader: path %d saved as partial but the %s "
                        "sensor reads filament -- position unknown", i,
                        "toolhead" if at_toolhead else "extruder")
                # A saved 'unknown' stays unknown. Guessing it from the
                # sensors would make an interrupted load 'partial' again.
                continue
            if at_toolhead:
                new_state = self.STATE_LOADED
            elif at_entry:
                new_state = self.STATE_PARTIAL
            else:
                new_state = self.STATE_EMPTY
            self.path_states[i] = new_state
            # str, as the SAVE_VARIABLE form stored it (VALUE="'%s'").
            updates['sa_state_%d' % i] = str(new_state)
            logging.info("Autoloader: path %d state inferred from "
                         "sensors (entry=%s toolhead=%s): %s",
                         i, at_entry, at_toolhead, new_state)
        if updates:
            self._persist_variables(updates)

    def _start_state_monitor(self):
        """Start the 1Hz timer that reconciles path_states with the entry
        sensors. Filament arriving is acted on at once; filament leaving is
        debounced for `runout_timeout_seconds` so a brief flicker does not
        mark a path empty.
        """
        # eventtime of the last "filament present" reading per path.
        # Used as the debounce reference point.
        self._sensor_last_active_time = {}
        # path -> eventtime a profile was first seen on a sensor-clear
        # path, i.e. when the material_select_timeout clock started.
        self._profile_pending_since = {}
        now = self.reactor.monotonic()
        # Seed every path, not just the ones reading present. The runout
        # check falls back to this value, and a fallback of
        # `eventtime - runout_timeout_seconds` is instantly satisfied on
        # the first tick -- emptying a path that had merely not been seen
        # yet. Starting the clock at boot gives one full debounce window
        # before anything can be declared a runout.
        for i in range(self.num_paths):
            self._sensor_last_active_time[i] = now
        self.flow_watch = FlowWatch(self)
        self._state_monitor_timer = self.reactor.register_timer(
            self._state_monitor_tick, now + 2.0)

    def _state_monitor_tick(self, eventtime):
        try:
            # What a paused print was using is noted by the first operation
            # in the pause; once the print is not paused it no longer holds.
            # Its own try: a failure here must not skip the runout checks.
            try:
                ps = self.printer.lookup_object('print_stats', None)
                if ps is None or \
                        ps.get_status(eventtime).get('state') != 'paused':
                    self.sequences.forget_pause()
                    self.material_checker.start_pause = False
                    if self._pause_dialog_open:
                        # Resumed from the print screen, or cancelled: the
                        # reason it paused no longer holds.
                        self._pause_dialog_open = False
                        self.gcode.respond_raw("// action:prompt_end")
            except Exception:
                logging.exception("Autoloader: pause check failed")
            for i in range(self.num_paths):
                if self.path_states[i] != self.STATE_UNKNOWN:
                    self._unknown_announced.discard(i)
                if i in self._op_paths:
                    # Load or unload in flight on this path. Its sensor
                    # goes clear and back mid-sequence, and a load can
                    # run longer than material_select_timeout, so acting
                    # on either clock here would fight the operation --
                    # up to wiping the profile the load is using.
                    # Hold the debounce reference at "now" so the path
                    # gets a full window once the operation finishes.
                    self._sensor_last_active_time[i] = eventtime
                    self._profile_pending_since.pop(i, None)
                    # Drop the baseline: a load or unload drives the sensor
                    # clear and back on purpose, and comparing against a
                    # reading from before the operation would read as a
                    # removal the moment it finishes.
                    self._entry_prev[i] = None
                    continue
                try:
                    active = self._entry_sensor_active(i)
                except Exception:
                    continue
                if active:
                    # Filament present: the debounce reference for the runout
                    # check below.
                    self._sensor_last_active_time[i] = eventtime
                    # The profile is kept while filament is here, until it is
                    # removed or changed by hand, so cancel any select timeout.
                    self._profile_pending_since.pop(i, None)
                    # Filament at the entry that has not been driven to the
                    # nozzle is what 'partial' means, so an empty path is
                    # promoted to it, matching KlipperScreen/sa_path_state.py.
                    # Only a load promotes a path to 'loaded'.
                    was = self._entry_prev[i]
                    self._entry_prev[i] = True

                    if self.path_states[i] == self.STATE_LOW:
                        # A spool went back on a path that was running out.
                        # The tube never emptied, so this is straight back to
                        # loaded -- and the profile was never cleared, so
                        # there is nothing to restore.
                        self._set_state_persist(
                            i, self.STATE_LOADED,
                            "filament returned to a low path")
                        self.gcode.respond_info(
                            "SA: Path %d is no longer low — filament is back "
                            "at the entry sensor." % i)
                        self._queue_led_refresh(i)
                    elif (self.path_states[i] == self.STATE_EMPTY
                          or (self.path_states[i] == self.STATE_UNKNOWN
                              and was is False
                              and not self._past_entry(i))):
                        self._set_state_persist(
                            i, self.STATE_PARTIAL,
                            "entry sensor detected filament")
                        self._queue_led_refresh(i)
                        self._queue_park(i)
                    elif self.path_states[i] == self.STATE_UNKNOWN:
                        # Not a fresh insert: the filament was already here
                        # when its last load, unload or park stopped short,
                        # so it can be anywhere from the gate to the nozzle.
                        # A park feeds forward first, assuming the tip is near
                        # the gate, which with the tip in the toolhead feeds a
                        # jam. SA_UNLOAD starts from whatever the sensors say,
                        # so the operator is pointed at it instead. A spool
                        # pulled and put back IS a fresh insert, which is the
                        # `was is False` case above.
                        self._announce_unknown(i)
                    elif was is False:
                        # Filament left and came back inside the runout
                        # debounce, so the state never reached 'empty' and the
                        # branch above never fired. The sensor edge is the
                        # real event: filament that has just arrived has not
                        # been parked yet.
                        logging.info(
                            "Autoloader: path %d filament returned before the "
                            "runout debounce expired — re-parking", i)
                        self._queue_park(i)

                    # Filament is here but the slot has no profile. If a wipe
                    # took one, say so once -- the operator is standing at the
                    # machine with the spool in hand, which is the only moment
                    # they can confirm whether it is the same one.
                    self._announce_stash(i)
                else:
                    self._entry_prev[i] = False
                    # A calibration empties an entry on purpose (the entry
                    # sensor test asks for exactly that), so neither clock
                    # below runs while one owns the machine. A path still
                    # clear afterwards is caught on the next pass, its
                    # debounce long expired.
                    if self.cal_owns_machine():
                        continue
                    # Sensor clear. Two clocks run here:
                    #  * a path that believed it held filament has lost it:
                    #    a removal, and the profile goes once the runout
                    #    debounce confirms it.
                    #  * an empty path carrying a profile the user selected
                    #    but never loaded gets the longer
                    #    material_select_timeout, so selecting a profile and
                    #    then fetching the spool does not lose it.
                    # STATE_LOW is excluded from both, unconditionally: a low
                    # path has already been through here once, and coming
                    # back would wipe the profile the low state protects.
                    # Checking _is_printing() instead is not enough, since it
                    # reads False while paused, which is when the reload needs
                    # the profile.
                    if self.path_states[i] in (self.STATE_LOADED,
                                               self.STATE_PARTIAL):
                        # Sensor inactive on a path that still believes it
                        # holds filament. Both states qualify: an unload ends
                        # by parking the filament at the drive gear and
                        # leaving the path "partial", so a path the roll is
                        # then pulled from would otherwise sit on "partial"
                        # forever with nothing to clear it. Debounce either
                        # way against runout_timeout_seconds so a flicker
                        # does not empty a good path.
                        last_active = self._sensor_last_active_time.get(
                            i, eventtime - self.runout_timeout_seconds)
                        if (eventtime - last_active
                                >= self.runout_timeout_seconds):
                            # A roll ending under a print is not an empty
                            # path: the tube still holds a Bowden's length the
                            # print is consuming, and the profile is the only
                            # record of what it is. Flag it low, keep
                            # everything, and say so once.
                            #
                            # Paused counts as under a print: the flow watch,
                            # or any other pause, can come before this debounce
                            # expires, and the reload needs the profile.
                            if (self._print_state() in ('printing', 'paused')
                                    and self.path_states[i] == self.STATE_LOADED):
                                self._set_state_persist(
                                    i, self.STATE_LOW,
                                    "roll ended mid-print; tube still loaded")
                                self.gcode.respond_info(
                                    "SA: LOW FILAMENT — path %d. The roll has "
                                    "ended but the tube still holds filament, "
                                    "and its profile is kept. Have a spool "
                                    "ready." % i)
                                self._queue_led_refresh(i)
                                continue
                            self._set_state_persist(
                                i, self.STATE_EMPTY,
                                "entry sensor clear for %.1fs (runout)"
                                % self.runout_timeout_seconds)
                            # The filament that profile described is gone.
                            # Clearing it lets the logo fall back to the
                            # breathing white that means "nothing here", and
                            # stops the next load inheriting the old brand,
                            # color and temperatures.
                            self._clear_material_profile(
                                i, "filament removed")
                            self._queue_led_refresh(i)
                    elif (self.path_states[i] != self.STATE_LOW
                            and self._has_material_profile(i)):
                        # Empty slot holding a profile nobody loaded. Not a
                        # low path, for the reason above: a run-out in a pause
                        # leaves the path low with its profile kept for the
                        # reload.
                        since = self._profile_pending_since.setdefault(
                            i, eventtime)
                        if (self.material_select_timeout > 0.
                                and eventtime - since
                                >= self.material_select_timeout):
                            self._clear_material_profile(
                                i, "selected but not loaded within %.0fs"
                                % self.material_select_timeout)
        except Exception:
            logging.exception(
                "Autoloader: state monitor tick failed (suppressed)")
        # The flow watch runs on its own, faster timer (FlowWatch.PERIOD).
        # 1 Hz check — runout detection latency is dominated by
        # runout_timeout_seconds anyway, so polling faster doesn't help.
        return eventtime + 1.0

    # Seconds between one auto-park finishing and the next starting. Lets the
    # toolhead flush before another STOP_ON_ENDSTOP home is queued behind it.
    PARK_SETTLE = 0.5

    def _queue_park(self, path):
        """Ask for an auto-park on *path*, serialized behind any other.

        This replaces the entry sensors' insert_gcode. Klipper's RunoutHelper
        runs insert_gcode only when idle_timeout is not "Printing", which it
        is during any gcode, another park included; and it sets
        filament_present before that check, so the edge is consumed and a
        second spool inserted quickly is never parked. Polling in the state
        monitor sees every insertion, and the queue runs a park that arrives
        mid-park next rather than dropping it.
        """
        if path in self._park_queue:
            return
        self._park_queue.append(path)

        # A calibration owns the machine: the entry sensor test asks the
        # operator to insert filament by hand, and a park would take the gcode
        # mutex and stall the test. Held rather than dropped, so the spool
        # still ends up parked once the calibration is done.
        if self.cal_owns_machine():
            logging.info("Autoloader: auto-park for path %d held while '%s' "
                         "is running", path, self._cal_state)
            return

        if self._park_active:
            return
        self._park_active = True
        try:
            self.reactor.register_callback(self._drain_park_queue)
        except Exception:
            self._park_active = False
            logging.exception("Autoloader: could not queue auto-park")

    # A prompt is not a calibration. `load_purge` and `unload_done` wait for
    # the operator with nothing moving and the gcode mutex free, so an
    # auto-park is not held for them: a spool inserted while the unload
    # prompt is open should park.
    PROMPT_STATES = ('load_purge', 'unload_done')

    def cal_owns_machine(self):
        """True when a calibration owns the machine, not merely a prompt is open."""
        return bool(self._cal_state) and self._cal_state not in self.PROMPT_STATES

    def clear_cal_state(self):
        """Clear the prompt/calibration state AND release what it held.

        One call on purpose: clearing the state without draining the park
        queue strands a queued park, and since _queue_park will not re-queue a
        path already listed, every later insert on that path is dropped too.
        """
        self._cal_state  = None
        self._cal_data   = {}
        self._cal_prompt = ''
        try:
            self.drain_pending_parks()
        except Exception:
            logging.exception("Autoloader: could not release held auto-parks")

    def drain_pending_parks(self):
        """Start draining anything held while a calibration was running."""
        if self.cal_owns_machine() or self._park_active or not self._park_queue:
            return
        self._park_active = True
        try:
            self.reactor.register_callback(self._drain_park_queue)
        except Exception:
            self._park_active = False
            logging.exception("Autoloader: could not resume held auto-parks")

    def _drain_park_queue(self, eventtime):
        """Run queued auto-parks one at a time, oldest first.

        Runs as a reactor callback rather than from the monitor timer:
        run_script blocks on the gcode mutex, which a timer must not do.
        New paths appended while a park is in flight are picked up by
        this same loop, so a burst of insertions still parks every one.
        """
        # One park per callback, then come back. Draining the whole queue in
        # one callback issues the next park's homing moves right behind the
        # last with no chance for the toolhead to flush, and STOP_ON_ENDSTOP
        # homing is the most timing-sensitive move the selector makes.
        #
        # Skips are free and keep looping; only real work ends the callback.
        try:
            while self._park_queue:
                path = self._park_queue.pop(0)
                try:
                    # Re-check rather than trusting the queued request:
                    # the filament may have been pulled back out while
                    # this sat behind another park.
                    if not self._entry_sensor_active(path):
                        continue
                except Exception:
                    continue
                if path in self._op_paths:
                    continue
                if self._is_printing():
                    # A real print owns the machine; don't inject moves.
                    # The path keeps its 'partial' state and can be
                    # parked by hand afterward.
                    continue
                try:
                    self.gcode.run_script("SA_PARK TOOL=%d" % path)
                except Exception:
                    logging.exception(
                        "Autoloader: auto-park of path %d failed", path)
                break
        finally:
            if self._park_queue:
                try:
                    self.reactor.register_callback(
                        self._drain_park_queue,
                        self.reactor.monotonic() + self.PARK_SETTLE)
                except Exception:
                    self._park_active = False
                    logging.exception(
                        "Autoloader: could not reschedule the park queue")
            else:
                self._park_active = False

    # ── Toolhead geometry ────────────────────────────────────────────────
    #
    # Five distances, three measured and two derived. Each falls back to the
    # global config value until SA_CALIBRATE_TOOLHEAD has measured it.
    #
    #   extruder sensor --[a]-- gear nip --...-- toolhead sensor --[b]-- melt
    #   \________________[c]________________/
    #
    #   c = sensor_to_toolhead   measured: fine sync feed between the sensors
    #   b = toolhead_to_nozzle   measured by the toolhead sensor test: fed
    #                            by hand, cold, until it stops at the bottom
    #                            of the hotend, then counted back by the
    #                            extruder until the toolhead sensor clears.
    #                            The saved name says nozzle and stays, so
    #                            variables.cfg files already written still
    #                            load.
    #   a = sensor_to_gear       measured: retract until the extruder lets go
    #   nozzle_to_sensor = b + c            (derived)
    #   gear_to_nozzle   = (c - a) + b      (derived)

    def th_sensor_to_toolhead(self, path):
        v = self._sensor_to_toolhead[path] if path < len(self._sensor_to_toolhead) else 0.0
        return v if v > 0 else 0.0

    def th_toolhead_to_nozzle(self, path):
        v = self._toolhead_to_nozzle[path] if path < len(self._toolhead_to_nozzle) else 0.0
        return v if v > 0 else self.fill_nozzle_length

    def th_sensor_to_gear(self, path):
        v = self._sensor_to_gear[path] if path < len(self._sensor_to_gear) else 0.0
        return v if v > 0 else 0.0

    def th_nozzle_to_sensor(self, path):
        """Melt -> extruder sensor: where a loaded filament's end is. What
        the tip former aims past."""
        c = self.th_sensor_to_toolhead(path)
        if c <= 0:
            return self.nozzle_to_sensor_dist
        return self.th_toolhead_to_nozzle(path) + c

    def th_gear_to_nozzle(self, path):
        """Extruder gear nip -> melt. Where the gears are, seen from a loaded
        filament's end, and the column a color-change purge displaces."""
        c = self.th_sensor_to_toolhead(path)
        a = self.th_sensor_to_gear(path)
        if c <= 0 or a <= 0:
            return self.nozzle_distance
        return max(0.0, c - a) + self.th_toolhead_to_nozzle(path)

    def th_color_changed(self, path):
        """True when the filament now on this path is a different color from
        the one last purged through its nozzle.

        Until a load has recorded that, the stashed profile stands in. Not
        after: the stash moves only when a profile is wiped, so every reload
        of one roll kept counting as the color change the first one was.

        Unknown counts as unchanged. A fresh machine has no stash and a proper
        unload empties the nozzle anyway, so treating "do not know" as a color
        change would purge generously on every first load for nothing.
        """
        try:
            svars = self.printer.lookup_object('save_variables').allVariables
            was = svars.get('sa_nozzle_color_%d' % path, None)
            if was is None:
                prev = svars.get('sa_lastprofile_%d' % path, None)
                if not isinstance(prev, dict):
                    return False
                was = prev.get('color_hex', '')
            was = str(was or '').strip().lower()
            now = str(self.path_color_hexes[path] or '').strip().lower()
            if not was or not now:
                return False
            return was != now
        except Exception:
            return False

    def note_nozzle_color(self, path):
        """Record the color a load has just purged through *path*'s nozzle."""
        self._persist_variables({
            'sa_nozzle_color_%d' % path:
                str(self.path_color_hexes[path] or '').strip().lower()})

    def purge_for_load(self, path):
        """How much to purge after the nozzle is full. Returns (mm, why).

        Same color, or unknown: the profile's own figure. The nozzle was
        emptied by the unload and this is priming, not clearing.

        Color change: the whole gear-nip-to-melt column has to leave, and that
        volume is th_gear_to_nozzle, an estimate. The error is asymmetric:
        under-purging puts the old color in the print, over-purging costs a
        few millimeters into the bucket.
        """
        base = float(self.path_purge_lengths[path])
        if not self.th_color_changed(path):
            return base, "same color"
        volume = self.th_gear_to_nozzle(path)
        if volume <= base:
            return base, "color change, profile figure already covers it"
        return volume, ("color change — clearing the %.0fmm gear-to-melt column"
                        % volume)

    def th_measured(self, path):
        """True when all three are measured on this path: a and c by
        SA_CALIBRATE_TOOLHEAD, b by SA_TEST_TOOLHEAD_SENSORS."""
        return (self.th_sensor_to_toolhead(path) > 0
                and self.th_sensor_to_gear(path) > 0
                and (path < len(self._toolhead_to_nozzle)
                     and self._toolhead_to_nozzle[path] > 0))

    def show_dialog(self, title, lines, ks_line, buttons=()):
        """A dialog on every screen: why a print paused, and the next step.

        A console line is not on screen: nobody reads the console from across
        the room. Klipper's action:prompt protocol, which Mainsail, Fluidd and
        KlipperScreen all render, from one emission. The two read prompt_text
        differently (sa_calibration._emit_ui_prompt has the detail): Mainsail
        shows every line as a paragraph, KlipperScreen keeps only the LAST. So
        `lines` are the detail for the web, and `ks_line` goes last and must
        stand on its own: lead with what to do, about 150 characters.
        `buttons` are (label, gcode, style); a CLOSE that only closes the
        dialog is added. One shown while a print is paused is closed by the
        state monitor once it is not, however it resumed.
        """
        r = self.gcode.respond_raw
        self._pause_dialog_open = self.sequences._print_paused()
        try:
            r("// action:prompt_end")
            r("// action:prompt_begin %s" % title)
            for line in lines:
                r("// action:prompt_text %s" % line)
            r("// action:prompt_text %s" % ks_line)
            if buttons:
                r("// action:prompt_button_group_start")
                for label, gcode, style in buttons:
                    r("// action:prompt_button %s|%s|%s" % (label, gcode, style))
                r("// action:prompt_button_group_end")
            r("// action:prompt_footer_button CLOSE|RESPOND TYPE=command "
              "MSG=action:prompt_end|secondary")
            r("// action:prompt_show")
        except Exception:
            logging.exception("Autoloader: could not show the dialog %r", title)

    def _is_printing(self):
        """True only during a real print job.

        Not idle_timeout.state, which reads "Printing" for any gcode at all.
        """
        return self._print_state() == 'printing'

    def _print_state(self):
        """print_stats' state ('printing', 'paused', 'standby', ...), or ''
        when it cannot be read."""
        ps = self.printer.lookup_object('print_stats', None)
        if ps is None:
            return ''
        try:
            return ps.get_status(self.reactor.monotonic()).get('state') or ''
        except Exception:
            return ''

    def flow_levels(self):
        """Each path's flow watch sensitivity (FlowWatch.LEVELS), from
        variables.cfg -- a user setting, never a tracked file. Normal until
        set. Read on every flow watch tick, so a change lands mid-print."""
        try:
            sv = self.printer.lookup_object('save_variables', None)
            saved = sv.allVariables.get('sa_flow_sensitivity') if sv else None
        except Exception:
            saved = None
        if not isinstance(saved, (list, tuple)):
            saved = []
        return [saved[i] if i < len(saved) and saved[i] in FlowWatch.LEVELS
                else 'normal' for i in range(self.num_paths)]

    def _cmd_purge(self, gcmd):
        """SA_PURGE [TOOL=N] [LENGTH=mm] -- sa_sequences.purge."""
        n = self.num_paths
        mounted = self.sequences._current_tool()
        tool = gcmd.get_int('TOOL', mounted if mounted >= 0 else None,
                            minval=0, maxval=n - 1)
        if tool is None:
            raise gcmd.error("SA: No tool is mounted. SA_PURGE TOOL=N.")
        length = gcmd.get_float('LENGTH', float(self.purge_length),
                                minval=5., maxval=200.)
        self.sequences.purge(gcmd, tool, length)

    def _cmd_flow_sensitivity(self, gcmd):
        """SA_FLOW_SENSITIVITY [TOOL=N] [LEVEL=high|normal|low|off] [RESUME=1]

        No LEVEL: each tool's level, what it means, and its last readings.
        LEVEL without TOOL sets every tool. RESUME=1 resumes a paused print
        afterward: the pause dialog's LESS SENSITIVE button."""
        fw = self.flow_watch
        n = self.num_paths
        tool = gcmd.get_int('TOOL', None, minval=0, maxval=n - 1)
        level = gcmd.get('LEVEL', None)
        if level is None:
            gcmd.respond_info(self._flow_report(fw, n))
            return
        level = level.strip().lower()
        if level not in FlowWatch.LEVELS:
            raise gcmd.error("SA: LEVEL must be one of %s"
                             % ", ".join(FlowWatch.LEVELS))
        levels = self.flow_levels()
        for p in (range(n) if tool is None else [tool]):
            levels[p] = level
        self._persist_variables({'sa_flow_sensitivity': levels})
        who = "every tool" if tool is None else "T%d" % tool
        gcmd.respond_info("SA: Flow sensitivity %s for %s: %s."
                          % (level.capitalize(), who,
                             self._flow_limits_text(
                                 fw.limits(0 if tool is None else tool))))
        if gcmd.get_int('RESUME', 0, minval=0, maxval=1) and \
                self._print_state() == 'paused':
            self.gcode.run_script_from_command("RESUME")

    @staticmethod
    def _flow_limits_text(lim):
        if lim is None:
            return "measured and logged, never warns or pauses"
        stall, warn, pause = lim
        parts = []
        if stall > 0.:
            parts.append("pauses after %.0fmm with the encoder still" % stall)
        if pause > 0.:
            parts.append("or below %.0f%% after a short window"
                         % (pause * 100.))
        if warn > 0.:
            parts.append("warns below %.0f%%" % (warn * 100.))
        return "; ".join(parts) or "never pauses"

    def _flow_report(self, fw, n):
        def mm(v):
            return "-" if v is None else "%.1fmm" % v
        lines = ["SA: Flow watch, per tool: sensitivity; last window's "
                 "share and longest still; longest still this print"]
        for p in range(n):
            r = fw.ratios[p]
            lines.append("T%d  %-6s  %s  |  last %s, still %s  |  worst %s"
                         % (p, fw.level(p).capitalize(),
                            self._flow_limits_text(fw.limits(p)),
                            "-" if r is None else "%.0f%%" % (r * 100.),
                            mm(fw.gaps[p]), mm(fw.worst[p])))
        return "\n".join(lines)

    def _queue_led_refresh(self, path):
        """Repaint one path's LEDs after a state change made off-gcode.

        The state monitor runs on a reactor timer and holds no gcode
        mutex, so it cannot call run_script itself. Handing the work to
        reactor.register_callback is the same pattern Klipper's own
        filament_switch_sensor uses to run its runout gcode, and it
        lets the existing _SA_LED_FROM_STATE rendering stay the single
        definition of what each state looks like.
        """
        def _run(eventtime, path=path):
            try:
                self.gcode.run_script("_SA_LED_FROM_STATE TOOL=%d" % path)
            except Exception:
                logging.exception(
                    "Autoloader: LED refresh for path %d failed", path)
        try:
            self.reactor.register_callback(_run)
        except Exception:
            logging.exception("Autoloader: could not queue LED refresh")

    def _persist_variables(self, updates):
        """Write several save_variables entries in one file rewrite.

        Mirrors save_variables.cmd_SAVE_VARIABLE, but deliberately does
        not go through the gcode dispatcher: the state monitor runs on a
        reactor timer and does not hold the gcode mutex, so
        run_script_from_command is not safe to call from there. It also
        collapses what would be a dozen separate SAVE_VARIABLE commands
        -- each of which rewrites the entire file -- into one write.
        """
        sv = self.printer.lookup_object('save_variables', None)
        if sv is None:
            return
        executor = getattr(sv, 'executor', None)
        try:
            if executor is None:
                # Older Klipper: SAVE_VARIABLE writes the file synchronously
                # on this thread, so nothing can interleave with this
                # read-modify-write.
                newvars = dict(sv.allVariables)
                newvars.update(updates)
                self._write_variables(sv.filename, newvars)
                sv.loadVariables()
                return
            # Newer Klipper: SAVE_VARIABLE hands its write to a worker thread
            # and yields until it is done, so a reactor timer (the state
            # monitor) can run in the middle of one. Writing the file straight
            # from here would race it, and whichever write landed second would
            # drop the other's value. So:
            #  1. update memory first, with no yield in between, so any
            #     SAVE_VARIABLE that starts after this builds on our values;
            #  2. hand the write to the SAME worker (one thread, one FIFO
            #     queue) and build it from the file as it stands when the
            #     worker gets there, so a SAVE_VARIABLE already queued ahead
            #     of us is read back in rather than overwritten;
            #  3. reload, which queues behind that write.
            sv.allVariables = dict(sv.allVariables, **updates)
            filename = sv.filename

            def merge_and_write():
                newvars = self._read_variables(filename)
                newvars.update(updates)
                self._write_variables(filename, newvars)
            executor.submit(merge_and_write)
            sv.loadVariables()
        except Exception:
            logging.exception(
                "Autoloader: failed to persist variables (suppressed)")

    @staticmethod
    def _read_variables(filename):
        """variables.cfg as save_variables.loadVariables parses it."""
        import ast
        varfile = configparser.ConfigParser()
        varfile.read(filename)
        if not varfile.has_section('Variables'):
            return {}
        return {name: ast.literal_eval(val)
                for name, val in varfile.items('Variables')}

    @staticmethod
    def _write_variables(filename, allvars):
        """variables.cfg as save_variables.cmd_SAVE_VARIABLE writes it."""
        varfile = configparser.ConfigParser()
        varfile.add_section('Variables')
        for name, val in sorted(allvars.items()):
            varfile.set('Variables', name, repr(val))
        with open(filename, 'w') as f:
            varfile.write(f)

    @staticmethod
    def _material_key(material):
        """Normalize a material name into a config-option key.

        configparser lowercases option names, and a hyphen reads badly in one.
        Both sides collapse to lowercase with runs of non-alphanumerics as
        single underscores, so 'PA-CF', 'pa_cf' and 'Pa Cf' all name the same
        material.
        """
        return re.sub(r'[^a-z0-9]+', '_',
                      (material or '').strip().lower()).strip('_')

    def _parse_tip_form_materials(self, config):
        """Collect tip_form_<name>_<MATERIAL> options into {material: {name: v}}."""
        table = {}
        for opt in config.get_prefix_options('tip_form_'):
            rest = opt[len('tip_form_'):]
            for base in self.TIP_FORM_BASES:
                if not rest.startswith(base + '_'):
                    continue
                mat = self._material_key(rest[len(base) + 1:])
                if mat:
                    table.setdefault(mat, {})[base] = config.getfloat(opt)
                break
        return table

    def tip_form_overrides(self, path, material=None):
        """Tip-form values for a path's material, and a line saying where from.

        Returns (dict, note). The dict is empty whenever nothing material
        specific applies, which leaves the tuned globals in force: an
        unrecognized material forms with the global values rather than being
        refused or guessed at.
        """
        if material is None:
            material = self.path_materials[path] or ''
        material = (material or '').strip()
        key = self._material_key(material)
        if not key:
            return {}, ("T%d has no filament profile — forming with the "
                        "global tip values." % path)
        vals = self.tip_form_by_material.get(key)
        if not vals:
            return {}, ("no tip values configured for %s — forming with the "
                        "global tip values." % material)
        return dict(vals), ("%s tip values — %s" % (
            material,
            ", ".join("%s=%g" % (k, v) for k, v in sorted(vals.items()))))

    def _has_material_profile(self, path):
        """True if path carries a user-selected filament profile.

        Material, brand and color are checked together rather than just one
        of them: a profile picked from the touchscreen color step can set a
        color with no material name yet, and one typed from the console can do
        the reverse.
        """
        return bool((self.path_materials[path]   or '').strip()
                    or (self.path_brands[path]     or '').strip()
                    or (self.path_color_hexes[path] or '').strip())

    def _profile_dict(self, path):
        """The stored profile for one path, as a plain dict."""
        return {
            'material':     self.path_materials[path],
            'brand':        self.path_brands[path],
            'product_line': self.path_product_lines[path],
            'color_name':   self.path_color_names[path],
            'color_hex':    self.path_color_hexes[path],
            'color_type':   self.path_color_types[path],
            'color_hex2':   self.path_color_hex2s[path],
            'color_hex3':   self.path_color_hex3s[path],
            'load_temp':    float(self.path_load_temps[path]),
            'purge_speed':  float(self.path_purge_speeds[path]),
            'purge_length': float(self.path_purge_lengths[path]),
        }

    def _profile_label(self, prof):
        """A human-readable one-liner for a stashed profile."""
        # Brand, line and material overlap constantly -- "Polymaker" +
        # "PolyLite ASA" + "ASA" reads as "Polymaker PolyLite ASA ASA". Keep
        # each part only when it is not already spelled out by another, in
        # either direction, so the longer name wins and the redundant one goes.
        bits = []
        for b in (prof.get('brand'), prof.get('product_line'),
                  prof.get('material')):
            b = (b or '').strip()
            if not b or any(b.lower() in k.lower() for k in bits):
                continue
            bits = [k for k in bits if k.lower() not in b.lower()]
            bits.append(b)
        name = " ".join(bits) or "unnamed profile"
        color = (prof.get('color_name') or '').strip()
        return "%s%s" % (name, (" — %s" % color) if color else "")

    def _stash_profile(self, path, reason=""):
        """Keep one path's profile aside so a wipe is recoverable.

        Stored as a single dict rather than twelve more variables: the
        variables file holds repr() of each value, and one dict of strings and
        floats round-trips through that safely while keeping the file readable.
        """
        prof = self._profile_dict(path)
        prof['cleared_because'] = reason or "no reason given"
        self._stashed_profiles[path] = prof
        self._stash_announced.discard(path)
        self._persist_variables({'sa_lastprofile_%d' % path: prof})
        logging.info("Autoloader: stashed profile on path %d (%s)",
                     path, self._profile_label(prof))

    def _cmd_restore_profile(self, gcmd):
        """SA_RESTORE_PROFILE TOOL=N — put back the profile a wipe removed.

        Deliberately not automatic. Restoring on its own would be right when
        the same spool goes back in and actively dangerous when a different one
        does: the machine would report red PLA while holding blue PETG and heat
        to PLA temperatures for it. A profile is a claim about what is
        physically in the path, and only the operator can confirm that claim,
        so this asks rather than assumes.
        """
        path = gcmd.get_int('TOOL', minval=0, maxval=self.num_paths - 1)
        try:
            self._restore_profile(gcmd, path)
        finally:
            # Pressed in the dialog _announce_stash shows: close it whatever
            # the outcome, since a refusal is said on the console. Not the
            # default, so a restore typed during another dialog keeps it.
            if gcmd.get_int('CLOSE', 0, minval=0, maxval=1):
                self.gcode.respond_raw("// action:prompt_end")

    def _restore_profile(self, gcmd, path):
        prof = self._stashed_profiles.get(path)
        if not prof:
            gcmd.respond_info(
                "SA: T%d has no stashed profile to restore." % path)
            return
        if self._has_material_profile(path):
            gcmd.respond_info(
                "SA: T%d already carries a profile (%s). Refusing to overwrite "
                "it — clear it first if the stashed %s is the right one."
                % (path, self._profile_label(self._profile_dict(path)),
                   self._profile_label(prof)))
            return

        self.gcode.run_script_from_command(
            "SA_SET_MATERIAL TOOL=%d MATERIAL=\"%s\" BRAND=\"%s\" LINE=\"%s\" "
            "COLOR_NAME=\"%s\" COLOR_HEX=\"%s\" COLOR_TYPE=\"%s\" "
            "COLOR_HEX_2=\"%s\" COLOR_HEX_3=\"%s\" LOAD_TEMP=%.1f "
            "PURGE_SPEED=%.1f PURGE_LENGTH=%.1f"
            % (path, prof.get('material', ''), prof.get('brand', ''),
               prof.get('product_line', ''), prof.get('color_name', ''),
               prof.get('color_hex', ''), prof.get('color_type', 'single'),
               prof.get('color_hex2', ''), prof.get('color_hex3', ''),
               float(prof.get('load_temp', self.load_temperature)),
               float(prof.get('purge_speed', 5.0)),
               float(prof.get('purge_length', self.purge_length))))
        gcmd.respond_info("SA: T%d profile restored — %s"
                          % (path, self._profile_label(prof)))

    def _past_entry(self, path):
        """True if the filament at this path's gate may be past the extruder
        sensor -- the question a park has to ask before it feeds forward.

        The extruder sensor alone answers it. The toolhead sensor is
        downstream of it, so a toolhead reading with the extruder sensor
        clear cannot be the filament at the gate: it is a piece left in the
        toolhead or a stuck sensor, and counting it would make the auto-park
        refuse a fresh insert. Only a path with no extruder sensor falls back
        on the toolhead one.
        """
        if self._extruder_sensor_names[path]:
            return self._extruder_sensor_active(path)
        return self._toolhead_sensor_active(path)

    def _toolhead_only(self, path):
        """True when the toolhead sensor reads filament and the extruder
        sensor, upstream of it, does not. Continuous filament cannot do that,
        so it is a piece left in the toolhead (broken filament, an old tip, a
        string) or a stuck ball sensor. SA_LOAD force-clears it."""
        return (bool(self._extruder_sensor_names[path])
                and self._toolhead_sensor_active(path)
                and not self._extruder_sensor_active(path))

    def _announce_unknown(self, path):
        """Say once what recovers a path whose filament position is unknown."""
        if path in self._unknown_announced:
            return
        self._unknown_announced.add(path)
        if self._toolhead_only(path):
            # Not "run SA_UNLOAD": there is nothing for an unload to pull.
            # The filament at the gate is upstream of the extruder sensor.
            self.gcode.respond_info(
                "SA: T%d — its toolhead sensor reads filament but its extruder "
                "sensor does not, so something is in the toolhead (a broken "
                "piece, an old tip, a string) or the sensor is stuck. "
                "SA_LOAD TOOL=%d force-clears it: the new filament pushes it "
                "out through the nozzle." % (path, path))
            return
        if self._toolhead_sensor_active(path):
            where = " Its filament is in the toolhead."
        elif self._extruder_sensor_active(path):
            where = " Its filament is at the extruder."
        else:
            where = ""
        self.gcode.respond_info(
            "SA: T%d — run SA_UNLOAD TOOL=%d before loading it. Its last "
            "load, unload or park did not finish (a failed step or a power "
            "loss), so the printer does not know where the filament is.%s "
            "The unload works from the sensors and parks it at the gate."
            % (path, path, where))

    # Seconds after Klipper is ready before a dialog is worth showing.
    # _clear_stale_prompt closes whatever is up at 3s, and the touchscreen
    # reconnects after that: 11s was measured.
    STARTUP_ASK = 20.0

    def _announce_stash(self, path):
        """Tell the operator a wiped profile is still recoverable.

        Fired when a path with no profile sees filament again. Said once per
        stash, because the alternative is a line on every sensor bounce.
        """
        prof = self._stashed_profiles.get(path)
        if not prof or self._has_material_profile(path):
            return
        if path in self._stash_announced:
            return
        # A dialog replaces whatever dialog is up: a calibration's question,
        # or the one that says why a print paused. Left unmarked, so it is
        # asked on the first monitor pass with the machine free; the monitor
        # calls this every pass while the path has filament. Asked over a
        # load's or an unload's what-next menu, which is not a dialog:
        # changing a roll ends an unload on that menu, with the spool going
        # back in under it.
        if (self.cal_owns_machine()
                or self._print_state() in ('printing', 'paused')):
            return
        # Nor while an auto-park is queued or running, which it is right
        # after an insert: the buttons run gcode, which waits for the park,
        # so a press sat for 16s on the Voron before anything happened.
        if self._park_active or self._park_queue:
            return
        # Nor just after a start: see STARTUP_ASK.
        if self.reactor.monotonic() < self._stash_ask_after:
            return
        self._stash_announced.add(path)
        label = self._profile_label(prof)
        why = prof.get('cleared_because', 'no reason given')
        self.gcode.respond_info(
            "SA: T%d has filament but no profile. The last one (%s) was cleared "
            "because %s — SA_RESTORE_PROFILE TOOL=%d puts it back, if that is "
            "the same spool." % (path, label, why, path))
        # Asked, never assumed (see _cmd_restore_profile). The operator has
        # the spool in hand now, the one moment they can say.
        self.show_dialog(
            "T%d: same filament as before?" % path,
            ["T%d's last profile, %s, was cleared because %s." % (path, label,
                                                                 why)],
            "Same spool or an identical roll in T%d? RESTORE puts back %s. "
            "A different one: NEW FILAMENT." % (path, label),
            buttons=[("RESTORE", "SA_RESTORE_PROFILE TOOL=%d CLOSE=1" % path,
                      "primary"),
                     ("NEW FILAMENT", "SA_PICK_MATERIAL TOOL=%d CLOSE=1" % path,
                      "secondary")])

    def _cmd_pick_material(self, gcmd):
        """SA_PICK_MATERIAL TOOL=N [CLOSE=1]: open N's material list on
        every UI, through the status object, the way SA_GUIDE opens the
        guide."""
        path = gcmd.get_int('TOOL', minval=0, maxval=self.num_paths - 1)
        self._material_pick = [path, int(self._material_pick[1]) + 1]
        if gcmd.get_int('CLOSE', 0, minval=0, maxval=1):
            self.gcode.respond_raw("// action:prompt_end")
        gcmd.respond_info(
            "SA: Set T%d's material: the touchscreen and the web panel open "
            "its list." % path)

    def _clear_material_profile(self, path, reason=""):
        """Wipe the stored filament profile for one path, and persist it.

        Called when the filament a profile describes is gone, so the next
        load cannot inherit the old brand, color and temperatures, and the
        logo falls back to the plain breathing pulse that means "nothing
        here".
        """
        if not self._has_material_profile(path):
            return

        # Stash before wiping. A 10s sensor dropout is enough to trigger this,
        # and the profile may hold tuning only the operator could reconstruct.
        # The stash survives a restart and is restored only on request: see
        # _cmd_restore_profile for why this does not restore itself.
        self._stash_profile(path, reason)

        self.path_materials[path]     = ''
        self.path_brands[path]        = ''
        self.path_product_lines[path] = ''
        self.path_color_names[path]   = ''
        self.path_color_hexes[path]   = ''
        self.path_color_types[path]   = 'single'
        self.path_color_hex2s[path]   = ''
        self.path_color_hex3s[path]   = ''
        self.path_load_temps[path]    = self.load_temperature
        self.path_purge_speeds[path]  = 5.0
        self.path_purge_lengths[path] = self.purge_length

        self._persist_variables({
            'sa_material_%d'     % path: '',
            'sa_brand_%d'        % path: '',
            'sa_product_line_%d' % path: '',
            'sa_color_name_%d'   % path: '',
            'sa_color_hex_%d'    % path: '',
            'sa_color_type_%d'   % path: 'single',
            'sa_color_hex2_%d'   % path: '',
            'sa_color_hex3_%d'   % path: '',
            'sa_load_temp_%d'    % path: self.load_temperature,
            'sa_purge_speed_%d'  % path: 5.0,
            'sa_purge_length_%d' % path: self.purge_length,
        })
        self._profile_pending_since.pop(path, None)
        logging.info("Autoloader: cleared filament profile on path %d (%s)",
                     path, reason or "no reason given")
        # No LED call needed: sa_led_animator reads path_color_hexes every
        # tick, so the slot drops back to the plain white "nothing here"
        # pulse on its own. Firing a macro from this reactor timer would
        # mean blocking on the gcode mutex, which the timer must not do.

    def _set_state_persist(self, path, new_state, reason=""):
        """Set path_states[path] and persist it."""
        if self.path_states[path] == new_state:
            return
        old = self.path_states[path]
        self.path_states[path] = new_state
        try:
            self.gcode.run_script_from_command(
                "SAVE_VARIABLE VARIABLE=sa_state_%d VALUE=\"'%s'\""
                % (path, new_state))
        except Exception:
            logging.exception(
                "Autoloader: could not persist new state for path %d", path)
        logging.info("Autoloader: path %d state %s -> %s%s",
                     path, old, new_state,
                     (" (%s)" % reason) if reason else "")

    def _restore_material_profiles(self):
        """Read per-path calibration and material/color fields from save_variables on boot."""
        sv = self.printer.lookup_object('save_variables', None)
        if not sv:
            return
        svars = sv.allVariables
        # Restore calibrated positions and bowden lengths (override config file defaults)
        for i in range(self.num_paths):
            if ('selector_position_%d' % i) in svars:
                self._selector_positions[i] = float(svars['selector_position_%d' % i])
            if ('bowden_length_%d' % i) in svars:
                self._bowden_lengths[i] = float(svars['bowden_length_%d' % i])
            for _nm, _lst in (('sensor_to_toolhead', self._sensor_to_toolhead),
                              ('toolhead_to_nozzle', self._toolhead_to_nozzle),
                              ('sensor_to_gear',     self._sensor_to_gear)):
                _k = '%s_%d' % (_nm, i)
                if _k in svars:
                    try:
                        _lst[i] = float(svars[_k])
                    except (TypeError, ValueError):
                        pass
            self._entry_sensor_ok[i] = bool(
                svars.get('entry_sensor_ok_%d' % i, False))
            self._toolhead_sensor_ok[i] = bool(
                svars.get('toolhead_sensor_ok_%d' % i, False))
        for i in range(self.num_paths):
            self.path_materials[i]     = svars.get('sa_material_%d'      % i, '')
            self.path_brands[i]        = svars.get('sa_brand_%d'         % i, '')
            self.path_product_lines[i] = svars.get('sa_product_line_%d'  % i, '')
            self.path_color_names[i]   = svars.get('sa_color_name_%d'    % i, '')
            self.path_color_hexes[i]   = svars.get('sa_color_hex_%d'     % i, '')
            self.path_color_types[i]   = svars.get('sa_color_type_%d'    % i, 'single')
            self.path_color_hex2s[i]   = svars.get('sa_color_hex2_%d'    % i, '')
            self.path_color_hex3s[i]   = svars.get('sa_color_hex3_%d'    % i, '')
            self.path_load_temps[i]    = float(svars.get(
                'sa_load_temp_%d'   % i, self.load_temperature))
            self.path_purge_speeds[i]  = float(svars.get(
                'sa_purge_speed_%d' % i, 5.0))
            self.path_purge_lengths[i] = float(svars.get(
                'sa_purge_length_%d' % i, self.purge_length))
            stashed = svars.get('sa_lastprofile_%d' % i, None)
            if isinstance(stashed, dict):
                self._stashed_profiles[i] = stashed
            # Restore the saved path state. `low` is included because a roll
            # that ended is still ended after a restart; left out, it would be
            # re-guessed as loaded.
            saved_state = svars.get('sa_state_%d' % i, None)
            if saved_state in (self.STATE_UNKNOWN, self.STATE_EMPTY,
                               self.STATE_PARTIAL, self.STATE_LOADED,
                               self.STATE_LOW):
                self.path_states[i] = saved_state
                self._saved_state_paths.add(i)

        # Servo angles found by SA_CALIBRATE_SERVO. Saved here rather than in
        # parameters.cfg so the installer's regeneration cannot discard them.
        for key, attr in (('sa_selector_end_offset',    'selector_end_offset'),
                          ('sa_servo_engaged_angle',    'servo_engaged_angle'),
                          ('sa_servo_disengaged_angle', 'servo_disengaged_angle')):
            v = svars.get(key, None)
            if v is not None:
                try:
                    setattr(self, attr, float(v))
                except (TypeError, ValueError):
                    logging.warning("Autoloader: bad %s in variables.cfg: %r",
                                    key, v)

        for key, attr in (('sa_drive_dir_invert',    'drive_dir_invert'),
                          ('sa_selector_dir_invert', 'selector_dir_invert')):
            v = svars.get(key, None)
            if v is not None:
                setattr(self, attr, str(v).strip().lower()
                        in ('1', 'true', 'yes', 'y'))
        # Apply the calibrated drive rotation_distance to the live stepper,
        # the way sa_encoder applies its mm_per_pulse. Writing hardware.cfg
        # instead would not survive post_update.sh copying the repo's copy
        # over it.
        self._endstop_ok = str(svars.get('endstop_ok', '')).lower() == 'true'
        saved_rd = svars.get('drive_rotation_distance', None)
        if saved_rd is not None:
            try:
                saved_rd = float(saved_rd)
                if saved_rd > 0.0:
                    self.apply_drive_rotation_distance(saved_rd, 'save_variables')
            except Exception as e:
                logging.warning("Autoloader: rotation_distance sync failed: %s", e)
        logging.info("Autoloader: calibrations restored from save_variables")

    # ══════════════════════════════════════════════════════════════════════════
    # Hardware name helpers
    # ══════════════════════════════════════════════════════════════════════════

    def _setup_sensor_endstops(self, config):
        """Make each path's extruder sensor an endstop the drive can stop on.

        The load's blast is one long move, and a queued move cannot be stopped
        by a sensor that is only polled after it. Any Klipper input pin can
        stop any stepper, from another board too, so the blast can be a
        homing move that ends when the filament reaches the sensor.

        The pin already belongs to the filament_switch_sensor, so it is
        declared shared: both only read it, with the same pull-up. A path
        whose pin cannot be shared keeps the polled blast.
        """
        ppins = self.printer.lookup_object('pins')
        for i, name in enumerate(self._extruder_sensor_names):
            if not name:
                continue
            try:
                pin = config.getsection(name).get('switch_pin')
                # allow_multi_use_pin parses without modifiers.
                ppins.allow_multi_use_pin(pin.strip().lstrip('^~!').strip())
                self._ext_endstops[i] = ppins.setup_pin('endstop', pin)
            except Exception:
                logging.exception(
                    "Autoloader: extruder sensor %d cannot be an endstop -- "
                    "its blast stays polled", i)

    def _attach_sensor_endstops(self):
        """Give every sensor endstop the drive motor to stop (mcu_identify,
        before the boards are configured -- as probe.py does)."""
        try:
            ms = self.printer.lookup_object(
                'manual_stepper %s' % self._drv_name())
        except Exception:
            logging.exception("Autoloader: no drive stepper for the sensor "
                              "endstops -- every blast stays polled")
            self._ext_endstops = [None] * self.num_paths
            return
        for es in self._ext_endstops:
            if es is None:
                continue
            for s in ms.get_steppers():
                es.add_stepper(s)
        logging.info("Autoloader: extruder sensors as drive endstops on "
                     "paths %s", [i for i, es in enumerate(self._ext_endstops)
                                  if es is not None])

    def _drv_name(self):
        """Short name for drive stepper (last word of drive_stepper_name)."""
        return self.drive_stepper_name.split()[-1]

    def _sel_name(self):
        """Short name for selector stepper (last word of selector_stepper_name)."""
        return self.selector_stepper_name.split()[-1]

    def _servo_short_name(self):
        """Short name for servo (last word of servo_name)."""
        return self.servo_name.split()[-1]

    # ══════════════════════════════════════════════════════════════════════════
    # Hardware sensor accessors
    # ══════════════════════════════════════════════════════════════════════════

    def _encoder(self, path):
        """Return the sa_encoder object for *path*."""
        return self.printer.lookup_object(self._encoder_names[path])

    def _entry_sensor_active(self, path):
        """True if filament is detected at the entry of *path*."""
        name = self._entry_sensor_names[path]
        if not name:
            return False
        try:
            return bool(self.printer.lookup_object(name).get_status(
                self.reactor.monotonic())['filament_detected'])
        except Exception:
            return False

    def _toolhead_sensor_active(self, path):
        """True if filament is past the extruder gears and entering the hotend on *path*."""
        name = self._toolhead_sensor_names[path]
        if not name:
            return False
        try:
            return bool(self.printer.lookup_object(name).get_status(
                self.reactor.monotonic())['filament_detected'])
        except Exception:
            return False

    def _extruder_sensor_active(self, path):
        """True if filament has arrived at toolhead entry (before extruder gears) on *path*."""
        name = self._extruder_sensor_names[path]
        if not name:
            return False
        try:
            return bool(self.printer.lookup_object(name).get_status(
                self.reactor.monotonic())['filament_detected'])
        except Exception:
            return False

    def _encoder_distance(self, path):
        """Current encoder distance for *path*, or None on error."""
        try:
            return self._encoder(path).get_distance()
        except Exception:
            return None

    def _encoder_mm_per_pulse(self, path):
        """mm_per_pulse for encoder *path*, or None on error."""
        try:
            return self._encoder(path).mm_per_pulse
        except Exception:
            return None

    def apply_drive_rotation_distance(self, rd, source='calibration'):
        """Set the live drive stepper's rotation_distance. Returns True if changed.

        Runtime, not a config rewrite: hardware.cfg is replaced by the updater
        on every pull, so a value written there would be lost.
        """
        try:
            drv_obj = self.printer.lookup_object(self.drive_stepper_name)
            steppers = drv_obj.get_steppers()
            current = steppers[0].get_rotation_distance()[0]
            if abs(current - rd) <= 0.0001:
                return False
            for st in steppers:
                st.set_rotation_distance(rd)
            logging.info(
                "Autoloader: drive rotation_distance %.4f -> %.4f (from %s)",
                current, rd, source)
            return True
        except Exception:
            logging.exception(
                "Autoloader: could not apply drive rotation_distance %.4f", rd)
            return False

    def _get_drive_rotation_distance(self):
        try:
            drv_obj = self.printer.lookup_object(self.drive_stepper_name)
            return round(drv_obj.get_steppers()[0].get_rotation_distance()[0], 4)
        except Exception:
            return 0.0

    def high_speed_moves(self):
        """Whether the blasts may run at the encoder's measured ceiling.

        Off until something turns it on (the guide's last page, or Settings),
        so a fresh install's first loads run the same sequence, only slowly
        enough to watch. Stored in variables.cfg, a user setting, never in a
        tracked file."""
        try:
            sv = self.printer.lookup_object('save_variables', None)
            return bool(sv and sv.allVariables.get('sa_high_speed_moves'))
        except Exception:
            return False

    def blast_speed(self):
        """The one place a blast's speed is decided (mm/s).

        High speed on: the encoder's measured ceiling (75 if never swept).
        Off: feed_speed, for every blast and unload blast alike."""
        if not self.high_speed_moves():
            return float(self.feed_speed)
        mx = self._get_encoder_max_speed()
        return mx if mx > 0 else 75.0

    def _cmd_high_speed(self, gcmd):
        on = gcmd.get_int('ENABLE', None, minval=0, maxval=1)
        if on is None:
            gcmd.respond_info(
                "SA: High speed is %s — blasts run at %.0fmm/s."
                % ("ON" if self.high_speed_moves() else "OFF",
                   self.blast_speed()))
            return
        self._persist_variables({'sa_high_speed_moves': bool(on)})
        gcmd.respond_info(
            "SA: High speed %s — blasts now run at %.0fmm/s%s."
            % ("ON" if on else "OFF", self.blast_speed(),
               "" if on else " (feed_speed), so every load and unload can be "
               "watched"))

    def _get_encoder_max_speeds(self):
        """Each path's tested speed (80% of its ceiling), or 0 if untested."""
        out = []
        try:
            sv = self.printer.lookup_object('save_variables', None)
            got = sv.allVariables if sv else {}
        except Exception:
            got = {}
        for i in range(self.num_paths):
            try:
                out.append(float(got.get('encoder_max_speed_%d' % i, 0) or 0))
            except (TypeError, ValueError):
                out.append(0.0)
        return out

    def _get_encoder_max_speed(self):
        """Return calibrated encoder_max_speed from save_variables, or 0 if not set."""
        try:
            sv = self.printer.lookup_object('save_variables', None)
            if sv:
                val = sv.allVariables.get('encoder_max_speed', 0)
                return float(val) if val else 0.0
        except Exception:
            pass
        return 0.0

    # ══════════════════════════════════════════════════════════════════════════
    # GCode command registration
    # ══════════════════════════════════════════════════════════════════════════

    def _register_commands(self):
        # Every inline tip override, named once in TIP_ARGMAP.
        tip_args = " ".join("[%s=]" % k for k in self.TIP_ARGMAP)
        cmds = [
            ('SA_HOME',
             self._cmd_home,
             "Home selector to endstop (double-touch)"),
            ('SA_SELECT',
             self._cmd_select,
             "Move the selector to path N, homing it first if its position is not trusted. Releases the drive gear. TOOL=N"),
            ('SA_ENGAGE',
             self._cmd_engage,
             "Engage drive servo — grip filament in selected path"),
            ('SA_DISENGAGE',
             self._cmd_disengage,
             "Disengage drive servo — path returns to neutral"),
            ('SA_LOAD',
             self._cmd_load,
             "Full load sequence. TOOL=N"),
            ('SA_UNLOAD',
             self._cmd_unload,
             "Full unload sequence. TOOL=N"),
            ('SA_STATUS',
             self._cmd_status,
             "Print status for all paths including encoders and sensors"),
            ('SA_BUZZ_DRIVE',
             self._cmd_buzz_drive,
             "Test drive motor. [DISTANCE=5] [SPEED=10] [REPS=3]"),
            ('SA_BUZZ_SELECTOR',
             self._cmd_buzz_selector,
             "Test selector motor. [DISTANCE=10] [SPEED=50] [REPS=3]"),
            ('SA_CALIBRATE_SELECTOR',
             self._cmd_calibrate_selector,
             "Automated selector position calibration (interactive)"),
            ('SA_CALIBRATE_DRIVE',
             self._cmd_calibrate_drive,
             "Interactive drive motor rotation_distance calibration"),
            ('SA_CALIBRATE_ENCODER',
             self._cmd_calibrate_encoder,
             "Interactive encoder mm_per_pulse calibration. TOOL=N"),
            ('SA_CALIBRATE_BOWDEN',
             self._cmd_calibrate_bowden,
             "Guided Bowden tube length calibration. TOOL=N"),
            ('SA_CALIBRATE_TOOLHEAD',
             self._cmd_calibrate_toolhead,
             "Measure, cold, the extruder sensor to the gears and to the "
             "toolhead sensor with the encoder, then park the filament at the "
             "gate. TOOL=N"),
            ('SA_PURGE_TAIL',
             self._cmd_purge_tail,
             "Push a run-out roll's tail out through the nozzle until the "
             "extruder sensor clears. TOOL=N"),
            ('SA_RECOVER',
             self._cmd_recover,
             "Force-feed a remnant out of the head with the roll behind it. "
             "TOOL=N [TEMP=]"),
            ('SA_CALIBRATE_ENCODER_SPEED',
             self._cmd_calibrate_encoder_speed,
             "Find the fastest feed each encoder counts accurately, and save "
             "the slowest path's as encoder_max_speed. TOOL=N tests one path; "
             "with no TOOL, every path parked at its gate. A path loaded to "
             "its toolhead is refused: unload it first. [TOOL=N]"),
            ('SA_VERIFY_FEED',
             self._cmd_verify_feed,
             "Drive one pass and check it against a ruler. "
             "[TOOL=N] [SPEED=mm/s] [DIST=mm]"),
            ('SA_ENCODER_QUERY',
             self._cmd_encoder_query,
             "Snapshot all encoder distances. [TOOL=N] [RESET=1]"),
            ('SA_ENCODER_WATCH',
             self._cmd_encoder_watch,
             "Live encoder delta stream. [TOOL=N] [DURATION=30] [INTERVAL=0.5]"),
            ('SA_SET_STATE',
             self._cmd_set_state,
             "Override path state. TOOL=N STATE=loaded/empty/partial/unknown/low"),
            ('SA_RESPOND',
             self._cmd_respond,
             "Send a value back to a waiting calibration routine. VALUE=x"),
            ('SA_SET_MATERIAL',
             self._cmd_set_material,
             "Store filament profile for a path. TOOL=N MATERIAL=PLA BRAND=x "
             "LINE=x COLOR_NAME=x COLOR_HEX=#rrggbb "
             "LOAD_TEMP=200 PURGE_SPEED=5 PURGE_LENGTH=30"),
            ('SA_SET_CONFIG',
             self._cmd_set_config,
             "Change a setting now and keep it in user.cfg. PARAM=name "
             "VALUE=val"),
            ('SA_PARK',
             self._cmd_park,
             "Park filament at drive encoder (phases 0-2 only). TOOL=N"),
            ('SA_CALIBRATE_SERVO',
             self._cmd_calibrate_servo,
             "Find the servo's gripping angle safely: arm off, fit at rest, "
             "then step toward the gear."),
            ('SA_SET_DIRECTION',
             self._cmd_set_direction,
             "Flip or set a motor's direction and save it. "
             "MOTOR=drive|selector [INVERT=0|1]"),
            ('SA_BUZZ_CHECK',
             self._cmd_buzz_check,
             "Buzz a motor then ask which way it went, and fix it if wrong. "
             "MOTOR=drive|selector"),
            ('SA_TEST_ENDSTOP',
             self._cmd_test_endstop,
             "Watch the selector endstop while you move the carriage by hand. "
             "Run this BEFORE SA_HOME. [DURATION=] [INTERVAL=]"),
            ('SA_ENCSPEED_STEP',
             self._cmd_encspeed_step,
             "Internal: one pass of the encoder speed test."),
            ('SA_TEST_ENTRY_SENSORS',
             self._cmd_test_entry_sensors,
             "Prove a path's entry sensor by hand. [TOOL=N]"),
            ('SA_TEST_TOOLHEAD_SENSORS',
             self._cmd_test_toolhead_sensors,
             "Prove a toolhead's extruder and toolhead sensors by hand, "
             "Bowden off, then measure the toolhead sensor to the melt: "
             "filament fed down until it stops, counted back by the "
             "extruder. [TOOL=N]"),
            ('SA_SENSOR_POLL',
             self._cmd_sensor_poll,
             "Internal: one read during a sensor test."),
            ('SA_ENDSTOP_POLL',
             self._cmd_endstop_poll,
             "Internal: one endstop read for the endstop test."),
            ('SA_GUIDE',
             self._cmd_guide,
             "Open, close or page the calibration guide on every UI at once, or "
             "show its pages as dialogs for a UI with no guide panel (what the "
             "AUTOLOADER_GUIDE macro does). [OPEN=0|1] [STEP=n] [DIALOG=0|1]"),
            ('SA_RESTORE_PROFILE',
             self._cmd_restore_profile,
             "Put back the filament profile a wipe removed, after a run-out "
             "or a roll taken out, when the same spool or an identical roll "
             "goes back in. Never automatic: inserting filament into a path "
             "whose profile was wiped asks with a RESTORE button instead. "
             "TOOL=N [CLOSE=1 also closes the dialog it was pressed in]"),
            ('SA_PICK_MATERIAL',
             self._cmd_pick_material,
             "Internal: open a path's material list on the touchscreen and "
             "the web panel; the NEW FILAMENT button of the restore dialog. "
             "TOOL=N [CLOSE=1]"),
            ('SA_HIGH_SPEED',
             self._cmd_high_speed,
             "Blast at the encoder's measured top speed, or slow for a first "
             "setup. [ENABLE=0|1]"),
            ('SA_PURGE',
             self._cmd_purge,
             "Refill a nozzle in a pause: purge, measured by the encoder, "
             "then clean and park. [TOOL=N] [LENGTH=mm]"),
            ('SA_FLOW_SENSITIVITY',
             self._cmd_flow_sensitivity,
             "Flow watch sensitivity per tool, and its last readings. "
             "[TOOL=N] [LEVEL=high|normal|low|off] [RESUME=1]"),
            ('SA_FORM_TIP',
             self._cmd_form_tip,
             "Run only the tip-forming sequence, for tuning. TOOL=N "
             "[MATERIAL=] [UNLOAD=0] " + tip_args),
            ('SA_TIP_CYCLE',
             self._cmd_tip_cycle,
             "Reload and re-form one tip repeatedly over a short travel: "
             "TOOL=N [COUNT=5] [BACK=100] [HOLD=20] [RECOVER=0] " + tip_args),
        ]
        for name, fn, desc in cmds:
            self.gcode.register_command(name, fn, desc=desc)

    # ══════════════════════════════════════════════════════════════════════════
    # Command handlers — motion
    # ══════════════════════════════════════════════════════════════════════════

    def _cmd_home(self, gcmd):
        gcmd.respond_info("SA: Homing selector...")
        self.motion.selector_home()
        gcmd.respond_info("SA: Selector homed — position 0.0mm.")

    def _cmd_select(self, gcmd):
        path = gcmd.get_int('TOOL', minval=0, maxval=self.num_paths - 1)
        self.sequences._ensure_selector(gcmd, path)
        gcmd.respond_info(
            "SA: Path %d selected (%.3fmm from home)."
            % (path, self._selector_positions[path]))

    def _cmd_engage(self, gcmd):
        self.motion.servo_engage()
        gcmd.respond_info("SA: Drive engaged (%.1f°)." % self.servo_engaged_angle)

    def _cmd_disengage(self, gcmd):
        self.motion.servo_disengage()
        gcmd.respond_info(
            "SA: Drive disengaged — neutral (%.1f°)." % self.servo_disengaged_angle)

    def _cmd_load(self, gcmd):
        path = gcmd.get_int('TOOL', minval=0, maxval=self.num_paths - 1)
        self.sequences.do_load(gcmd, path)

    def _cmd_unload(self, gcmd):
        path = gcmd.get_int('TOOL', minval=0, maxval=self.num_paths - 1)
        self.sequences.do_unload(gcmd, path)

    def _cmd_park(self, gcmd):
        path = gcmd.get_int('TOOL', minval=0, maxval=self.num_paths - 1)
        self.sequences.park_filament(gcmd, path)

    # ══════════════════════════════════════════════════════════════════════════
    # Command handlers — status and diagnostics
    # ══════════════════════════════════════════════════════════════════════════

    def _cmd_status(self, gcmd):
        sel_str = ("path %d" % self.current_path
                   if self.current_path >= 0 else "none / unhomed")
        lines = [
            "╔══ Autoloader Status ══════════════════════════════╗",
            "  Paths    : %d configured" % self.num_paths,
            "  Selector : %s" % sel_str,
            "  Drive    : %s" % ("ENGAGED" if self._servo_is_engaged else "neutral"),
            "╠══ [N] Entry   TH    Ext  State      Encoder  mm/pulse ═══╣",
        ]
        for i in range(self.num_paths):
            entry   = self._entry_sensor_active(i)
            toolhd  = self._toolhead_sensor_active(i)
            extsens = self._extruder_sensor_active(i)
            state   = self.path_states[i]
            dist    = self._encoder_distance(i)
            mpp     = self._encoder_mm_per_pulse(i)

            state_str = "%-9s" % (state or self.STATE_UNKNOWN)

            entry_str = "FIL" if entry   else "---"
            th_str    = "FIL" if toolhd  else "---"
            ext_str   = "FIL" if extsens else "---"
            dist_str  = ("%.2fmm" % dist) if dist is not None else "n/a   "
            mpp_str   = ("%.4f"   % mpp)  if mpp  is not None else "n/a"
            marker    = " <" if i == self.current_path else ""

            lines.append(
                "  [%d] %-5s  %-5s %-5s %-10s %-8s %s%s"
                % (i, entry_str, th_str, ext_str, state_str, dist_str, mpp_str, marker))

        lines.append("╚══════════════════════════════════════════════════════════╝")
        gcmd.respond_info("\n".join(lines))

    def _cmd_encoder_query(self, gcmd):
        tool  = gcmd.get_int('TOOL', -1)
        reset = gcmd.get_int('RESET', 0)
        paths = [tool] if tool >= 0 else list(range(self.num_paths))

        if reset:
            for i in paths:
                try:
                    self._encoder(i).reset_distance()
                except Exception:
                    pass

        lines = [
            "SA encoder snapshot%s%s:" % (
                (" (path %d)" % tool) if tool >= 0 else " (all paths)",
                " — counters zeroed" if reset else ""),
            "  Path  Distance    mm/pulse  Entry   TH      Extruder",
        ]
        for i in paths:
            dist    = self._encoder_distance(i)
            mpp     = self._encoder_mm_per_pulse(i)
            entry   = "FILAMENT" if self._entry_sensor_active(i)   else "empty"
            th      = "FILAMENT" if self._toolhead_sensor_active(i) else "empty"
            ext     = "FILAMENT" if self._extruder_sensor_active(i) else "empty"
            dist_s  = ("%.3fmm" % dist) if dist is not None else "n/a"
            mpp_s   = ("%.4f"   % mpp)  if mpp  is not None else "n/a"
            marker  = "  <- active" if i == self.current_path else ""
            lines.append(
                "  [%d]   %-10s  %-8s  %-8s  %-8s  %s%s"
                % (i, dist_s, mpp_s, entry, th, ext, marker))
        gcmd.respond_info("\n".join(lines))

    def _cmd_calibrate_servo(self, gcmd):
        """SA_CALIBRATE_SERVO — see SACalibration.calibrate_servo."""
        self.calibration.calibrate_servo(gcmd)

    def _cmd_set_direction(self, gcmd):
        """SA_SET_DIRECTION MOTOR=drive|selector [INVERT=0|1]

        With no INVERT, flips whatever is set. Saved to variables.cfg rather
        than written as a `!` on dir_pin: it takes effect on the next move
        with no restart, and the installer regenerates hardware.cfg, which
        would discard a pin edit.
        """
        motor = (gcmd.get('MOTOR', '') or '').strip().lower()
        if motor not in ('drive', 'selector'):
            gcmd.respond_info(
                "SA: MOTOR must be 'drive' or 'selector'. "
                "Example: SA_SET_DIRECTION MOTOR=selector")
            return

        attr = '%s_dir_invert' % motor
        cur = bool(getattr(self, attr, False))
        want = gcmd.get_int('INVERT', None)
        new = (not cur) if want is None else bool(want)

        setattr(self, attr, new)
        self._persist_variables({'sa_%s_dir_invert' % motor: '1' if new else '0'})

        gcmd.respond_info(
            "SA: %s direction is now %s (was %s). Saved — it applies to the "
            "next move, no restart needed."
            % (motor, "INVERTED" if new else "normal",
               "inverted" if cur else "normal"))

        if motor == 'selector':
            # Homing drives toward the endstop, so a flip invalidates a home
            # done under the old sign: the carriage is not where the machine
            # thinks it is.
            self._selector_homed = False
            self.current_path = -1
            gcmd.respond_info(
                "SA: The selector must be re-homed after a direction change — "
                "run SA_HOME.")

    def _cmd_buzz_check(self, gcmd):
        """SA_BUZZ_CHECK MOTOR=drive|selector — buzz, then ask which way it
        went, and fix the direction if it was wrong."""
        motor = (gcmd.get('MOTOR', '') or '').strip().lower()
        if motor not in ('drive', 'selector'):
            gcmd.respond_info("SA: MOTOR must be 'drive' or 'selector'.")
            return

        if motor == 'drive':
            self._cmd_buzz_drive(gcmd)
            expect = ("The drive gear should have fed filament FORWARD first "
                      "(toward the toolhead), then back.")
        else:
            self._cmd_buzz_selector(gcmd)
            expect = ("The carriage should have moved AWAY from the endstop "
                      "first, then back toward it.")

        self.calibration.ask_direction(gcmd, motor, expect)

    def _selector_endstop_state(self):
        """(triggered, name) for the selector endstop, or (None, name).

        QUERY_ENDSTOPS is the only way to read a manual_stepper's endstop --
        it has no status object of its own -- so this asks for a fresh query
        and then reads the result out of query_endstops' last_query.
        """
        name = "manual_stepper %s" % self.selector_stepper_name.split()[-1]
        try:
            qe = self.printer.lookup_object('query_endstops', None)
            if qe is None:
                return None, name
            self.gcode.run_script_from_command("QUERY_ENDSTOPS")
            last = qe.get_status(self.reactor.monotonic()).get('last_query', {})
            if name in last:
                return bool(last[name]), name
            # Fall back to any manual_stepper entry: a rename should degrade to
            # "found something plausible" rather than to silence.
            for k, v in last.items():
                if k.startswith('manual_stepper'):
                    return bool(v), k
            return None, name
        except Exception:
            logging.exception("Autoloader: endstop query failed")
            return None, name

    def _cmd_guide(self, gcmd):
        """SA_GUIDE [OPEN=0|1] [STEP=n] [DIALOG=0|1] — drive the guide on every
        UI at once.

        A guide panel (the touchscreen's, the Mainsail plugin's) follows
        guide_open and guide_step in the status object. In dialog mode the
        printer sends each page as an action:prompt instead, for a UI with no
        panel, and reports the guide closed so no panel opens a second copy.
        OPEN=1 is what a panel sends, so it ends dialog mode; STEP=n keeps
        whichever mode is on.

        Deliberately does not validate STEP against what is calibrated: paging
        ahead to read what a later step will do is a reasonable thing to want,
        and refusing it would make the guide worse at the one job it has.
        """
        total = self.calibration._STEP_TOTAL
        opened = gcmd.get_int('OPEN', None, minval=0, maxval=1)
        step = gcmd.get_int('STEP', None, minval=1, maxval=total)
        dialog = gcmd.get_int('DIALOG', None, minval=0, maxval=1)
        if dialog is None and opened == 1:
            dialog = 0
        was_dialog = self._guide_dialog

        if opened is not None:
            self._guide_open = bool(opened)
        if step is not None:
            self._guide_step = step
        if dialog is not None:
            self._guide_dialog = bool(dialog)
        # Asking for a page, or for dialogs, implies wanting to see it.
        if opened is None and (step is not None or dialog):
            self._guide_open = True

        # Never while a calibration is waiting: its question is the dialog on
        # screen, and the guide returns once it is answered.
        idle = self._cal_state is None
        if self._guide_open and self._guide_dialog:
            if idle:
                pages = self.get_status(self.reactor.monotonic())['guide_pages']
                self.calibration.show_guide_dialog(
                    gcmd, pages[self._guide_step - 1], total)
        else:
            self._guide_dialog = False
            if was_dialog and idle:
                self.calibration.close_ui_prompt(gcmd)

        gcmd.respond_info(
            "SA: Guide %s on step %d of %d%s."
            % ("open" if self._guide_open else "closed",
               self._guide_step, total,
               ", as dialogs" if self._guide_dialog else ""))

    def _cmd_test_endstop(self, gcmd):
        """SA_TEST_ENDSTOP — prove the endstop reads the right way round.

        Runs before homing: SA_HOME trusts the switch to stop the move, so a
        switch that is not wired, not triggering or inverted would be found by
        driving into the hard stop. The operator moves the carriage by hand
        and each change is confirmed against what that reading should mean,
        since a switch wired backwards still changes state.
        """
        self.calibration.start_endstop_test(gcmd)

    def _cmd_encspeed_step(self, gcmd):
        """One pass for the encoder speed sweep's delayed_gcode."""
        self.calibration.encspeed_step(gcmd)

    def _cmd_test_entry_sensors(self, gcmd):
        self.calibration.test_entry_sensors(gcmd)

    def _cmd_test_toolhead_sensors(self, gcmd):
        self.calibration.test_toolhead_sensors(gcmd)

    def _cmd_sensor_poll(self, gcmd):
        self.calibration.sensor_poll(gcmd)

    def _cmd_endstop_poll(self, gcmd):
        """One read for the endstop test's delayed_gcode. Not for humans."""
        self.calibration.poll_endstop(gcmd)

    def selector_endstop_pin(self):
        """The configured endstop_pin for the selector, as written."""
        section = "manual_stepper %s" % self.selector_stepper_name.split()[-1]
        try:
            settings = self.printer.lookup_object('configfile').get_status(
                self.reactor.monotonic())['settings']
            return str(settings.get(section.lower(), {}).get('endstop_pin', ''))
        except Exception:
            logging.exception("Autoloader: could not read endstop_pin")
            return ''

    def _cmd_encoder_watch(self, gcmd):
        tool     = gcmd.get_int(  'TOOL',      -1, minval=-1,
                                  maxval=self.num_paths - 1)
        duration = gcmd.get_float('DURATION',  30.0, minval=1.0,  maxval=300.0)
        interval = gcmd.get_float('INTERVAL',   0.5, minval=0.05, maxval=10.0)

        paths = [tool] if tool >= 0 else list(range(self.num_paths))

        def read():
            return {i: self._encoder_distance(i) or 0.0 for i in paths}

        prev = read()

        header = "  t(s)  " + "  ".join("[%d]     " % i for i in paths)
        gcmd.respond_info(
            "SA encoder watch — %.0fs, every %.2fs. Move filament to test.\n%s"
            % (duration, interval, header))

        end_time = self.reactor.monotonic() + duration
        elapsed  = 0.0

        while self.reactor.monotonic() < end_time:
            self.reactor.pause(self.reactor.monotonic() + interval)
            elapsed += interval
            cur = read()
            cols = []
            for i in paths:
                delta = cur[i] - prev[i]
                mark  = "*" if abs(delta) > 0.01 else " "
                cols.append("%s[%d]%+.3f" % (mark, i, delta))
            prev = cur
            gcmd.respond_info("%6.1f  %s" % (elapsed, "  ".join(cols)))

        totals = ["[%d]: %.3fmm" % (i, d) for i, d in read().items()]
        gcmd.respond_info(
            "SA watch complete. Encoder totals:\n  " + "  ".join(totals))

    # ══════════════════════════════════════════════════════════════════════════
    # Command handlers — motor buzz tests
    # ══════════════════════════════════════════════════════════════════════════

    def _buzz_stepper(self, gcmd, stepper_short_name, distance, speed, reps,
                      sign):
        """Forward then back, REPS times. sign is the motor's saved direction,
        so the buzz after SA_SET_DIRECTION moves the corrected way."""
        sn = stepper_short_name
        gcmd.respond_info(
            "SA: Buzzing %s — +/-%.0fmm x %d reps @ %.0fmm/s"
            % (sn, distance, reps, speed))
        self.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s ENABLE=1" % sn)
        self.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s SET_POSITION=0" % sn)
        for _ in range(reps):
            self.gcode.run_script_from_command(
                "MANUAL_STEPPER STEPPER=%s MOVE=%.1f SPEED=%.1f"
                % (sn, sign * distance, speed))
            self.gcode.run_script_from_command("M400")
            self.gcode.run_script_from_command(
                "MANUAL_STEPPER STEPPER=%s MOVE=%.1f SPEED=%.1f"
                % (sn, -sign * distance, speed))
            self.gcode.run_script_from_command("M400")
        self.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s ENABLE=0" % sn)
        # A buzz does SET_POSITION=0 and then cuts the power, so for the
        # selector it destroys the origin twice over. Anything that can leave
        # the carriage somewhere the origin does not describe has to say so,
        # or the next move is absolute against a lie.
        if sn == self._sel_name():
            self._selector_homed = False
            gcmd.respond_info(
                "SA: Selector buzzed — position no longer known, it will "
                "re-home on the next move.")
        gcmd.respond_info("SA: Buzz complete — did the motor move?")

    def _cmd_buzz_drive(self, gcmd):
        dist  = gcmd.get_float('DISTANCE',  5.0, minval=1.0, maxval=50.0)
        speed = gcmd.get_float('SPEED',    10.0, minval=1.0, maxval=100.0)
        reps  = gcmd.get_int(  'REPS',        3, minval=1,   maxval=10)
        self._buzz_stepper(gcmd, self._drv_name(), dist, speed, reps,
                           self.motion._drv_sign())

    def _cmd_buzz_selector(self, gcmd):
        dist  = gcmd.get_float('DISTANCE', 10.0, minval=1.0, maxval=100.0)
        speed = gcmd.get_float('SPEED',    50.0, minval=1.0, maxval=300.0)
        reps  = gcmd.get_int(  'REPS',        3, minval=1,   maxval=10)
        self._buzz_stepper(gcmd, self._sel_name(), dist, speed, reps,
                           self.motion._sel_sign())

    # ══════════════════════════════════════════════════════════════════════════
    # Command handlers — calibration (delegate to SACalibration)
    # ══════════════════════════════════════════════════════════════════════════

    def _cmd_calibrate_selector(self, gcmd):
        self.calibration.calibrate_selector_auto(gcmd)

    def _cmd_calibrate_drive(self, gcmd):
        self.calibration.calibrate_drive(gcmd)

    def _cmd_calibrate_encoder(self, gcmd):
        self.calibration.calibrate_encoder(gcmd)

    def _cmd_calibrate_bowden(self, gcmd):
        self.calibration.calibrate_bowden(gcmd)

    def _cmd_calibrate_toolhead(self, gcmd):
        self.calibration.calibrate_toolhead(gcmd)

    def _cmd_purge_tail(self, gcmd):
        path = gcmd.get_int('TOOL', minval=0, maxval=self.num_paths - 1)
        self.sequences._run_op(gcmd, path,
                               lambda g, p: self.sequences.purge_tail(g, p))

    def _cmd_recover(self, gcmd):
        path = gcmd.get_int('TOOL', minval=0, maxval=self.num_paths - 1)
        self.sequences.recover(gcmd, path)

    def _cmd_calibrate_encoder_speed(self, gcmd):
        self.calibration.calibrate_encoder_speed(gcmd)

    def _cmd_verify_feed(self, gcmd):
        self.calibration.verify_feed(gcmd)

    # ══════════════════════════════════════════════════════════════════════════
    # Command handlers — state management
    # ══════════════════════════════════════════════════════════════════════════

    def _cmd_set_state(self, gcmd):
        path  = gcmd.get_int('TOOL', minval=0, maxval=self.num_paths - 1)
        state = gcmd.get('STATE').lower().strip()
        valid = [self.STATE_UNKNOWN, self.STATE_EMPTY,
                 self.STATE_PARTIAL, self.STATE_LOADED, self.STATE_LOW]
        if state not in valid:
            gcmd.respond_info(
                "SA: Invalid STATE '%s'. Valid values: %s" % (state, ', '.join(valid)))
            return
        # `low` is a claim about the physical path: the roll has ENDED (entry
        # sensor clear) and the tube behind it is still FULL (it was loaded).
        # Forced where either is false, the monitor would read filament at the
        # entry as "a spool went back on a low path" and set LOADED. Holding
        # the hand-set state to a real runout also makes it a faithful
        # rehearsal: pull a loaded path's roll back past its entry sensor,
        # then set it.
        if state == self.STATE_LOW:
            current = self.path_states[path]
            if self._entry_sensor_active(path):
                gcmd.respond_info(
                    "SA: Not setting path %d low — its entry sensor still reads "
                    "FILAMENT, and low means the roll has ended. To rehearse a "
                    "runout, pull the roll back past the entry sensor first."
                    % path)
                return
            if current != self.STATE_LOADED:
                gcmd.respond_info(
                    "SA: Not setting path %d low — it is '%s', and low means the "
                    "tube is still full from a load. Only a loaded path can run "
                    "low." % (path, current))
                return
        self.path_states[path] = state
        sv = self.printer.lookup_object('save_variables', None)
        if sv:
            self.gcode.run_script_from_command(
                "SAVE_VARIABLE VARIABLE=sa_state_%d VALUE=\"'%s'\"" % (path, state))
        gcmd.respond_info("SA: Path %d state set to '%s'." % (path, state))

    def _cmd_set_material(self, gcmd):
        """SA_SET_MATERIAL — store and persist a filament profile for one path."""
        path = gcmd.get_int('TOOL', minval=0, maxval=self.num_paths - 1)

        material     = gcmd.get('MATERIAL',    '')
        brand        = gcmd.get('BRAND',       '')
        product_line = gcmd.get('LINE',        '')
        color_name   = gcmd.get('COLOR_NAME',  '')
        color_hex    = gcmd.get('COLOR_HEX',   '')
        color_type   = gcmd.get('COLOR_TYPE',  'single')
        color_hex2   = gcmd.get('COLOR_HEX_2', '')
        color_hex3   = gcmd.get('COLOR_HEX_3', '')
        load_temp    = gcmd.get_float('LOAD_TEMP',    self.load_temperature)
        purge_speed  = gcmd.get_float('PURGE_SPEED',  5.0)
        purge_length = gcmd.get_float('PURGE_LENGTH', self.purge_length)

        self.path_materials[path]     = material
        self.path_brands[path]        = brand
        self.path_product_lines[path] = product_line
        self.path_color_names[path]   = color_name
        self.path_color_hexes[path]   = color_hex
        self.path_color_types[path]   = color_type
        self.path_color_hex2s[path]   = color_hex2
        self.path_color_hex3s[path]   = color_hex3
        self.path_load_temps[path]    = load_temp
        self.path_purge_speeds[path]  = purge_speed
        self.path_purge_lengths[path] = purge_length

        # ONE file rewrite, not one per field. Each SAVE_VARIABLE rewrites
        # variables.cfg synchronously, and while Klipper's host process is
        # blocked in that I/O it is not feeding the MCUs; a burst of them can
        # shut the autoloader board down with "Timer too close".
        #
        # str() on every value on purpose: these have always been stored as
        # strings (the gcode form wrote VALUE="'%s'") and the readers expect
        # that.
        self._persist_variables({
            'sa_material_%d'     % path: str(material),
            'sa_brand_%d'        % path: str(brand),
            'sa_product_line_%d' % path: str(product_line),
            'sa_color_name_%d'   % path: str(color_name),
            'sa_color_hex_%d'    % path: str(color_hex),
            'sa_color_type_%d'   % path: str(color_type),
            'sa_color_hex2_%d'   % path: str(color_hex2),
            'sa_color_hex3_%d'   % path: str(color_hex3),
            'sa_load_temp_%d'    % path: str(load_temp),
            'sa_purge_speed_%d'  % path: str(purge_speed),
            'sa_purge_length_%d' % path: str(purge_length),
        })

        gcmd.respond_info(
            "SA: Path %d profile set — %s %s %s | %s %s | "
            "%.0f°C load / %.0fmm purge"
            % (path, brand, product_line, material,
               color_name, color_hex,
               load_temp, purge_length))

        # Push the new color to the toolhead's LEDs now. _SA_LED_FROM_STATE
        # picks ACTIVE / PARKED-with-color / UNLOADED from whether the path is
        # the mounted tool, has a color set, or is empty, so no toolchange or
        # restart is needed.
        try:
            self.gcode.run_script_from_command(
                "_SA_LED_FROM_STATE TOOL=%d" % path)
        except Exception:
            logging.exception(
                "SA: SA_SET_MATERIAL LED refresh failed (non-fatal)")

    def _cmd_set_config(self, gcmd):
        """SA_SET_CONFIG PARAM=name VALUE=val -- change a setting now and keep
        it in user.cfg, the file the user edits by hand."""
        param = gcmd.get('PARAM', '').strip().lower()
        if param not in self.SETTABLE:
            raise gcmd.error("SA_SET_CONFIG: PARAM must be one of %s."
                             % ", ".join(sorted(self.SETTABLE)))
        lo, hi = self.SETTABLE[param]
        value = gcmd.get_float('VALUE', minval=lo, maxval=hi)
        config_file = self.printer.get_start_args().get('config_file', '')
        path = os.path.join(os.path.dirname(config_file),
                            'autoloader', 'user.cfg')
        try:
            set_cfg_option(path, 'autoloader', param, '%g' % value)
        except OSError as e:
            raise gcmd.error("SA_SET_CONFIG: could not write %s: %s"
                             % (path, e))
        setattr(self, param, value)
        gcmd.respond_info("SA: %s = %g, in effect now and kept in user.cfg."
                          % (param, value))

    def _tip_overrides(self, gcmd):
        """The SA_FORM_TIP-style inline overrides present on `gcmd`."""
        ov = {}
        for arg, name in self.TIP_ARGMAP.items():
            val = gcmd.get_float(arg, None)
            if val is not None:
                ov[name] = val
        return ov

    def _cmd_tip_cycle(self, gcmd):
        """SA_TIP_CYCLE TOOL=N [COUNT=5] [BACK=100] [HOLD=20] [overrides] -- see
        SASequences.tip_cycle. With no overrides it tests the configured
        standard as shipped. It takes the same inline overrides as
        SA_FORM_TIP, so a candidate (TEMP=190, DIP=20) can be proved over
        repeated reloads before it goes in the config."""
        path  = gcmd.get_int('TOOL', minval=0, maxval=self.num_paths - 1)
        count = gcmd.get_int('COUNT', 5, minval=1, maxval=20)
        back  = gcmd.get_float('BACK', 100.0, minval=20.0, maxval=300.0)
        hold  = gcmd.get_float('HOLD', 20.0, minval=0.0, maxval=300.0)
        recover = gcmd.get_int('RECOVER', 1, minval=0, maxval=1) == 1
        ov = self._tip_overrides(gcmd)
        if ov:
            gcmd.respond_info(
                "SA_TIP_CYCLE: overrides %s"
                % ", ".join("%s=%g" % (k, v) for k, v in sorted(ov.items())))
        self.sequences.tip_cycle(gcmd, path, count, back, hold, ov or None,
                                 recover)

    def _cmd_form_tip(self, gcmd):
        """SA_FORM_TIP TOOL=N [overrides] — tip forming on its own, for tuning.

        Tip shape is judged with calipers over a dozen runs at different
        values. This runs the sequence and nothing else, and takes the values
        inline, so nothing has to be saved or restarted between attempts. It
        loads the path first if the toolhead is empty, and retracts the tip to
        the gate afterward (UNLOAD=0 leaves it where it was formed).
        """
        path = gcmd.get_int('TOOL', minval=0, maxval=self.num_paths - 1)

        # Inline name -> config name. Anything omitted falls back to config.
        ov = self._tip_overrides(gcmd)

        # Tuning a material means a dozen runs, and loading its spool for each
        # one costs more than the run does. MATERIAL= picks the per-material
        # values without touching what is actually in the path.
        material = gcmd.get('MATERIAL', None)

        if (self._toolhead_sensor_active(path)
                and self.path_states[path] not in (self.STATE_LOADED,
                                                   self.STATE_LOW)):
            # Filament past the toolhead sensor on a path that is not loaded
            # is a load that stopped short. Forming from it would shape
            # filament that never reached the melt, and loading straight over
            # it is what wedged it. So recover first: SA_UNLOAD starts from
            # the sensors and brings it to the gate. Then STOP rather than
            # reload, because the end that comes back is the end that jammed,
            # and an unsnipped end can wedge a reload.
            gcmd.respond_info(
                "SA_FORM_TIP: T%d has filament in the toolhead from a load "
                "that did not finish (state: %s), so there is nothing melted "
                "to form. Retracting it to the gate first. Snip the end, "
                "then run this again." % (path, self.path_states[path]))
            try:
                self.gcode.run_script_from_command("SA_UNLOAD TOOL=%d" % path)
            except Exception:
                logging.exception("SA_FORM_TIP: recovery unload failed")
                gcmd.respond_info(
                    "SA_FORM_TIP: the recovery unload did not finish — see "
                    "above. Nothing formed.")
                return
            # The unload ends on its own "what next?" dialog, whose LOAD
            # would put the end that jammed straight back in before it is
            # snipped. This sequence has said what comes next, so close it.
            if self._cal_state == 'unload_done':
                self.clear_cal_state()
            if self.path_states[path] == self.STATE_PARTIAL:
                gcmd.respond_info(
                    "SA_FORM_TIP: T%d recovered and parked at the gate — "
                    "nothing was formed this run. Snip the end before the "
                    "next one." % path)
            else:
                gcmd.respond_info(
                    "SA_FORM_TIP: T%d's recovery unload did not park it "
                    "(state: %s) — see above. Nothing formed."
                    % (path, self.path_states[path]))
            return

        if not self._toolhead_sensor_active(path):
            # Load it rather than refuse. Tuning a tip is a ladder (form,
            # look, change one value, form again) and every rung starts from
            # an empty toolhead, because forming leaves the tip past the
            # gears. Only when the entry sensor says there is filament to
            # load; with nothing on the path there is nothing to do.
            if not self._entry_sensor_active(path):
                gcmd.respond_info(
                    "SA_FORM_TIP: T%d has no filament at the toolhead and none "
                    "at the entry sensor either — there is nothing to load or "
                    "form. Put a spool on this path first." % path)
                return
            gcmd.respond_info(
                "SA_FORM_TIP: T%d is empty at the toolhead — loading it first, "
                "then forming." % path)
            self._suppress_load_prompt = True
            try:
                self.gcode.run_script_from_command("SA_LOAD TOOL=%d" % path)
            except Exception:
                logging.exception("SA_FORM_TIP: load before forming failed")
                gcmd.respond_info(
                    "SA_FORM_TIP: that load did not complete — see above. "
                    "Nothing formed.")
                return
            finally:
                self._suppress_load_prompt = False
            if not self._toolhead_sensor_active(path):
                gcmd.respond_info(
                    "SA_FORM_TIP: the load finished but T%d's toolhead sensor "
                    "is still clear, so there is nothing at the nozzle to "
                    "form. Check the load before tuning a tip against it."
                    % path)
                return
            # The sensor alone is not enough: a tip can wedge past the
            # toolhead sensor and short of the melt. A load only marks the
            # path loaded once the fill actually went in.
            if self.path_states[path] != self.STATE_LOADED:
                gcmd.respond_info(
                    "SA_FORM_TIP: T%d's load did not complete — see above. "
                    "Nothing formed." % path)
                return

        if ov:
            gcmd.respond_info(
                "SA_FORM_TIP: overrides %s"
                % ", ".join("%s=%g" % (k, v) for k, v in sorted(ov.items())))

        is_printing = self.sequences._is_printing()
        self.sequences._park(gcmd, is_printing)
        self.sequences._switch_tool(gcmd, path)
        try:
            self.sequences.form_tip(gcmd, path, is_printing, ov, material)
        finally:
            # Formed and out of the melt, so nothing after this needs heat,
            # as after SA_UNLOAD's Branch A. The retract below is Branch B,
            # which never turns a heater off, so without this every tuning run
            # would leave the nozzle hot until idle_timeout. In a finally, so
            # a run that fails part way does not leave it hot either.
            self.gcode.run_script_from_command(
                "SET_HEATER_TEMPERATURE HEATER=%s TARGET=0"
                % self._extruder_names[path])
            gcmd.respond_info("SA: Heater off — filament clear of melt zone.")

        # Free the extruder so the filament can be wound out by hand: the
        # gears hold it otherwise.
        extruder_name = self._extruder_names[path]
        self.gcode.run_script_from_command(
            "SET_STEPPER_ENABLE STEPPER=%s ENABLE=0" % extruder_name)

        # Bring it back to the gate, where the tip can be looked at, rather
        # than leave a full Bowden to wind out by hand.
        #
        # Reuses SA_UNLOAD rather than duplicating its retract. After forming,
        # the path reads entry+extruder with the toolhead sensor clear, which
        # is Branch B, and Branch B only retracts; it does NOT form a tip. So
        # the tip just made is the one that arrives at the gate.
        #
        # UNLOAD=0 leaves the tip where it was formed.
        if gcmd.get_int('UNLOAD', 1) and self._entry_sensor_active(path):
            gcmd.respond_info(
                "SA_FORM_TIP: retracting to the gate so the tip can be "
                "reached — the tip itself is already made and Branch B does "
                "not re-form it.")
            try:
                self.gcode.run_script_from_command("SA_UNLOAD TOOL=%d" % path)
            except Exception:
                logging.exception("SA_FORM_TIP: retract after forming failed")
                gcmd.respond_info(
                    "SA_FORM_TIP: the tip is formed but the retract did not "
                    "finish — see above. Pull from the roll end to reach it.")
                return
            # The unload ends like a full one, with its own "what next?"
            # dialog. This run has said what comes next, so close it.
            if self._cal_state == 'unload_done':
                self.clear_cal_state()
            gcmd.respond_info(
                "SA_FORM_TIP: done. The tip is parked at the drive gear — pull "
                "it out from the entry side and measure. Target is under "
                "1.75mm across with no ball and no string.")
            return

        gcmd.respond_info(
            "SA_FORM_TIP: done. %s is disabled and the filament is left where "
            "it was formed — wind it out from the entry side to measure. "
            "Target is under 1.75mm across with no ball and no string."
            % extruder_name)

    def _cmd_respond(self, gcmd):
        """SA_RESPOND VALUE=x — deliver a console response to a waiting calibration routine."""
        value = gcmd.get('VALUE')
        gcmd.respond_info("SA: Response received: '%s'" % value)
        self.calibration.respond(gcmd, value)

    # ══════════════════════════════════════════════════════════════════════════
    # Klipper status — readable in macros as printer['autoloader']
    # ══════════════════════════════════════════════════════════════════════════

    def get_status(self, eventtime):
        enc_distances    = []
        entry_filament   = []
        toolhead_filament = []
        extruder_filament = []
        filament_loaded  = []

        for i in range(self.num_paths):
            d = self._encoder_distance(i)
            enc_distances.append(round(d, 2) if d is not None else -1.0)
            entry_filament.append(self._entry_sensor_active(i))
            toolhead_filament.append(self._toolhead_sensor_active(i))
            extruder_filament.append(self._extruder_sensor_active(i))
            filament_loaded.append(self.path_states[i] == self.STATE_LOADED)

        sel_pos = (self._selector_positions[self.current_path]
                   if self.current_path >= 0 else -1.0)

        status = {
            'num_paths'          : self.num_paths,
            'current_path'       : self.current_path,
            'servo_engaged'      : self._servo_is_engaged,
            'path_states'        : list(self.path_states),
            'encoder_dist'       : enc_distances,
            'entry_filament'     : entry_filament,
            'toolhead_filament'  : toolhead_filament,
            'extruder_filament'  : extruder_filament,
            'filament_loaded'    : filament_loaded,
            'selector_position'  : sel_pos,
            'path_materials'     : list(self.path_materials),
            'path_brands'        : list(self.path_brands),
            'path_product_lines' : list(self.path_product_lines),
            'path_color_names'   : list(self.path_color_names),
            'path_color_hexes'   : list(self.path_color_hexes),
            'path_color_types'   : list(self.path_color_types),
            'path_color_hex2s'   : list(self.path_color_hex2s),
            'path_color_hex3s'   : list(self.path_color_hex3s),
            'path_load_temps'    : list(self.path_load_temps),
            'path_purge_speeds'  : list(self.path_purge_speeds),
            'path_purge_lengths' : list(self.path_purge_lengths),
            # What a wipe kept aside, per path, '' where nothing is: the UIs
            # offer it as RESTORE on a path with filament and no profile.
            'path_stash_labels'  : [self._profile_label(self._stashed_profiles[i])
                                    if self._stashed_profiles.get(i) else ''
                                    for i in range(self.num_paths)],
            'path_stash_hexes'   : [str(self._stashed_profiles[i].get('color_hex')
                                        or '')
                                    if self._stashed_profiles.get(i) else ''
                                    for i in range(self.num_paths)],
            'material_pick'      : list(self._material_pick),
            'feed_speed'              : self.feed_speed,
            # Live: what the drive is being commanded at right now, and 0
            # once that move has finished. See SAMotion.note_drive_speed.
            'drive_speed'             : (
                self.drive_speed
                if eventtime < getattr(self, '_drive_speed_until', 0.0)
                else 0.0),
            'selector_speed'          : self.selector_speed,
            'purge_length'            : self.purge_length,
            'nozzle_distance'         : self.nozzle_distance,
            'nozzle_to_sensor_dist'   : self.nozzle_to_sensor_dist,
            'load_temperature'        : self.load_temperature,
            'engage_max_distance'     : self.engage_max_distance,
            'servo_engaged_angle'     : self.servo_engaged_angle,
            'servo_disengaged_angle'  : self.servo_disengaged_angle,
            'drive_dir_invert'        : bool(self.drive_dir_invert),
            'selector_dir_invert'     : bool(self.selector_dir_invert),
            'tip_form_temp'           : self.tip_form_temp,
            'tip_form_sever_dist'     : self.tip_form_sever_dist,
            'tip_form_cooling_pos'    : self.tip_form_cooling_pos,
            'tip_form_cooling_len'    : self.tip_form_cooling_len,
            'tip_form_cooling_moves'  : self.tip_form_cooling_moves,
            'encoder_max_speed'       : self._get_encoder_max_speed(),
            'encoder_max_speeds'      : self._get_encoder_max_speeds(),
            'high_speed_moves'        : self.high_speed_moves(),
            'blast_speed'             : self.blast_speed(),
            'bowden_lengths'          : list(self._bowden_lengths),
            'sensor_to_toolhead'      : list(self._sensor_to_toolhead),
            'toolhead_to_nozzle'      : list(self._toolhead_to_nozzle),
            'sensor_to_gear'          : list(self._sensor_to_gear),
            'toolhead_geom_ok'        : [self.th_measured(i)
                                         for i in range(self.num_paths)],
            # The guide grid renders ONE value per path, so give it the one
            # that matters: nozzle to extruder sensor, the span the tip former
            # aims past.
            'toolhead_geom_mm'        : [
                (self.th_nozzle_to_sensor(i) if self.th_measured(i) else 0.0)
                for i in range(self.num_paths)],
            'endstop_ok'              : bool(self._endstop_ok),
            'entry_sensor_ok'         : list(self._entry_sensor_ok),
            'toolhead_sensor_ok'      : list(self._toolhead_sensor_ok),
            'selector_positions'      : list(self._selector_positions),
            'encoder_mpp'             : [self._encoder_mm_per_pulse(i) or 0.0
                                         for i in range(self.num_paths)],
            'drive_rotation_distance' : self._get_drive_rotation_distance(),
            'cal_state'               : self._cal_state or '',
            # The step the waiting phase belongs to, derived in one place in
            # sa_calibration so a panel can follow the prompt instead of
            # re-deriving the mapping and drifting from it.
            'cal_step'                : (self.calibration._current_step()[0]
                                         or 0),
            'cal_step_name'           : (self.calibration._current_step()[1]
                                         or ''),
            'cal_step_total'          : self.calibration._STEP_TOTAL,
            # Dialog mode shows the guide as prompts, so no panel opens it.
            'guide_open'              : bool(self._guide_open
                                             and not self._guide_dialog),
            'guide_step'              : int(self._guide_step),
            'cal_path'                : self._cal_data.get('path', -1),
            'cal_prompt'              : self._cal_prompt or '',
        }
        # Built from the status just assembled, because the pages show live
        # values from it. Every UI renders this rather than keeping its own
        # copy of the steps, so no UI can disagree with the guide.
        status['guide_pages'] = self.calibration.guide_pages(status)
        fw = getattr(self, 'flow_watch', None)
        if fw is not None:
            status.update(fw.get_status())
        return status

    # ══════════════════════════════════════════════════════════════════════════
    # Klipper entry point
    # ══════════════════════════════════════════════════════════════════════════

def load_config(config):
    return Autoloader(config)
