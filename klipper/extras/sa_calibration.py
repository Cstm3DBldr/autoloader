# Autoloader calibration routines and the calibration guide
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# Each calibration command runs its first phase and prompts. SA_RESPOND
# VALUE=<answer> dispatches to the next phase, so nothing blocks waiting for
# input. The phase lives in owner._cal_state / owner._cal_data and is cleared
# on a Klipper restart. Calibrated values are written straight to
# save_variables and override the config defaults at klippy:ready. _GUIDE is
# the one definition of the calibration guide; every UI renders what
# guide_pages() resolves from it.

import sys, os as _os, re, math
_extras_dir = _os.path.dirname(_os.path.abspath(__file__))
if _extras_dir not in sys.path:
    sys.path.insert(0, _extras_dir)

NL = chr(10)

import ast as _ast
import logging


class SACalibration:

    def __init__(self, owner):
        self.owner = owner

    # ══════════════════════════════════════════════════════════════════════════
    # SA_RESPOND dispatch  (called from Autoloader._cmd_respond)
    # ══════════════════════════════════════════════════════════════════════════

    def respond(self, gcmd, value):
        """Route an SA_RESPOND value to the correct phase handler."""
        owner = self.owner
        state = owner._cal_state

        if state is None:
            gcmd.respond_info("SA: No calibration is waiting for input.")
            return

        val = value.strip()
        if val.lower() in ('abort', 'cancel'):
            self.close_ui_prompt(gcmd)
            self._abort(gcmd)
            return

        # A +/- tap from the numeric prompt: adjust and re-ask, staying in the
        # same phase rather than answering it.
        if val.lower().startswith('adj:'):
            self._numeric_adjust(gcmd, val[4:])
            return

        # SKIP STEP is answered here rather than in every phase handler: it
        # means "leave this one alone and move on", which is the same action
        # whatever question is on screen.
        if val.lower() == 'skipstep':
            self.close_ui_prompt(gcmd)
            self._skip_step(gcmd)
            return

        # A real answer closes the dialog; the next phase raises its own.
        self.close_ui_prompt(gcmd)

        try:
            if state.startswith('srv_'):
                self._srv_respond(gcmd, state, val)
            elif state.startswith('sen_'):
                self._sen_respond(gcmd, state, val)
            elif state.startswith('end_'):
                self._end_respond(gcmd, state, val)
            elif state.startswith('dir_'):
                self._dir_respond(gcmd, state, val)
            elif state.startswith('sel_'):
                self._sel_respond(gcmd, state, val)
            elif state.startswith('vf_'):
                self._vf_respond(gcmd, state, val)
            elif state.startswith('drv_'):
                self._drv_respond(gcmd, state, val)
            # Before the generic enc_ branch: these start with it too.
            elif state.startswith('enc_speed'):
                self._encspeed_respond(gcmd, state, val)
            elif state.startswith('enc_'):
                self._enc_respond(gcmd, state, val)
            elif state.startswith('bow_'):
                self._bow_respond(gcmd, state, val)
            elif state.startswith('thg_'):
                self._thg_respond(gcmd, state, val)
            elif state == 'load_purge':
                self.owner.sequences._load_purge_respond(gcmd, val)
            elif state == 'unload_done':
                self.owner.sequences._unload_done_respond(gcmd, val)
            else:
                gcmd.respond_info(
                    "SA CAL: Unknown calibration state '%s' — clearing." % state)
                self._clear()
        except Exception as e:
            logging.exception("SACalibration: error in respond()")
            self._clear()
            raise gcmd.error("SA CAL: %s" % str(e))

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _abort(self, gcmd):
        gcmd.respond_info("SA CAL: Calibration aborted.")
        # Stop anything that re-arms itself, or the sweep keeps running after
        # the phase it belongs to has been cleared.
        self._encspeed_disarm()
        self._sen_disarm()
        self._end_disarm(self.owner)
        self.owner.motion.servo_disengage()
        self._clear()
        if self.owner._guide_dialog:
            self._to_guide(gcmd, self.owner._guide_step)

    def _select_path(self, gcmd, path):
        """Put the carriage on *path* before driving filament through it.

        Homing alone is not enough: it leaves the carriage at T0's gate, and
        homing only when the position is untrusted drives at wherever the last
        operation left it. Every routine that drives filament for a path goes
        through here.
        """
        self.owner.sequences._ensure_selector(gcmd, path)

    def _assert_on_path(self, gcmd, path):
        """Refuse to drive filament when the carriage is not on *path*.

        Driving the wrong path looks healthy: the gear engages whatever is in
        front of it and the filament it pushes really moves.
        """
        cur = getattr(self.owner, 'current_path', -1)
        if cur == path:
            return True
        raise gcmd.error(
            "SA CAL: Carriage is on path %s but this is path %d. Refusing to "
            "drive filament at the wrong gate — run SA_SELECT TOOL=%d, or "
            "re-run this step so it selects for you."
            % ("none" if cur is None or cur < 0 else cur, path, path))

    def _safe_selector_move(self, motion, position_mm):
        """Disengage servo if engaged, move selector, restore servo state."""
        was_engaged = self.owner._servo_is_engaged
        if was_engaged:
            motion.servo_disengage()
        motion.selector_move_to(position_mm)
        if was_engaged:
            motion.servo_engage()

    def _clear(self):
        # One implementation of "clear the state and release what it held".
        self.owner.clear_cal_state()

    def _yes(self, value):
        return value.lower() in ('yes', 'y', '1', 'true', 'ok')

    # -- Prompts ---------------------------------------------------------------
    #
    # Every prompt goes out twice: as console text with copy-paste commands,
    # and as Klipper's `action:prompt_*` protocol, which KlipperScreen,
    # Mainsail and Fluidd all render. A native prompt needs no panel to be
    # open, and one emission keeps every UI asking the same question.

    _BTN_LABEL = {'yes': 'YES', 'no': 'NO', 'abort': 'ABORT'}
    _BTN_STYLE = {'yes': 'primary', 'no': 'secondary', 'abort': 'error'}

    SECT_EXPECT = "%s What to expect" % '✓'
    SECT_WARN   = "%s Watch out for" % '⚠'

    def _section(self, heading, items):
        """One marked block: a heading line, then bulleted lines."""
        if not items:
            return ""
        lines = [heading]
        for item in items:
            for part in str(item).split(NL):
                part = part.strip()
                if part:
                    lines.append("%s %s" % ('•', part))
        return NL.join(lines)

    def _emit_ui_prompt(self, gcmd, title, text, buttons, footer=(),
                        columns=None, expect=(), warn=(), restate=False,
                        ks_line=None):
        """Send one action:prompt_* sequence.

        `buttons` and `footer` are (label, value, style) triples; each becomes a
        button that runs `SA_RESPOND VALUE=<value>`. Each button group is a
        Gtk.FlowBox on KlipperScreen and re-flows to the screen width, so
        `columns` splits the buttons across several groups to get a fixed
        grid: columns=3 over six buttons gives 2x3.
        """
        # Remember it so a dismissed dialog can be brought back: closing the
        # prompt does not answer the question.
        try:
            self.owner._cal_data['_ui_last'] = (
                title, text, list(buttons), list(footer), columns)
        except Exception:
            pass

        # The step name, as the guide panel prints it above its body; the
        # title carries the step number.
        step_n, step_name = self._current_step()
        if step_name and not str(text).startswith(step_name):
            text = step_name + NL + NL + str(text)

        # Keep the guide on this phase's page on every UI.
        if step_n is not None:
            self.owner._guide_step = step_n

        for heading, items in ((self.SECT_EXPECT, expect),
                               (self.SECT_WARN, warn)):
            block = self._section(heading, items)
            if block:
                text = str(text) + NL + NL + block

        # Somewhere to go that is not ABORT. The phases are not reversible,
        # so there is no BACK, but skipping forward is always meaningful.
        footer = list(footer)
        if step_n is not None and step_n < self._STEP_TOTAL:
            footer = [("SKIP STEP", "skipstep", "secondary")] + footer

        r = gcmd.respond_raw
        try:
            # restate: the dialog is already on screen and only its contents
            # change. prompt_begin alone clears the text and buttons on both
            # UIs, so skipping prompt_end avoids a flash on every +/- tap.
            if not restate:
                r("// action:prompt_end")
            r("// action:prompt_begin %s" % title)
            # Each "//" line is a separate command, so a newline cannot be
            # sent inside one, and KlipperScreen's prompts.py assigns rather
            # than appends (`self.text = data.replace('prompt_text ', '')`),
            # keeping only the last prompt_text. So the body goes as one line.
            if ks_line:
                # Mainsail renders one paragraph per prompt_text while
                # KlipperScreen keeps only the last, so send the detail line
                # by line and end with ks_line. ks_line must make sense on its
                # own.
                for part in str(text).split(NL):
                    part = part.strip()
                    if part:
                        r("// action:prompt_text %s" % part)
                r("// action:prompt_text %s" % str(ks_line).strip())
            else:
                body = " ".join(
                    part.strip() for part in str(text).split(NL) if part.strip())
                r("// action:prompt_text %s" % body)
            if buttons:
                step = columns if columns and columns > 0 else len(buttons)
                for i in range(0, len(buttons), step):
                    r("// action:prompt_button_group_start")
                    for label, value, style in buttons[i:i + step]:
                        r("// action:prompt_button %s|SA_RESPOND VALUE=%s|%s"
                          % (label, value, style))
                    r("// action:prompt_button_group_end")
            for label, value, style in footer:
                r("// action:prompt_footer_button %s|SA_RESPOND VALUE=%s|%s"
                  % (label, value, style))
            r("// action:prompt_show")
        except Exception:
            logging.exception("SA CAL: failed to emit UI prompt")

    # The guide as dialogs. The touchscreen and the Mainsail plugin draw the
    # guide from the status object; stock Mainsail and Fluidd have no panel
    # for it, so SA_GUIDE DIALOG=1 shows each page as a dialog instead, with
    # the page's own buttons and BACK / NEXT / CLOSE.

    def show_guide_dialog(self, gcmd, page, total):
        """One resolved guide page (see guide_pages) as a dialog."""
        n = page['n']
        # Top to bottom on the web: the step, what it does, what to expect,
        # what to watch for, then where it stands, just above its buttons.
        # KlipperScreen keeps only the last prompt_text, so that last line
        # has to stand on its own: the live status, or on a per-tool page
        # the instruction to pick a tool. The touchscreen's own guide panel
        # shows the whole page either way.
        lines = [page['title'], page['hint']]
        for heading, items in ((self.SECT_EXPECT, page['expect']),
                               (self.SECT_WARN, page['warn'])):
            lines += self._section(heading, items).split(NL)
        last = (page['status'] or '').strip()
        if not last and page['grid']:
            last = "Pick a tool below to run this step on it."
        if last:
            lines.append(last)
        buttons = [(b['label'], b['gcode']) for b in page['buttons']]
        for cell in page['grid'] or ():
            label = "T%d" % cell['tool']
            if cell['value']:
                label += " " + cell['value']
            buttons.append((label, cell['gcode']))
        footer = []
        if n > 1:
            footer.append(("BACK", "SA_GUIDE STEP=%d" % (n - 1), "secondary"))
        if n < total:
            footer.append(("NEXT", "SA_GUIDE STEP=%d" % (n + 1), "primary"))
        footer.append(("CLOSE", "SA_GUIDE OPEN=0", "error"))

        r = gcmd.respond_raw
        r("// action:prompt_end")
        r("// action:prompt_begin Calibration guide — Step %d / %d" % (n, total))
        for line in lines:
            if line.strip():
                r("// action:prompt_text %s" % line.strip())
        for i in range(0, len(buttons), 3):
            r("// action:prompt_button_group_start")
            for label, gcode in buttons[i:i + 3]:
                r("// action:prompt_button %s|%s|primary" % (label, gcode))
            r("// action:prompt_button_group_end")
        for label, gcode, style in footer:
            r("// action:prompt_footer_button %s|%s|%s" % (label, gcode, style))
        r("// action:prompt_show")

    def close_ui_prompt(self, gcmd):
        """Dismiss any open prompt on every UI."""
        try:
            gcmd.respond_raw("// action:prompt_end")
        except Exception:
            pass

    def reraise_prompt(self, gcmd):
        """Show the waiting phase's prompt again.

        Closing a dialog does not answer its question, so asking for a
        calibration that is already running puts the question back.
        """
        last = self.owner._cal_data.get('_ui_last')
        if not last:
            return False
        title, text, buttons, footer, columns = last
        self._emit_ui_prompt(gcmd, title, text, buttons, footer, columns)
        return True

    def _busy(self, gcmd):
        """True if a calibration is already waiting; re-raises its prompt."""
        owner = self.owner
        if owner._cal_state is None:
            return False
        if self.reraise_prompt(gcmd):
            gcmd.respond_info(
                "SA CAL: Already at phase '%s' — prompt re-opened.\n"
                "  Answer it, or SA_RESPOND VALUE=abort to cancel."
                % owner._cal_state)
        else:
            gcmd.respond_info(
                "SA CAL: Calibration already in progress (state=%s).\n"
                "  SA_RESPOND VALUE=abort" % owner._cal_state)
        return True

    def _prompt(self, gcmd, message, *commands, **kw):
        """Print a message with copy-paste commands, and raise the same
        question on every UI.

        Keyword options:
          choices -- [(label, value), ...] for a fixed set of answers
          numeric -- {'value': float, 'unit': str, 'steps': (...)} for a value
                     the operator dials in; see _numeric_prompt
        """
        detail = kw.get('detail')
        self.owner._cal_prompt = message
        lines = [
            "",
            "SA CAL: " + message,
            "",
        ]
        if detail:
            lines.extend(str(detail).split(NL))
            lines.append("")
        for cmd in commands:
            lines.append("  " + cmd)
        lines.append("")
        gcmd.respond_info("\n".join(lines))

        numeric = kw.get('numeric')
        if numeric is not None:
            self._numeric_prompt(gcmd, message, **numeric)
            return

        choices = kw.get('choices')
        if choices is None:
            # Derive the answers from the commands being printed. A command
            # carrying a parenthetical is a fill-in-the-blank template, not a
            # choice.
            choices = []
            for cmd in commands:
                m = re.match(r'^SA_RESPOND\s+VALUE=(\S+)\s*$', cmd.strip())
                if not m:
                    continue
                val = m.group(1)
                choices.append((self._BTN_LABEL.get(val.lower(), val.upper()),
                                val))
        if not choices:
            return

        # A choice may carry its own style as a third element; otherwise it
        # falls back to the yes/no/abort mapping.
        buttons = []
        for c in choices:
            if len(c) == 3:
                buttons.append(tuple(c))
            else:
                lbl, val = c
                buttons.append((lbl, val,
                                self._BTN_STYLE.get(str(val).lower(),
                                                    'default')))
        # The detail goes into the dialog too: on a touchscreen, a question
        # whose numbers went only to the console cannot be answered.
        body = message if not detail else (message + NL + NL + str(detail))
        self._emit_ui_prompt(
            gcmd, self._ui_title(), body, buttons,
            footer=[("ABORT", "abort", "error")],
            columns=kw.get('columns'),
            expect=kw.get('expect', ()), warn=kw.get('warn', ()))

    _PATH_STYLE = {'loaded': 'primary', 'partial': 'info'}

    def _path_choices(self):
        """Path buttons for a "which path?" prompt, colored by path state."""
        owner  = self.owner
        states = list(getattr(owner, 'path_states', []) or [])
        out = []
        for i in range(owner.num_paths):
            st = states[i] if i < len(states) else 'unknown'
            out.append(("T%d" % i, str(i),
                        self._PATH_STYLE.get(st, 'secondary')))
        return out

    # ── Where am I? ───────────────────────────────────────────────────────────
    #
    # A phase maps to a guide step by its state prefix, and a finished
    # command by its name, so both land on the page that describes them.

    # ══════════════════════════════════════════════════════════════════════
    # The guide. One definition; every UI renders from it.
    # ══════════════════════════════════════════════════════════════════════
    #
    # Keys:
    #   title    heading
    #   status   which live line to resolve, or None
    #   hint     what this step does, in a sentence or two
    #   buttons  [(label, gcode)] -- plain, run as-is
    #   grid     (status_field | None, fmt, gcode) -- a per-path row of
    #            buttons; {t} in the gcode is the path number
    #   expect   what should happen
    #   warn     what to do when it does not
    _GUIDE = [
        {'title': "Motor direction check", 'status': 'motors',
         'hint': "Buzz each motor and answer which way it moved. Answering "
                 "'wrong way' flips that motor in software, saves it, and "
                 "buzzes again so you can check the fix.",
         'buttons': [("BUZZ DRIVE", "SA_BUZZ_CHECK MOTOR=drive"),
                     ("BUZZ SELECTOR", "SA_BUZZ_CHECK MOTOR=selector")],
         'grid': None,
         'expect': ["Drive: first move pushes filament toward the toolhead.",
                    "Selector: first move travels away from the endstop, "
                    "toward higher path numbers.",
                    "Both buzz, return to where they started, then ask which "
                    "way they went."],
         'warn': ["No movement — check motor wiring and driver power.",
                  "Wrong direction — answer WRONG WAY; no rewiring needed.",
                  "Very weak — raise that motor's run_current, in user.cfg."]},

        {'title': "Test the selector endstop", 'status': 'endstop',
         'hint': "Move the selector carriage by hand onto the endstop and off "
                 "again while this watches. Nothing is driven.",
         'buttons': [("TEST ENDSTOP", "SA_TEST_ENDSTOP DURATION=30")],
         'grid': None,
         'expect': ["Reads open off the switch and TRIGGERED on it, reporting "
                    "every change.",
                    "It ends with ENDSTOP OK only after seeing BOTH states, so "
                    "a switch stuck either way fails rather than passing."],
         'warn': ["Never triggers — check wiring and the SA_SELECTOR_STOP pin.",
                  "Always triggered — polarity is inverted; check the '^' or "
                  "'^!' on the endstop pin.",
                  "Do not run HOME until this passes: homing is the first "
                  "thing that trusts the switch, and it finds out by driving "
                  "the carriage at it."]},

        {'title': "Entry sensor check (per tool)", 'status': None,
         'hint': "Per path. Push filament into the entry by hand and pull it "
                 "out again. Nothing is driven.",
         'buttons': [],
         'grid': ('entry_sensor_ok', "proved", "SA_TEST_ENTRY_SENSORS TOOL={t}"),
         'expect': ["Empty reads CLEAR, filament reads FILAMENT, and it clears "
                    "again when you pull it out.",
                    "All three have to happen — a sensor stuck on is as bad as "
                    "one that never triggers."],
         'warn': ["Reads FILAMENT while empty — the pin is inverted; add or "
                  "remove the '!' on that sensor's switch_pin.",
                  "Never changes — check the connector, and that the lever "
                  "actually moves when filament passes.",
                  "A load waits on this sensor and a runout is declared by it, "
                  "so a bad one means a path that never starts or never stops."]},

        {'title': "Home the selector", 'status': 'homed',
         'hint': "Moves the selector to the physical endstop and zeros its "
                 "position. Required before any selector movement.",
         'buttons': [("HOME SELECTOR", "SA_HOME")],
         'grid': None,
         'expect': ["Moves toward the endstop, slows, touches, backs off and "
                    "touches again to confirm."],
         'warn': ["Moves away from the endstop — go back to step 1 and answer "
                  "WRONG WAY for the selector.",
                  "Never triggers — check the endstop wiring and pin.",
                  "Slams hard — reduce selector_homing_speed."]},

        {'title': "Calibrate selector positions", 'status': 'selector',
         'hint': "Drives the carriage into the far end of the rail at reduced "
                 "current, homes back to measure the total travel, and "
                 "divides it into even path positions. You confirm each one "
                 "before it saves. The far end must be at the last path: "
                 "without a stop there, press ADJUST, then END OFFSET, until "
                 "the last path lines up.",
         'buttons': [("CAL SELECTOR", "SA_CALIBRATE_SELECTOR")],
         'grid': None,
         'expect': ["Homes, runs out to the far end and grinds there briefly, "
                    "then homes back.",
                    "Then offers a button per path so you can see each one "
                    "centered before saving, and adjust gate width or end "
                    "offset with the carriage following as you dial."],
         'warn': ["Stops short of the far end — raise selector_cal_current, "
                  "or selector_max_travel if the rail is longer.",
                  "Hits the far end hard — lower selector_cal_current.",
                  "Spacing wrong — check the rail is unobstructed and re-run."]},

        {'title': "Calibrate the engage servo", 'status': 'servo',
         'hint': "Load filament to the drive gear first. You will be asked to "
                 "REMOVE the servo arm before anything moves, refit it at the "
                 "rest position, then step toward the gear until it grips.",
         'buttons': [("CAL SERVO", "SA_CALIBRATE_SERVO")],
         'grid': None,
         'expect': ["Arm off, servo moves to rest, refit the arm resting "
                    "against the servo body and away from the drive gear.",
                    "Then step in 1/5/10° until the gear just grips, and save. "
                    "Effective immediately, no restart."],
         'warn': ["Take the arm OFF when asked. Fitted at the wrong angle its "
                  "whole travel is a hard stop and the gears strip in seconds.",
                  "Arm moves away from the gear as the angle rises — the servo "
                  "is reversed; press WRONG WAY.",
                  "Near the grip point move in 1° steps."]},

        {'title': "Calibrate drive rotation distance", 'status': 'drive',
         'hint': "Filament must reach the drive gear. The gear holds it and "
                 "the motor is released, so the knob feeds it: set the tip "
                 "flush with the gate exit, it feeds, and you measure what is "
                 "sticking out. No tape or marker.",
         'buttons': [("CAL DRIVE", "SA_CALIBRATE_DRIVE")],
         'grid': None,
         'expect': ["Three passes, averaged. Measure from the gate exit to the "
                    "tip each time and enter what you read."],
         'warn': ["No movement — check the gear grips and the servo is engaged.",
                  "Filament slips — tighten the idler, or re-run the servo step "
                  "for a firmer engage angle.",
                  "Passes disagree by more than a few percent — that is "
                  "measurement scatter, not the machine; re-seat and repeat."]},

        {'title': "Encoder mm/pulse (per tool)", 'status': None,
         'hint': "Per path. Sets how far one encoder count means. Feeds until "
                 "the encoder reads the datum, you measure what came out of "
                 "the gate, three times, averaged.",
         'buttons': [],
         'grid': ('encoder_mpp', "%.4f", "SA_CALIBRATE_ENCODER TOOL={t}"),
         'expect': ["Most of the datum is fed in one continuous move, then "
                    "the last 50mm in small steps.",
                    "Three passes at the same starting value, so they are "
                    "three samples rather than a chain.",
                    "The path is parked once its value is saved, so it ends "
                    "ready rather than with the tip at the gate.",
                    "The spread is shown next to the mean; passes disagreeing "
                    "by more than a few percent are refused rather than "
                    "averaged into a confident wrong answer."],
         'warn': ["Value near zero — the encoder is not counting; check the "
                  "wiring and pin.",
                  "Paths differ by more than about 1% — the odd one out is "
                  "worth looking at rather than accepting.",
                  "Every distance downstream is measured in these units, so "
                  "Bowden lengths must be re-measured after this changes."]},

        {'title': "Encoder max speed", 'status': 'enc_speed',
         'hint': "Finds the fastest feed each encoder still counts accurately. "
                 "Test one path, or every path parked at its gate in turn. "
                 "The filament must be parked, not loaded: each pass feeds "
                 "forward from the gate.",
         'buttons': [("TEST ALL PATHS", "SA_CALIBRATE_ENCODER_SPEED")],
         'grid': ('encoder_max_speeds', "%.0fmm/s",
                  "SA_CALIBRATE_ENCODER_SPEED TOOL={t}"),
         'expect': ["The slowest pass is the reference: at that speed the "
                    "encoder cannot alias, so what it reads is this path's "
                    "scale. Every later pass is measured against it, which is "
                    "why the figures start at zero -- a mm_per_pulse a few "
                    "percent out would otherwise be charged to whichever speed "
                    "is on screen.",
                    "Speed climbs until the encoder falls behind, then stops "
                    "and shows the result for that path.",
                    "Testing all paths lists them side by side so a slow one "
                    "stands out, and any of them can be retested alone. A "
                    "loaded or empty path is skipped and listed.",
                    "The results screen asks before saving anything. The "
                    "shared speed it saves is the slowest path's, counting "
                    "paths tested before as well as this run's."],
         'warn': ["A path loaded to its toolhead is refused: unload it first. "
                  "Each pass feeds up to 70% of the Bowden forward from the "
                  "gate, which a loaded path has no room for.",
                  "One path far below the others — usually mechanical: a tight "
                  "tube, a dirty or slipping encoder wheel.",
                  "Fails at the slowest speed too — that is the channel, not "
                  "the speed. Check the wheel and its wiring.",
                  "The shared speed is the slowest path's, so fix a bad path "
                  "rather than accepting the number it produces."]},

        {'title': "Toolhead sensor check (per tool)", 'status': None,
         'hint': "Per path. It changes to that toolhead and brings it to the "
                 "middle of the bed first, so pick a path only when the "
                 "printer is clear. Then, with the Bowden off: push a scrap of "
                 "filament into the inlet, feed it past the gears by hand, and "
                 "pull it out. Last, feed it down until it stops in the "
                 "hotend and press MEASURE.",
         'buttons': [],
         'grid': ('toolhead_sensor_ok', "proved",
                  "SA_TEST_TOOLHEAD_SENSORS TOOL={t}"),
         'expect': ["It asks before the toolchange, and does nothing until "
                    "you say the printer is clear.",
                    "Both read CLEAR when empty.",
                    "The extruder sensor sees the filament BEFORE the toolhead "
                    "one — that ordering is the point of the test.",
                    "Both clear again on the way out.",
                    "Last, the extruder motor turns off so its knob turns. "
                    "Feed filament down until it stops, cold, at the bottom "
                    "of the hotend, and press MEASURE. The extruder pulls it "
                    "back until the toolhead sensor clears and asks before "
                    "saving that distance: toolhead sensor to the melt, how "
                    "far every load fills past the sensor."],
         'warn': ["The far sensor triggers first — they are crossed. Swap the "
                  "two connectors or the two pins.",
                  "Reads FILAMENT while empty — that pin is inverted.",
                  "Do this before the Bowden step: that one blasts filament "
                  "most of a meter at speed and stops on the extruder sensor. "
                  "Crossed, it stops on a sensor the filament has not reached, "
                  "at the gears.",
                  "MEASURE says the sensor still reads filament after the "
                  "whole pull: the extruder is not gripping. Close its latch "
                  "and press MEASURE again.",
                  "Straight after an unload the nozzle is near 100°C. The "
                  "screen shows it cooling and asks for the filament once it "
                  "is under 50°C, a few minutes.",
                  "One head far off the others — the filament stopped on "
                  "something above the hotend, or that nozzle holds old "
                  "plastic higher up. Measure it again after a load and "
                  "unload."]},

        {'title': "Bowden tube length (per tool)", 'status': None,
         'hint': "Per path. Feeds from the drive gear until the extruder "
                 "sensor triggers and records the distance. Needs the encoder "
                 "calibrated and the toolhead sensors proven first.",
         'buttons': [],
         'grid': ('bowden_lengths', "%.0fmm", "SA_CALIBRATE_BOWDEN TOOL={t}"),
         'expect': ["Filament loads until the extruder sensor triggers; the "
                    "distance is saved per path.",
                    "Paths should agree to within about 10mm unless the tubes "
                    "are genuinely different lengths."],
         'warn': ["Sensor never triggers — go back and run the toolhead sensor "
                  "test.",
                  "Distance too short — the filament may have buckled; check "
                  "the tube routing.",
                  "This is stored in encoder millimeters, so re-measure it "
                  "whenever mm/pulse changes."]},

        {'title': "Toolhead geometry (per tool)", 'status': 'toolhead_geom',
         'hint': "Per path. Measures the two distances between the toolhead "
                 "sensors and the gears with this path's own encoder, cold, "
                 "then parks the filament back at the gate. Needs the Bowden "
                 "step done and the toolhead EMPTY. The third, toolhead "
                 "sensor to the melt, is the last part of the toolhead sensor "
                 "check.",
         'buttons': [],
         'grid': ('toolhead_geom_mm', "%.1fmm",
                  "SA_CALIBRATE_TOOLHEAD TOOL={t}"),
         'expect': ["Two run on their own and cold: the span between the two "
                    "toolhead sensors, then the gear nip — found by retracting "
                    "until the extruder stops moving filament, which the "
                    "encoder can see because it is fixed on this lane.",
                    "It feeds to the toolhead sensor twice and prints both "
                    "readings. They should agree within a millimeter or two.",
                    "Nothing heats. It parks the filament back at the gate, "
                    "then asks before saving the two distances."],
         'warn': ["\"The extruder never lost grip\" — the encoder is not "
                  "counting on this lane, or the drive did not release. "
                  "Nothing was measured; no value is saved.",
                  "The two repeat readings disagree by more than a couple of "
                  "millimeters — a slipping encoder wheel or a tight tube.",
                  "Measure it again after any toolhead change — a different "
                  "hotend or extruder moves every one of these."]},

        {'title': "Full speed", 'status': 'high_speed',
         'hint': "Test each path with its button below: a parked path "
                 "loads and a loaded one unloads. Do each once at slow speed "
                 "and watch it work, then turn on full speed and do them "
                 "again -- that finishes the guide. The same switch is in "
                 "Settings, for troubleshooting later.",
         'buttons': [("FULL SPEED ON", "SA_HIGH_SPEED ENABLE=1"),
                     ("SLOW", "SA_HIGH_SPEED ENABLE=0")],
         # Resolved per path by _load_test_cell: the action follows the state.
         'grid': ('path_states', None, 'load_test'),
         'expect': ["Slow, every blast and unload blast runs at feed_speed, "
                    "so a first load is the whole sequence at a pace you can "
                    "follow. Nothing else about it changes.",
                    "Full speed, they run at the encoder's measured top "
                    "speed (step 9), which is what makes a load take seconds "
                    "rather than most of a minute."],
         'warn': ["Turn it back to slow before chasing a load fault: the same "
                  "sequence, slow enough to see where it goes wrong.",
                  "Never measured the encoder's speed? Full speed then means "
                  "75mm/s, a guess -- run step 9 first."]},
    ]

    _STEP_TOTAL = 13
    _STEP_NAMES = {
        1: "Motor direction",
        2: "Endstop test",
        3: "Entry sensors",
        4: "Home selector",
        5: "Selector positions",
        6: "Servo engage angle",
        7: "Drive rotation distance",
        8: "Encoder mm/pulse",
        9: "Encoder speed",
        10: "Toolhead sensors",
        11: "Bowden length",
        12: "Toolhead geometry",
        13: "Full speed",
    }

    # Longest prefix first, so SA_CALIBRATE_ENCODER_SPEED is not read as
    # SA_CALIBRATE_ENCODER. check_drift.py checks this order.
    _STEP_BY_COMMAND = (
        ("SA_BUZZ_CHECK",               1),
        ("SA_TEST_ENDSTOP",             2),
        ("SA_TEST_ENTRY_SENSORS",       3),
        ("SA_HOME",                     4),
        ("SA_CALIBRATE_SELECTOR",       5),
        ("SA_CALIBRATE_SERVO",          6),
        ("SA_CALIBRATE_DRIVE",          7),
        ("SA_CALIBRATE_ENCODER_SPEED",  9),
        ("SA_CALIBRATE_ENCODER",        8),
        ("SA_TEST_TOOLHEAD_SENSORS",   10),
        ("SA_CALIBRATE_BOWDEN",        11),
        ("SA_CALIBRATE_TOOLHEAD",      12),
        ("SA_HIGH_SPEED",              13),
    )

    # load_purge and unload_done are absent on purpose: they are load/unload
    # flows, not calibration steps.
    _STEP_BY_STATE = (
        ("dir_", 1),
        ("end_", 2),
        ("sen_entry", 3),
        ("sel_", 5),
        ("srv_", 6),
        ("drv_", 7),
        # More specific first: the loop takes the first match, and
        # "enc_speed_run" starts with "enc_" too.
        ("enc_speed", 9),
        ("enc_", 8),
        ("sen_th", 10),
        ("bow_", 11),
        ("thg_", 12),
    )

    @classmethod
    def _step_for_command(cls, cmd):
        text = (cmd or "").strip().upper()
        best = None
        for prefix, step in cls._STEP_BY_COMMAND:
            if text.startswith(prefix):
                if best is None or len(prefix) > len(best[0]):
                    best = (prefix, step)
        return best[1] if best else None

    def _current_step(self):
        """(number, name) for the phase now waiting, or (None, None)."""
        st = (self.owner._cal_state or "").lower()
        if not st:
            return None, None
        n = None
        for prefix, step in self._STEP_BY_STATE:
            if st.startswith(prefix):
                n = step
                break
        if n is None:
            return None, None
        return n, self._STEP_NAMES.get(n, "")

    def _ui_title(self):
        """Prompt heading, matching the guide panel's own title."""
        n, _name = self._current_step()
        if n is not None:
            return "Calibration — Step %d / %d" % (n, self._STEP_TOTAL)
        return "Autoloader Calibration"

    # -- Numeric entry without a numpad ----------------------------------------
    #
    # The prompt protocol has buttons and text but no text entry, so a measured
    # value is dialed in with coarse-to-fine steps and confirmed. The value
    # lives in _cal_data between taps, and each tap re-sends the prompt with
    # the running value in the text and in ACCEPT.

    _NUM_STEPS = (10.0, 1.0, 0.1)

    def _numeric_prompt(self, gcmd, message, value=0.0, unit='mm', steps=None):
        d = self.owner._cal_data
        d['_np_val']   = float(value)
        d['_np_msg']   = message
        d['_np_unit']  = unit
        d['_np_steps'] = tuple(steps or self._NUM_STEPS)
        self._numeric_render(gcmd)

    def _numeric_render(self, gcmd, restate=False):
        d     = self.owner._cal_data
        val   = float(d.get('_np_val', 0.0))
        unit  = d.get('_np_unit', 'mm')
        steps = d.get('_np_steps', self._NUM_STEPS)

        buttons = []
        for st in sorted(steps, reverse=True):
            buttons.append(("-%g" % st, "adj:-%g" % st, 'secondary'))
        for st in sorted(steps):
            buttons.append(("+%g" % st, "adj:+%g" % st, 'primary'))

        text = "%s\n\nCurrent: %.2f %s" % (d.get('_np_msg', ''), val, unit)
        # One row of decrements above one row of increments, the coarse step
        # at the outside of each, so the pair reads as a mirrored scale.
        self._emit_ui_prompt(
            gcmd, self._ui_title(), text, buttons,
            footer=[("ACCEPT  %.2f %s" % (val, unit), "%.4f" % val, 'primary'),
                    ("ABORT", "abort", "error")],
            columns=len(steps), restate=restate)

    def _numeric_adjust(self, gcmd, delta):
        """Apply one +/- tap and re-raise the prompt with the new value."""
        d = self.owner._cal_data
        if '_np_val' not in d:
            gcmd.respond_info("SA: No value is being entered.")
            return
        try:
            d['_np_val'] = max(0.0, float(d['_np_val']) + float(delta))
        except ValueError:
            return
        # The servo phase moves to the new angle as you step, so the operator
        # is watching the mechanism rather than reading a number.
        if (self.owner._cal_state or '').startswith('srv_'):
            self._srv_render(gcmd, restate=True)
            return
        if self.owner._cal_state == 'sel_tune':
            self._sel_tune_render(gcmd, restate=True)
            return
        self._numeric_render(gcmd, restate=True)

    def _save_variables(self, updates):
        """Persist several calibration values in one file rewrite.

        Each SAVE_VARIABLE rewrites variables.cfg synchronously, and the
        single-threaded host stops feeding the MCUs meanwhile; a run of them
        can trip "Timer too close". Values are literal_eval'd as SAVE_VARIABLE
        does with an unquoted VALUE=, so "24.69" stays a float and "True" a
        bool.
        """
        parsed = {}
        for key, value in updates.items():
            if isinstance(value, str):
                try:
                    value = _ast.literal_eval(value)
                except (ValueError, SyntaxError):
                    pass
            parsed[key] = value
        self.owner._persist_variables(parsed)

    def _save_variable(self, key, value):
        """Write a calibration value to save_variables; no restart needed."""
        self.owner.gcode.run_script_from_command(
            "SAVE_VARIABLE VARIABLE=%s VALUE=%s" % (key, str(value)))

    # ══════════════════════════════════════════════════════════════════════════
    # SA_CALIBRATE_SELECTOR
    # ══════════════════════════════════════════════════════════════════════════

    def calibrate_selector_auto(self, gcmd):
        """Phase 0 — automated sweep + measurement, then prompt to accept."""
        owner  = self.owner
        motion = owner.motion
        sn     = owner._sel_name()

        if owner._cal_state is not None:
            self._busy(gcmd)
            return

        gcmd.respond_info(
            "SA SELECTOR CALIBRATION\n"
            "========================\n"
            "Homing → sweep to far stop → home back → calculate positions.\n"
            "No filament loaded. Servo must be free.")

        # ── Home ──────────────────────────────────────────────────────────────
        gcmd.respond_info("SA CAL: Homing...")
        motion.selector_home()

        # ── Stepper object for MCU position measurement ───────────────────────
        sel_obj   = owner.printer.lookup_object('manual_stepper sa_selector')
        stepper   = sel_obj.get_steppers()[0]
        step_dist = stepper.get_step_dist()

        # ── Sweep to the far wall ────────────────────────────────────────────
        # Overshoot at reduced current: a brief grind at the far wall is
        # acceptable for a one-time calibration. Accuracy comes from homing
        # back, not from detecting the far stop.
        far_target = owner.selector_max_travel + 30.0

        owner.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s ENABLE=1" % sn)
        owner.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s SET_POSITION=0" % sn)
        cal_current = owner.selector_cal_current
        sign = motion._sel_sign()
        motion.selector_full_current()  # reads the run current before lowering it
        owner.gcode.run_script_from_command(
            "SET_TMC_CURRENT STEPPER=%s CURRENT=%.3f" % (sn, cal_current))
        gcmd.respond_info("SA CAL: Sweeping to far wall (%.0fmm) at %.2fA..." % (far_target, cal_current))
        owner.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s MOVE=%.2f SPEED=%.1f SYNC=1"
            % (sn, sign * far_target, owner.selector_homing_speed))
        owner.gcode.run_script_from_command("M400")
        motion.selector_full_current()
        owner.reactor.pause(owner.reactor.monotonic() + 0.3)
        gcmd.respond_info("SA CAL: Sweep complete.")

        # ── Zero at far wall, home back to measure total travel ───────────────
        owner.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s SET_POSITION=0" % sn)
        mcu_far = stepper.get_mcu_position()
        home_target = -(owner.selector_max_travel + 50.0)

        gcmd.respond_info("SA CAL: Homing back to measure total travel...")
        owner.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s MOVE=%.1f SPEED=%.1f STOP_ON_ENDSTOP=%s"
            % (sn, sign * home_target, owner.selector_homing_speed,
               motion.stop_on_endstop()))
        owner.gcode.run_script_from_command("M400")

        mcu_home     = stepper.get_mcu_position()
        total_travel = abs(mcu_far - mcu_home) * step_dist
        owner.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s SET_POSITION=0" % sn)

        gcmd.respond_info(
            "SA CAL: MCU steps far=%d  home=%d  delta=%d  step_dist=%.5fmm\n"
            "SA CAL: Total travel: %.2fmm"
            % (mcu_far, mcu_home, abs(mcu_far - mcu_home), step_dist, total_travel))

        # ── Restore internal state ────────────────────────────────────────────
        motion.selector_hold_current()
        owner.motion._selector_position = 0.0
        owner.current_path = -1

        # ── Calculate positions ───────────────────────────────────────────────
        n          = owner.num_paths
        end_offset = owner.selector_end_offset
        path_width = owner.path_width
        usable     = total_travel - end_offset

        if n == 1:
            positions = [0.0]
            spacing   = 0.0
        else:
            if usable < (n - 1) * 5.0:
                raise gcmd.error(
                    "SA CAL: Usable travel %.1fmm (total %.1fmm - offset %.1fmm) "
                    "too short for %d paths. "
                    "Check assembly or reduce selector_end_offset."
                    % (usable, total_travel, end_offset, n))
            spacing   = usable / float(n - 1)
            positions = [round(i * spacing, 2) for i in range(n)]

        offset_note = ""
        if end_offset != 0.0:
            offset_note = ("  end_offset %.2fmm  usable %.2fmm\n"
                           % (end_offset, usable))
        width_note  = ""
        if path_width > 0.0:
            width_note = (
                "  path_width configured %.1fmm  calculated %.2fmm  "
                "delta %.2fmm\n" % (path_width, spacing, abs(spacing - path_width)))

        pos_lines = "\n".join(
            "  Path %d: %.2fmm" % (i, p) for i, p in enumerate(positions))
        gcmd.respond_info(
            "SA CAL: Total travel %.2fmm → %d paths  spacing %.2fmm\n%s%s%s"
            % (total_travel, n, spacing, offset_note, width_note, pos_lines))

        owner._cal_data  = {'positions': positions, 'total_travel': total_travel,
                            'summary': ("Total travel %.2fmm over %d paths, "
                                        "spacing %.2fmm"
                                        % (total_travel, n, spacing)
                                        + NL + offset_note + width_note),
                            'at': None}
        owner._cal_state = 'sel_confirm'
        self._sel_confirm_render(gcmd)

    def _sel_confirm_render(self, gcmd):
        """Show the computed positions, with a button to drive to each one."""
        owner     = self.owner
        d         = owner._cal_data
        positions = d.get('positions') or []
        at        = d.get('at')

        lines = []
        for i, pos in enumerate(positions):
            lines.append("%s Path %d: %.2fmm"
                         % ("->" if at == i else "  ", i, pos))

        buttons = [("T%d" % i, "go:%d" % i,
                    "primary" if at == i else "secondary")
                   for i in range(len(positions))]
        buttons.append(("SAVE THESE", "yes", "primary"))
        buttons.append(("ADJUST", "no", "warning"))

        note = ("Press a path to drive the carriage there and check it lines "
                "up. The drive gear is released first, so nothing grips the "
                "filament while you look.")
        if at is not None:
            note = ("Carriage is at path %d. Check it is centered, then try "
                    "another or save." % at)

        self._emit_ui_prompt(
            gcmd, self._ui_title(),
            ("Accept these positions?" + NL + NL
             + str(d.get('summary', '')) + NL.join(lines) + NL + NL
             + note),
            buttons,
            footer=[("ABORT", "abort", "error")],
            columns=3)
        owner._cal_prompt = "Accept these positions?"

    def _guide_status(self, key, st):
        """The live one-liner for a page: (text, tone).

        Resolved here so every UI answers "is this done yet" the same way.
        tone is 'ok' | 'warn' | 'idle'.
        """
        owner = self.owner
        if key == 'motors':
            drv = bool(st.get('drive_dir_invert'))
            sel = bool(st.get('selector_dir_invert'))
            return ("Direction: drive %s · selector %s"
                    % ("INVERTED" if drv else "normal",
                       "INVERTED" if sel else "normal"),
                    'warn' if (drv or sel) else 'idle')
        if key == 'toolhead_geom':
            ok  = list(st.get('toolhead_geom_ok') or [])
            num = int(st.get('num_paths') or 0)
            done = sum(1 for v in ok[:num] if v)
            if done == 0:
                return ("Not measured — using the config defaults", 'warn')
            stg = list(st.get('sensor_to_gear') or [])
            stt = list(st.get('sensor_to_toolhead') or [])
            ttn = list(st.get('toolhead_to_nozzle') or [])
            # Every measured path, not just the first.
            vals = []
            for i in range(min(num, len(stg), len(stt), len(ttn))):
                if stg[i] and stt[i] and ttn[i]:
                    vals.append((max(0.0, stt[i] - stg[i]) + ttn[i], i))
            if not vals:
                return ("%d/%d measured" % (done, num),
                        'ok' if done >= num else 'warn')
            lo, hi = min(vals), max(vals)
            tone = 'ok' if done >= num else 'warn'
            if len(vals) == 1:
                return ("%d/%d measured — T%d gears to melt %.1fmm"
                        % (done, num, lo[1], lo[0]), tone)
            spread = hi[0] - lo[0]
            # The toolheads are nominally identical, so the spread is the
            # reading that matters: it shows the one that is out.
            txt = ("%d/%d measured — gears to melt %.1f-%.1fmm"
                   % (done, num, lo[0], hi[0]))
            if spread > 5.0:
                txt += ", T%d is %.1fmm off the rest" % (hi[1], spread)
                tone = 'warn'
            return (txt, tone)
        if key == 'homed':
            if owner._selector_homed:
                return ("Homed", 'ok')
            if getattr(owner, '_selector_position_restored', False):
                # A restored position has no evidence behind it; say so
                # rather than a bare "Not homed".
                return ("Position restored from last session — not homed", 'warn')
            return ("Not homed", 'warn')
        if key == 'selector':
            pos = list(st.get('selector_positions') or [])
            done = bool(pos) and any(abs(pos[i] - i * 21.0) > 1.0
                                     for i in range(len(pos)))
            if not done:
                return ("Using defaults — run to calibrate", 'warn')
            return ("  ".join("T%d %.1f" % (i, pos[i])
                              for i in range(len(pos))), 'ok')
        if key == 'servo':
            return ("Engaged %.0f°   Disengaged %.0f°"
                    % (float(st.get('servo_engaged_angle') or 0.0),
                       float(st.get('servo_disengaged_angle') or 0.0)), 'idle')
        if key == 'drive':
            rd = float(st.get('drive_rotation_distance') or 0.0)
            return (("rotation_distance %.4f" % rd) if rd > 0
                    else "Not calibrated", 'ok' if rd > 0 else 'warn')
        if key == 'endstop':
            # Whether it has been proved, not what the pin reads now: reading
            # the pin means QUERY_ENDSTOPS, and this runs on every status query.
            if bool(st.get('endstop_ok')):
                return ("Proved — both states seen", 'ok')
            return ("Not tested", 'warn')
        if key == 'high_speed':
            spd = float(st.get('blast_speed') or 0.0)
            if st.get('high_speed_moves'):
                return ("Full speed — blasts at %.0fmm/s" % spd, 'ok')
            return ("Slow — blasts at %.0fmm/s (feed_speed)" % spd, 'warn')
        if key == 'enc_speed':
            mx = float(st.get('encoder_max_speed') or 0.0)
            if mx <= 0:
                return ("Not calibrated — blast defaults to 75mm/s", 'warn')
            # The blast runs at the saved figure, with no derate.
            return ("Max %.0fmm/s — blasts at this speed" % mx, 'ok')
        return ("", 'idle')

    @staticmethod
    def _load_test_cell(t, state):
        """Full speed page: path *t*'s button loads it when parked and
        unloads it when loaded, and its label says which it will do."""
        s = str(state or 'unknown')
        if s in ('loaded', 'low'):
            return {'tool': t, 'value': "%s \u00b7 UNLOAD" % s, 'done': True,
                    'gcode': "SA_UNLOAD TOOL=%d" % t}
        word = 'parked' if s == 'partial' else s
        return {'tool': t, 'value': "%s \u00b7 LOAD" % word, 'done': False,
                'gcode': "SA_LOAD TOOL=%d" % t}

    def guide_pages(self, st):
        """The whole guide, resolved, for whichever UI is asking.

        Rebuilt only when something it displays has changed -- this is read on
        every status query and the text does not move between calibrations.
        """
        sig = (len(self._GUIDE),
               tuple(st.get('selector_positions') or ()),
               tuple(st.get('encoder_mpp') or ()),
               tuple(st.get('bowden_lengths') or ()),
               tuple(st.get('sensor_to_gear') or ()),
               tuple(st.get('sensor_to_toolhead') or ()),
               tuple(st.get('toolhead_to_nozzle') or ()),
               tuple(st.get('toolhead_geom_mm') or ()),
               tuple(st.get('entry_sensor_ok') or ()),
               tuple(st.get('toolhead_sensor_ok') or ()),
               bool(st.get('endstop_ok')),
               st.get('drive_rotation_distance'), st.get('encoder_max_speed'),
               tuple(st.get('encoder_max_speeds') or ()),
               tuple(st.get('path_states') or ()),
               bool(st.get('high_speed_moves')), st.get('blast_speed'),
               st.get('servo_engaged_angle'), st.get('servo_disengaged_angle'),
               st.get('drive_dir_invert'), st.get('selector_dir_invert'),
               bool(self.owner._selector_homed),
               bool(getattr(self.owner, '_selector_position_restored', False)),
               int(st.get('num_paths') or 0))
        if getattr(self, '_guide_sig', None) == sig:
            return self._guide_cache

        num   = int(st.get('num_paths') or 0)
        pages = []
        for i, g in enumerate(self._GUIDE):
            text, tone = self._guide_status(g['status'], st)
            grid = None
            if g['grid'] is not None:
                field, fmt, cmd = g['grid']
                vals = list(st.get(field) or []) if field else []
                cells = []
                for t in range(num):
                    v = vals[t] if t < len(vals) else None
                    if cmd == 'load_test':
                        cells.append(self._load_test_cell(t, v))
                        continue
                    # A pass/fail field has no number to print, so its format
                    # is the word itself. Anything with a placeholder is a
                    # measurement and gets formatted.
                    if field and v:
                        cell = (fmt % v) if '%' in fmt else fmt
                    else:
                        cell = ""
                    cells.append({
                        'tool': t,
                        'value': cell,
                        'done': bool(field and v),
                        'gcode': cmd.replace('{t}', str(t)),
                    })
                grid = cells
            pages.append({
                'n': i + 1, 'title': g['title'],
                'status': text, 'tone': tone, 'hint': g['hint'],
                'buttons': [{'label': l, 'gcode': c} for l, c in g['buttons']],
                'grid': grid,
                'expect': list(g['expect']), 'warn': list(g['warn']),
            })
        self._guide_sig   = sig
        self._guide_cache = pages
        return pages

    def _to_guide(self, gcmd, step_n, note=""):
        """Put the guide on *step_n* and show it on every UI."""
        if note:
            gcmd.respond_info(note)
        try:
            self.owner.gcode.run_script_from_command(
                "SA_GUIDE STEP=%d" % int(step_n))
        except Exception:
            logging.exception("SA CAL: could not return to the guide")

    def _offer_next_path(self, gcmd, path, cmd_fmt, label):
        """Return to this step's guide page for the next path, or move on.

        A per-path step is not finished until the last path is done.
        """
        nxt = int(path) + 1
        if nxt >= int(self.owner.num_paths):
            self._offer_next(gcmd, cmd_fmt % int(path))
            return

        # Back to this step's own page rather than a prompt naming the next
        # path. That page carries a button per path and marks the ones already
        # done, which answers "what is left" better than a sentence can.
        step_n = self._step_for_command(cmd_fmt % nxt)
        self._clear()
        self._to_guide(
            gcmd, step_n or 1,
            "SA CAL: %s done for T%d (%d of %d). The guide shows which paths "
            "are still to do." % (label, int(path), int(path) + 1,
                                  int(self.owner.num_paths)))

    def _offer_next(self, gcmd, cmd, note=None):
        """A calibration has finished: open the guide on the step after it.

        *cmd* is the command that just finished; its step number comes from
        _STEP_BY_COMMAND, the table check_drift.py keeps in step with _GUIDE.
        """
        step_n = self._step_for_command(cmd) or 1
        self._clear()
        if note is None:
            note = "SA CAL: %s saved." % self._STEP_NAMES.get(step_n, "Step")
        self._to_guide(gcmd, min(step_n + 1, self._STEP_TOTAL), note)

    def _skip_step(self, gcmd):
        """Abandon the waiting phase and move the guide to the next step.

        Nothing is saved, and the message says so, so a skipped step cannot
        look accepted.
        """
        step_n, step_name = self._current_step()
        self._clear()
        gcmd.respond_info(
            "SA CAL: %s skipped — nothing saved, it keeps its previous value."
            % (step_name or "Step"))
        if step_n is None or step_n >= self._STEP_TOTAL:
            gcmd.respond_info("SA CAL: That was the last step.")
            return
        self._to_guide(gcmd, step_n + 1)

    # ── Selector: "no, I don't like these numbers" ────────────────────────────
    #
    # The sweep's total travel is kept; only its division is in question, and
    # that is arithmetic, so it can be redone instantly with the positions
    # shown each time.

    _OFFSET_STEPS  = (0.5, 2.0, 10.0)
    _SPACING_STEPS = (0.1, 1.0, 5.0)

    def _sel_compute(self, total_travel, n, end_offset, spacing=None):
        """(positions, spacing) for a travel divided n ways."""
        usable = max(0.0, total_travel - end_offset)
        if n <= 1:
            return [0.0], 0.0
        sp = float(spacing) if spacing else usable / float(n - 1)
        return [round(i * sp, 2) for i in range(n)], sp

    def _sel_reject_menu(self, gcmd):
        owner = self.owner
        d     = owner._cal_data
        owner._cal_state = 'sel_reject'
        self._prompt(
            gcmd,
            "What do you want to change?",
            "SA_RESPOND VALUE=offset",
            "SA_RESPOND VALUE=spacing",
            "SA_RESPOND VALUE=resweep",
            detail=(
                "The sweep measured %.2fmm of travel. That measurement is "
                "probably fine -- it is how it gets divided that is in "
                "question, and that is just arithmetic, so it can be redone "
                "instantly." % d.get('total_travel', 0.0) + NL + NL
                + "END OFFSET  - hold some travel back before dividing, if "
                  "path 0 or the last path sits slightly off." + NL
                + "GATE WIDTH  - set the gap between paths directly, if you "
                  "know what it should measure." + NL
                + "SWEEP AGAIN - if the travel measurement itself looks wrong."),
            choices=[("END OFFSET",  "offset",  "primary"),
                     ("GATE WIDTH",  "spacing", "primary"),
                     ("SWEEP AGAIN", "resweep", "secondary")],
            columns=3)

    def _sel_tune_render(self, gcmd, restate=False):
        """Show the positions the current offset/spacing would produce."""
        owner = self.owner
        d     = owner._cal_data
        mode  = d.get('_tune')
        tt    = float(d.get('total_travel', 0.0))
        n     = int(owner.num_paths)
        val   = float(d.get('_np_val', 0.0))

        if mode == 'offset':
            positions, spacing = self._sel_compute(tt, n, val)
            head = "End offset: %.2fmm  ->  spacing %.2fmm" % (val, spacing)
            steps = self._OFFSET_STEPS
        else:
            positions, spacing = self._sel_compute(tt, n, 0.0, spacing=val)
            head = "Gate width: %.2fmm  ->  last path at %.2fmm" % (
                val, positions[-1] if positions else 0.0)
            steps = self._SPACING_STEPS

        d['_preview'] = positions

        # Which path is being watched. Path 0 sits at zero under every scheme,
        # so it can never show a change; the last path has accumulated the most
        # and is where an error is easiest to see.
        watch = d.get('at')
        if watch is None or not (0 <= int(watch) < len(positions)):
            watch = len(positions) - 1
        watch = int(watch)
        d['at'] = watch

        # Drive there so the alignment moves with the number. Same idea as the
        # servo screen, which also moves before it renders.
        moved = ""
        if positions:
            try:
                owner.motion.servo_disengage()
                owner.motion.selector_move_to(positions[watch])
            except Exception as e:
                moved = NL + "Could not move the carriage: %s" % e

        buttons = [("%+g" % s,  "adj:%g" % s,  "secondary") for s in steps]
        buttons += [("%+g" % -s, "adj:%g" % -s, "secondary") for s in steps]
        buttons += [("T%d" % i, "go:%d" % i,
                     "primary" if i == watch else "secondary")
                    for i in range(len(positions))]
        buttons.append(("SAVE THESE", "yes", "primary"))
        buttons.append(("BACK", "back", "secondary"))

        pos_lines = NL.join(
            "%s Path %d: %.2fmm" % ("->" if i == watch else "  ", i, p)
            for i, p in enumerate(positions))
        over = ""
        if positions and positions[-1] > tt + 0.01:
            over = (NL + "WARNING: the last path is beyond the %.2fmm the "
                         "selector can travel." % tt)

        self._emit_ui_prompt(
            gcmd, "Selector Calibration",
            head + NL + NL + pos_lines + over + NL + NL
            + "Watching path %d — the carriage moves there on every change, "
              "so you can see it line up. Press another to watch that one "
              "instead." % watch + moved,
            buttons,
            footer=[("ABORT", "abort", "error")],
            columns=3, restate=restate)
        owner._cal_prompt = head

    def _sel_tune_respond(self, gcmd, value):
        owner = self.owner
        d     = owner._cal_data
        v     = str(value).strip().lower()

        if v.startswith('go:'):
            # Watch a different path. Changes nothing but where you are looking.
            try:
                idx = int(v.split(':', 1)[1])
            except ValueError:
                idx = -1
            if 0 <= idx < int(owner.num_paths):
                d['at'] = idx
            self._sel_tune_render(gcmd)
            return

        if v == 'back':
            self._sel_reject_menu(gcmd)
            return

        if self._yes(v):
            positions = d.get('_preview') or []
            batch = {}
            for i, pos in enumerate(positions):
                owner._selector_positions[i] = pos
                batch['selector_position_%d' % i] = round(float(pos), 2)
            if d.get('_tune') == 'offset':
                owner.selector_end_offset = float(d.get('_np_val', 0.0))
                batch['sa_selector_end_offset'] = round(
                    float(owner.selector_end_offset), 2)
            self._save_variables(batch)
            self._clear()
            gcmd.respond_info(
                "SA CAL: Selector positions saved — effective now, no restart "
                "needed.\nRun SA_HOME then SA_SELECT TOOL=N to check each one.")
            owner.motion.selector_home()
            self._offer_next(gcmd, 'SA_CALIBRATE_SELECTOR')
            return

        self._clear()
        gcmd.respond_info("SA CAL: Nothing saved.")

    # ── Servo ─────────────────────────────────────────────────────────────────
    #
    # Ordered to protect the servo, not to be quick. A servo driven against a
    # hard stop strips its gears in seconds, and an arm fitted at the wrong
    # angle makes its whole travel a hard stop. So nothing moves until the arm
    # is off; it goes back on at the end that is safe by definition (resting
    # against the servo body, away from the drive gear), and only the engaged
    # angle is searched, stepping toward the gear until it grips. The
    # disengaged angle is defined by where the arm is fitted, not measured.

    # Two sizes, so the steps make one row of four on the touchscreen:
    # -10 -1 +1 +10. Three rows of buttons under the text did not fit an
    # 800x480 screen (measured 2026-12-09: about 100px a row, 25px over).
    _SERVO_STEPS = (1.0, 10.0)

    def calibrate_servo(self, gcmd):
        owner = self.owner
        owner._cal_data = {
            'dis': float(owner.servo_disengaged_angle),
            'eng': float(owner.servo_engaged_angle),
        }
        owner._cal_state = 'srv_armoff'
        self._prompt(
            gcmd,
            "Is the servo arm removed?",
            "SA_RESPOND VALUE=yes",
            detail=(
                "TAKE THE SERVO ARM OFF before continuing." + NL + NL
                + "With the arm fitted, moving the servo can drive it into the "
                  "mechanism and strip the gears -- and if the arm was "
                  "fitted at the wrong angle, its whole travel is a hard stop."
                + NL + NL
                + "Undo the arm screw and lift the arm off the spline. Leave "
                  "the screw somewhere you will find it."),
            choices=[("ARM IS OFF", "yes", "primary")])

    def _srv_respond(self, gcmd, state, value):
        owner = self.owner
        d     = owner._cal_data

        def move(angle):
            owner.gcode.run_script_from_command(
                "SET_SERVO SERVO=%s ANGLE=%.1f"
                % (owner._servo_short_name(), angle))

        if state == 'srv_armoff':
            # Safe now: nothing is attached to the spline.
            move(d['dis'])
            owner._cal_state = 'srv_armon'
            self._prompt(
                gcmd,
                "Fit the arm at the rest position",
                "SA_RESPOND VALUE=yes",
                detail=(
                    "The servo is now at %.0f deg -- the DISENGAGED end."
                    % d['dis'] + NL + NL
                    + "Fit the arm so it rests against the servo body, on "
                      "the side AWAY from the drive gear, and tighten the "
                      "screw." + NL + NL
                    + "That position is what 'disengaged' means, so it is not "
                      "measured -- it is defined by where you fit the arm. "
                      "Only the gripping angle is searched from here."),
                choices=[("ARM IS FITTED", "yes", "primary")])
            return

        if state == 'srv_armon':
            # Start the search AT the rest angle and walk toward the gear, so
            # the first move is zero and every move after it is small.
            d['_np_val'] = d['dis']
            owner._cal_state = 'srv_find'
            self._srv_render(gcmd)
            return

        if state == 'srv_find':
            if str(value).strip().lower() == 'flip':
                # A reversed servo cannot be fixed by stepping the other way:
                # the arm sits near one extreme, so the search would run out of
                # travel. The arm comes off first, because crossing the full
                # range with it fitted is the hard-stop crash this routine
                # avoids, and goes back on at the mirrored end.
                span = float(getattr(owner, 'servo_max_angle', 180.0))
                d['dis'] = max(0.0, min(span, span - d['dis']))
                d['eng'] = max(0.0, min(span, span - d['eng']))
                owner._cal_state = 'srv_armoff'
                self._prompt(
                    gcmd,
                    "Take the arm off again",
                    "SA_RESPOND VALUE=yes",
                    detail=(
                        "This servo runs the other way, so the rest position "
                        "is at the opposite end of its travel." + NL + NL
                        + "REMOVE THE ARM before continuing -- it will be "
                          "driven to %.0f deg, and crossing that far with the "
                          "arm fitted is what strips the gears." % d['dis']
                        + NL + NL
                        + "You will refit it at the new rest position, then "
                          "search from there."),
                    choices=[("ARM IS OFF", "yes", "primary")])
                return
            if self._yes(value):
                eng = float(d.get('_np_val', d['eng']))
                owner.servo_engaged_angle = eng
                self._save_variables({
                    'sa_servo_engaged_angle':    round(float(eng), 1),
                    'sa_servo_disengaged_angle': round(float(d['dis']), 1),
                })
                move(d['dis'])
                self._clear()
                gcmd.respond_info(
                    "SA CAL: Servo saved — engaged %.1f deg, disengaged %.1f "
                    "deg. Effective now, no restart needed." % (eng, d['dis']))
                self._offer_next(gcmd, 'SA_CALIBRATE_SERVO')
                return
            self._clear()
            move(d['dis'])
            gcmd.respond_info(
                "SA CAL: Servo calibration canceled. Returned to %.0f deg."
                % d['dis'])
            return

    def _srv_render(self, gcmd, restate=False):
        """Re-ask the engage question at the current angle, moving there first.

        Every angle is approached from the rest position: a step of a few
        degrees gives a loaded arm too little run-up to arrive, and the angle
        on screen would not be where the arm is.
        """
        owner = self.owner
        d     = owner._cal_data
        ang   = float(d.get('_np_val', d['dis']))
        srv   = owner._servo_short_name()
        rest  = float(d['dis'])

        if abs(ang - rest) > 0.05:
            owner.gcode.run_script_from_command(
                "SET_SERVO SERVO=%s ANGLE=%.1f" % (srv, rest))
            owner.reactor.pause(
                owner.reactor.monotonic() + owner.servo_move_delay)
        owner.gcode.run_script_from_command(
            "SET_SERVO SERVO=%s ANGLE=%.1f" % (srv, ang))

        toward = "up" if d['eng'] >= d['dis'] else "down"
        # One mirrored scale, the coarse step at each end, as the numeric
        # prompt does. "up" or "down" in the text says which side grips.
        buttons = []
        for step in sorted(self._SERVO_STEPS, reverse=True):
            buttons.append(("-%g" % step, "adj:-%g" % step, "secondary"))
        for step in sorted(self._SERVO_STEPS):
            buttons.append(("+%g" % step, "adj:+%g" % step, "secondary"))
        buttons.append(("WRONG WAY", "flip", "warning"))

        self._emit_ui_prompt(
            gcmd, "Servo Calibration",
            ("Angle: %.1f deg" % ang) + NL + NL
            + ("Step %s until the drive gear just grips the filament, then "
               "save. Move in small steps: past the grip point the arm is "
               "pushing against the mechanism." % toward) + NL
            + "The arm returns to rest before each move -- it needs the run-up "
              "to reach a loaded angle." + NL
            + ("Rest position is %.0f deg; previously saved grip was %.0f deg."
               % (d['dis'], d['eng'])) + NL
            + "If the arm is moving AWAY from the gear, press WRONG WAY.",
            buttons,
            # SAVE in the footer: KlipperScreen draws footer buttons below
            # the scrolled area, so they are on screen however tall the body
            # is. In the body, three rows of buttons under the text pushed it
            # off an 800x480 screen (2026-12-09).
            footer=[("GRIPS — SAVE %.0f°" % ang, "yes", "primary"),
                    ("CANCEL", "abort", "error")],
            columns=2 * len(self._SERVO_STEPS), restate=restate,
            # Last, and self-sufficient: the touchscreen keeps only this line.
            ks_line=("Now %.0f°. Step %s until the gear just grips the "
                     "filament, then save. Saved before: %.0f°."
                     % (ang, toward, d['eng'])))
        owner._cal_prompt = "Servo: %.1f deg" % ang


    # ── Endstop: prove the mapping, not just the movement ─────────────────────

    _END_TIMEOUT = 180.0

    def _end_meaning(self, triggered):
        """What a reading is supposed to mean about the carriage."""
        return ("the carriage is ON the switch" if triggered
                else "the carriage is OFF the switch")

    def _end_word(self, triggered):
        return "TRIGGERED" if triggered else "open"

    # ══════════════════════════════════════════════════════════════════════
    # SA_TEST_ENTRY_SENSORS / SA_TEST_TOOLHEAD_SENSORS
    # ══════════════════════════════════════════════════════════════════════

    _SEN_TIMEOUT = 240.0

    _SEN_LABEL = {
        'entry':    "Entry sensor",
        'extruder': "Extruder sensor (before the gears)",
        'toolhead': "Toolhead sensor (past the gears)",
    }
    _SEN_TITLE = {'entry': "Entry sensor test", 'th': "Toolhead sensor test"}
    # The same sensors in the one line a touchscreen keeps.
    _SEN_SHORT = {'entry': "Entry sensor", 'extruder': "Extruder sensor",
                  'toolhead': "Toolhead sensor"}

    def _sen_read(self, path, key):
        """(configured, reading) for one sensor on one path.

        The owner's accessors answer False for a sensor that is not configured,
        which is indistinguishable from one reading clear -- so configuration is
        checked against the name list, not the reading.
        """
        owner = self.owner
        try:
            names, fn = {
                'entry':    (owner._entry_sensor_names,    owner._entry_sensor_active),
                'extruder': (owner._extruder_sensor_names, owner._extruder_sensor_active),
                'toolhead': (owner._toolhead_sensor_names, owner._toolhead_sensor_active),
            }[key]
            name = names[path]
        except Exception:
            return False, None
        if not name:
            return False, None
        try:
            return True, bool(fn(path))
        except Exception:
            return True, None

    def _sen_word(self, v):
        return "FILAMENT" if v else ("CLEAR" if v is not None else "unreadable")

    def _sen_plan(self, group, path):
        """The stages, in the order that makes each one meaningful."""
        if group == 'entry':
            return [
                {'want': {'entry': False},
                 'confirm': "Path %d is empty" % path,
                 'ask': "Take any filament out of path %d's entry, then "
                        "confirm." % path,
                 'why': "Nothing else can check this one: CLEAR reads the "
                        "same whether the sensor works, is unplugged, or is "
                        "backwards. Your answer is what tells them apart."},
                {'want': {'entry': True},
                 'ask': "Now push a piece of filament into path %d's entry, "
                        "past the sensor." % path},
                {'want': {'entry': False},
                 'ask': "Now pull it back out."},
            ]
        return [
            {'want': {}, 'action': 'toolchange',
             'confirm': "Printer is clear",
             'ask': "About to change to toolhead %d and move it to the middle "
                    "of the bed. Check the bed is clear first." % path,
             'why': "A real toolchange and a real move. Check the bed is "
                    "clear and nothing is in the gantry's way."},
            {'want': {'extruder': False, 'toolhead': False},
             'confirm': "Toolhead %d is empty" % path,
             'ask': "Toolhead %d is in front of you. Detach its Bowden and "
                    "take out any filament, then confirm." % path,
             'why': "Nothing else can check this one: CLEAR reads the same "
                    "whether a sensor works, is unplugged, or is backwards. "
                    "Your answer is what tells them apart."},
            {'want': {'extruder': True},
             'wrong_first': 'toolhead',
             'ask': "Push a scrap of filament into the toolhead inlet until it "
                    "reaches the extruder gears."},
            {'want': {'toolhead': True},
             'ask': "Now turn the extruder knob to feed it past the gears. "
                    "Its motor is off, so the knob turns."},
            {'want': {'extruder': False, 'toolhead': False},
             'ask': "Now pull the filament back out."},
        ]

    def _sen_action(self, gcmd, name, path):
        """Run whatever a confirmed stage asked for. Raises on refusal."""
        if name != 'toolchange':
            return
        owner = self.owner
        th    = owner.printer.lookup_object('toolhead')
        st    = th.get_status(owner.reactor.monotonic())

        homed = st.get('homed_axes') or ''
        if not all(a in homed for a in 'xyz'):
            # Not a failure: the machine can home itself, so offer to.
            return 'need_home'

        amax = st.get('axis_maximum') or []
        try:
            x = float(amax[0]) / 2.0
            y = float(amax[1]) / 2.0
        except Exception:
            raise owner.printer.command_error(
                "SA: could not read the bed size, so there is nowhere known to "
                "put the toolhead. Check the printer's stepper limits.")
        z = float(owner.load_park_z)

        gcmd.respond_info("SA: changing to T%d and moving to %.0f, %.0f at Z%.0f..."
                          % (path, x, y, z))
        owner.gcode.run_script_from_command("T%d" % path)
        owner.gcode.run_script_from_command("G90")
        owner.gcode.run_script_from_command(
            "G1 X%.1f Y%.1f Z%.1f F6000" % (x, y, z))
        owner.gcode.run_script_from_command("M400")
        # The test asks for the extruder's knob to be turned by hand. Straight
        # after an unload its motor is still on and holds the knob: seen on
        # T5, 2026-12-12.
        self._melt_release(path)

    def _sen_advance(self, gcmd):
        """Move to the next stage, which may be another question."""
        owner = self.owner
        d     = owner._cal_data
        d['stage'] += 1
        d['shown']  = None
        d['deadline'] = owner.reactor.monotonic() + self._SEN_TIMEOUT
        # This test asks twice before it reads anything, so the next stage is
        # not necessarily a watch.
        nxt = d['plan'][d['stage']]
        owner._cal_state = ('sen_%s_confirm' % d['group'] if nxt.get('confirm')
                            else 'sen_%s_wait' % d['group'])
        self._sen_render(gcmd)
        self._sen_arm()

    def _sen_ask_home(self, gcmd):
        """Offer to home rather than sending the operator away to do it."""
        owner = self.owner
        d     = owner._cal_data
        owner._cal_state = 'sen_%s_home' % d['group']
        self._emit_ui_prompt(
            gcmd, self._ui_title(),
            ("%s — path %d" % (self._SEN_TITLE[d['group']], d['path'])
             + NL + NL
             + "The printer is not homed, so there is nowhere known to put the "
               "toolhead." + NL + NL
             + "Home it now and carry on?" + NL + NL
             + "Runs G28, and any homing override the printer defines."),
            [("HOME", "home", "primary")],
            footer=[("STOP", "abort", "error")])

    def _sen_arm(self, delay=0.25):
        try:
            self.owner.gcode.run_script_from_command(
                "UPDATE_DELAYED_GCODE ID=sa_sensor_poll DURATION=%.2f" % delay)
        except Exception:
            logging.exception("SA CAL: could not arm the sensor poll")

    def _sen_disarm(self):
        try:
            self.owner.gcode.run_script_from_command(
                "UPDATE_DELAYED_GCODE ID=sa_sensor_poll DURATION=0")
        except Exception:
            pass

    def test_entry_sensors(self, gcmd):
        self._sen_start(gcmd, 'entry')

    def test_toolhead_sensors(self, gcmd):
        self._sen_start(gcmd, 'th')

    def _sen_start(self, gcmd, group):
        owner = self.owner
        if owner._cal_state is not None:
            self._busy(gcmd)
            return

        path = gcmd.get_int('TOOL', None, minval=0, maxval=owner.num_paths - 1)
        if path is None:
            path = owner.current_path if owner.current_path >= 0 else 0

        keys = ['entry'] if group == 'entry' else ['extruder', 'toolhead']
        missing = [k for k in keys if not self._sen_read(path, k)[0]]
        if missing:
            gcmd.respond_info(
                "SA: path %d has no %s configured, so there is nothing to "
                "test.%s    Add %s to [autoloader]."
                % (path, " or ".join(missing), NL,
                   ", ".join("%s_sensor_%d" % (k, path) for k in missing)))
            return

        owner._cal_data = {
            'group': group, 'path': path, 'keys': keys, 'stage': 0,
            'plan': self._sen_plan(group, path),
            'deadline': owner.reactor.monotonic() + self._SEN_TIMEOUT,
            # The entry test ends with the entry empty. If it began with a
            # roll in the path, the pass screen asks for it back, because
            # once the test lets go of the machine an empty entry is a roll
            # taken out, and its profile is cleared after runout_timeout.
            'refill': group == 'entry' and self._sen_holds_roll(path),
        }
        owner._cal_state = ('sen_%s_confirm' % group
                            if owner._cal_data['plan'][0].get('confirm')
                            else 'sen_%s_wait' % group)
        gcmd.respond_info(
            "SA %s — path %d%s"
            "===========================================%s"
            "Nothing is driven. Move the filament by hand; this only watches."
            % (self._SEN_TITLE[group].upper(), path, "\n", "\n"))
        self._sen_render(gcmd)
        self._sen_arm()

    def _sen_render(self, gcmd, now=None):
        owner = self.owner
        d     = owner._cal_data
        path  = d['path']
        if now is None:
            now = dict((k, self._sen_read(path, k)[1]) for k in d['keys'])
        stage  = d['plan'][d['stage']]
        asking = bool(stage.get('confirm')) and \
            (self.owner._cal_state or '').endswith('_confirm')

        # Nothing to say if neither the question nor the readings have moved.
        sig = (d['stage'], tuple((k, now.get(k)) for k in d['keys']))
        if d.get('shown') == sig:
            return
        d['shown'] = sig

        lines = ["  %-36s %s" % (self._SEN_LABEL[k], self._sen_word(now.get(k)))
                 for k in d['keys']]

        # What the stage before saw, when it was a watch. The operator's hands
        # are on the filament, and on the touchscreen the body is one
        # paragraph, so a reading changing inside it goes unnoticed: the
        # title and the first words say it registered.
        seen = word = None
        if d['stage'] > 0:
            prev = d['plan'][d['stage'] - 1]
            if prev.get('want') and not prev.get('confirm'):
                seen = " and ".join(
                    "%s reads %s" % (self._SEN_SHORT[k], self._sen_word(v))
                    for k, v in prev['want'].items())
                words = set(self._sen_word(v) for v in prev['want'].values())
                word = words.pop() if len(words) == 1 else "change"
        title = self._ui_title()
        if seen:
            title += " · ✓ %s seen" % word
        if seen:
            ks_line = "✓ %s. %s" % (seen, stage['ask'])
        else:
            ks_line = "%s (%s)" % (stage['ask'], ", ".join(
                "%s: %s" % (self._SEN_SHORT[k], self._sen_word(now.get(k)))
                for k in d['keys']))

        self._emit_ui_prompt(
            gcmd, title,
            ("%s — path %d" % (self._SEN_TITLE[d['group']], path) + NL + NL
             + NL.join(lines)
             + ((NL + NL + stage['why']) if stage.get('why') else "")
             + NL + NL
             + ("Nothing is driven." if asking else
                "Nothing is driven — this waits for the readings to change.")
             + NL + "Stage %d of %d." % (d['stage'] + 1, len(d['plan']))),
            ([(stage['confirm'], 'yes', 'primary'),
              ("NOT YET", 'no', 'secondary')] if asking else []),
            footer=[("STOP", "abort", "error")],
            # Last, and self-sufficient: the touchscreen keeps only this line.
            ks_line=ks_line)

    def sensor_poll(self, gcmd):
        """One read. Re-armed by the delayed_gcode while the test runs."""
        owner = self.owner
        st    = owner._cal_state or ''
        waiting  = st.startswith('sen_') and st.endswith('_wait')
        asking   = st.startswith('sen_') and st.endswith('_confirm')
        if st == 'sen_th_melt':
            if owner._cal_data.get('cooling'):
                self._melt_poll(gcmd)
            return
        if st == 'sen_entry_pass' and owner._cal_data.get('refill'):
            # Passed, and waiting for the roll to go back in. No deadline:
            # CONTINUE is the operator's, whenever they are ready.
            self._sen_pass_render(gcmd)
            return
        if not (waiting or asking):
            return

        if asking:
            # Keep the readings live so they can be watched changing, but do
            # not advance on them: this stage is answered by the operator.
            d = owner._cal_data
            now = dict((k, self._sen_read(d['path'], k)[1]) for k in d['keys'])
            if owner.reactor.monotonic() > d['deadline']:
                self._sen_fault(gcmd, 'stuck', now, None)
                return
            self._sen_render(gcmd, now)
            self._sen_arm()
            return

        d     = owner._cal_data
        path  = d['path']
        stage = d['plan'][d['stage']]
        now   = dict((k, self._sen_read(path, k)[1]) for k in d['keys'])

        satisfied = all(now.get(k) == v for k, v in stage['want'].items())

        # The far sensor leading the near one means they are crossed. This is
        # the fault worth catching: during a Bowden blast the stop signal would
        # come from a sensor the filament has not reached.
        wrong = stage.get('wrong_first')
        if wrong and now.get(wrong) and not satisfied:
            self._sen_fault(gcmd, 'swapped', now, wrong)
            return

        if satisfied:
            d['stage'] += 1
            d['deadline'] = owner.reactor.monotonic() + self._SEN_TIMEOUT
            if d['stage'] >= len(d['plan']):
                self._sen_done(gcmd)
                return
            self._sen_render(gcmd)
            self._sen_arm()
            return

        if owner.reactor.monotonic() > d['deadline']:
            self._sen_fault(gcmd, 'stuck', now, None)
            return

        # _sen_render redraws only when something moved. A prompt is
        # delivered as prompt_end + prompt_begin, so re-raising it every poll
        # would rebuild the dialog four times a second.
        self._sen_render(gcmd, now)
        self._sen_arm()

    def _sen_fault(self, gcmd, kind, now, wrong):
        owner = self.owner
        d     = owner._cal_data
        path  = d['path']
        self._sen_disarm()
        owner._cal_state = 'sen_%s_fault' % d['group']

        readings = NL.join("  %-36s %s" % (self._SEN_LABEL[k],
                                           self._sen_word(now.get(k)))
                           for k in d['keys'])
        if kind == 'inverted':
            body = ("You said it is empty, but %s reads FILAMENT."
                    % self._SEN_LABEL[wrong] + NL + NL
                    + "Usually the pin polarity: add or remove the '!' on that "
                      "sensor's switch_pin." + NL
                    + "If the pin is right, the switch or lever is stuck."
                    + NL + NL
                    + "Left alone, this path would be recorded as proved.")
        elif kind == 'swapped':
            body = ("%s read FILAMENT first. These two are crossed."
                    % self._SEN_LABEL[wrong] + NL + NL
                    + "The filament reaches the near sensor first, so swap the "
                      "two connectors at the toolhead -- or swap "
                      "extruder_sensor_%d and toolhead_sensor_%d." % (path, path)
                    + NL + NL
                    + "Fix this before the Bowden step: it stops on the "
                      "extruder sensor at speed.")
        else:
            body = ("Nothing changed in %.0f seconds." % self._SEN_TIMEOUT
                    + NL + NL
                    + "If the filament moved and the reading did not, check "
                      "the connector at both ends and that the lever actually "
                      "moves." + NL
                    + "If it is stuck on FILAMENT while empty, the pin needs "
                      "inverting.")

        self._emit_ui_prompt(
            gcmd, self._ui_title(),
            ("%s — path %d" % (self._SEN_TITLE[d['group']], path) + NL + NL
             + readings + NL + NL + body),
            [("TRY AGAIN", "retry", "primary")],
            footer=[("STOP", "abort", "error")])

    def _sen_done(self, gcmd):
        owner = self.owner
        d     = owner._cal_data
        path  = d['path']
        group = d['group']
        self._sen_disarm()
        proved = (["Empty read CLEAR, and filament read FILAMENT.",
                   "It cleared again when you pulled it out."]
                  if group == 'entry' else
                  ["Both read CLEAR when empty.",
                   "The extruder sensor saw the filament first, then the "
                   "toolhead sensor — so they are the right way round.",
                   "Both cleared again when you pulled it out."])
        gcmd.respond_info("SA: %s path %d — all checks passed."
                          % (self._SEN_TITLE[group], path))

        # Record it: only a hand test can tell a working sensor reading CLEAR
        # from an unwired one.
        key = ('entry_sensor_ok_%d' if group == 'entry'
               else 'toolhead_sensor_ok_%d') % path
        self._save_variable(key, 'True')
        try:
            lst = (owner._entry_sensor_ok if group == 'entry'
                   else owner._toolhead_sensor_ok)
            lst[path] = True
        except Exception:
            logging.exception("SA CAL: could not record the sensor result")

        d['proved'] = proved
        d['back'] = None
        if group == 'th':
            # The Bowden is off and the head is in reach: the one moment the
            # melt can be measured by hand.
            self._melt_ask(gcmd)
            return
        # Show the pass on screen, so a passed test does not look skipped.
        owner._cal_state = 'sen_%s_pass' % group
        self._sen_pass_render(gcmd)

    # ── toolhead sensor -> melt, by hand ─────────────────────────────────
    # The toolhead sensor test's last part. With the Bowden off and the
    # extruder motor off, filament fed down with the extruder's knob stops,
    # cold, at the bottom of the hotend. The extruder's own steps then pull it
    # back until the toolhead sensor clears: how far a load pushes past that
    # sensor before it meets the melt. It is saved as toolhead_to_nozzle, the
    # name the measurement has always had.
    _MELT_STEP  = 1.0    # mm per pull, as the edge hunts in SA_CALIBRATE_TOOLHEAD
    _MELT_MAX   = 150.0  # cap: no hotend is this deep
    _MELT_SPEED = 10.0   # mm/s
    # Above this the filament does not stop at the melt, it goes into it.
    # Straight after an unload the nozzle is still near 100°C.
    _MELT_COLD_MAX = 50.0
    _MELT_POLL     = 5.0    # s between temperature reads while it cools

    def _melt_heat(self, path):
        """(temperature, target) of this path's hotend, or (None, None)."""
        owner = self.owner
        try:
            heater = owner.printer.lookup_object(
                owner._extruder_names[path]).get_heater()
            return heater.get_temp(owner.reactor.monotonic())
        except Exception:
            return None, None

    def _melt_release(self, path):
        """Extruder motor off, so its knob turns by hand."""
        owner = self.owner
        try:
            owner.gcode.run_script_from_command(
                "SET_STEPPER_ENABLE STEPPER=%s ENABLE=0"
                % owner._extruder_names[path])
        except Exception:
            logging.exception("SA CAL: could not release extruder %d", path)

    def _melt_ask(self, gcmd, note=None):
        owner = self.owner
        d     = owner._cal_data
        path  = d['path']
        self._melt_release(path)
        temp, target = self._melt_heat(path)
        if target and owner._print_state() not in ('printing', 'paused'):
            # Measured cold, so nothing heats it while the operator works.
            owner.gcode.run_script_from_command(
                "SET_HEATER_TEMPERATURE HEATER=%s TARGET=0"
                % owner._extruder_names[path])
            gcmd.respond_info("SA CAL: T%d's heater turned off — this "
                              "measurement is made cold." % path)
        owner._cal_state = 'sen_th_melt'
        if temp is not None and temp > self._MELT_COLD_MAX:
            self._melt_cooling(gcmd, temp)
            return
        d['cooling'] = None
        self._emit_ui_prompt(
            gcmd, self._ui_title() + " · ✓ sensors pass",
            ("%s — path %d" % (self._SEN_TITLE['th'], path) + NL + NL
             + ((note + NL + NL) if note else "")
             + "Both sensors pass. Last, how far filament goes in." + NL + NL
             + "Feed filament into the inlet and turn the extruder knob until "
               "it stops at the bottom of the hotend. The extruder motor is "
               "off, so the knob turns." + NL + NL
             + "Then press MEASURE. The extruder pulls it back and counts "
               "until the toolhead sensor clears."),
            [("MEASURE", "measure", "primary"),
             ("SKIP", "skip", "secondary")],
            footer=[("STOP", "abort", "error")],
            # Last, and self-sufficient: the touchscreen keeps only this line.
            ks_line=(note + " Then MEASURE.") if note else
            ("✓ Sensors pass. Turn the knob until the filament stops in the "
             "hotend, then MEASURE."))

    def _melt_cooling(self, gcmd, temp):
        """Too hot to measure: say so, with the temperature, and keep it
        current. The sensor poll re-draws it as the nozzle cools, and asks
        for the filament once it is cool enough. No MEASURE button meanwhile:
        a button that cannot work only looks broken."""
        owner = self.owner
        d     = owner._cal_data
        path  = d['path']
        d['cooling'] = int(round(temp))
        self._emit_ui_prompt(
            gcmd, self._ui_title() + " · nozzle %d°C, cooling" % d['cooling'],
            ("%s — path %d" % (self._SEN_TITLE['th'], path) + NL + NL
             + "Both sensors pass. Last, how far filament goes in." + NL + NL
             + "Wait: the nozzle is %d°C. It has to be under %.0f°C, or the "
               "filament goes into the melt instead of stopping at it. This "
               "screen updates as it cools." % (d['cooling'],
                                                self._MELT_COLD_MAX) + NL + NL
             + "If filament is already down in the hotend, pull it out and "
               "feed it again once this says it is cool."),
            [("SKIP", "skip", "secondary")],
            footer=[("STOP", "abort", "error")],
            ks_line="Wait: nozzle %d°C, too hot to measure. This updates and "
                    "says when it is under %.0f°C." % (d['cooling'],
                                                      self._MELT_COLD_MAX))
        self._sen_arm(self._MELT_POLL)

    def _melt_poll(self, gcmd):
        """Re-draw the cooling screen every few degrees; ask for the filament
        once the nozzle is cool enough."""
        owner = self.owner
        d     = owner._cal_data
        temp, _ = self._melt_heat(d['path'])
        if temp is None or temp <= self._MELT_COLD_MAX:
            self._melt_ask(gcmd, note=(
                "✓ Nozzle %.0f°C, cool enough. Turn the knob until the "
                "filament stops in the hotend." % (temp or 0.0)))
            return
        if d['cooling'] - temp >= 3.0:
            self._melt_cooling(gcmd, temp)
            return
        self._sen_arm(self._MELT_POLL)

    def _melt_respond(self, gcmd, value):
        owner = self.owner
        d     = owner._cal_data
        path  = d['path']
        v     = str(value).strip().lower()
        if v == 'skip':
            gcmd.respond_info(
                "SA CAL: Toolhead sensor to the melt skipped — T%d keeps its "
                "earlier value." % path)
            self._melt_done(gcmd)
            return
        if v != 'measure':
            self._melt_ask(gcmd)
            return
        temp, _ = self._melt_heat(path)
        if temp is not None and temp > self._MELT_COLD_MAX:
            self._melt_cooling(gcmd, temp)
            return
        if not owner._toolhead_sensor_active(path):
            self._melt_ask(gcmd, note=(
                "The toolhead sensor reads CLEAR, so the filament has not "
                "reached it. Feed it further down."))
            return
        # G1 E drives the active extruder, which the toolchange at the start
        # of this test made this path's.
        try:
            active = owner.printer.lookup_object(
                'toolhead').get_extruder().get_name()
        except Exception:
            active = None
        if active != owner._extruder_names[path]:
            self._melt_ask(gcmd, note=(
                "T%d is not the active tool, so its extruder cannot be "
                "driven. STOP, then start this test again." % path))
            return

        seq    = owner.sequences
        pulled = 0.0
        cold   = seq._allow_cold_extrude(path)
        try:
            owner.gcode.run_script_from_command("M83")
            while pulled < self._MELT_MAX:
                if not owner._toolhead_sensor_active(path):
                    break
                owner.gcode.run_script_from_command(
                    "G1 E-%.3f F%d"
                    % (self._MELT_STEP, int(self._MELT_SPEED * 60.0)))
                owner.gcode.run_script_from_command("M400")
                owner.reactor.pause(
                    owner.reactor.monotonic() + owner.sensor_delay)
                pulled += self._MELT_STEP
        finally:
            seq._restore_extrude_floor(cold)
            self._melt_release(path)

        if owner._toolhead_sensor_active(path):
            self._melt_ask(gcmd, note=(
                "Pulled back %.0fmm and the toolhead sensor still reads "
                "filament, so the extruder is not gripping it. Close its "
                "latch." % pulled))
            return
        gcmd.respond_info(
            "SA CAL: T%d — the toolhead sensor cleared after %.0fmm pulled "
            "back from where the filament stopped." % (path, pulled))
        d['melt'] = pulled
        owner._cal_state = 'sen_th_melt_save'
        was = self._was(owner._toolhead_to_nozzle, path)
        self._prompt(
            gcmd,
            "Save T%d's toolhead sensor to the melt?" % path,
            "SA_RESPOND VALUE=yes",
            "SA_RESPOND VALUE=no",
            detail=("Toolhead sensor to the melt %.0fmm (was %s)"
                    % (pulled, ("%.1f" % was) if was > 0 else "not measured")
                    + NL + "Every load fills this far past the toolhead "
                           "sensor."),
            choices=[("SAVE", "yes", "primary"),
                     ("DON'T SAVE", "no", "secondary")])

    def _melt_save_respond(self, gcmd, value):
        owner = self.owner
        d     = owner._cal_data
        path  = d['path']
        melt  = float(d.get('melt', 0.0))
        if self._yes(value) and melt > 0:
            self._save_variables({'toolhead_to_nozzle_%d' % path: round(melt, 2)})
            owner._toolhead_to_nozzle[path] = melt
            gcmd.respond_info(
                "SA CAL: T%d toolhead sensor to the melt saved: %.0fmm. Used "
                "from the next load, no restart needed." % (path, melt))
            d['proved'] = list(d.get('proved', ())) + [
                "Toolhead sensor to the melt measured and saved: %.0fmm."
                % melt]
        else:
            gcmd.respond_info(
                "SA CAL: Not saved. T%d keeps its earlier toolhead sensor to "
                "the melt." % path)
        self._melt_done(gcmd)

    def _melt_done(self, gcmd):
        self.owner._cal_state = 'sen_th_pass'
        self._sen_pass_render(gcmd)

    def _sen_holds_roll(self, path):
        """Whether path held a roll when the test began."""
        owner = self.owner
        try:
            if self._sen_read(path, 'entry')[1]:
                return True
            if owner.path_states[path] != owner.STATE_EMPTY:
                return True
            return bool(owner._has_material_profile(path))
        except Exception:
            logging.exception("SA CAL: could not read path %d's state" % path)
            return False

    def _sen_pass_render(self, gcmd):
        """The pass screen. Waits for the roll to go back in, if it was in."""
        owner = self.owner
        d     = owner._cal_data
        path  = d['path']
        group = d['group']
        back  = None
        if d.get('refill'):
            back = bool(self._sen_read(path, 'entry')[1])
            # Keep watching until CONTINUE, so the screen can say it is in.
            self._sen_arm(0.5)
            if back == d.get('back'):
                return
            d['back'] = back

        if group == 'th':
            do = ("Take the filament out, put the Bowden back on toolhead %d, "
                  "then press CONTINUE." % path)
            ks = "✓ PASSED. Both sensors work and are the right way round. " + do
        elif back is None:
            do = "Press CONTINUE."
            ks = "✓ PASSED. Path %d's entry sensor sees filament arrive and " \
                 "leave. %s" % (path, do)
        elif back:
            do = ("Filament is back in path %d. Press CONTINUE: it parks "
                  "itself then." % path)
            ks = "✓ PASSED. " + do
        else:
            do = ("Put path %d's filament back in, then press CONTINUE: it "
                  "parks itself then." % path)
            ks = "✓ PASSED. " + do
        keep = ""
        if back is False:
            keep = (NL + NL + "Leaving this path empty? Press CONTINUE without "
                    "it: its profile is then cleared after %.0fs, as for any "
                    "roll taken out." % float(getattr(
                        owner, 'runout_timeout_seconds', 10.0)))

        self._emit_ui_prompt(
            gcmd, self._ui_title() + " · ✓ PASSED",
            ("%s — path %d" % (self._SEN_TITLE[group], path) + NL + NL
             + "PASSED. " + do + NL + NL
             + "This path's wiring is proved:" + NL + NL
             + NL.join("  \u2713 " + line for line in d.get('proved', ()))
             + keep + NL + NL
             + "It stays ticked in the guide, so you can see at a glance which "
               "paths are still to do."),
            [("CONTINUE", "next", "primary")],
            footer=[("STOP", "abort", "error")],
            # Last, and self-sufficient: the touchscreen keeps only this line.
            ks_line=ks)

    def _sen_respond(self, gcmd, state, value):
        owner = self.owner
        d     = owner._cal_data

        if state == 'sen_th_melt':
            self._melt_respond(gcmd, value)
            return
        if state == 'sen_th_melt_save':
            self._melt_save_respond(gcmd, value)
            return

        if state.endswith('_pass'):
            path, group = d.get('path', 0), d.get('group', 'entry')
            self._clear()
            self._offer_next_path(
                gcmd, path,
                'SA_TEST_ENTRY_SENSORS TOOL=%d' if group == 'entry'
                else 'SA_TEST_TOOLHEAD_SENSORS TOOL=%d',
                self._SEN_TITLE[group])
            return

        if state.endswith('_home'):
            # G28 rather than a HOME_ALL-style macro: [homing_override] and a
            # [gcode_macro G28] with rename_existing both intercept G28, so
            # issuing it runs whatever homing the printer defines.
            gcmd.respond_info("SA: homing (G28)...")
            owner.gcode.run_script_from_command("G28")
            owner.gcode.run_script_from_command("M400")
            path  = d['path']
            stage = d['plan'][d['stage']]
            if self._sen_action(gcmd, stage['action'], path) == 'need_home':
                # G28 ran and the axes still are not homed. Something is wrong
                # with homing itself, and this test is not the place to chase it.
                self._sen_ask_home(gcmd)
                return
            self._sen_advance(gcmd)
            return

        if state.endswith('_confirm'):
            v = str(value).strip().lower()
            if v not in ('yes', 'y', '1', 'true', 'ok'):
                d['shown'] = None          # redraw the question
                self._sen_render(gcmd)
                self._sen_arm()
                return

            path  = d['path']
            stage = d['plan'][d['stage']]

            # A stage's action runs before the readings are judged: the
            # toolchange is what brings the sensors within reach.
            if stage.get('action'):
                if self._sen_action(gcmd, stage['action'], path) == 'need_home':
                    self._sen_ask_home(gcmd)
                    return

            # The operator says it is empty. Now the reading means something:
            # anything not CLEAR is the sensor being wrong, and this is the
            # only moment in the test when that can be established.
            now = dict((k, self._sen_read(path, k)[1]) for k in d['keys'])
            bad = [k for k, want in stage['want'].items() if now.get(k) != want]
            if bad:
                self._sen_fault(gcmd, 'inverted', now, bad[0])
                return

            self._sen_advance(gcmd)
            return

        if str(value).strip().lower() == 'retry':
            d['stage'] = 0
            d['shown'] = None
            d['deadline'] = owner.reactor.monotonic() + self._SEN_TIMEOUT
            # Back to stage 0 means back to its question, if it has one --
            # otherwise a retry would walk straight past the empty check that
            # the retry usually exists to redo.
            owner._cal_state = (
                'sen_%s_confirm' % d['group']
                if d['plan'][0].get('confirm') else 'sen_%s_wait' % d['group'])
            self._sen_render(gcmd)
            self._sen_arm()
            return
        self._sen_disarm()
        self._clear()
        gcmd.respond_info("SA: sensor test stopped.")

    def start_endstop_test(self, gcmd):
        owner = self.owner
        state, name = owner._selector_endstop_state()
        if state is None:
            gcmd.respond_info(
                "SA: Could not read an endstop for the selector (looked for "
                "'%s').%s    Check that the selector's manual_stepper has an "
                "endstop_pin in hardware.cfg." % (name, NL))
            return
        # Start by confirming the state it is already in, which the operator
        # can see, then ask for the other one.
        owner._cal_data = {
            'name': name,
            'first': bool(state),
            'seen': [bool(state)],
            'deadline': owner.reactor.monotonic() + self._END_TIMEOUT,
        }
        owner._cal_state = 'end_confirm'
        self._end_render_confirm(gcmd)

    def _end_arm(self, owner, delay=0.25):
        """Re-arm the poll. A delayed_gcode rather than a loop, so the mutex is
        free between reads and the buttons below actually work."""
        try:
            owner.gcode.run_script_from_command(
                "UPDATE_DELAYED_GCODE ID=sa_endstop_poll DURATION=%.2f" % delay)
        except Exception:
            logging.exception("SA CAL: could not arm the endstop poll")

    def _end_disarm(self, owner):
        try:
            owner.gcode.run_script_from_command(
                "UPDATE_DELAYED_GCODE ID=sa_endstop_poll DURATION=0")
        except Exception:
            pass

    def _end_render_wait(self, gcmd):
        d = self.owner._cal_data
        now = bool(d['first']) if not d['seen'] else bool(d['seen'][-1])
        want = not now
        # Action first, and no fault language: nothing has gone wrong yet.
        # The stuck screen covers what to check.
        do = ("Now push the carriage ON to the switch." if want else
              "Now move the carriage OFF the switch.")
        self._emit_ui_prompt(
            gcmd, self._ui_title(),
            (do + " It reads %s until you do." % self._end_word(now).upper()),
            [],
            footer=[("STOP", "abort", "error")])

    def poll_endstop(self, gcmd):
        """One read. Called by the delayed_gcode while the test is running."""
        owner = self.owner
        if (owner._cal_state or '') not in ('end_wait',):
            return
        d = owner._cal_data
        now, _name = owner._selector_endstop_state()
        if now is None:
            self._end_arm(owner)
            return

        prev = bool(d['first']) if not d['seen'] else bool(d['seen'][-1])
        if bool(now) == prev:
            if owner.reactor.monotonic() > d['deadline']:
                owner._cal_state = 'end_stuck'
                self._emit_ui_prompt(
                    gcmd, self._ui_title(),
                    ("Endstop test" + NL + NL
                     + "It stayed on %s the whole time."
                       % self._end_word(prev).upper() + NL + NL
                     + "Either the carriage never reached the switch, or the "
                       "switch is not reaching the board." + NL + NL
                     + "Check the wiring and the SA_SELECTOR_STOP pin."),
                    [("TRY AGAIN", "restart", "primary")],
                    footer=[("STOP", "abort", "error")])
                return
            self._end_arm(owner)
            return

        # It changed. Stop and ask what it means.
        d['seen'].append(bool(now))
        owner._cal_state = 'end_confirm'
        self._end_render_confirm(gcmd)

    def _end_render_confirm(self, gcmd):
        d = self.owner._cal_data
        now = bool(d['seen'][-1])
        self._emit_ui_prompt(
            gcmd, self._ui_title(),
            # Short on purpose: four buttons leave a few lines on a 480px
            # screen, and what the reading means must stay visible. The fix
            # for a backwards switch has its own screen.
            ("It reads %s, which means %s. Is it?"
             % (self._end_word(now).upper(), self._end_meaning(now))),
            [("YES, THAT IS RIGHT", "yes", "primary"),
             ("NO, IT IS BACKWARDS", "no", "warning"),
             ("START OVER", "restart", "secondary")],
            footer=[("STOP", "abort", "error")],
            columns=2)
        self.owner._cal_prompt = (
            "Endstop reads %s" % self._end_word(now))

    def _end_respond(self, gcmd, state, value):
        owner = self.owner
        v = str(value).strip().lower()

        if v == 'restart':
            self._end_disarm(owner)
            self._clear()
            self.start_endstop_test(gcmd)
            return

        if state == 'end_stuck':
            self._end_disarm(owner)
            self._clear()
            gcmd.respond_info("SA CAL: Endstop test stopped.")
            return

        if state != 'end_confirm':
            return

        if not self._yes(v):
            # Say what is wrong and how to correct it. Deliberately not doing
            # it here: this is a claim about physical wiring, inverting the pin
            # is not the only valid fix, and a config edit made on one button
            # press is hard to notice later.
            self._end_disarm(owner)
            self._clear()
            pin = owner.selector_endstop_pin() or "(could not read it)"
            bare = pin.replace('!', '')
            flipped = ('^!' + bare.lstrip('^')) if '!' not in pin else bare
            section = "manual_stepper %s" % owner.selector_stepper_name.split()[-1]
            gcmd.respond_info(
                "SA CAL: Endstop reads backwards. endstop_pin is %s; "
                "inverting it gives %s." % (pin, flipped))
            self._emit_ui_prompt(
                gcmd, self._ui_title(),
                ("Endstop test — reads backwards" + NL + NL
                 + "The switch reports the opposite of where the carriage "
                   "actually is. Homing trusts this reading, so as it stands "
                   "it will either stop immediately and call that position "
                   "zero, or drive into the hard stop waiting for a signal "
                   "that never comes." + NL + NL
                 + "Right now:" + NL
                 + "  endstop_pin: %s" % pin + NL + NL
                 + "Two ways to fix it. Either invert the pin:" + NL
                 + "  endstop_pin: %s" % flipped + NL
                 + "or move the switch wire between its NC and NO contacts."
                 + NL + NL
                 + "hardware.cfg is regenerated by the installer, so put the "
                   "change in user.cfg to keep it:" + NL
                 + "  [%s]" % section + NL
                 + "  endstop_pin: %s" % flipped + NL + NL
                 + "Then FIRMWARE_RESTART and run this test again."),
                [("RUN IT AGAIN", "restart", "primary")],
                footer=[("STOP", "abort", "error")])
            owner._cal_state = 'end_stuck'
            return

        # Correct. One state proven; go round for the other, or finish.
        d = owner._cal_data
        if len(d['seen']) >= 2:
            self._end_disarm(owner)
            self._clear()
            gcmd.respond_info(
                "SA CAL: ENDSTOP OK — both states read the right way round.")
            self.owner._endstop_ok = True
            self._save_variable('endstop_ok', 'True')
            self._offer_next(gcmd, 'SA_TEST_ENDSTOP')
            return

        d['deadline'] = owner.reactor.monotonic() + self._END_TIMEOUT
        owner._cal_state = 'end_wait'
        self._end_render_wait(gcmd)
        self._end_arm(owner)

    # ── Motor direction ───────────────────────────────────────────────────────

    def ask_direction(self, gcmd, motor, expect):
        """Ask which way a motor just moved, and fix it if it was wrong.

        The answer is acted on, not just reported: "wrong way" flips the saved
        direction and re-buzzes so the operator can confirm the fix rather than
        take it on trust.
        """
        owner = self.owner
        owner._cal_data  = {'motor': motor}
        owner._cal_state = 'dir_confirm'
        inverted = bool(getattr(owner, '%s_dir_invert' % motor, False))

        self._prompt(
            gcmd,
            "Did the %s motor move the right way?" % motor,
            "SA_RESPOND VALUE=yes",
            "SA_RESPOND VALUE=no",
            "SA_RESPOND VALUE=again",
            detail="Currently: %s." % ("INVERTED" if inverted else "normal"),
            expect=[expect,
                    "The move is short and happens once, so it is easy to "
                    "miss. BUZZ AGAIN repeats it and changes nothing."],
            warn=["WRONG WAY flips this motor and saves it, so answer it "
                  "rather than guessing -- a wrong answer inverts a motor "
                  "that was fine."],
            choices=[("RIGHT WAY", "yes", "primary"),
                     ("WRONG WAY", "no", "warning"),
                     ("BUZZ AGAIN", "again", "secondary")],
            columns=3)

    def _dir_respond(self, gcmd, state, value):
        owner = self.owner
        motor = (owner._cal_data or {}).get('motor', 'drive')

        if str(value).strip().lower() == 'again':
            # Re-running the whole command re-buzzes AND re-asks, so the
            # operator is never left looking at a stale question. Nothing is
            # decided here: the direction and the saved value are exactly as
            # they were.
            self._clear()
            gcmd.respond_info("SA CAL: Buzzing the %s motor again..." % motor)
            owner.gcode.run_script_from_command(
                "SA_BUZZ_CHECK MOTOR=%s" % motor)
            return

        if self._yes(value):
            self._clear()
            note = "SA CAL: %s direction confirmed. Nothing changed." % motor
            if motor == 'drive':
                self._to_guide(gcmd, 1, note)
            else:
                self._offer_next(gcmd, 'SA_BUZZ_CHECK', note)
            return

        owner.gcode.run_script_from_command(
            "SA_SET_DIRECTION MOTOR=%s" % motor)
        self._clear()
        gcmd.respond_info(
            "SA CAL: Direction flipped and saved. Buzzing again — check it now "
            "moves the right way.")
        owner.gcode.run_script_from_command(
            "SA_BUZZ_CHECK MOTOR=%s" % motor)

    def _sel_respond(self, gcmd, state, value):
        owner = self.owner

        if state == 'sel_reject':
            v = str(value).strip().lower()
            if v == 'resweep':
                self._clear()
                gcmd.respond_info("SA CAL: Sweeping again...")
                self.calibrate_selector_auto(gcmd)
                return
            if v in ('offset', 'spacing'):
                d = owner._cal_data
                d['_tune'] = v
                if v == 'offset':
                    d['_np_val'] = float(getattr(owner, 'selector_end_offset', 0.0))
                else:
                    n  = int(owner.num_paths)
                    tt = float(d.get('total_travel', 0.0))
                    d['_np_val'] = (tt / float(n - 1)) if n > 1 else 0.0
                owner._cal_state = 'sel_tune'
                self._sel_tune_render(gcmd)
                return
            self._clear()
            gcmd.respond_info("SA CAL: Nothing saved.")
            return

        if state == 'sel_tune':
            self._sel_tune_respond(gcmd, value)
            return

        if state == 'sel_confirm':
            v = str(value).strip().lower()
            if v.startswith('go:'):
                # Drive to one position so it can be eyeballed. Nothing is
                # saved by looking, so this stays in the same phase and comes
                # straight back to the same screen.
                try:
                    idx = int(v.split(':', 1)[1])
                except ValueError:
                    idx = -1
                positions = owner._cal_data.get('positions') or []
                if 0 <= idx < len(positions):
                    try:
                        owner.motion.servo_disengage()
                        owner.motion.selector_move_to(positions[idx])
                        owner._cal_data['at'] = idx
                        gcmd.respond_info(
                            "SA CAL: Moved to path %d (%.2fmm)."
                            % (idx, positions[idx]))
                    except Exception as e:
                        gcmd.respond_info(
                            "SA CAL: Could not move to path %d: %s" % (idx, e))
                self._sel_confirm_render(gcmd)
                return
            if self._yes(value):
                positions = owner._cal_data['positions']
                batch = {}
                for i, pos in enumerate(positions):
                    owner._selector_positions[i] = pos
                    batch['selector_position_%d' % i] = round(float(pos), 2)
                self._save_variables(batch)
                self._clear()
                gcmd.respond_info(
                    "SA CAL: Selector positions saved immediately — "
                    "effective now, no restart needed.")
                owner.motion.selector_home()
                self._offer_next(gcmd, 'SA_CALIBRATE_SELECTOR')
            else:
                # No _clear() here: the retune arithmetic needs total_travel
                # from _cal_data. Only the division of the measured travel is
                # in question, so it can be redone here as often as needed.
                self._sel_reject_menu(gcmd)

    # ══════════════════════════════════════════════════════════════════════════
    # SA_CALIBRATE_DRIVE
    # ══════════════════════════════════════════════════════════════════════════

    def _loaded_reason(self, path):
        """Why path's filament is in its toolhead, or None if it is not.

        Every calibration that feeds forward from the gate assumes the tip is
        at the gate or parked before the encoder. On a path loaded to the
        nozzle that feed has nowhere to go and the drive gear grinds the
        filament: seen 2026-12-09, a speed test fed loaded T0 192mm.
        """
        owner = self.owner
        try:
            if owner.path_states[path] == owner.STATE_LOADED:
                return "it is loaded"
        except Exception:
            logging.exception("SA CAL: could not read path %d's state" % path)
        for key, word in (('extruder', "extruder sensor"),
                          ('toolhead', "toolhead sensor")):
            try:
                configured, active = self._sen_read(path, key)
            except Exception:
                continue
            if configured and active:
                return "its %s sees filament" % word
        return None

    def _refuse_if_loaded(self, gcmd, path, what):
        """Stop before *what* feeds a path whose filament is in its toolhead."""
        why = self._loaded_reason(path)
        if why:
            raise gcmd.error(
                "SA CAL: Unload T%d first: SA_UNLOAD TOOL=%d. %s feeds forward "
                "from the gate, and %s, so the drive gear would grind the "
                "filament." % (path, path, what, why))

    def calibrate_drive(self, gcmd):
        """Phase 0 — intro, ask which path has filament."""
        owner = self.owner

        if owner._cal_state is not None:
            self._busy(gcmd)
            return

        # No select here: this routine ASKS which path has filament, so there
        # is nothing to select yet. _drv_respond does it once the answer is in.
        if not owner._selector_homed:
            gcmd.respond_info("SA CAL: Selector not homed — homing now...")
            owner.motion.selector_home()

        gcmd.respond_info(
            "SA DRIVE CALIBRATION\n"
            "====================\n"
            "Calibrates drive motor rotation_distance — one motor, one-time setup.\n"
            "\n"
            "Requirements: filament loaded past drive gear on one path. Calipers or ruler.")

        owner._cal_data  = {'attempt': 0, 'best_rd': None, 'path': None,
                            'original_rd': None, 'original_sd': None}
        owner._cal_state = 'drv_path'

        self._drv_ask_path(gcmd)

    def _drv_ask_path(self, gcmd, note=None):
        """Which path to calibrate on. Asked again after a loaded path."""
        owner = self.owner
        self._prompt(gcmd,
            (note + NL + NL if note else "")
            + "Which path? Pick one with its filament parked at the gate, past "
              "the drive gear, not loaded into the toolhead. (0-%d)"
            % (owner.num_paths - 1),
            "SA_RESPOND VALUE=0",
            "SA_RESPOND VALUE=1  (etc.)",
            choices=self._path_choices(),
            columns=3)

    def _drv_respond(self, gcmd, state, value):
        owner  = self.owner
        motion = owner.motion
        data   = owner._cal_data

        if state == 'drv_path':
            try:
                path = int(value)
            except ValueError:
                gcmd.respond_info(
                    "SA CAL: Enter a path number (0-%d)." % (owner.num_paths - 1))
                return
            if not (0 <= path < owner.num_paths):
                gcmd.respond_info("SA CAL: Path %d out of range." % path)
                return
            # Asked again rather than refused, so another path can be picked:
            # an error here would end the calibration.
            why = self._loaded_reason(path)
            if why:
                self._drv_ask_path(
                    gcmd, note=("Unload T%d first, or pick another path: %s, "
                                "and this feeds forward from the gate."
                                % (path, why)))
                return

            gcmd.respond_info("SA CAL: Selecting path %d..." % path)
            self._safe_selector_move(motion, owner._selector_positions[path])
            owner.current_path = path
            # Gear closed so the knob can feed the filament, motor released so
            # it does not hold against the operator.
            motion.servo_engage()
            motion.drive_disable()

            drive_obj = owner.printer.lookup_object(owner.drive_stepper_name)
            steppers  = drive_obj.get_steppers()
            best_rd   = steppers[0].get_rotation_distance()[0] if steppers else 22.0
            orig_sd   = steppers[0].get_step_dist() if steppers else None

            data.update({'path': path, 'best_rd': best_rd, 'attempt': 0,
                         'original_rd': best_rd, 'original_sd': orig_sd,
                         'steppers': steppers, 'ratios': [],
                         'cmd_mm': self._DRV_CAL_LENGTH})
            owner._cal_state = 'drv_mark'

            self._prompt(gcmd,
                "Set the filament tip flush with the gate exit.",
                "SA_RESPOND VALUE=yes",
                detail=(
                    "Turn the drive knob by hand until the very tip of the "
                    "filament is level with the exit of the gate -- not "
                    "protruding, not recessed." + NL + NL
                    + "The drive gear is holding the filament and the motor is "
                      "released, so the knob feeds it either way." + NL + NL
                    + "The gate exit is the measurement datum, so no tape or "
                      "pen is needed: whatever sticks out afterwards is "
                      "exactly how far it traveled."),
                choices=[("TIP IS FLUSH", "yes", "primary")])

        elif state == 'drv_mark':
            attempt        = data['attempt'] + 1
            data['attempt'] = attempt
            path   = data['path']
            cmd_mm = data.get('cmd_mm', self._DRV_CAL_LENGTH)

            gcmd.respond_info(
                "SA CAL: Attempt %d/3 — commanding %.1fmm..." % (attempt, cmd_mm))
            enc = owner._encoder(path)
            enc.set_direction(forward=True)
            enc.reset_distance()
            motion.drive_move(cmd_mm, speed=owner.feed_speed * 0.5)
            motion.drive_disable()
            data['last_cmd_mm'] = cmd_mm

            owner._cal_state = 'drv_meas'
            self._prompt(gcmd,
                "How much filament is sticking out of the gate?",
                "SA_RESPOND VALUE=%.1f  (replace with actual mm)" % cmd_mm,
                detail=(
                    "Measure from the gate exit to the tip. The tip started "
                    "flush, so that length is exactly how far the filament "
                    "traveled." + NL + NL
                    + "Commanded %.1fmm. Dial in what you measured."
                      % cmd_mm),
                numeric={'value': cmd_mm, 'unit': 'mm'})

        elif state == 'drv_meas':
            try:
                measured = float(value)
            except ValueError:
                gcmd.respond_info("SA CAL: Enter a number (e.g. 103.5).")
                return
            if measured <= 0.0:
                gcmd.respond_info("SA CAL: Must be > 0.")
                return

            cmd_mm   = data.get('last_cmd_mm', self._DRV_CAL_LENGTH)
            orig_rd  = data['original_rd']
            attempt  = data['attempt']

            # Every pass is commanded the same length with the stored
            # rotation_distance, so each ratio is a sample of one quantity.
            # Feeding each pass the last one's correction made a chain in
            # which the last pass alone decided.
            ratio  = measured / cmd_mm
            data.setdefault('ratios', []).append(ratio)
            ratios = data['ratios']
            new_rd = orig_rd * (sum(ratios) / len(ratios))
            data['best_rd'] = new_rd

            done = (attempt >= 3)
            gcmd.respond_info(
                "SA CAL: Pass %d/3 — commanded %.1fmm  measured %.2fmm  "
                "(%+.2f%%)\n"
                "  running mean of %d: rotation_distance %.4f → %.4f%s"
                % (attempt, cmd_mm, measured, (ratio - 1.0) * 100.0,
                   len(ratios), orig_rd, new_rd, "  ✓ done" if done else ""))

            if done:
                # While the gear still holds it: after servo_disengage there
                # is nothing left to drive the filament with.
                self._enc_return(gcmd, measured)

                # Three numbers that disagree badly are not worth averaging.
                spread = (max(ratios) - min(ratios)) * 100.0
                if spread > self._PASS_SPREAD_MAX:
                    motion.drive_disable()
                    data['attempt'] = 0
                    data['ratios']  = []
                    owner._cal_state = 'drv_mark'
                    self._prompt(gcmd,
                        "Those three disagree by %.1f%% — start over?" % spread,
                        "SA_RESPOND VALUE=yes",
                        detail=("Measured %s against %.0fmm."
                                % (", ".join("%.1f" % (r * cmd_mm)
                                             for r in ratios), cmd_mm)
                                + NL + NL
                                + "That is measurement scatter, not the "
                                  "drive, and averaging it just hides it. The "
                                  "usual causes are the tip not being truly "
                                  "flush at the gate to start, and the "
                                  "filament bowing rather than lying straight "
                                  "when measured." + NL + NL
                                + "It is wound back for you — nudge the last "
                                  "%.0fmm flush and run the three again."
                                  % self._ENC_CAL_LEAVE),
                        choices=[("TIP IS FLUSH", "yes", "primary")])
                    return

                motion.servo_disengage()
                owner._cal_state = 'drv_save'
                self._prompt(gcmd,
                    "Save rotation_distance=%.4f?" % new_rd,
                    "SA_RESPOND VALUE=yes",
                    "SA_RESPOND VALUE=no",
                    detail=("Mean of 3 passes, spread %.1f%%  (%s)"
                            % (spread, ", ".join("%+.1f%%" % ((r - 1.0) * 100.0)
                                                 for r in ratios))
                            + NL
                            + "Was %.4f, %+.2f%%."
                              % (orig_rd, (new_rd / orig_rd - 1.0) * 100.0)),
                    # Say what each button does: a bare YES under a long
                    # body reads as "carry on", not "write this value".
                    choices=[("SAVE %.4f" % new_rd, "yes", "primary"),
                             ("DON'T SAVE", "no", "secondary")])
            else:
                # Back to the datum. The pass left the tip proud of the gate by
                # what was measured, so wind that back before releasing rather
                # than making the operator turn the knob a whole pass back.
                # _ENC_CAL_LEAVE is left for them to nudge flush.
                self._enc_return(gcmd, measured)
                motion.drive_disable()
                owner._cal_state = 'drv_mark'
                self._prompt(gcmd,
                    "Set the tip flush with the gate exit again.",
                    "SA_RESPOND VALUE=yes",
                    detail=(
                        "Turn the drive knob by hand to pull the filament back "
                        "until its tip is level with the gate exit." + NL + NL
                        + "Each pass measures from that same datum, which is "
                          "what lets the three attempts be compared."),
                    choices=[("TIP IS FLUSH", "yes", "primary")])

        elif state == 'drv_save':
            new_rd   = data['best_rd']
            orig_rd  = data.get('original_rd') or new_rd
            self._clear()

            if self._yes(value):
                self._save_variable('drive_rotation_distance', '%.4f' % new_rd)
                # Applied live and persisted in variables.cfg, which an update
                # does not overwrite.
                self.owner.apply_drive_rotation_distance(new_rd)
                gcmd.respond_info(
                    "SA CAL: rotation_distance=%.4f saved and applied — no "
                    "restart needed. 100mm now means 100mm." % new_rd)
                self._offer_next(gcmd, 'SA_CALIBRATE_DRIVE')
            else:
                gcmd.respond_info(
                    "SA CAL: Not saved. rotation_distance remains %.4f." % orig_rd)

    # ══════════════════════════════════════════════════════════════════════════
    # SA_CALIBRATE_ENCODER
    # ══════════════════════════════════════════════════════════════════════════

    # Feed per pass. Long enough that the fixed few mm of error in setting the
    # tip flush and reading the rule stops dominating: +/-3mm is 3% of 100mm
    # and 1% of 300mm. 300 still fits a 12in rule.
    _ENC_CAL_LENGTH = 300.0
    # The drive calibration is measured the same way, by the same hand.
    _DRV_CAL_LENGTH = _ENC_CAL_LENGTH
    # Passes of a hand-measured calibration that disagree by more than this
    # (percent, highest ratio minus lowest) are refused rather than averaged.
    _PASS_SPREAD_MAX = 4.0

    # Left sticking out of the gate for the operator to nudge flush by hand.
    # Enough to see and pinch, little enough to be quick.
    _ENC_CAL_LEAVE = 10.0
    # How much of the datum is approached in small steps; the rest is one
    # continuous move. Reading the encoder once after a long move gives the
    # same answer as stopping every 10mm, in far less time.
    _ENC_CAL_PECK = 50.0

    def _enc_return(self, gcmd, actual):
        """Drive the filament back to roughly the datum.

        Needs the motor energized, so it must run before drive_disable() --
        and, on the last pass, before the servo lets go of the filament.
        """
        owner = self.owner
        back  = actual - self._ENC_CAL_LEAVE
        if back <= 0.0:
            return 0.0
        owner.motion.drive_move(-back, speed=owner.feed_speed * 0.5)
        gcmd.respond_info(
            "SA CAL: wound back %.0fmm — about %.0fmm left to set by hand."
            % (back, self._ENC_CAL_LEAVE))
        return back

    def calibrate_encoder(self, gcmd):
        """Phase 0 — select path, engage, release the motor, set the datum."""
        owner = self.owner
        path  = gcmd.get_int('TOOL', minval=0, maxval=owner.num_paths - 1)
        length = gcmd.get_float('LENGTH', self._ENC_CAL_LENGTH, minval=50.)

        if owner._cal_state is not None:
            self._busy(gcmd)
            return
        self._refuse_if_loaded(gcmd, path, "The encoder calibration")

        if not owner._selector_homed:
            gcmd.respond_info("SA CAL: Selector not homed — homing now...")
            owner.motion.selector_home()

        gcmd.respond_info(
            "SA ENCODER CALIBRATION — Path %d\n"
            "==================================\n"
            "Feeds until the encoder reads %.0fmm, you measure what actually\n"
            "came out of the gate — 3 passes, averaged. No mark or tape needed.\n"
            "\n"
            "Requirements: filament through drive gear AND encoder for path %d,\n"
            "with ~%.0fmm free past the gate, and a rule that long."
            % (path, length, path, length + 50.0))

        gcmd.respond_info("SA CAL: Selecting path %d..." % path)
        self._safe_selector_move(owner.motion, owner._selector_positions[path])
        owner.current_path = path

        # Gear holding, motor released, so the knob feeds the filament by
        # hand; engaging alone locks it solid.
        owner.motion.servo_engage()
        owner.motion.drive_disable()

        enc = owner._encoder(path)
        owner._cal_data  = {
            'path':         path,
            'attempt':      0,
            'target':       length,
            'ratios':       [],
            'best_mpp':     enc.mm_per_pulse,
            'original_mpp': enc.mm_per_pulse,
        }
        owner._cal_state = 'enc_mark_%d' % path

        self._prompt(gcmd,
            "Set the filament tip flush with the gate exit.",
            "SA_RESPOND VALUE=yes",
            detail=("The drive gear is holding the filament and the motor is "
                    "released, so the knob feeds it by hand." + NL
                    + "Then it feeds until the encoder reads %.0fmm and you "
                      "measure what came out." % length),
            choices=[("TIP IS FLUSH", "yes", "primary")])

    def _enc_respond(self, gcmd, state, value):
        owner  = self.owner
        motion = owner.motion
        data   = owner._cal_data
        path   = int(state.rsplit('_', 1)[-1])
        enc    = owner._encoder(path)

        if state.startswith('enc_mark_'):
            attempt        = data['attempt'] + 1
            data['attempt'] = attempt
            target         = data.get('target') or self._ENC_CAL_LENGTH
            max_travel     = target * 2.0 + 100.0
            cal_speed      = owner.feed_speed * 0.5

            # Every pass runs at the same starting scale, so the three are
            # independent samples of one ratio and can be averaged.
            enc.mm_per_pulse = data['original_mpp']

            # Seat the gear before resetting: servo_engage jitters the drive
            # ±0.8mm three times, and the encoder cannot sense direction, so
            # all 4.8mm would count as feed.
            dn = owner._drv_name()
            motion.servo_engage()
            enc.set_direction(forward=True)
            enc.reset_distance()
            motion._cancel_timeout(dn)
            owner.gcode.run_script_from_command(
                "MANUAL_STEPPER STEPPER=%s ENABLE=1" % dn)

            gcmd.respond_info(
                "SA CAL: Attempt %d/3 — stepping until encoder reads "
                "%.0fmm (mm_per_pulse=%.5f)..."
                % (attempt, target, data['original_mpp']))

            # Step so the encoder is read between moves: 10mm steps, then 3mm
            # steps for the last 15mm.
            fast_step     = 10.0
            slow_step     = 3.0
            slow_threshold = target - 15.0
            travelled     = 0.0

            # The bulk in one move, the last _ENC_CAL_PECK in steps. Guarded
            # so a short LENGTH= still pecks the whole way rather than making
            # one blind move at a datum too small to correct afterwards.
            opening = target - self._ENC_CAL_PECK
            if opening > fast_step:
                motion.drive_move(opening, speed=cal_speed)
                travelled += opening

            while enc.get_distance() < target and travelled < max_travel:
                step = slow_step if enc.get_distance() >= slow_threshold else fast_step
                motion.drive_move(step, speed=cal_speed)
                travelled += step

            enc_reading = enc.get_distance()

            if enc_reading < 3.0:
                motion.servo_disengage()
                motion.drive_disable()
                self._clear()
                raise gcmd.error(
                    "SA CAL: Encoder %d not responding — %.2fmm counted after "
                    "%.0fmm travel. Check wiring and filament grip."
                    % (path, enc_reading, max_travel))

            gcmd.respond_info(
                "SA CAL: Motor stopped — encoder reads %.2fmm." % enc_reading)

            # Hold servo + motor torque while user measures
            dn = owner._drv_name()
            motion._cancel_timeout(dn)
            owner.gcode.run_script_from_command(
                "MANUAL_STEPPER STEPPER=%s ENABLE=1" % dn)
            data['enc_reading'] = enc_reading
            owner._cal_state = 'enc_meas_%d' % path

            self._prompt(gcmd,
                "How much filament is sticking out of the gate?",
                "SA_RESPOND VALUE=%.0f  (replace with what you measured)"
                % target,
                detail=("The gear and motor are both holding, so nothing will "
                        "move while you measure." + NL
                        + "The encoder counted %.2fmm. Measure from the gate "
                          "exit to the tip." % enc_reading),
                numeric={'value': round(target, 0), 'unit': 'mm'})

        elif state.startswith('enc_meas_'):
            # The motor stays energized: it has to drive the filament back
            # before it is released.
            try:
                actual = float(value)
            except ValueError:
                gcmd.respond_info("SA CAL: Enter a number (e.g. 199.5).")
                return
            if actual <= 0.0:
                gcmd.respond_info("SA CAL: Must be > 0.")
                return

            orig_mpp    = data['original_mpp']
            attempt     = data['attempt']
            enc_reading = data['enc_reading']
            target      = data.get('target') or self._ENC_CAL_LENGTH

            # One sample, not a correction. enc_reading rather than the target
            # because the feed steps in 3mm chunks and overshoots slightly.
            ratio = actual / enc_reading
            data.setdefault('ratios', []).append(ratio)
            ratios  = data['ratios']
            new_mpp = orig_mpp * (sum(ratios) / len(ratios))
            data['best_mpp'] = new_mpp

            done = (attempt >= 3)
            gcmd.respond_info(
                "SA CAL: Pass %d/3 — encoder %.2fmm  measured %.2fmm  "
                "(%.2f%% out)\n"
                "  running mean of %d: mm_per_pulse %.5f → %.5f%s"
                % (attempt, enc_reading, actual, (ratio - 1.0) * 100.0,
                   len(ratios), orig_mpp, new_mpp, "  ✓ done" if done else ""))

            if done:
                # Three numbers that disagree badly are not worth averaging --
                # say so rather than handing back a confident-looking mean.
                spread = (max(ratios) - min(ratios)) * 100.0
                if spread > self._PASS_SPREAD_MAX:
                    self._enc_return(gcmd, actual)
                    motion.drive_disable()
                    data['attempt'] = 0
                    data['ratios']  = []
                    owner._cal_state = 'enc_mark_%d' % path
                    self._prompt(gcmd,
                        "Those three disagree by %.1f%% — start over?" % spread,
                        "SA_RESPOND VALUE=yes",
                        detail=("Measured %s against %.0fmm."
                                % (", ".join("%.0f" % (r * enc_reading)
                                             for r in ratios), target)
                                + NL + NL
                                + "That is measurement scatter, not encoder "
                                  "error, and averaging it just hides it. The "
                                  "usual causes are the tip not being truly "
                                  "flush at the gate to start, and the "
                                  "filament bowing rather than lying straight "
                                  "when measured." + NL + NL
                                + "It is wound back for you — nudge the last "
                                  "%.0fmm flush and run the three again."
                                  % self._ENC_CAL_LEAVE),
                        choices=[("TIP IS FLUSH", "yes", "primary")])
                    return

                # Before the gear lets go, or there is nothing to drive the
                # filament back with.
                self._enc_return(gcmd, actual)
                motion.drive_disable()
                motion.servo_disengage()
                owner._cal_state = 'enc_save_%d' % path
                self._prompt(gcmd,
                    "Save mm_per_pulse=%.5f?" % new_mpp,
                    "SA_RESPOND VALUE=yes",
                    "SA_RESPOND VALUE=no",
                    detail=("Mean of 3 passes, spread %.1f%%  (%s)"
                            % ((max(ratios) - min(ratios)) * 100.0,
                               ", ".join("%+.1f%%" % ((r - 1.0) * 100.0)
                                         for r in ratios))
                            + NL
                            + "Was %.5f, %+.1f%%."
                              % (orig_mpp, (new_mpp / orig_mpp - 1.0) * 100.0)),
                    choices=[("SAVE %.5f" % new_mpp, "yes", "primary"),
                             ("DON'T SAVE", "no", "secondary")])
            else:
                # Drive it back first, then release so the knob can do the
                # last few mm against the gate.
                self._enc_return(gcmd, actual)
                motion.drive_disable()
                owner._cal_state = 'enc_mark_%d' % path
                self._prompt(gcmd,
                    "Nudge the last %.0fmm flush with the gate exit."
                    % self._ENC_CAL_LEAVE,
                    "SA_RESPOND VALUE=yes",
                    detail=("Wound back for you; the motor is released and the "
                            "gear is still holding, so the knob does the rest."
                            + NL + "Pass %d of 3 next." % (attempt + 1)),
                    choices=[("TIP IS FLUSH", "yes", "primary")])

        elif state.startswith('enc_save_'):
            new_mpp  = data['best_mpp']
            orig_mpp = data.get('original_mpp') or new_mpp
            self._clear()

            if self._yes(value):
                enc.mm_per_pulse = new_mpp
                # Record which edge counting produced it, so a later mode
                # change can tell a measured value from a legacy one. Written
                # in the same rewrite as the scale.
                try:
                    edges = 2 if self.owner._encoder(path).count_both_edges else 1
                except Exception:
                    edges = 2
                self._save_variables({
                    'encoder_mpp_%d'   % path: round(float(new_mpp), 5),
                    'encoder_edges_%d' % path: int(edges),
                })
                gcmd.respond_info(
                    "SA CAL: Encoder %d mm_per_pulse=%.5f saved and applied — "
                    "no restart needed." % (path, new_mpp))
                # Back to the guide first, then park: the UI shows the guide
                # only while no prompt is waiting, so the page is up while the
                # park runs.
                self._offer_next_path(gcmd, path,
                                      'SA_CALIBRATE_ENCODER TOOL=%d',
                                      'Encoder mm/pulse')
                # Say it before it moves: filament moving on its own with no
                # explanation is worse than the wait.
                gcmd.respond_info("SA CAL: Parking path %d..." % path)
                try:
                    self.owner.sequences.park_filament(gcmd, path)
                except Exception as e:
                    gcmd.respond_info(
                        "SA CAL: mm_per_pulse saved, but parking path %d "
                        "failed: %s" % (path, e))
            else:
                enc.mm_per_pulse = orig_mpp
                gcmd.respond_info(
                    "SA CAL: Not saved. mm_per_pulse remains %.5f." % orig_mpp)

    # ══════════════════════════════════════════════════════════════════════
    # SA_VERIFY_FEED — check a feed speed against a ruler
    # ══════════════════════════════════════════════════════════════════════

    def verify_feed(self, gcmd):
        """Drive one pass at a chosen speed and have the operator measure it.

        The speed test can only compare the encoder against the stepper, so a
        failing pass is ambiguous: a motor losing steps and an encoder missing
        counts produce the same short reading. A ruler is outside both.
        """
        owner  = self.owner
        motion = owner.motion

        if owner._cal_state is not None:
            self._busy(gcmd)
            return

        path = gcmd.get_int('TOOL', None, minval=0, maxval=owner.num_paths - 1)
        if path is None:
            path = owner.current_path if owner.current_path >= 0 else 0
        self._refuse_if_loaded(gcmd, path, "The feed check")

        speed = gcmd.get_float('SPEED', None, above=0.)
        if speed is None:
            speed = self._vf_default_speed(path)

        cap   = self._encspeed_cap(path)
        floor = self._encspeed_floor(path)
        dist  = gcmd.get_float('DIST', None, above=0.)
        if dist is None:
            dist, _ = self._encspeed_distance(speed, cap, floor)
            if dist is None:
                dist = cap
        dist = min(dist, cap)

        if not owner._selector_homed:
            gcmd.respond_info("SA CAL: Selector not homed — homing now...")
            motion.selector_home()

        gcmd.respond_info(
            "SA FEED VERIFICATION — path %d at %.0fmm/s\n"
            "===========================================\n"
            "The speed test compares the encoder against the stepper, so a\n"
            "failure could be either one. This measures the filament instead."
            % (path, speed))

        owner._cal_data = {'path': path, 'speed': speed, 'dist': dist,
                           'counted': None}
        motion.servo_disengage()
        motion.selector_move_to(owner._selector_positions[path])
        owner.current_path = path
        self._vf_setup(gcmd)

    def _vf_default_speed(self, path):
        """The rung above the one this channel passed — the disputed speed.

        Testing at a speed that already passed proves little; the interesting
        one is the first that did not.
        """
        try:
            sv = self.owner.printer.lookup_object('save_variables', None)
            safe = float(sv.allVariables.get('encoder_max_speed_%d' % path, 0.0))
        except Exception:
            safe = 0.0
        passed = safe / 0.80 if safe else 0.0
        for sp in self._ENC_SPEEDS:
            if sp > passed + 0.5:
                return float(sp)
        return float(self._ENC_SPEEDS[-1])

    def _vf_setup(self, gcmd):
        """Servo holding, motor released: the knob feeds it by hand."""
        owner  = self.owner
        motion = owner.motion
        d      = owner._cal_data

        motion.servo_engage()
        motion.drive_disable()
        owner._cal_state = 'vf_setup'
        self._emit_ui_prompt(
            gcmd, self._ui_title(),
            ("Feed check — path %d at %.0fmm/s" % (d['path'], d['speed'])
             + NL + NL
             + "The drive gear is holding the filament and the motor is "
               "released, so the knob feeds it by hand." + NL + NL
             + "Set the filament tip flush with the gate exit." + NL + NL
             + "Then it drives %.0fmm at %.0fmm/s and you measure what came "
               "out. No tape or marker — the gate is the datum."
               % (d['dist'], d['speed'])),
            [("FEED IT", "go", "primary")],
            footer=[("STOP", "abort", "error")])

    def _vf_drive(self, gcmd):
        """One measured pass at the speed under test."""
        owner  = self.owner
        motion = owner.motion
        d      = owner._cal_data
        enc    = owner._encoder(d['path'])

        enc.set_direction(forward=True)
        enc.reset_distance()
        motion.drive_move(d['dist'], speed=float(d['speed']))
        owner.reactor.pause(owner.reactor.monotonic() + 0.25)
        d['counted'] = enc.get_distance()

        gcmd.respond_info(
            "SA CAL: drove %.1fmm at %.0fmm/s; encoder counted %.1fmm"
            % (d['dist'], d['speed'], d['counted']))

        owner._cal_state = 'vf_meas'
        self._prompt(
            gcmd, "How much filament came out of the gate?",
            "SA_RESPOND VALUE=<measured mm>",
            detail=("Drove %.1fmm at %.0fmm/s. The encoder counted %.1fmm."
                    % (d['dist'], d['speed'], d['counted'])
                    + NL + "Measure from the gate exit to the tip."),
            numeric={'value': round(d['dist'], 0), 'unit': 'mm'})

    def _vf_verdict(self, gcmd, measured):
        """Three numbers, and which of them disagree."""
        owner = self.owner
        d     = owner._cal_data
        cmd_mm  = d['dist']
        counted = d['counted'] or 0.0
        path    = d['path']

        try:
            mpp = float(owner._encoder(path).mm_per_pulse)
        except Exception:
            mpp = 0.0

        # The encoder cannot do better than its own resolution; the operator
        # cannot do better than a couple of mm with a tape measure.
        enc_tol   = max(2.0 * mpp, cmd_mm * 0.01)
        ruler_tol = max(3.0, cmd_mm * 0.01)

        moved_ok = abs(measured - cmd_mm) <= ruler_tol
        enc_ok   = abs(counted - cmd_mm) <= enc_tol
        enc_matches_ruler = abs(counted - measured) <= enc_tol + ruler_tol

        if moved_ok and enc_ok:
            verdict = ("Both agree with the ruler. %.0fmm/s is genuinely good "
                       "on this path." % d['speed'])
        elif moved_ok and not enc_ok:
            # Work the ceiling out from this measurement, not the tooth pitch:
            # the sensor's duty cycle is not 50%. Klipper samples the pin
            # every SAMPLE seconds, so a state must last that long to be seen.
            # Missing a fraction L of the counts puts the active window at
            # (1-L)*SAMPLE, and misses begin at (1-L) times the tested speed.
            SAMPLE = 0.002
            lost = ((measured - counted) / measured) if measured > 0 else 0.0
            lost = min(max(lost, 0.0), 0.99)
            window = (1.0 - lost) * SAMPLE * d['speed']
            ceiling = (1.0 - lost) * d['speed']
            # Below this a state lasts several sample periods and counts
            # cannot be missed to sampling, so a shortfall is scale
            # (mm_per_pulse) or ruler scatter, not a speed ceiling. A scale
            # error holds its percentage as the distance grows; an offset
            # does not.
            states_per_sample = (SAMPLE * d['speed']) / 1.9 if d['speed'] else 0
            if states_per_sample < 0.25:          # >4 samples per state
                verdict = ("The filament moved the full distance and the "
                           "encoder read %.1f%% short — but at %.0fmm/s a "
                           "state lasts several sample periods, so counts "
                           "CANNOT be going missing to sampling here."
                           % (lost * 100.0, d['speed']) + NL + NL
                           + "That makes this a SCALE error, not a ceiling: "
                             "mm_per_pulse is probably off by about that much. "
                             "Re-run SA_CALIBRATE_ENCODER on this path." + NL + NL
                           + "To tell scale from a fixed offset, run this "
                             "again at double the distance. Scale holds its "
                             "percentage; an offset does not.")
            else:
                verdict = ("The filament moved the full distance — the encoder is "
                       "what fell short. This is an ENCODER ceiling, not a "
                       "drive one." + NL + NL
                       + "It missed %.1f%% of its counts. Klipper samples that "
                         "pin every %.0fms, so a state has to last that long "
                         "to be seen; losing that many puts this sensor's "
                         "active window at about %.2fmm of travel — so counts "
                         "start going missing around %.0fmm/s."
                         % (lost * 100.0, SAMPLE * 1000.0, window, ceiling)
                       + NL + NL
                       + "Feeding faster than that works. Reading it does not.")
        elif not moved_ok and enc_matches_ruler:
            verdict = ("The filament really did not move that far, and the "
                       "encoder said so. This is a DRIVE ceiling: steps lost "
                       "at speed, or the gear slipping on the filament."
                       + NL + NL
                       + "Lower accel, more run_current, or a lower feed "
                         "speed. The encoder is reporting honestly.")
        else:
            verdict = ("The filament is short and the encoder does not agree "
                       "with it either. That points at the gear slipping "
                       "underneath the encoder wheel while the wheel keeps "
                       "turning — check the wheel's grip and its tension.")

        owner._cal_state = 'vf_done'
        self._emit_ui_prompt(
            gcmd, self._ui_title(),
            ("Feed check — path %d at %.0fmm/s" % (path, d['speed'])
             + NL + NL
             + "  commanded   %7.1fmm" % cmd_mm + NL
             + "  encoder     %7.1fmm   (%+.1fmm)" % (counted, counted - cmd_mm)
             + NL
             + "  ruler       %7.1fmm   (%+.1fmm)" % (measured, measured - cmd_mm)
             + NL + NL + verdict),
            [("TEST AGAIN", "again", "secondary"),
             ("DONE", "done", "primary")],
            footer=[("STOP", "abort", "error")])

    def _vf_respond(self, gcmd, state, value):
        owner = self.owner
        v     = str(value).strip().lower()

        if state == 'vf_setup':
            self._vf_drive(gcmd)
            return

        if state == 'vf_meas':
            try:
                measured = float(value)
            except (TypeError, ValueError):
                gcmd.respond_info("SA CAL: Enter the measured length in mm.")
                return
            if measured < 0.0:
                gcmd.respond_info("SA CAL: That cannot be negative.")
                return
            self._vf_verdict(gcmd, measured)
            return

        if state == 'vf_done':
            if v == 'again':
                owner._cal_data['counted'] = None
                self._vf_setup(gcmd)
                return
            owner.motion.servo_disengage()
            self._clear()
            gcmd.respond_info("SA CAL: Feed check finished.")
            return

    # ══════════════════════════════════════════════════════════════════════════
    # SA_CALIBRATE_ENCODER_SPEED
    # ══════════════════════════════════════════════════════════════════════════

    def calibrate_encoder_speed(self, gcmd):
        """Find the fastest feed each encoder still counts accurately.

        With no TOOL, every channel is tested in turn. The faults this finds
        are per channel (a tight tube, a dirty wheel, a marginal connector),
        so comparing the channels is what points at the bad one.
        """
        owner  = self.owner
        motion = owner.motion

        if owner._cal_state is not None:
            raise gcmd.error(
                "SA CAL: Calibration in progress (state=%s). SA_RESPOND VALUE=abort"
                % owner._cal_state)

        one = gcmd.get_int('TOOL', None, minval=0, maxval=owner.num_paths - 1)
        if one is not None:
            self._refuse_if_loaded(gcmd, one, "The speed test")
            queue, skipped = [one], {}
        else:
            # A sweep tests the paths that are ready and says which it left,
            # rather than refusing them all for one loaded path.
            queue, skipped = [], {}
            for p in range(owner.num_paths):
                why = self._loaded_reason(p)
                if why is None and not owner._entry_sensor_active(p):
                    why = "no filament at its entry"
                if why:
                    skipped[p] = why
                else:
                    queue.append(p)
            if not queue:
                raise gcmd.error(
                    "SA CAL: No path is ready for the speed test: %s. Each "
                    "needs filament parked at the gate, not loaded. Unload "
                    "one first: SA_UNLOAD TOOL=n."
                    % "; ".join("T%d: %s" % (p, w)
                                for p, w in sorted(skipped.items())))

        if not owner._selector_homed:
            gcmd.respond_info("SA CAL: Homing selector...")
            motion.selector_home()

        gcmd.respond_info(
            "SA ENCODER SPEED CALIBRATION — %s\n"
            "===========================================\n"
            "Requires filament through the drive gear and encoder.\n"
            "Tests 25→%dmm/s, 3 passes each. Pass length follows the speed "
            "and this path's encoder resolution."
            % ("path %d" % one if one is not None
               else "paths %s" % ", ".join("T%d" % p for p in queue),
               self._ENC_SPEEDS[-1]))
        for p, why in sorted(skipped.items()):
            gcmd.respond_info(
                "SA CAL: Skipping T%d: %s. Unload it first to test it: "
                "SA_UNLOAD TOOL=%d." % (p, why, p))

        owner._cal_data = {'queue': queue, 'results': {}, 'skipped': skipped,
                           'single': one is not None}
        self._encspeed_next(gcmd)

    # 25mm/s steps to 200, where most machines land, coarser above. Past 200
    # the pass must grow with the speed: a 100mm move at the drive's stock
    # accel of 400mm/s^2 peaks at sqrt(a*D) = 200mm/s. _encspeed_distance
    # does that.
    _ENC_SPEEDS = [25, 50, 75, 100, 125, 150, 175, 200,
                   # Finer where the ceiling falls: 2ms pin sampling puts the
                   # design limit near 219mm/s. Coarse again above it, where
                   # the answer is only "faster than it will be asked for".
                   215, 230, 245, 265, 285, 305, 325,
                   350, 400, 450, 500]

    # How much cruise to buy on top of the ramp. A move that only touches the
    # speed measures the ramp; holding it for half the ramp again means most of
    # what the encoder counted happened at the speed on the label.
    _ENC_CRUISE_FRAC = 0.5

    # Bound on a pass. The filament goes from the gate into the Bowden and
    # comes straight back, so the tube it is feeding is the real limit -- taken
    # per path from SA_CALIBRATE_BOWDEN, not guessed at globally.
    _ENC_BOWDEN_FRAC = 0.70    # leave the last third of the tube alone
    _ENC_ABS_MAX     = 900.0   # and never more than this, calibrated or not
    _ENC_MIN_DIST    = 100.0

    # A pass has to be long enough for the encoder to resolve it. At around
    # 1.9mm per pulse a 100mm pass is 53 counts, and one miscount is already
    # 1.9% of a 5% tolerance. At 200 counts two miscounts are 1.0%, which
    # leaves the tolerance measuring slip rather than quantization.
    _ENC_MIN_PULSES = 200

    # Ceiling on the return move. It only has to be safe, not slow; a fixed
    # 25mm/s would double the sweep at these pass lengths.
    _ENC_RETURN_MAX = 100.0

    # Driven slowly before each measured pass, and not measured. Every pass
    # follows a reversal, and the gear's first few mm take slack out of the
    # filament rather than feed it, which would be charged to the pass as
    # error. 10mm leaves room for a long or tight tube.
    _ENC_TAKEUP = 10.0

    def _encspeed_floor(self, path):
        """Shortest pass that this path's encoder can resolve, in mm."""
        try:
            mpp = float(self.owner._encoder(path).mm_per_pulse)
        except Exception:
            mpp = 0.0
        if mpp <= 0.0:
            return self._ENC_MIN_DIST
        return max(self._ENC_MIN_DIST, self._ENC_MIN_PULSES * mpp)

    def _encspeed_cap(self, path):
        """Longest pass this path may drive, in mm."""
        try:
            bowden = float(self.owner._bowden_lengths[path])
        except Exception:
            bowden = 0.0
        if bowden <= 0.0:
            # Bowden not calibrated yet: stay short enough to be safe in any
            # tube worth building.
            return 400.0
        return max(self._ENC_MIN_DIST,
                   min(self._ENC_ABS_MAX, bowden * self._ENC_BOWDEN_FRAC))

    def _drive_accel(self):
        """The drive stepper's configured acceleration, mm/s^2."""
        try:
            settings = self.owner.printer.lookup_object(
                'configfile').get_status(self.owner.reactor.monotonic())['settings']
            name = self.owner.drive_stepper_name.lower()
            return float(settings.get(name, {}).get('accel', 0.0)) or 0.0
        except Exception:
            return 0.0

    def _encspeed_distance(self, speed, cap, floor=None):
        """How far to drive so *speed* is held, not merely touched.

        A move ramps up, maybe cruises, then ramps down. Accelerating to v and
        back costs v^2/a of travel and spends none of it at v. The cruise on top
        is what the test is actually reading.

        Returns (distance, cruise_mm). Distance is None when it does not fit in
        *cap*, and the second value is then the distance it would have needed --
        so the rung is reported as untested rather than passed on a speed the
        move never reached.
        """
        if floor is None:
            floor = self._ENC_MIN_DIST
        floor = min(floor, cap)               # a short tube still wins
        accel = self._drive_accel()
        if accel <= 0.0:
            return floor, 0.0                 # accel unknown: just use the floor
        ramp = (speed * speed) / accel        # up and down together
        want = ramp * (1.0 + self._ENC_CRUISE_FRAC)
        if want <= floor:
            # The floor already dwarfs the ramp; all the rest is cruise.
            return round(floor, 0), floor - ramp
        if want > cap:
            return None, want
        return round(want, 0), want - ramp

    def _encspeed_accel_for(self, speed, dist):
        """A practical accel that would fit *speed* into *dist*.

        Rounded up to the next 50: the exact figure sits on the boundary, where
        the move fits only by floating-point luck, and it is not a number anyone
        would type into a config anyway.
        """
        if dist <= 0.0:
            return 0.0
        exact = (speed * speed) * (1.0 + self._ENC_CRUISE_FRAC) / dist
        return math.ceil(exact / 50.0) * 50.0

    def _encspeed_explain(self):
        # Short because it is repeated on every screen of the sweep. Why the
        # slowest pass is the reference, and why that cancels a scale error,
        # is on the guide page for this step where there is room for it.
        return ("Figures are how far the encoder was from the distance "
                "driven. Under 5% passes; two of three must pass.")

    def _encspeed_next(self, gcmd):
        """Run the sweep for the next queued path, then stop on its result."""
        owner = self.owner
        d     = owner._cal_data
        if not d.get('queue'):
            self._encspeed_summary(gcmd)
            return
        path = d['queue'].pop(0)
        self._encspeed_run(gcmd, path)

    def _encspeed_arm(self, delay=0.05):
        try:
            self.owner.gcode.run_script_from_command(
                "UPDATE_DELAYED_GCODE ID=sa_encspeed_step DURATION=%.2f" % delay)
        except Exception:
            logging.exception("SA CAL: could not arm the encoder speed step")

    def _encspeed_disarm(self):
        try:
            self.owner.gcode.run_script_from_command(
                "UPDATE_DELAYED_GCODE ID=sa_encspeed_step DURATION=0")
        except Exception:
            pass

    def _encspeed_run(self, gcmd, path):
        """Begin the sweep for one path. The passes happen one per call."""
        owner  = self.owner
        motion = owner.motion
        d      = owner._cal_data

        motion.servo_disengage()
        motion.selector_move_to(owner._selector_positions[path])
        owner.current_path = path
        motion.servo_engage()

        d.update({'at': path, 'si': 0, 'ai': 0, 'errors': [], 'errors_mm': [],
                  'per_speed': [], 'max_pass': 0, 'ref_ratio': None})
        owner._cal_state = 'enc_speed_run'
        self._encspeed_show(gcmd)
        self._encspeed_arm()

    def _encspeed_show(self, gcmd, note=""):
        d    = self.owner._cal_data
        # A row per rung: Mainsail renders each as its own paragraph, so this
        # is a readable table there. The touchscreen gets the head line, passed
        # as ks_line below.
        done = d.get('per_speed', [])
        rows = ["%3dmm/s  %s" % (sp, txt) for sp, txt in done]
        si   = d.get('si', 0)
        speed = (self._ENC_SPEEDS[si] if si < len(self._ENC_SPEEDS) else 0)
        dist, cruise = d.get('dist', 0.0), d.get('cruise', 0.0)
        geom = ("  %.0fmm pass, %.0fmm at speed" % (dist, cruise)
                if dist else "")
        if dist:
            try:
                mpp = float(self.owner._encoder(d.get('at', 0)).mm_per_pulse)
                geom += ", %d counts" % int(dist / mpp)
            except Exception:
                pass
        head = (note or ("Now %dmm/s, pass %d/3%s"
                         % (speed, d.get('ai', 0) + 1, geom)))
        self._emit_ui_prompt(
            self.owner.gcode if gcmd is None else gcmd, self._ui_title(),
            ("Encoder speed test — path %d" % d.get('at', 0)
             + (NL + NL.join(rows) if rows else "")),
            [],
            footer=[("STOP", "abort", "error")],
            # Last, and self-sufficient: names the path's speed, which pass it
            # is on and how much of the move was at speed. A touchscreen
            # showing only this still knows what the machine is doing.
            ks_line="Path %d — %s" % (d.get('at', 0), head))

    def encspeed_step(self, gcmd):
        """One pass. Length follows the speed and the encoder's resolution.

        Called by the delayed_gcode while a sweep runs.
        """
        owner  = self.owner
        motion = owner.motion
        d      = owner._cal_data
        if (owner._cal_state or '') != 'enc_speed_run':
            return                      # aborted, or moved on

        si, ai = d.get('si', 0), d.get('ai', 0)
        if si >= len(self._ENC_SPEEDS):
            self._encspeed_finish(gcmd)
            return

        speed = self._ENC_SPEEDS[si]
        path  = d['at']
        cap   = self._encspeed_cap(path)
        floor = self._encspeed_floor(path)
        dist, cruise = self._encspeed_distance(speed, cap, floor)

        if dist is None:
            # Will not fit in the tube this path feeds. Say so, and say what
            # would change it -- the travel needed falls as v^2/a, so accel is
            # the lever here, not a longer move.
            d['per_speed'].append(
                (speed, "not tested - needs %.0fmm, this path allows %.0fmm "
                        "(accel %.0f would fit it)"
                        % (cruise, cap, self._encspeed_accel_for(speed, cap))))
            d['errors'] = []
            d['errors_mm'] = []
            d['ai'] = 0
            d['si'] = si + 1
            if d['si'] >= len(self._ENC_SPEEDS):
                self._encspeed_finish(gcmd)
                return
            self._encspeed_show(gcmd)
            self._encspeed_arm()
            return

        d['dist']   = dist
        d['cruise'] = cruise

        enc   = owner._encoder(path)
        enc.set_direction(forward=True)

        # The fastest speed this channel has already passed is safe to move
        # at, so the return does not have to crawl. 25 until something passes.
        back = max(25.0, min(self._ENC_RETURN_MAX, float(d.get('max_pass') or 0)))

        # Take the slack out first, slowly, with the encoder not yet reset: a
        # reversal is the wrong place to start a measurement.
        motion.drive_move(self._ENC_TAKEUP, speed=25.0)
        owner.reactor.pause(owner.reactor.monotonic() + 0.1)

        enc.reset_distance()
        motion.drive_move(dist, speed=float(speed))
        owner.reactor.pause(owner.reactor.monotonic() + 0.15)
        counted = enc.get_distance()
        ratio   = (counted / dist) if dist > 0 else 0.0

        # The first pass of a channel is the reference. It runs at the slowest
        # speed on the ladder, where a state lasts several sample periods and
        # aliasing cannot happen, so whatever it reads short is scale -- and
        # scale is present at every speed equally. Comparing later passes to it
        # rather than to the stepper cancels that out.
        if d.get('ref_ratio') is None:
            d['ref_ratio'] = ratio if ratio > 0 else 1.0
        ref = d['ref_ratio'] or 1.0
        err = abs(ratio - ref) / ref
        d['errors'].append(err * 100.0)
        d.setdefault('errors_mm', []).append((ref - ratio) * dist)

        # Give back the take-up as well, so the pass is position-neutral and
        # the filament does not walk down the tube over the ladder.
        enc.set_direction(forward=False)
        enc.reset_distance()
        motion.drive_move(-(dist + self._ENC_TAKEUP), speed=back)
        owner.reactor.pause(owner.reactor.monotonic() + 0.2)

        d['ai'] = ai + 1
        if d['ai'] < 3:
            self._encspeed_show(gcmd)
            self._encspeed_arm()
            return

        errors = d['errors']
        mms    = d.get('errors_mm') or [0.0] * len(errors)
        passes = sum(1 for e in errors if e <= 5.0)
        ok     = passes >= 2
        avg_mm = sum(mms) / len(mms)
        gcmd.respond_info(
            "  path %d  %3dmm/s: %s  (off by %s%%  avg %.1f%%  %.1fmm)"
            % (path, speed, "PASS" if ok else "FAIL",
               [round(e, 1) for e in errors], sum(errors) / len(errors),
               avg_mm))
        # mm as well as percent: a fixed offset -- slack, backlash, a stiff
        # tube -- stays the same number of mm while the percent moves with the
        # pass length, which is what tells it apart from real slip.
        d['per_speed'].append(
            (speed, "%s  off by %s%%  (%.1fmm)"
                    % ("PASS" if ok else "FAIL",
                       [round(e, 1) for e in errors], avg_mm)))
        d['errors'] = []
        d['errors_mm'] = []
        d['ai'] = 0
        if ok:
            d['max_pass'] = speed
            d['si'] = si + 1
            if d['si'] >= len(self._ENC_SPEEDS):
                self._encspeed_finish(gcmd)
                return
            self._encspeed_show(gcmd)
            self._encspeed_arm()
        else:
            self._encspeed_finish(gcmd)

    def _encspeed_finish(self, gcmd):
        """This path is done: stop, save, and wait to be read."""
        owner  = self.owner
        motion = owner.motion
        d      = owner._cal_data
        path   = d['at']
        max_pass = d.get('max_pass', 0)

        self._encspeed_disarm()
        motion.servo_disengage()

        safe = max_pass * 0.80 if max_pass else 0.0
        ref  = d.get('ref_ratio') or 1.0
        scale_off = (1.0 - ref) * 100.0        # +ve = reads low at every speed
        # Held until the results screen's SAVE, never written here: a test
        # run to diagnose a bad encoder must not lower a working machine's
        # speed by itself.
        d.setdefault('results', {})[path] = {
            'max': max_pass, 'safe': safe, 'scale': scale_off,
            'rows': list(d.get('per_speed', []))}

        owner._cal_state = 'enc_speed_done'
        more = bool(d.get('queue'))
        scale_note = ""
        if abs(scale_off) >= 2.0:
            scale_note = (NL + NL
                          + "Note: at the slowest speed, where aliasing cannot "
                            "happen, this encoder still read %.1f%% %s. That is "
                            "mm_per_pulse being out, not a speed problem — it "
                            "is canceled out of the figures above, but run "
                            "SA_CALIBRATE_ENCODER TOOL=%d to fix the distances "
                            "this path reports everywhere else."
                          % (abs(scale_off), "low" if scale_off > 0 else "high",
                             path))

        verdict = ("Fastest reliable speed: %dmm/s  ->  using %.0fmm/s (80%%)."
                   % (max_pass, safe) if max_pass else
                   "No speed counted accurately, including the slowest. That "
                   "points at this channel rather than at the speed: check the "
                   "encoder wheel, its wiring, and that mm_per_pulse is "
                   "calibrated for this path.")
        buttons = [("NEXT PATH" if more else "SEE ALL RESULTS", "next", "primary"),
                   ("REPEAT PATH %d" % path, "again", "secondary")]
        self._emit_ui_prompt(
            gcmd, self._ui_title(),
            ("Encoder speed test — path %d done" % path
             + NL + verdict
             + NL + NL.join("%3dmm/s  %s" % (sp, txt)
                            for sp, txt in d.get('per_speed', []))
             + scale_note
             + NL + NL + self._encspeed_explain()),
            buttons,
            footer=[("STOP", "abort", "error")],
            # The verdict alone is the answer this screen exists to give, and
            # it names the path, so it holds up as the only line a touchscreen
            # keeps.
            ks_line="Path %d — %s" % (path, verdict))

    def _encspeed_summary(self, gcmd):
        """All channels side by side, with a way to redo any of them."""
        owner = self.owner
        d     = owner._cal_data
        res   = d.get('results') or {}

        rows = []
        for p in sorted(res):
            r = res[p]
            rows.append("  T%d  %s" % (
                p,
                ("%3dmm/s  (using %.0f)" % (r['max'], r['safe'])) if r['max']
                else "FAILED at every speed"))

        for p, why in sorted((d.get('skipped') or {}).items()):
            rows.append("  T%d  skipped: %s" % (p, why))

        speeds = [r['max'] for r in res.values() if r['max']]
        note = ""
        if speeds and len(speeds) > 1:
            if min(speeds) < max(speeds) * 0.6:
                note = (NL + NL
                        + "T%d is well below the others. That is usually "
                          "mechanical -- a tight tube, a dirty or slipping "
                          "encoder wheel, or filament dragging -- rather than "
                          "the encoder being wrong."
                        % min(res, key=lambda k: res[k]['max'] or 0))
            else:
                note = (NL + NL + "The channels agree closely, which is what a "
                                  "healthy build looks like.")

        new, shared, shared_old = self._encspeed_plan(d)
        buttons = [("RETEST T%d" % p, "re:%d" % p, "secondary")
                   for p in sorted(res)]
        if new:
            buttons.append(("SAVE", "done", "primary"))
            buttons.append(("DON'T SAVE", "discard", "secondary"))
            writes = ", ".join("T%d %.0fmm/s" % (p, new[p]) for p in sorted(new))
            if shared_old > 0.0 and abs(shared - shared_old) < 0.5:
                share = "the shared speed stays %.0fmm/s" % shared
            elif shared_old > 0.0:
                share = ("the shared speed goes from %.0f to %.0fmm/s"
                         % (shared_old, shared))
            else:
                share = "the shared speed becomes %.0fmm/s" % shared
            plan = "SAVE writes %s; %s." % (writes, share)
        else:
            buttons.append(("CLOSE", "discard", "secondary"))
            plan = "No path counted accurately, so there is nothing to save."
        owner._cal_state = 'enc_speed_all'
        self._emit_ui_prompt(
            gcmd, self._ui_title(),
            ("Encoder speed — results"
             + NL + NL.join(rows) + note + NL + NL
             + plan + NL + NL
             + "Inspect, clean or repair a path and retest just that one; the "
               "others keep their results."
             + (" Nothing is saved until you press SAVE." if new else "")),
            buttons,
            footer=[("STOP", "abort", "error")],
            columns=3,
            # What SAVE will write is the question this screen asks, so it is
            # the line the touchscreen keeps.
            ks_line=plan)

    def _encspeed_plan(self, d):
        """What SAVE would write: ({path: speed} from this run, the shared
        speed afterwards, the shared speed now).

        The shared speed is the slowest of every path's figure, not only this
        run's: retesting one path must not lift it above a slower path tested
        before.
        """
        owner = self.owner
        sv = owner.printer.lookup_object('save_variables', None)
        got = sv.allVariables if sv else {}

        def num(key):
            try:
                return float(got.get(key, 0.0) or 0.0)
            except (TypeError, ValueError):
                return 0.0

        new = {p: float(r['safe'])
               for p, r in (d.get('results') or {}).items() if r.get('safe')}
        per = {}
        for p in range(owner.num_paths):
            if num('encoder_max_speed_%d' % p) > 0.0:
                per[p] = num('encoder_max_speed_%d' % p)
        per.update(new)
        shared = min(per.values()) if per else 0.0
        return new, shared, num('encoder_max_speed')

    def _encspeed_respond(self, gcmd, state, value):
        owner = self.owner
        d     = owner._cal_data
        v     = str(value).strip().lower()

        if state == 'enc_speed_done':
            if v == 'again':
                self._encspeed_run(gcmd, int(d.get('at', 0)))
                return
            self._encspeed_next(gcmd)
            return

        if state == 'enc_speed_all':
            if v.startswith('re:'):
                try:
                    p = int(v.split(':', 1)[1])
                except ValueError:
                    return
                self._encspeed_run(gcmd, p)
                return
            new, shared, shared_old = self._encspeed_plan(d)
            self._clear()
            if v != 'done' or not new:
                self._to_guide(
                    gcmd,
                    self._step_for_command('SA_CALIBRATE_ENCODER_SPEED') or 1,
                    "SA CAL: Not saved. The encoder speeds stay as they were"
                    + (" (shared %.0fmm/s)." % shared_old
                       if shared_old > 0.0 else "."))
                return
            batch = dict(('encoder_max_speed_%d' % p, '%.1f' % sp)
                         for p, sp in new.items())
            # The Bowden blast uses one number for the machine, so the
            # slowest channel sets it -- the fastest would outrun the worst
            # path every time it was used.
            batch['encoder_max_speed'] = '%.1f' % shared
            self._save_variables(batch)
            gcmd.respond_info(
                "SA CAL: Saved %s; encoder_max_speed=%.0fmm/s (the slowest "
                "path; a shared speed has to suit the worst one)."
                % (", ".join("T%d %.0fmm/s" % (p, new[p]) for p in sorted(new)),
                   shared))
            self._offer_next(gcmd, 'SA_CALIBRATE_ENCODER_SPEED')
            return

    # ══════════════════════════════════════════════════════════════════════════
    # SA_CALIBRATE_TOOLHEAD — toolhead geometry, measured with the path's encoder
    # ══════════════════════════════════════════════════════════════════════════
    #
    # Three measured, two derived:
    #
    #   extruder sensor --[a]-- gear nip --...-- toolhead sensor --[b]-- tip
    #   \________________________[c]________________________/
    #
    #   c  a load's own feed past the toolhead sensor, then back to its edge
    #   a  retract until the extruder stops moving filament -- that is the nip
    #   b  not here: the toolhead sensor test measures it by hand (_melt_*)
    #
    # The order is c, a, then c again. Nothing heats: `a` is the gears letting
    # go of a cold tip, and after it the tip sits at the extruder sensor edge,
    # so the repeat of `c` is a short feed and a repeatability check. Then
    # the filament goes back to the gate, cold, as it came.
    #
    # b, toolhead sensor to the melt, was measured here by extruding until
    # the operator saw plastic, which read whatever refilled the nozzle plus
    # whatever the eye called ooze: T2 read 41 and 55 on the same head. With
    # the Bowden off, filament fed by hand stops at the bottom of the hotend,
    # and the extruder's own steps count it back to the toolhead sensor.

    _THG_STEP       = 2.0    # mm per increment while hunting an edge
    _THG_EDGE_STEP  = 1.0    # mm per increment back to the toolhead sensor
    _THG_EDGE_MAX   = 40.0   # cap: the same
    _THG_FAR        = 100.0  # fed this far, the toolhead sensor missed it
    _THG_GRIP_MAX   = 200.0  # cap: retract hunting the gear nip
    _THG_CLEAR_MAX  = 200.0  # cap: drive retract to the extruder sensor edge

    def calibrate_toolhead(self, gcmd):
        """Measure c and a, then c again, all cold, and ask to save."""
        owner = self.owner
        seq   = owner.sequences
        path  = gcmd.get_int('TOOL', minval=0, maxval=owner.num_paths - 1)

        if owner._cal_state is not None:
            self._busy(gcmd)
            return

        if not owner._extruder_sensor_names[path]:
            raise gcmd.error(
                "SA CAL: No extruder_sensor_%d configured — SA_CALIBRATE_TOOLHEAD needs it."
                % path)
        if not owner._toolhead_sensor_names[path]:
            raise gcmd.error(
                "SA CAL: No toolhead_sensor_%d configured — SA_CALIBRATE_TOOLHEAD needs it."
                % path)
        if not owner._entry_sensor_active(path):
            raise gcmd.error(
                "SA CAL: No filament at entry of path %d. Load a spool first."
                % path)
        if owner._bowden_lengths[path] <= 0:
            raise gcmd.error(
                "SA CAL: Bowden length for path %d is not calibrated — run "
                "step 11 first." % path)
        if owner._toolhead_sensor_active(path):
            raise gcmd.error(
                "SA CAL: Path %d still has filament at the toolhead. This step "
                "measures from an empty toolhead — unload it first." % path)

        gcmd.respond_info(
            "SA TOOLHEAD GEOMETRY — Path %d\n"
            "==============================" % path)

        seq._park(gcmd, False)

        # Mount the tool before any G1 E: _allow_cold_extrude lowers the floor
        # on this path's heater, but G1 E moves the active extruder, and with
        # another tool mounted Klipper rejects it with "Extrude below minimum
        # temp".
        seq._switch_tool(gcmd, path)

        # Select, not merely home; see _select_path.
        self._select_path(gcmd, path)

        # Where every load feeds into the extruder. On the Voron on 2026-12-11
        # T0's tip jammed just past its gears seven times out of seven with
        # the head on the cooling pad, and went straight in both times here,
        # once hot and once cold.
        seq._move_to_purge_position(gcmd, False)

        owner._cal_data  = {'path': path}
        owner._cal_state = 'thg_run_%d' % path

        cold = None
        try:
            cold = seq._allow_cold_extrude(path)
            owner.gcode.run_script_from_command("M83")

            a = None
            c = self._thg_measure_c(gcmd, path)
            if c is not None:
                a = self._thg_measure_a(gcmd, path, c)
        except Exception:
            # Never leave the state set on the way out, or every later
            # calibration answers "busy" until Klipper restarts.
            self._clear()
            raise
        finally:
            seq._restore_extrude_floor(cold)

        if a is None:
            self._thg_abort(gcmd, path)
            return

        owner._cal_data['c'] = c
        owner._cal_data['a'] = a
        gcmd.respond_info(
            "SA CAL: extruder sensor -> toolhead sensor %.2fmm · "
            "extruder sensor -> gear nip %.2fmm." % (c, a))

        self._thg_finish(gcmd, path, c)

    # What the dialog says when a measurement stops. Each _thg_measure_* that
    # returns None has set _thg_why to one of these first.
    _THG_GRIP = ("The drive gear did not grip T%(t)d's filament. Pull it out, "
                 "push it back in and let it park. Then press T%(t)d again.")
    _THG_SHORT = ("T%(t)d's filament did not reach the extruder. Check that "
                  "its roll turns freely. Then press T%(t)d again.")
    _THG_STUCK = ("T%(t)d's filament stopped in the toolhead. Check that its "
                  "extruder is latched, and snip the end clean. Then press "
                  "T%(t)d again.")
    _THG_EXT = ("T%(t)d's extruder sensor did not read as expected. Test it "
                "on page 10.")
    _THG_TH = ("T%(t)d's toolhead sensor never saw the filament. Test it on "
               "page 10.")
    _THG_NIP = ("Could not find T%(t)d's extruder gears. Press T%(t)d to try "
                "again.")
    _thg_why = _THG_STUCK

    def _thg_abort(self, gcmd, path):
        """End a measurement that stopped: bring the filament back to the
        gate, then say why on screen.

        The console is not on screen, so a run that stopped looked like one
        that had not started, and the filament was left in the extruder with
        the drive gear holding it.
        """
        owner = self.owner
        try:
            self._thg_to_gate(gcmd, path)
        finally:
            self._clear()
        owner.show_dialog("T%d was not measured" % path,
                          ["Nothing was saved."],
                          self._thg_why % {'t': path})

    def _thg_to_toolhead(self, gcmd, path):
        """Take the tip from the extruder sensor's clear edge to the toolhead
        sensor's. Returns the mm between them, or None with _thg_why set.

        In with a load's own feed, so what passes here is what passes there.
        That overshoots the sensor by up to a step, so the extruder alone then
        pulls it back to the edge. The drive gear is off by then, which lets
        the filament straighten in the tube.
        """
        owner = self.owner
        enc   = owner._encoder(path)
        if not owner.sequences._sync_feed_to_toolhead_sensor(gcmd, path):
            far = enc.get_distance() >= self._THG_FAR
            self._thg_why = self._THG_TH if far else self._THG_STUCK
            return None

        enc.set_direction(forward=False)
        owner.reactor.pause(owner.reactor.monotonic() + owner.servo_move_delay)
        pulled = 0.0
        while owner._toolhead_sensor_active(path):
            if pulled >= self._THG_EDGE_MAX:
                gcmd.respond_info(
                    "SA CAL: The toolhead sensor still reads filament %.0fmm "
                    "back from where it first saw it — aborted." % pulled)
                self._thg_why = self._THG_TH
                return None
            owner.gcode.run_script_from_command(
                "G1 E-%.3f F%d" % (self._THG_EDGE_STEP,
                                   int(owner.feed_speed * 60.0)))
            owner.gcode.run_script_from_command("M400")
            owner.reactor.pause(
                owner.reactor.monotonic() + owner.sensor_delay)
            pulled += self._THG_EDGE_STEP
        dist = abs(enc.get_distance())
        gcmd.respond_info(
            "SA CAL: Back %.0fmm to the toolhead sensor's edge — %.2fmm from "
            "the extruder sensor's." % (pulled, dist))
        return dist

    # ── c: the span between the two toolhead sensors ─────────────────────
    def _thg_measure_c(self, gcmd, path):
        owner  = self.owner
        seq    = owner.sequences
        motion = owner.motion
        enc    = owner._encoder(path)

        # Driving the wrong gate can look healthy, so check the carriage.
        self._assert_on_path(gcmd, path)

        if not owner._extruder_sensor_active(path):
            gcmd.respond_info(
                "SA CAL: Feeding path %d to the extruder sensor..." % path)
            motion.servo_engage()
            if not seq._engage_check(gcmd, path):
                gcmd.respond_info("SA CAL: Could not confirm grip — aborted.")
                self._thg_why = self._THG_GRIP
                return None
            if not seq._blast_and_approach(gcmd, path):
                gcmd.respond_info(
                    "SA CAL: Extruder sensor never triggered — aborted.")
                self._thg_why = self._THG_SHORT
                return None
        else:
            motion.servo_engage()

        # Back off to the sensor's clear edge and start from there. A switch
        # releases at a different point from where it triggers, and `a` ends
        # on the clear edge, so every distance in this step shares one datum
        # and the repeat reading in _thg_finish is comparable.
        if owner._extruder_sensor_active(path):
            backed = 0.0
            enc.set_direction(forward=False)
            enc.reset_distance()
            while backed < self._THG_CLEAR_MAX:
                if not owner._extruder_sensor_active(path):
                    break
                motion.drive_move(-self._THG_STEP, speed=owner.feed_speed)
                owner.reactor.pause(
                    owner.reactor.monotonic() + owner.sensor_delay)
                backed = abs(enc.get_distance())
            else:
                gcmd.respond_info(
                    "SA CAL: Could not back off to the extruder sensor edge "
                    "in %.0fmm — aborted." % self._THG_CLEAR_MAX)
                self._thg_why = self._THG_EXT
                return None

        gcmd.respond_info(
            "SA CAL: Measuring extruder sensor -> toolhead sensor...")
        return self._thg_to_toolhead(gcmd, path)

    # ── a: where the extruder gears actually are ─────────────────────────
    def _thg_measure_a(self, gcmd, path, c):
        """Retract until the extruder stops moving filament, then to the edge.

        Pull, never push. Feeding a tip INTO stationary gears would locate
        them just as well and buckles filament in the tube the moment it
        overshoots; losing grip on a retract costs nothing.
        """
        owner  = self.owner
        motion = owner.motion
        enc    = owner._encoder(path)

        gcmd.respond_info(
            "SA CAL: Finding the gear nip — retracting with the extruder "
            "while the drive is released. The encoder still counts because it "
            "is fixed on this lane.")

        motion.servo_disengage()
        owner.reactor.pause(owner.reactor.monotonic() + owner.servo_move_delay)

        enc.set_direction(forward=False)
        enc.reset_distance()
        pulled   = 0.0
        no_motion = 0
        while pulled < self._THG_GRIP_MAX:
            prev = abs(enc.get_distance())
            owner.gcode.run_script_from_command(
                "G1 E-%.3f F%d"
                % (self._THG_STEP, int(owner.feed_speed * 60.0)))
            owner.gcode.run_script_from_command("M400")
            owner.reactor.pause(
                owner.reactor.monotonic() + owner.sensor_delay)
            step_moved = abs(enc.get_distance()) - prev
            pulled = abs(enc.get_distance())
            if step_moved < self._THG_STEP * 0.3:
                no_motion += 1
                # Two in a row, not one: a single short step is quantization.
                if no_motion >= 2:
                    break
            else:
                no_motion = 0
        else:
            gcmd.respond_info(
                "SA CAL: The extruder never lost grip in %.0fmm. Either it is "
                "gripping something it should not, or the encoder is not "
                "counting — aborted." % self._THG_GRIP_MAX)
            self._thg_why = self._THG_NIP
            return None

        gcmd.respond_info(
            "SA CAL: Extruder let go after %.2fmm — the tip is at the nip. "
            "Now backing off to the extruder sensor edge." % pulled)

        # The tip sits at the nip, which is `a` DOWNSTREAM of the extruder
        # sensor, so the sensor still reads filament. Retracting until it
        # clears travels exactly that gap.
        if not owner._extruder_sensor_active(path):
            gcmd.respond_info(
                "SA CAL: Extruder sensor already clear — it cannot be between "
                "the sensor and the gears, so this reading would be zero. "
                "Aborted.")
            self._thg_why = self._THG_EXT
            return None

        motion.servo_engage()
        owner.reactor.pause(owner.reactor.monotonic() + owner.servo_move_delay)
        enc.set_direction(forward=False)
        enc.reset_distance()
        # The nip lies between the two sensors, so past c it is not coming.
        cap    = c + 20.0
        backed = 0.0
        while backed < cap:
            if not owner._extruder_sensor_active(path):
                break
            motion.drive_move(-self._THG_STEP, speed=owner.feed_speed)
            owner.reactor.pause(
                owner.reactor.monotonic() + owner.sensor_delay)
            backed = abs(enc.get_distance())
        else:
            gcmd.respond_info(
                "SA CAL: Extruder sensor never cleared in %.0fmm — aborted."
                % cap)
            self._thg_why = self._THG_EXT
            return None

        a = abs(enc.get_distance())
        gcmd.respond_info(
            "SA CAL: Pulled back %.2fmm in all, against %.2fmm on the way in."
            % (pulled + a, c))
        return a

    # ── the repeat reading, then back to the gate ────────────────────────
    def _thg_finish(self, gcmd, path, c):
        """Feed to the toolhead sensor again, take the filament back to the
        gate, then ask to save a and c."""
        owner  = self.owner
        seq    = owner.sequences
        motion = owner.motion

        gcmd.respond_info(
            "SA CAL: Feeding back to the toolhead sensor — this repeats the "
            "first measurement, so the two should agree.")
        cold = None
        try:
            cold = seq._allow_cold_extrude(path)
            owner.gcode.run_script_from_command("M83")
            motion.servo_engage()
            c2 = self._thg_to_toolhead(gcmd, path)
        finally:
            seq._restore_extrude_floor(cold)
        if c2 is None:
            self._thg_abort(gcmd, path)
            return

        a = float(owner._cal_data.get('a', 0.0))
        # Both readings are the same span from the same datum; average them
        # rather than keep whichever came first.
        gcmd.respond_info(
            "SA CAL: Two readings of the span between the sensors, %.2f and "
            "%.2f, %.2fmm apart — using the mean %.2fmm."
            % (c, c2, abs(c2 - c), (c + c2) / 2.0))
        c = (c + c2) / 2.0

        home = self._thg_to_gate(gcmd, path)

        b = self._was(owner._toolhead_to_nozzle, path)
        gcmd.respond_info(
            "SA CAL: === TOOLHEAD GEOMETRY — path %d ===\n"
            "  extruder sensor -> gear nip        %.2fmm   measured\n"
            "  extruder sensor -> toolhead sensor %.2fmm   measured\n"
            "  toolhead sensor -> melt            %s"
            % (path, a, c,
               ("%.2fmm   from the toolhead sensor test" % b) if b > 0
               else "not measured: the toolhead sensor test measures it"))

        owner._cal_data  = {'path': path, 'a': a, 'c': c}
        owner._cal_state = 'thg_save_%d' % path
        self._prompt(
            gcmd,
            "Save T%d's toolhead measurements?" % path,
            "SA_RESPOND VALUE=yes",
            "SA_RESPOND VALUE=no",
            detail=("Sensor to gears %.1fmm (was %.1f)"
                    % (a, self._was(owner._sensor_to_gear, path))
                    + NL + "Between the sensors %.1fmm (was %.1f)"
                    % (c, self._was(owner._sensor_to_toolhead, path))
                    + NL + ("The filament is back at the gate." if home else
                            "The unload stopped short: run SA_UNLOAD "
                            "TOOL=%d next." % path)),
            choices=[("SAVE", "yes", "primary"),
                     ("DON'T SAVE", "no", "secondary")])

    def _thg_to_gate(self, gcmd, path):
        """Take filament that stopped short of the toolhead sensor back to
        the gate, cold. It never reached the melt, so there is no tip to
        form: the unload pulls it out of the gears and blasts it home.
        True when nothing is left at the extruder sensor afterwards."""
        owner = self.owner
        if (owner._extruder_sensor_active(path)
                and not owner._toolhead_sensor_active(path)):
            owner.path_states[path] = owner.STATE_UNKNOWN
            owner._suppress_unload_prompt = True
            try:
                owner.sequences.do_unload(gcmd, path)
            finally:
                owner._suppress_unload_prompt = False
        else:
            owner.motion.servo_disengage()
        # Seen on T1, 2026-12-12: the tip caught at the extruder sensor, the
        # unload stopped, and the save question still said it was home.
        return not owner._extruder_sensor_active(path)

    @staticmethod
    def _was(lst, path):
        """A path's stored value, 0.0 when there is none."""
        try:
            return float(lst[path] or 0.0)
        except (IndexError, TypeError, ValueError):
            return 0.0

    def _thg_respond(self, gcmd, state, value):
        owner = self.owner
        path  = int(state.rsplit('_', 1)[-1])
        d     = owner._cal_data
        if not state.startswith('thg_save_'):
            self._clear()
            return
        if self._yes(value):
            a, c = float(d['a']), float(d['c'])
            self._save_variables({
                'sensor_to_toolhead_%d' % path: round(c, 2),
                'sensor_to_gear_%d'     % path: round(a, 2),
            })
            owner._sensor_to_toolhead[path] = c
            owner._sensor_to_gear[path]     = a
            gcmd.respond_info(
                "SA CAL: Toolhead geometry for T%d saved — used from the "
                "next load, no restart needed." % path)
        else:
            gcmd.respond_info(
                "SA CAL: Not saved. T%d keeps its earlier toolhead "
                "measurements." % path)
        self._clear()
        self._offer_next_path(
            gcmd, path,
            "SA_CALIBRATE_TOOLHEAD TOOL=%d", "MEASURE TOOLHEAD")

    # ══════════════════════════════════════════════════════════════════════════
    # SA_CALIBRATE_BOWDEN
    # ══════════════════════════════════════════════════════════════════════════

    def calibrate_bowden(self, gcmd):
        """Phase 0 — validate sensors, prompt for estimated tube length."""
        owner = self.owner
        path  = gcmd.get_int('TOOL', minval=0, maxval=owner.num_paths - 1)

        if owner._cal_state is not None:
            self._busy(gcmd)
            return

        if not owner._selector_homed:
            gcmd.respond_info("SA CAL: Selector not homed — homing now...")
            owner.motion.selector_home()

        gcmd.respond_info(
            "SA BOWDEN CALIBRATION — Path %d\n"
            "================================" % path)

        if not owner._extruder_sensor_names[path]:
            raise gcmd.error(
                "SA CAL: No extruder_sensor_%d configured.\n"
                "Add to [autoloader] in user.cfg:\n"
                "  extruder_sensor_%d : filament_switch_sensor extruder_sensor_%d"
                % (path, path, path))

        if not owner._entry_sensor_active(path):
            raise gcmd.error(
                "SA CAL: No filament at entry of path %d. Load a spool first." % path)
        self._refuse_if_loaded(gcmd, path, "The Bowden calibration")

        owner._cal_data  = {'path': path, 'trials': []}
        owner._cal_state = 'bow_est_%d' % path

        self._prompt(gcmd,
            "Enter estimated Bowden tube length for path %d (mm). "
            "Over-estimate is safer: the first 87.5%% is fed without "
            "watching the sensor." % path,
            "SA_RESPOND VALUE=800  (replace with your estimate)",
            numeric={'value': float(owner._bowden_lengths[path]
                                    if path < len(owner._bowden_lengths)
                                    else 800.0),
                     'unit': 'mm', 'steps': (100.0, 10.0, 1.0)})

    def _bow_respond(self, gcmd, state, value):
        owner  = self.owner
        motion = owner.motion
        data   = owner._cal_data
        path   = int(state.rsplit('_', 1)[-1])

        if state.startswith('bow_save_'):
            avg = float(data.get('avg', 0.0))
            old = float(data.get('old', 0.0))
            if self._yes(value) and avg > 0.0:
                owner._bowden_lengths[path] = avg
                self._save_variable('bowden_length_%d' % path, '%.2f' % avg)
                gcmd.respond_info(
                    "SA CAL: bowden_length_%d=%.2fmm saved — effective "
                    "immediately, no restart needed." % (path, avg))
                self._offer_next_path(gcmd, path,
                                      'SA_CALIBRATE_BOWDEN TOOL=%d',
                                      'Bowden length')
                return
            self._clear()
            self._to_guide(
                gcmd,
                self._step_for_command('SA_CALIBRATE_BOWDEN') or 1,
                "SA CAL: Not saved. bowden_length_%d stays %.2fmm."
                % (path, old))
            return

        if state.startswith('bow_est_'):
            try:
                estimated = float(value)
            except ValueError:
                gcmd.respond_info("SA CAL: Enter a number (e.g. 800).")
                return
            if estimated <= 0.0:
                gcmd.respond_info("SA CAL: Must be > 0.")
                return

            # Three-phase approach. The blast runs at the calibrated
            # encoder_max_speed, else 75mm/s.
            sv = owner.printer.lookup_object('save_variables', None)
            saved_max = float(sv.allVariables.get('encoder_max_speed', 0)) if sv else 0
            # No derate: the speed sweep already drives most of the tube under
            # real friction (_encspeed_cap), and the saved figure is 80% of
            # what passed.
            blast_speed = saved_max if saved_max > 0 else 75.0
            quick_speed    = 50.0              # 75–87.5% — no sensor check
            approach_speed = owner.feed_speed  # 87.5%+ — sensor polling

            # Distances scale with user's estimate:
            #   blast = 75%, quick = half of remainder (12.5%), approach = final 12.5%+
            blast_end  = estimated * 0.75
            quick_end  = blast_end + (estimated - blast_end) * 0.5   # midpoint of remainder
            # Sensor polling from quick_end, for at most 20% of the estimate
            inch_limit = estimated * 0.20

            gcmd.respond_info(
                "SA CAL: Running 3 trials\n"
                "  Blast  %.0f–%.0fmm @ %.0fmm/s (no sensor)\n"
                "  Quick  %.0f–%.0fmm @ %.0fmm/s (no sensor)\n"
                "  Approach %.0fmm+ @ %.0fmm/s with sensor polling\n"
                "  NOTE: accuracy depends on your estimate being close to actual length."
                % (0, blast_end, blast_speed,
                   blast_end, quick_end, quick_speed,
                   quick_end, approach_speed))

            # Select path and engage servo once — stays engaged for all 3 trials
            motion.servo_disengage()
            motion.selector_move_to(owner._selector_positions[path])
            owner.current_path = path
            motion.servo_engage()

            enc = owner._encoder(path)
            retract_speed = blast_speed * 0.5

            def _retract_to_clear(fast_dist):
                """Retract fast_dist at retract_speed, then 5mm pulses at 25mm/s
                until encoder goes quiet (filament tip clears encoder).
                Max 20 slow pulses (100mm) before giving up."""
                if fast_dist > 0:
                    motion.drive_move(-fast_dist, speed=retract_speed)
                enc.set_direction(forward=False)
                for _ in range(20):
                    enc.reset_distance()
                    motion.drive_move(-5.0, speed=25.0)
                    owner.reactor.pause(owner.reactor.monotonic() + 0.15)
                    if abs(enc.get_distance()) < 0.5:
                        break
                enc.set_direction(forward=True)
                enc.reset_distance()

            # Pre-run: clear any filament stub sitting in encoder before trial 1
            gcmd.respond_info("SA CAL: Clearing encoder — retracting until filament clears...")
            _retract_to_clear(0.0)   # no fast phase — just slow pulses from current position
            gcmd.respond_info("SA CAL: Encoder cleared — starting 3 trials.")

            for trial in range(3):
                gcmd.respond_info("SA CAL: === Trial %d/3 ===" % (trial + 1))

                enc.set_direction(forward=True)
                enc.reset_distance()

                # Phase 1: blast to 75% — single move, no sensor check
                motion.drive_move(blast_end, speed=blast_speed)

                # Phase 2: quick to midpoint of remainder — single move, no sensor check
                motion.drive_move(quick_end - blast_end, speed=quick_speed)

                # Phase 3: from quick_end to the extruder sensor, stopping on it
                triggered = self._bow_approach(
                    gcmd, path, enc, inch_limit, approach_speed)

                if not triggered:
                    motion.servo_disengage()
                    self._clear()
                    raise gcmd.error(
                        "SA CAL: Extruder sensor path %d not triggered within %.0fmm of "
                        "your estimate (%.0fmm). Re-run with a larger estimate."
                        % (path, inch_limit, estimated))

                length = enc.get_distance()
                gcmd.respond_info("SA CAL: Sensor triggered at %.2fmm." % length)
                data['trials'].append(length)

                # Retract 95% fast, then slow-pulse until encoder goes quiet
                # Stops before overshooting drive gears — no fixed overshoot distance
                _retract_to_clear(length * 0.95)
                owner.reactor.pause(owner.reactor.monotonic() + 0.3)

            motion.servo_disengage()

            trials     = data['trials']
            avg_length = sum(trials) / len(trials)
            spread     = max(trials) - min(trials)
            old        = float(owner._bowden_lengths[path] or 0.0)

            gcmd.respond_info(
                "SA CAL: Bowden path %d — trials %s\n"
                "  Average: %.2fmm  Spread: %.2fmm"
                % (path, [round(x, 2) for x in trials], avg_length, spread))

            # Asked, never assumed: someone chasing an encoder fault runs this
            # to see what it reads, and a bad reading saved over a good one
            # breaks a path that was working.
            data['avg'] = avg_length
            data['old'] = old
            owner._cal_state = 'bow_save_%d' % path
            if spread > self._BOW_SPREAD_MAX:
                verdict = ("They should agree within %.0fmm. A slip at the "
                           "drive gear or a snag in the tube on one trial "
                           "does this: run it again rather than save."
                           % self._BOW_SPREAD_MAX)
            else:
                verdict = "They agree within the encoder's resolution."
            was = ("Saved now: %.1fmm (%+.1fmm)." % (old, avg_length - old)
                   if old > 0.0 else "Nothing is saved for T%d yet." % path)
            self._prompt(gcmd,
                "Save Bowden length %.1fmm for T%d?" % (avg_length, path),
                "SA_RESPOND VALUE=yes",
                "SA_RESPOND VALUE=no",
                detail=("Trials %s mm, spread %.1fmm. %s"
                        % (", ".join("%.1f" % t for t in trials), spread,
                           verdict)
                        + NL + was),
                choices=[("SAVE %.1fmm" % avg_length, "yes", "primary"),
                         ("DON'T SAVE", "no", "secondary")])
            return

    # Three sensor-stopped trials land within a count or so of each other at
    # each end, about 1mm a count; more than this means one trial slipped.
    _BOW_SPREAD_MAX = 3.0
    # Step of the polled fallback's second, fine approach. A polled step can
    # only say the edge is somewhere inside it, so the step is the resolution.
    _BOW_FINE_STEP = 1.0

    def _bow_approach(self, gcmd, path, enc, limit, speed):
        """Feed to *path*'s extruder sensor and stop on it. True if reached.

        A sensor-stopped move where the path has one, the same move a load
        makes: the drive stops on the sensor's edge, so the encoder reading
        is the length to about a count. Polling in feed_step_size steps could
        only say the edge was somewhere inside the last 10mm, and where that
        grid fell depended on where the trial started: one T2 run read
        1447.08, 1451.87, 1451.87, the first trial 5 counts off the others.
        """
        owner  = self.owner
        motion = owner.motion
        start  = enc.get_distance()
        try:
            res = motion.drive_to_sensor(path, limit, speed)
        except Exception as e:
            # As in the load: anything but a real shutdown falls back to
            # polling from wherever the drive stopped.
            if owner.printer.is_shutdown():
                raise
            logging.exception(
                "SA CAL: sensor-stopped approach failed on path %d", path)
            gcmd.respond_info(
                "SA CAL: The sensor-stopped move failed (%s); finishing by "
                "polling instead." % e)
            res = None
        if res is not None:
            return bool(res[0])

        def poll(step, budget):
            moved = 0.0
            while moved < budget:
                if owner._extruder_sensor_active(path):
                    return True
                motion.drive_move(step, speed=speed)
                moved += step
                owner.reactor.pause(
                    owner.reactor.monotonic() + owner.sensor_delay)
            return owner._extruder_sensor_active(path)

        # No sensor endstop: find the edge coarsely, back off past it, and
        # come up to it again a millimeter at a time.
        coarse = float(owner.feed_step_size)
        remaining = max(0.0, limit - (enc.get_distance() - start))
        if not poll(coarse, remaining):
            return False
        back = coarse + 2.0
        enc.set_direction(forward=False)
        motion.drive_move(-back, speed=speed)
        enc.set_direction(forward=True)
        owner.reactor.pause(owner.reactor.monotonic() + owner.sensor_delay)
        return poll(self._BOW_FINE_STEP, back + coarse)
