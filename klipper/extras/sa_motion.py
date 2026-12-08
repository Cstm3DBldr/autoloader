# Motion primitives for the autoloader: servo, selector and drive
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# Servo engage/disengage, selector homing and moves, drive moves (including
# sensor-stopped ones), stepper idle timeouts, and selector position
# persistence in save_variables. Hardware names and motion parameters are
# read from the Autoloader instance, so this module parses no config.

import sys, os as _os
_extras_dir = _os.path.dirname(_os.path.abspath(__file__))
if _extras_dir not in sys.path:
    sys.path.insert(0, _extras_dir)

import logging

# ══════════════════════════════════════════════════════════════════════════════
# SAMotion
# ══════════════════════════════════════════════════════════════════════════════

class SAMotion:
    """All motion primitives for the Autoloader; ``owner`` is the Autoloader."""

    def __init__(self, owner):
        self.owner = owner
        # stepper_name → reactor timer handle
        self._timeout_handles = {}
        self._sel_full = None   # cached selector run current
        # last known selector position in mm from home
        self._selector_position = 0.0

    # ── internal shorthand ────────────────────────────────────────────────────

    def _owner_sel_name(self):
        """Selector stepper short name (last word of selector_stepper_name)."""
        return self.owner._sel_name()

    def _owner_drv_name(self):
        """Drive stepper short name (last word of drive_stepper_name)."""
        return self.owner._drv_name()

    def _owner_srv_name(self):
        """Servo short name (last word of servo_name)."""
        return self.owner._servo_short_name()

    _stop_on_endstop = None

    def stop_on_endstop(self):
        """The STOP_ON_ENDSTOP value meaning "home": 'home' or '1'.

        Newer Klipper takes 'home' and warns on '1'; older Klipper parses an
        int and rejects 'home'. Decided from the API, since a fork carries no
        useful version string: the same change gave
        ManualStepper.do_homing_move its `probe_pos` argument.
        """
        if SAMotion._stop_on_endstop is None:
            value = '1'
            try:
                import inspect
                ms = self.owner.printer.lookup_object(
                    'manual_stepper %s' % self._owner_sel_name())
                params = inspect.signature(
                    type(ms).do_homing_move).parameters
                if 'probe_pos' in params:
                    value = 'home'
            except Exception:
                logging.exception("SAMotion: STOP_ON_ENDSTOP form unknown, "
                                  "using 1")
            SAMotion._stop_on_endstop = value
            logging.info("SAMotion: STOP_ON_ENDSTOP=%s", value)
        return SAMotion._stop_on_endstop

    # ══════════════════════════════════════════════════════════════════════════
    # Servo
    # ══════════════════════════════════════════════════════════════════════════

    def servo_engage(self, force_seat=False):
        """Engage the drive gear and jitter the drive to seat its teeth.

        PWM stays on while engaged, because the spring-loaded servo returns to
        disengaged when PWM is cut. The jitter is ±0.8mm x 3 at 25mm/s, retract
        first so the last move is forward. On a gear that is already engaged it
        seats nothing and only walks the filament off any datum or encoder
        reading, so it is skipped unless *force_seat* is set.
        """
        owner = self.owner
        sn    = self._owner_srv_name()
        dn    = self._owner_drv_name()

        if getattr(owner, '_servo_is_engaged', False) and not force_seat:
            logging.debug("SAMotion: already engaged — not re-seating")
            return

        owner.gcode.run_script_from_command(
            "SET_SERVO SERVO=%s ANGLE=%.1f" % (sn, owner.servo_engaged_angle))
        owner.reactor.pause(owner.reactor.monotonic() + owner.servo_move_delay)

        owner.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s ENABLE=1" % dn)
        for _ in range(3):
            owner.gcode.run_script_from_command(
                "MANUAL_STEPPER STEPPER=%s SET_POSITION=0 MOVE=-0.8 SPEED=25" % dn)
            owner.gcode.run_script_from_command(
                "MANUAL_STEPPER STEPPER=%s SET_POSITION=0 MOVE=0.8 SPEED=25" % dn)
        owner.gcode.run_script_from_command("M400")

        # PWM intentionally left active — do NOT cut here.
        owner._servo_is_engaged = True
        logging.debug("SAMotion: servo engaged (%.1f°), PWM active", owner.servo_engaged_angle)

    def servo_disengage(self):
        """Move servo to disengaged angle then cut PWM (spring holds at disengaged)."""
        owner = self.owner
        sn = self._owner_srv_name()
        owner.gcode.run_script_from_command(
            "SET_SERVO SERVO=%s ANGLE=%.1f" % (sn, owner.servo_disengaged_angle))
        owner.reactor.pause(owner.reactor.monotonic() + owner.servo_move_delay)
        owner.gcode.run_script_from_command("SET_SERVO SERVO=%s WIDTH=0" % sn)
        owner._servo_is_engaged = False
        logging.debug("SAMotion: servo disengaged (%.1f°), PWM cut", owner.servo_disengaged_angle)

    # ══════════════════════════════════════════════════════════════════════════
    # Stepper idle-timeout management
    # ══════════════════════════════════════════════════════════════════════════

    def _arm_timeout(self, stepper_name):
        """Disable *stepper_name* after owner.stepper_timeout seconds idle; 0 never.

        Any armed timer is cancelled first, so the timeout runs from the last
        motion.
        """
        self._cancel_timeout(stepper_name)
        owner = self.owner
        reactor = owner.reactor
        delay = owner.stepper_timeout
        if delay <= 0:
            return

        # Capture stepper_name in closure
        _name = stepper_name

        def _timer_cb(eventtime):
            try:
                owner.gcode.run_script_from_command(
                    "MANUAL_STEPPER STEPPER=%s ENABLE=0" % _name)
                logging.info("SAMotion: auto-disabled stepper '%s' after %.0fs idle",
                             _name, delay)
                if _name == self._owner_drv_name():
                    self.note_drive_speed(0.0)
                # The position is only trustworthy while the motor holds it,
                # so cutting the current drops the home too. Otherwise the
                # next absolute move would be against an unheld origin.
                if _name == self._owner_sel_name():
                    owner._selector_homed = False
                    owner.gcode.respond_info(
                        "SA: Selector idle %.0fs — motor off, so its position "
                        "is no longer trusted. It will re-home on the next "
                        "move." % delay)
            except Exception as e:
                logging.warning("SAMotion: failed to disable stepper '%s': %s", _name, e)
            self._timeout_handles.pop(_name, None)
            return reactor.NEVER

        handle = reactor.register_timer(
            _timer_cb, reactor.monotonic() + delay)
        self._timeout_handles[stepper_name] = handle

    def _cancel_timeout(self, stepper_name):
        """Cancel an existing idle-timeout timer for *stepper_name* if one is armed."""
        handle = self._timeout_handles.pop(stepper_name, None)
        if handle is not None:
            self.owner.reactor.unregister_timer(handle)

    # ══════════════════════════════════════════════════════════════════════════
    # Selector motor
    # ══════════════════════════════════════════════════════════════════════════

    def _sel_sign(self):
        """+1, or -1 when the selector is wired backwards.

        Applied to every selector move, homing included, so a reversed motor
        still homes toward the endstop rather than into the far stop.
        """
        return -1.0 if getattr(self.owner, 'selector_dir_invert', False) else 1.0

    def _drv_sign(self):
        """+1, or -1 when the drive motor is wired backwards."""
        return -1.0 if getattr(self.owner, 'drive_dir_invert', False) else 1.0

    def _endstop_state(self):
        """(triggered, name) for the selector endstop, or (None, name).

        None means unreadable and is treated as unknown: homing still runs,
        but is not reported as verified.
        """
        try:
            return self.owner._selector_endstop_state()
        except Exception:
            logging.exception("SAMotion: could not read the selector endstop")
            return None, ""

    def selector_home(self):
        """Home the selector to its endstop (at path 0) with a double touch.

        Fast approach, zero, back off, slow re-approach, zero.
        """
        owner = self.owner
        sn    = self._owner_sel_name()
        hs    = owner.selector_homing_speed
        bo    = owner.selector_homing_backoff
        mt    = owner.selector_max_travel

        self.servo_disengage()
        self._cancel_timeout(sn)

        owner.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s ENABLE=1" % sn)
        self.selector_full_current()
        owner.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s SET_POSITION=0" % sn)

        # An endstop that already reads triggered stops the first move at once,
        # so the move "succeeds" and zero lands wherever the carriage stands.
        # Back off far enough to clear the switch and check again.
        pre, _n = self._endstop_state()
        if pre:
            logging.info("SAMotion: endstop already triggered — backing off "
                         "before homing")
            owner.gcode.run_script_from_command(
                "MANUAL_STEPPER STEPPER=%s MOVE=%.1f SPEED=%.1f"
                % (sn, self._sel_sign() * (bo * 4.0), hs))
            owner.gcode.run_script_from_command("M400")
            still, _n = self._endstop_state()
            if still:
                raise owner.printer.command_error(
                    "SA: the selector endstop still reads TRIGGERED after "
                    "backing off %.1fmm, so homing cannot tell where home is.\n"
                    "Run SA_TEST_ENDSTOP: either the switch is stuck, or its "
                    "polarity is inverted in hardware.cfg." % (bo * 4.0))

        # Fast approach
        sg = self._sel_sign()
        owner.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s MOVE=%.1f SPEED=%.1f STOP_ON_ENDSTOP=%s"
            % (sn, sg * -(mt + 20.0), hs, self.stop_on_endstop()))
        owner.gcode.run_script_from_command("M400")
        owner.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s SET_POSITION=0" % sn)

        # Back off
        owner.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s MOVE=%.1f SPEED=%.1f" % (sn, sg * bo, hs))
        owner.gcode.run_script_from_command("M400")

        # Slow re-approach
        owner.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s MOVE=%.1f SPEED=%.1f STOP_ON_ENDSTOP=%s"
            % (sn, sg * -(bo * 4.0), hs / 4.0, self.stop_on_endstop()))
        owner.gcode.run_script_from_command("M400")
        owner.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s SET_POSITION=0" % sn)

        self._arm_timeout(sn)

        # Verify: everything is measured from this zero, so a homing that did
        # not end on the switch must not be recorded as homed.
        post, _n = self._endstop_state()
        if post is False:
            owner._selector_homed = False
            owner.current_path = -1
            raise owner.printer.command_error(
                "SA: homing finished but the selector endstop does not read "
                "TRIGGERED, so this is not home.\n"
                "The carriage may be jammed short of the switch. Clear it, "
                "then run SA_TEST_ENDSTOP before homing again.")

        owner.current_path = -1
        owner._selector_homed = True
        self._selector_position = 0.0
        logging.info("SAMotion: selector homed%s",
                     "" if post else " (endstop not readable — unverified)")
        self.save_position()

    # Fraction of the run current the selector holds at between moves. Nothing
    # pushes on the carriage at rest, and full current only heats the driver
    # and motor.
    SELECTOR_HOLD_FRACTION = 0.5

    def _sel_run_current(self):
        """The selector's configured run current, or None if unreadable."""
        try:
            tmc = self.owner.printer.lookup_object(
                'tmc5160 manual_stepper %s' % self._owner_sel_name(), None)
            if tmc is None:
                return None
            return float(tmc.get_status(
                self.owner.reactor.monotonic())['run_current'])
        except Exception:
            return None

    def _sel_set_current(self, amps):
        try:
            self.owner.gcode.run_script_from_command(
                "SET_TMC_CURRENT STEPPER=%s CURRENT=%.3f"
                % (self._owner_sel_name(), amps))
            return True
        except Exception:
            logging.exception("SAMotion: could not set selector current")
            return False

    def _sel_full_amps(self):
        """The configured run current, read once before anything lowers it."""
        if self._sel_full is None:
            self._sel_full = self._sel_run_current()
        return self._sel_full

    def selector_full_current(self):
        """Back to full current. Called before anything that moves."""
        amps = self._sel_full_amps()
        if amps is not None:
            self._sel_set_current(amps)

    def selector_hold_current(self):
        """Drop to the holding current, keeping the motor energized.

        The position is only trustworthy while the motor has held it since the
        last home, so it stays energized; the lower current keeps the driver
        cool.
        """
        amps = self._sel_full_amps()
        if amps is not None:
            self._sel_set_current(amps * self.SELECTOR_HOLD_FRACTION)

    def selector_move_to(self, position_mm):
        """Move selector carriage to *position_mm* (absolute, mm from home).

        Cancels any pending idle timer, enables stepper, moves, then re-arms
        the idle timer.
        """
        owner = self.owner
        sn = self._owner_sel_name()

        self._cancel_timeout(sn)
        owner.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s ENABLE=1" % sn)
        self.selector_full_current()
        owner.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s MOVE=%.3f SPEED=%.1f"
            % (sn, self._sel_sign() * position_mm, owner.selector_speed))
        owner.gcode.run_script_from_command("M400")
        self.selector_hold_current()
        self._arm_timeout(sn)
        self._selector_position = position_mm
        logging.debug("SAMotion: selector moved to %.3fmm", position_mm)

    # ══════════════════════════════════════════════════════════════════════════
    # Drive motor
    # ══════════════════════════════════════════════════════════════════════════

    def drive_move(self, distance_mm, speed=None):
        """Move the drive stepper by *distance_mm* at *speed* (mm/s).

        Positive = feed (toward extruder).  Negative = retract.
        Cancels pending idle timer, enables, moves, re-arms timer.
        """
        owner = self.owner
        if speed is None:
            speed = owner.feed_speed
        dn = self._owner_drv_name()

        self._cancel_timeout(dn)
        self.note_drive_speed(speed, distance_mm)
        owner.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s ENABLE=1" % dn)
        owner.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s SET_POSITION=0" % dn)
        owner.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s MOVE=%.3f SPEED=%.1f"
            % (dn, self._drv_sign() * distance_mm, speed))
        owner.gcode.run_script_from_command("M400")
        # M400 means the move has finished, so release the speed reading after
        # the short hold rather than at the predicted end.
        owner._drive_speed_until = min(
            owner._drive_speed_until,
            owner.reactor.monotonic() + self.DRIVE_SPEED_HOLD)
        self._arm_timeout(dn)

    def drive_to_sensor(self, path, distance_mm, speed):
        """Feed up to *distance_mm*, stopping when *path*'s extruder sensor
        reads filament.

        Returns (stopped_on_sensor, fed_mm), or None when the path has no
        sensor endstop and the caller must poll instead. This is a homing move,
        so the stop is made by the MCU and fed_mm is Klipper's trigger
        position rather than the commanded length.
        """
        owner = self.owner
        endstops = getattr(owner, '_ext_endstops', None) or []
        es = endstops[path] if path < len(endstops) else None
        if es is None or not es.get_steppers():
            return None
        # Klipper's homing module, as Klipper loaded it. A relative import
        # fails here: autoloader.py puts this directory on sys.path, so these
        # files are top-level modules with no package.
        homing = sys.modules[
            type(owner.printer.lookup_object('homing')).__module__]
        dn = self._owner_drv_name()
        ms = owner.printer.lookup_object('manual_stepper %s' % dn)
        self._cancel_timeout(dn)
        self.note_drive_speed(speed, distance_mm)
        owner.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s ENABLE=1" % dn)
        owner.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s SET_POSITION=0" % dn)
        # What MANUAL_STEPPER ... STOP_ON_ENDSTOP does, with an endstop it
        # chooses per path -- a manual_stepper's own endstop_pin can name
        # only one, and this drive serves six sensors on six boards.
        ms.homing_accel = ms.accel
        hmove = homing.HomingMove(
            owner.printer, [(es, 'extruder_sensor_%d' % path)], ms)
        try:
            trig = hmove.homing_move(
                [self._drv_sign() * distance_mm, 0., 0., 0.], speed,
                probe_pos=True, triggered=True, check_triggered=False)
            # Newer Klipper moved this from ManualStepper.drip_move into
            # do_homing_move, which this bypasses. Without it the next drive
            # move is queued in the past; on older Klipper it is a no-op.
            ms.sync_print_time()
        finally:
            owner._drive_speed_until = min(
                owner._drive_speed_until,
                owner.reactor.monotonic() + self.DRIVE_SPEED_HOLD)
            self._arm_timeout(dn)
        fed = abs(trig[0])
        # A move that ran its whole length did not stop on the sensor, even
        # if filament reached it on the last millimeter.
        stopped = fed < distance_mm - 0.5
        return stopped, fed

    # Seconds the speed reading outlives its move. The feed loops pause about
    # sensor_polling_delay between steps, and without a hold the UI would
    # flicker to Stopped between them.
    DRIVE_SPEED_HOLD = 0.75

    def _drive_accel(self):
        """The drive's configured accel in mm/s^2, or 0 if it has none."""
        try:
            ms = self.owner.printer.lookup_object(
                'manual_stepper %s' % self._owner_drv_name())
            return float(getattr(ms, 'accel', 0.0) or 0.0)
        except Exception:
            return 0.0

    def note_drive_speed(self, speed, distance=None):
        """Record the commanded drive speed for the UIs.

        Set by the caller rather than inferred, since each operation chooses
        its own speed. With *distance* the reading expires when the move should
        have ended (length / speed, plus accel time, plus DRIVE_SPEED_HOLD);
        without it the reading holds until the motor is released.
        """
        owner = self.owner
        try:
            speed = float(speed or 0.0)
        except (TypeError, ValueError):
            speed = 0.0
        owner.drive_speed = speed
        if speed <= 0.0:
            owner._drive_speed_until = 0.0
        elif distance is None:
            owner._drive_speed_until = float('inf')
        else:
            # d/v + v/a bounds a trapezoid from above, and a short move that
            # never reaches speed (a triangle) from above too.
            accel = self._drive_accel()
            span = abs(float(distance)) / speed
            if accel > 0.0:
                span += speed / accel
            owner._drive_speed_until = (owner.reactor.monotonic() + span
                                        + self.DRIVE_SPEED_HOLD)

    def drive_disable(self):
        """Immediately disable drive stepper (no timeout delay)."""
        owner = self.owner
        dn = self._owner_drv_name()
        self.note_drive_speed(0.0)
        self._cancel_timeout(dn)
        owner.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s ENABLE=0" % dn)
        logging.info("SAMotion: drive stepper disabled")

    # ══════════════════════════════════════════════════════════════════════════
    # Position persistence via save_variables
    # ══════════════════════════════════════════════════════════════════════════

    def save_position(self):
        """Persist selector position and current_path to save_variables if available."""
        owner = self.owner
        sv = owner.printer.lookup_object('save_variables', None)
        if sv is None:
            return
        try:
            # One rewrite, not two: each SAVE_VARIABLE rewrites the whole file
            # synchronously, and this runs after every park.
            owner._persist_variables({
                'sa_selector_pos': round(float(self._selector_position), 3),
                'sa_current_path': int(owner.current_path),
            })
            logging.debug("SAMotion: position saved (sel=%.3f path=%d)",
                          self._selector_position, owner.current_path)
        except Exception as e:
            logging.warning("SAMotion: could not save position: %s", e)

    def load_position(self):
        """Load persisted selector position and current_path.

        Returns (selector_pos_mm, current_path).
        Falls back to (0.0, -1) if save_variables unavailable or key absent.
        """
        owner = self.owner
        sv = owner.printer.lookup_object('save_variables', None)
        if sv is None:
            return 0.0, -1
        try:
            pos  = float(sv.allVariables.get('sa_selector_pos', 0.0))
            path = int(sv.allVariables.get('sa_current_path', -1))
            return pos, path
        except Exception as e:
            logging.warning("SAMotion: could not load saved position: %s", e)
            return 0.0, -1

    # ══════════════════════════════════════════════════════════════════════════
    # Startup
    # ══════════════════════════════════════════════════════════════════════════

    def on_ready(self):
        """Disengage the servo and restore the saved selector position."""
        owner = self.owner
        try:
            self.servo_disengage()
            logging.info("SAMotion: servo disengaged at startup")
        except Exception as e:
            logging.warning("SAMotion: servo init failed: %s", e)

        pos, path = self.load_position()
        if pos != 0.0 or path != -1:
            self._selector_position = pos
            owner.current_path = path
            # Restored but NOT homed: it assumes nothing moved while the power
            # was off. Like any Klipper axis after a restart, it must re-home
            # before the position is trusted.
            owner._selector_homed = False
            owner._selector_position_restored = True
            logging.info("SAMotion: restored selector position=%.3fmm path=%d "
                         "from save_variables — NOT homed until the endstop "
                         "confirms it", pos, path)
        else:
            logging.info("SAMotion: no saved position found — selector position unknown")
