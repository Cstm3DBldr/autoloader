# Autoloader load and unload sequences
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# High-level filament sequences built on the motion primitives in
# sa_motion.py and the sensor reads in autoloader.py. Loads and unloads
# pick a branch from what the entry, extruder and toolhead sensors read.
# Loads, unloads, parks and the tip cycle run through _run_op, so one that
# stops part way leaves the path 'unknown' rather than a state a load
# would trust.

import sys, os as _os
_extras_dir = _os.path.dirname(_os.path.abspath(__file__))
if _extras_dir not in sys.path:
    sys.path.insert(0, _extras_dir)

import logging
import math

# filament cross-section for 1.75mm diameter
_FILAMENT_AREA = math.pi * (1.75 / 2.0) ** 2   # ~2.405 mm²

# ══════════════════════════════════════════════════════════════════════════════
# SASequences
# ══════════════════════════════════════════════════════════════════════════════

class SASequences:
    """Load and unload sequences for the Autoloader."""

    def __init__(self, owner):
        self.owner = owner
        self._nozzle_failed = False
        # Set when a load finds the toolhead sensor already reading filament
        # that cannot be this filament -- see _sync_feed_to_toolhead_sensor.
        self._remnant_seen = False
        # Share of the normal speed the nozzle stage runs at -- the sync push
        # to the toolhead sensor and the fill + purge. 1.0 except on a load
        # retry, which slows each attempt down (LOAD_TRY_SPEEDS).
        self._load_speed = 1.0
        # What the paused print was using: the tool to remount at the end,
        # and each heater's target so a load never cools the print below it.
        # Cleared by the state monitor once the print is no longer paused.
        self._pause_tool = None
        self._pause_targets = {}

    # ═══════════════════════════════════════════════════════════════════════════
    # Internal helpers
    # ═══════════════════════════════════════════════════════════════════════════

    def _is_homed(self):
        """True if X Y Z are all homed."""
        try:
            th = self.owner.printer.lookup_object('toolhead')
            homed = th.get_kinematics().get_status(
                self.owner.reactor.monotonic()).get('homed_axes', '')
            return ('x' in homed and 'y' in homed and 'z' in homed)
        except Exception:
            return False

    def _is_printing(self):
        """True if PRINT_START.printing variable is set.

        Unless the user's PRINT_START sets it True, this is False even
        mid-print and every operation runs the idle flow. That flow is made
        safe for a paused print (_z_park, _print_paused) instead; the
        mid-print branches gated here have not been run on a machine.
        """
        try:
            ps = self.owner.printer.lookup_object('gcode_macro PRINT_START')
            return bool(ps.variables.get('printing', False))
        except Exception:
            return False

    def _print_paused(self):
        """True while a print job is paused, per print_stats. A load or
        unload in a pause leaves the heater on, because the print resumes
        on it."""
        ps = self.owner.printer.lookup_object('print_stats', None)
        if ps is None:
            return False
        try:
            return ps.get_status(
                self.owner.reactor.monotonic()).get('state') == 'paused'
        except Exception:
            return False

    def _note_pause(self, gcmd):
        """During a paused print, remember what the print was using, once
        per pause and before anything changes it.

        The tool is remounted at the end (_restore_state) and the heater
        targets are the floor for any heating (_heat_for_load), so RESUME
        never finds the wrong tool mounted or a heater below the print's
        temperature.

        An error in the pause leaves the toolchanger 'uninitialized' with no
        tool, so ask it to detect the mounted one first -- no motion, the
        same thing RESUME does.
        """
        if not self._print_paused() or getattr(self, '_pause_said', False):
            return
        owner = self.owner
        try:
            tc = owner.printer.lookup_object('toolchanger', None)
            if tc is not None and tc.get_status(
                    owner.reactor.monotonic()).get('status') == 'uninitialized':
                owner.gcode.run_script_from_command("INITIALIZE_TOOLCHANGER")
        except Exception:
            logging.exception("Autoloader: could not re-detect the tool in "
                              "a pause")
        tool = self._current_tool()
        if tool < 0:
            return
        if self._pause_tool is None:
            self._pause_tool = tool
        tool = self._pause_tool
        if not self._pause_targets:
            # Normally noted the moment the print paused (note_pause_targets).
            self._pause_targets = self._heater_targets()
        self._pause_said = True
        gcmd.respond_info(
            "SA: Print paused on T%d — it is remounted when this finishes, "
            "and no heater goes below the print's temperature." % tool)

    def _heater_targets(self):
        """Every path extruder's target right now, {name: target}."""
        owner = self.owner
        now = owner.reactor.monotonic()
        targets = {}
        for name in set(owner._extruder_names):
            try:
                targets[name] = float(owner.printer.lookup_object(name)
                                      .get_status(now).get('target', 0.))
            except Exception:
                continue
        return targets

    def note_pause_targets(self):
        """The heater targets the print was using, noted the moment it paused.

        Called from the flow watch's 0.25s tick on the first sight of
        'paused'. Waiting for the first autoloader operation is too late: a
        macro or a pause-timeout may already have changed the targets. The
        tool is noted here too when the toolchanger knows it; _note_pause
        fills it in otherwise (asking the toolchanger needs gcode).
        """
        if self._pause_targets:
            return
        self._pause_targets = self._heater_targets()
        if self._pause_tool is None:
            tool = self._current_tool()
            if tool >= 0:
                self._pause_tool = tool

    def forget_pause(self):
        """The print is no longer paused: nothing noted applies any more.
        Called by the state monitor."""
        self._pause_tool = None
        self._pause_targets = {}
        self._pause_said = False

    def _warn_left_behind(self, gcmd, path):
        """The roll is parked at the gate, so any toolhead or extruder
        sensor still reading filament is reading something left behind, or
        is stuck. Say so now; the next load would stop on either."""
        owner = self.owner
        th = owner._toolhead_sensor_active(path)
        ex = owner._extruder_sensor_active(path)
        if not (th or ex):
            return
        which = ("toolhead and extruder sensors" if th and ex else
                 "toolhead sensor" if th else "extruder sensor")
        gcmd.respond_info(
            "SA: WARNING — path %d is parked, but its %s still read%s "
            "filament: a piece was left in the toolhead, or the sensor is "
            "stuck (dust holding a ball sensor's ball). Look at the sensor "
            "first; pushing a piece of filament through frees a stuck one%s."
            % (path, which, "" if th and ex else "s",
               "; SA_RECOVER TOOL=%d pushes a real piece out" % path
               if th else ""))

    def _worklight(self, path, on=True):
        """Light tool *path*'s nozzle as a work light while it is loaded or
        unloaded, so the tip forming and the purge can be watched.

        Bright white is the palette's own 'ready'. on=False hands the nozzle
        back to _SA_LED_FROM_STATE, the one place a tool's resting look is
        decided. The LED config is opt-in: without its helper nothing is
        sent."""
        owner = self.owner
        # Read by sa_led_animator, which otherwise repaints a warm mounted
        # nozzle red-orange over this white. It honors the flag only while
        # an operation runs or its dialog is open, so a load that stops part
        # way cannot leave the nozzle white for good.
        owner._worklight_path = path if on else None
        if owner.printer.lookup_object(
                'gcode_macro _sa_set_nozzle_by_state', None) is None:
            return
        try:
            owner.gcode.run_script_from_command(
                ("_sa_set_nozzle_by_state TOOL=%d STATE=ready" % path) if on
                else ("_SA_LED_FROM_STATE TOOL=%d" % path))
        except Exception:
            logging.exception("Autoloader: work light on path %d failed", path)

    def _heater_off_unless_paused(self, gcmd, path):
        """Turn the path's heater off, except during a paused print. Returns
        the words for the console: 'heater off' or why it is still on."""
        if self._print_paused():
            return "heater left on — the print is paused and resumes on it"
        self.owner.gcode.run_script_from_command(
            "SET_HEATER_TEMPERATURE HEATER=%s TARGET=0"
            % self.owner._extruder_names[path])
        return "heater off"

    def _z_park(self):
        """load_park_z, but never below where the nozzle already is.

        The idle flow also runs during a paused print, and an absolute move
        to load_park_z from a print paused above it would go down into the
        part. Gcode coordinates, because the move it feeds is a G0.

        No margin above the nozzle: a margin would compound, lifting each
        operation from where the last one stopped. PAUSE already lifts the
        nozzle off the part.
        """
        owner = self.owner
        z = float(owner.load_park_z)
        try:
            gm  = owner.printer.lookup_object('gcode_move')
            cur = float(gm.get_status(
                owner.reactor.monotonic())['gcode_position'][2])
            th  = owner.printer.lookup_object('toolhead')
            kin = th.get_kinematics().get_status(owner.reactor.monotonic())
            max_z = float(kin.get('axis_maximum', [0, 0, 300])[2])
            if cur > z:
                z = min(cur, max_z)
        except Exception:
            logging.exception("Autoloader: could not read Z for the park; "
                              "using load_park_z")
        return z

    def _current_tool(self):
        """Active toolchanger tool number, or -1."""
        try:
            tc = self.owner.printer.lookup_object('toolchanger')
            return int(tc.get_status(self.owner.reactor.monotonic()).get('tool_number', -1))
        except Exception:
            return -1

    def _z_safe(self):
        """Current Z + 2mm, capped at axis maximum."""
        try:
            th  = self.owner.printer.lookup_object('toolhead')
            pos = th.get_position()
            kin = th.get_kinematics().get_status(self.owner.reactor.monotonic())
            max_z = kin.get('axis_maximum', [0, 0, 300])[2]
            return min(pos[2] + 2.0, max_z)
        except Exception:
            return 50.0

    def _extruder_temp(self, path):
        """Current temperature of the extruder for *path*, or 0 on error."""
        extruder_name = self.owner._extruder_names[path]
        try:
            ext_obj = self.owner.printer.lookup_object(extruder_name)
            return ext_obj.get_status(self.owner.reactor.monotonic())['temperature']
        except Exception:
            return 0.0

    def _park(self, gcmd, is_printing):
        """Park active toolhead out of the way for drive work.

        No-print: raise to load_park_z then park on cooling pad.
                  Purge position (load_park_x/y) is applied AFTER heating.
        Mid-print: raise to z_safe, move to safe side position.

        Homes first if it has to. Every routine that moves the toolhead
        comes through here, so the check lives here rather than in each
        caller, where a new routine could forget it.
        """
        owner = self.owner
        # Before any tool switch: every routine comes through here first.
        self._note_pause(gcmd)
        if not self._is_homed():
            gcmd.respond_info("SA: Printer not homed — running G28...")
            owner.gcode.run_script_from_command("G28")
            owner.gcode.run_script_from_command("M400")
        if is_printing:
            z = self._z_safe()
            gcmd.respond_info(
                "SA: Mid-print park X%.1f Y%.1f Z%.1f..."
                % (owner.load_print_park_x, owner.load_print_park_y, z))
            owner.gcode.run_script_from_command("G0 Z%.3f F600" % z)
            owner.gcode.run_script_from_command(
                "G0 X%.3f Y%.3f F5000"
                % (owner.load_print_park_x, owner.load_print_park_y))
        elif owner.cooling_pad_enabled:
            z = self._z_park()
            gcmd.respond_info("SA: Raising Z to %.1f and parking on cooling pad..." % z)
            owner.gcode.run_script_from_command("G0 Z%.3f F600" % z)
            owner.gcode.run_script_from_command("PARK_ON_COOLING_PAD")
        else:
            # No pad: the load park position, so a printer without the
            # PARK_ON_COOLING_PAD macro can still load.
            z = self._z_park()
            gcmd.respond_info("SA: Raising Z to %.1f and parking at X%.1f Y%.1f..."
                              % (z, owner.load_park_x, owner.load_park_y))
            owner.gcode.run_script_from_command("G0 Z%.3f F600" % z)
            owner.gcode.run_script_from_command(
                "G0 X%.3f Y%.3f F5000" % (owner.load_park_x, owner.load_park_y))
        owner.gcode.run_script_from_command("M400")

    # How far above min_extrude_temp a forming temperature still gets the
    # lowered extrude floor -- see form_tip.
    FORM_TEMP_MARGIN = 5.0

    def _move_to_purge_position(self, gcmd, is_printing):
        """After heating, move toolhead to the purge/extrude position.

        In a paused print, the print's own park position (load_print_park_x/y,
        clear of the part) rather than load_park_x/y, which is front center
        and would drop the purge onto the part."""
        owner = self.owner
        if not is_printing:
            if self._print_paused():
                x, y = owner.load_print_park_x, owner.load_print_park_y
            else:
                x, y = owner.load_park_x, owner.load_park_y
            gcmd.respond_info("SA: Moving to purge position X%.1f Y%.1f..."
                              % (x, y))
            owner.gcode.run_script_from_command(
                "G0 X%.3f Y%.3f F5000" % (x, y))
            owner.gcode.run_script_from_command("M400")

    def _switch_tool(self, gcmd, path):
        """Switch to toolhead *path* if not already active."""
        if self._current_tool() != path:
            gcmd.respond_info("SA: Switching to toolhead T%d..." % path)
            self.owner.gcode.run_script_from_command("T%d" % path)
            self.owner.gcode.run_script_from_command("M400")

    def _ensure_selector(self, gcmd, path):
        """Put the carriage on *path*, homing only when the position is stale.

        The position is trusted only while the selector has been energized
        continuously since the last home: the idle timeout that de-energizes
        it also clears _selector_homed (sa_motion._arm_timeout), and so does
        a Klipper restart. A position restored from save_variables is not
        treated as homed. MANUAL_STEPPER MOVE= is absolute against the
        stepper's own origin, so a trusted origin cannot stack offsets.

        Homing is STOP_ON_ENDSTOP on the autoloader MCU, the most
        timing-critical thing that board does while it also bit-bangs SPI
        and polls six encoder pins, and it can shut down with "Timer too
        close" there. Homing less often is less exposure, not just faster.
        """
        owner = self.owner
        motion = owner.motion
        if not owner._selector_homed:
            gcmd.respond_info(
                "SA: Selector position not trusted — homing first...")
            motion.selector_home()
        motion.servo_disengage()
        motion.selector_move_to(owner._selector_positions[path])
        owner.current_path = path

    def _extrude_speed_mmm(self):
        """Volumetric-flow-limited extrusion speed in mm/min."""
        return int((self.owner.max_volumetric_flow / _FILAMENT_AREA) * 60)

    def _heat_for_load(self, gcmd, path):
        """Heat the extruder to this path's load temperature and wait.

        The path's profile LOAD_TEMP, never below the global load_temperature
        (the minimum before extruding), and in a pause never below the
        paused print's target.
        """
        owner = self.owner
        extruder_name = owner._extruder_names[path]
        temp, why = float(owner.load_temperature), "load_temperature"
        try:
            prof = float(owner.path_load_temps[path])
        except (TypeError, ValueError, IndexError):
            prof = 0.0
        if prof > temp:
            temp = prof
            why = "%s profile" % (owner.path_materials[path] or "path")
        if self._print_paused():
            printing = self._pause_targets.get(extruder_name, 0.)
            if printing > temp:
                temp, why = printing, "the paused print's temperature"
        gcmd.respond_info("SA: Heating %s to %.0f°C (%s)..."
                          % (extruder_name, temp, why))
        owner.gcode.run_script_from_command(
            "SET_TOOL_TEMPERATURE T=%d TARGET=%.0f WAIT=1" % (path, temp))

    def _restore_state(self, gcmd, path, is_printing, after_unload=False):
        """After load/unload: resume print or clean + park + heater off.

        after_unload=True  — nozzle is empty; skip the clean, park on the
                             cooling pad or at the load position.
        after_unload=False — nozzle is hot+primed; clean then park on cooling pad.
        Either way, end on the tool the print needs (_remount_for_print).
        """
        owner = self.owner
        if is_printing:
            gcmd.respond_info("SA: Resuming print...")
            owner.gcode.run_script_from_command("RESUME")
        else:
            # Re-assert load height — macros below must not lower Z
            owner.gcode.run_script_from_command(
                "G0 Z%.3f F600" % self._z_park())
            owner.gcode.run_script_from_command("M400")
            gcmd.respond_info(
                "SA: %s." % self._heater_off_unless_paused(gcmd, path)
                .capitalize())
            if after_unload:
                # Nozzle is empty — park on cooling pad if enabled, else load position
                if owner.cooling_pad_enabled:
                    gcmd.respond_info("SA: Parking on cooling pad...")
                    owner.gcode.run_script_from_command("PARK_ON_COOLING_PAD")
                else:
                    gcmd.respond_info("SA: Parking at load position...")
                    owner.gcode.run_script_from_command(
                        "G0 X%.3f Y%.3f F5000"
                        % (owner.load_park_x, owner.load_park_y))
                    owner.gcode.run_script_from_command("M400")
            else:
                # Nozzle is hot+primed — wipe then cool
                if owner.clean_nozzle_enabled:
                    gcmd.respond_info("SA: Cleaning nozzle...")
                    try:
                        owner.gcode.run_script_from_command("SA_CLEAN_NOZZLE")
                    except Exception as e:
                        gcmd.respond_info(
                            "SA: WARNING — SA_CLEAN_NOZZLE failed (%s). "
                            "Check its brush position: see macros.cfg."
                            % str(e))
                if owner.cooling_pad_enabled:
                    gcmd.respond_info("SA: Parking on cooling pad...")
                    owner.gcode.run_script_from_command("PARK_ON_COOLING_PAD")
            self._remount_for_print(gcmd, path)

    def _remount_for_print(self, gcmd, path):
        """End an operation on the tool the print needs: T0 when idle; in a
        pause, the tool the print paused on, every heater where the print
        had it, and the print's tool AT temperature.

        Every heater, not just this path's: a reload through the dialogs can
        cool the print's tool and leave another path at its load
        temperature. Heaters first, so the pickup below waits at the dock
        for the print's temperature and wipes on the way out."""
        owner = self.owner
        if not self._print_paused():
            owner.gcode.run_script_from_command("T0")
            return
        self._restore_pause_heaters(gcmd)
        tool = self._pause_tool
        if tool is None:
            gcmd.respond_info(
                "SA: The print is paused, and which tool it was using is not "
                "known — leaving T%d mounted. Mount the print's tool before "
                "RESUME." % self._current_tool())
            return
        if self._current_tool() != tool:
            gcmd.respond_info(
                "SA: Remounting T%d — the tool the print paused on." % tool)
            owner.gcode.run_script_from_command("T%d" % tool)
            owner.gcode.run_script_from_command("M400")
        self._wait_print_tool_hot(gcmd)

    def _restore_pause_heaters(self, gcmd):
        """Every extruder back to the target it had when the print paused.

        An operation in a pause heats and cools whatever it needs along the
        way -- an unload turns its heater off once the tip is clear, a
        "load:N" answer switches paths -- and the print resumes on none of
        that. What it resumes on is what it paused with."""
        owner = self.owner
        changed = []
        now = owner.reactor.monotonic()
        for name, target in sorted(self._pause_targets.items()):
            try:
                cur = float(owner.printer.lookup_object(name).get_status(
                    now).get('target', 0.))
            except Exception:
                continue
            if abs(cur - target) < 0.5:
                continue
            owner.gcode.run_script_from_command(
                "SET_HEATER_TEMPERATURE HEATER=%s TARGET=%.0f" % (name, target))
            changed.append("%s %.0f→%.0f°C" % (name, cur, target))
        if changed:
            gcmd.respond_info("SA: Heaters back to the paused print's: %s."
                              % ", ".join(changed))

    def _wait_print_tool_hot(self, gcmd):
        """Wait for the mounted tool to reach the print's temperature.

        Stock Klipper's RESUME does not wait: it un-retracts and prints at
        once, so a tool still heating is refused as a cold extrusion or prints
        cold. Some printers' RESUME macros do wait, so the message says why
        it waits, not what RESUME does."""
        owner = self.owner
        tool = self._current_tool()
        if not 0 <= tool < len(owner._extruder_names):
            return
        name = owner._extruder_names[tool]
        target = self._pause_targets.get(name, 0.)
        if target <= 0.:
            return
        gcmd.respond_info(
            "SA: Waiting for T%d to reach the print's %.0f°C, so RESUME "
            "starts on a hot nozzle." % (tool, target))
        owner.gcode.run_script_from_command(
            "TEMPERATURE_WAIT SENSOR=%s MINIMUM=%.0f" % (name, target - 2.))

    def _exit_in_pause(self, gcmd):
        """EXIT during a paused print. The toolhead stays where it is, as
        EXIT promises, but the heaters go back to the print's -- the
        operation may have cooled the print's own tool -- and the operator
        is told when the mounted tool is not the one the print paused on."""
        if not self._print_paused():
            return
        self._restore_pause_heaters(gcmd)
        tool, cur = self._pause_tool, self._current_tool()
        if tool is not None and cur != tool:
            gcmd.respond_info(
                "SA: T%d is mounted, and the print paused on T%d. Mount T%d "
                "before RESUME." % (cur, tool, tool))
        else:
            self._wait_print_tool_hot(gcmd)

    # ═══════════════════════════════════════════════════════════════════════════
    # Wiggle checks
    # ═══════════════════════════════════════════════════════════════════════════

    def _wiggle_check_encoder(self, gcmd, path):
        """Retract *wiggle_distance* mm and check encoder for motion.

        Returns True if filament is confirmed real; False if no encoder motion
        (possible broken piece or jam).
        Servo must already be engaged before calling this.
        """
        owner = self.owner
        motion = owner.motion
        enc = owner._encoder(path)
        retract = owner.wiggle_distance

        gcmd.respond_info("SA: Wiggle check — retracting %.1fmm on path %d..." % (retract, path))
        enc.set_direction(forward=False)
        enc.reset_distance()
        motion.drive_move(-retract, speed=25.0)
        owner.reactor.pause(owner.reactor.monotonic() + 0.3)
        distance = abs(enc.get_distance())
        gcmd.respond_info("SA: Wiggle encoder: %.2fmm motion detected." % distance)

        # Push back to restore position
        enc.set_direction(forward=True)
        motion.drive_move(retract, speed=25.0)
        owner.reactor.pause(owner.reactor.monotonic() + 0.15)

        if distance < 0.5:
            gcmd.respond_info(
                "SA: WARNING — no encoder motion on path %d. "
                "Filament may be broken or missing in tube." % path)
            return False
        return True

    def _wiggle_check_toolhead(self, gcmd, path, retract_mm=5.0):
        """Verify toolhead sensor by small extruder retract + re-feed.

        Extruder must be at temperature before calling.
        Returns True if sensor responds correctly (or is plausibly real).
        """
        owner = self.owner
        gcmd.respond_info(
            "SA: Wiggle check toolhead sensor path %d (%.1fmm retract)..."
            % (path, retract_mm))
        enc = None
        try:
            enc = owner._encoder(path)
            enc_before = enc.get_distance()
        except Exception:
            enc = None

        owner.gcode.run_script_from_command("M83")
        owner.gcode.run_script_from_command("G1 E-%.2f F300" % retract_mm)
        owner.gcode.run_script_from_command("M400")
        owner.reactor.pause(owner.reactor.monotonic() + 0.2)

        still_triggered = owner._toolhead_sensor_active(path)
        seen = (abs(enc.get_distance() - enc_before)
                if enc is not None else None)

        # Push back
        owner.gcode.run_script_from_command("G1 E%.2f F300" % retract_mm)
        owner.gcode.run_script_from_command("M400")
        owner.reactor.pause(owner.reactor.monotonic() + 0.2)

        if still_triggered:
            # Expected, not a fault. With filament continuous to the nozzle
            # the toolhead sensor sits tens of mm above the tip, so a short
            # pull never clears it. Report what the encoder saw instead:
            # whether a short retraction reaches an encoder far up the tube
            # matters for watching flow during a print.
            gcmd.respond_info(
                "SA: Toolhead sensor path %d reads filament through the "
                "%.1fmm retract, as continuous filament should.%s"
                % (path, retract_mm,
                   "" if seen is None else
                   " The encoder saw %.1fmm of it." % seen))
            return True

        re_triggered = owner._toolhead_sensor_active(path)
        if re_triggered:
            gcmd.respond_info("SA: Toolhead sensor confirmed on path %d." % path)
            return True

        gcmd.respond_info(
            "SA: WARNING — toolhead sensor path %d did not retrigger after push-back. "
            "Filament may be short or sensor fault." % path)
        return False

    # ═══════════════════════════════════════════════════════════════════════════
    # Park filament
    # ═══════════════════════════════════════════════════════════════════════════

    def _park_filament_at_encoder(self, gcmd, path, from_load=True):
        """Park filament tip at a consistent position just before the encoder.

        Two paths because the call sites have different starting conditions:

        from_load=True (default — fresh-insert / load Branch C):
            Filament is barely inserted at the entry sensor; we don't yet know
            if the drive gear has gripped it. The 6-step logic (feed-forward
            → retract-quiet → Pass 1 find → back-off → Pass 2 find → final
            retract) handles barely-gripped filament. DO NOT change this
            path without testing all load + auto-insert flows.

        from_load=False (unload):
            Filament tip is somewhere inside the bowden after a long blast
            retract; servo is engaged with confirmed grip. Use the 3-phase
            algorithm (debounced retract-while-motion → feed-find →
            calibrated park retract). Even if the find phase doesn't see the
            encoder, the park retract still runs so the filament is never
            left in an unknown position.

        Servo must already be engaged before calling this.
        """
        owner  = self.owner
        motion = owner.motion
        enc    = owner._encoder(path)
        mpp    = enc.mm_per_pulse or 1.5

        gcmd.respond_info("SA: Parking filament at encoder — path %d..." % path)

        if from_load:
            # ── Load-path park (6 steps; settings: park_load_* in parameters.cfg)

            # Step 1 — feed forward to engage drive gear and push past encoder.
            enc.set_direction(forward=True)
            enc.reset_distance()
            motion.drive_move(
                owner.encoder_to_gear_distance + owner.park_load_initial_extra,
                speed=owner.park_load_initial_speed)
            owner.reactor.pause(owner.reactor.monotonic() + 0.3)

            # Step 2 — retract until encoder is quiet (filament cleared).
            # One pulse = mm_per_pulse; less than that in a chunk = wheel
            # didn't rotate = filament no longer in encoder contact.
            enc.set_direction(forward=False)
            max_chunks = int(owner.park_load_retract_max / owner.park_load_retract_chunk)
            cleared = False
            for _ in range(max_chunks):
                enc.reset_distance()
                motion.drive_move(-owner.park_load_retract_chunk,
                                  speed=owner.park_load_retract_speed)
                owner.reactor.pause(
                    owner.reactor.monotonic() + owner.park_load_retract_pause)
                if abs(enc.get_distance()) < mpp:
                    cleared = True
                    break
            if not cleared:
                # Still at the encoder after the whole retract, so the tip is
                # further down the tube than a fresh insert can be (fed in by
                # hand). Steps 3-5 would find the encoder at once and report
                # "parked" with the tip far down the tube, and the load's
                # blast would then run into the extruder gears. The unload's
                # park is built for "the tip is somewhere in the bowden".
                gcmd.respond_info(
                    "SA: Filament still at the encoder after %.0fmm of retract "
                    "— it is further in than a fresh insert. Retracting it back "
                    "to the encoder before parking (path %d)."
                    % (owner.park_load_retract_max, path))
                return self._park_filament_at_encoder(gcmd, path,
                                                      from_load=False)

            # Step 3 — Pass 1: feed forward until encoder detects.
            # Cumulative distance (no per-chunk reset) so sub-pulse motion
            # across iterations still trips the threshold.
            enc.set_direction(forward=True)
            enc.reset_distance()
            max_chunks = int(owner.park_load_find_max / owner.park_load_find_chunk)
            found = False
            for _ in range(max_chunks):
                motion.drive_move(owner.park_load_find_chunk,
                                  speed=owner.park_load_find_speed)
                owner.reactor.pause(
                    owner.reactor.monotonic() + owner.park_load_find_pause)
                if abs(enc.get_distance()) >= mpp:
                    found = True
                    break
            if not found:
                gcmd.respond_info(
                    "SA: WARNING — Pass 1 fed %.0fmm without encoder detection "
                    "on path %d." % (owner.park_load_find_max, path))

            # Step 4 — back off so Pass 2 has room to re-detect.
            motion.drive_move(
                -(owner.park_offset + owner.park_load_backoff_extra),
                speed=owner.park_offset_speed)
            owner.reactor.pause(owner.reactor.monotonic() + 0.2)

            # Step 5 — Pass 2: same logic as Pass 1, confirm position.
            enc.set_direction(forward=True)
            enc.reset_distance()
            found = False
            for _ in range(max_chunks):
                motion.drive_move(owner.park_load_find_chunk,
                                  speed=owner.park_load_find_speed)
                owner.reactor.pause(
                    owner.reactor.monotonic() + owner.park_load_find_pause)
                if abs(enc.get_distance()) >= mpp:
                    found = True
                    break
            # Step 6 — retract to park_offset. Runs either way: leaving the
            # filament wherever the failed search left it is worse than backing
            # it off to a known offset.
            motion.drive_move(-owner.park_offset, speed=owner.park_offset_speed)
            owner.reactor.pause(owner.reactor.monotonic() + 0.2)

            if not found:
                # Do NOT claim success: a park that fed into thin air must
                # not report the same line as one that worked.
                gcmd.respond_info(
                    ("SA: PARK FAILED on path %d — fed %.0fmm twice and the "
                     "encoder never moved, so the filament was never gripped."
                     % (path, owner.park_load_find_max)))
                gcmd.respond_info(
                    "SA: The path is NOT parked. Usual causes: filament not "
                    "pushed in far enough to reach the drive gear, the drive "
                    "gear not gripping, or a dead encoder on this channel.")
                gcmd.respond_info(
                    "SA: Push the filament in until it stops, then run: "
                    "SA_PARK TOOL=%d" % path)
                return False

            gcmd.respond_info(
                "SA: Filament parked %.1fmm before encoder (path %d)."
                % (owner.park_offset, path))
            return True

        # ── Unload-path park (3 phases; settings: park_unload_* in parameters.cfg)

        # Phase 1 — retract while encoder shows motion (debounced).
        # Break only after park_unload_quiet_iters consecutive sub-pulse
        # chunks; a single dropped pulse can't end the retract early.
        enc.set_direction(forward=False)
        quiet_iters  = 0
        retracted_mm = 0.0

        # Coarse chunks while the encoder is plainly still turning, fine ones
        # once it goes quiet. Confirming "quiet" with full chunks would
        # overshoot by about encoder_to_gear_distance and leave the tip
        # upstream of the drive gear, with nothing able to push it back.
        fine_chunk = max(2.0, min(owner.park_unload_chunk,
                                  owner.encoder_to_gear_distance * 0.15))
        # Fine from the chunk the tip LEFT the encoder in, not only from the
        # first quiet one: a coarse chunk on top of a partial one can carry
        # the tip past the gear.
        passing = False
        while retracted_mm < owner.park_unload_max:
            chunk = (fine_chunk if (quiet_iters > 0 or passing)
                     else owner.park_unload_chunk)
            enc.reset_distance()
            motion.drive_move(-chunk, speed=owner.park_unload_speed)
            owner.reactor.pause(
                owner.reactor.monotonic() + owner.park_unload_pause)
            retracted_mm += chunk
            seen = abs(enc.get_distance())
            if seen < mpp:
                quiet_iters += 1
                if quiet_iters >= owner.park_unload_quiet_iters:
                    gcmd.respond_info(
                        "SA: Encoder quiet %d× after %.0fmm retract — "
                        "filament cleared (path %d)."
                        % (owner.park_unload_quiet_iters, retracted_mm, path))
                    break
            else:
                quiet_iters = 0
                # Short of the chunk: the tip left partway through it (or the
                # drive slipped, and a full fine chunk puts coarse back).
                passing = seen < chunk * 0.8
        else:
            # The filament never left the encoder, so phases 2-3 would find it
            # at once and call it parked with the tip still far down the tube
            # -- the same false park as the load path's, one level down.
            gcmd.respond_info(
                "SA: PARK FAILED on path %d — retracted %.0fmm and the filament "
                "is still at the encoder, so its tip is further in than the "
                "park can reach. NOT parked. Pull it back by hand past the "
                "encoder, then: SA_PARK TOOL=%d"
                % (path, owner.park_unload_max, path))
            return False

        # Phase 2 — feed forward to re-find tip. If not found, still proceed
        # to Phase 3 so filament always ends at a defined offset.
        enc.set_direction(forward=True)
        max_chunks = int(owner.park_unload_find_max / owner.park_unload_find_chunk)
        found   = False
        feed_mm = 0.0
        for _ in range(max_chunks):
            enc.reset_distance()
            motion.drive_move(owner.park_unload_find_chunk,
                              speed=owner.park_unload_find_speed)
            owner.reactor.pause(
                owner.reactor.monotonic() + owner.park_unload_find_pause)
            feed_mm += owner.park_unload_find_chunk
            if enc.get_distance() >= mpp:
                found = True
                break
        if found and feed_mm <= 2 * owner.park_unload_find_chunk:
            # A tip that really went past the encoder comes back to it only
            # after the quiet retract that confirmed it, roughly 20mm.
            # Motion inside the first two steps means the filament was still
            # on the encoder: whatever stopped the retract was a snag in the
            # tube, not the tip passing, and the tip is somewhere else.
            gcmd.respond_info(
                "SA: PARK FAILED on path %d — the encoder saw the filament again "
                "after only %.1fmm, so it never left the encoder: the retract "
                "stopped on a snag, not the tip passing. NOT parked."
                % (path, feed_mm))
            return False
        if found:
            gcmd.respond_info(
                "SA: Encoder re-acquired filament after %.1fmm feed (path %d)."
                % (feed_mm, path))
        else:
            gcmd.respond_info(
                "SA: WARNING — fed %.0fmm forward without encoder triggering "
                "on path %d. Continuing with park anyway." % (feed_mm, path))

        # Phase 3 — final retract to park_offset (always runs).
        motion.drive_move(-owner.park_offset, speed=owner.park_offset_speed)
        owner.reactor.pause(owner.reactor.monotonic() + 0.2)

        gcmd.respond_info(
            "SA: Filament parked %.1fmm before encoder (path %d)."
            % (owner.park_offset, path))
        # The unload park always retracts to a known offset, so it is a real
        # park either way -- but report whether the encoder actually confirmed
        # the filament, so the caller is not told "parked" on faith alone.
        return found

    def park_filament(self, gcmd, path):
        """Public: park filament on *path* — selects path, parks, disengages.

        Called by SA_PARK and the state monitor's auto-park queue.
        """
        return self._run_op(gcmd, path, self._park_filament_inner)

    def _run_op(self, gcmd, path, inner):
        """Run a load, unload or park so that stopping part way is visible.

        Marks the path in flight for the state monitor, and persists
        'unknown' for the duration, so a power loss mid-sequence never
        leaves a state (such as 'partial') a load would blast a whole
        Bowden from. The in-memory state is left alone while the sequence
        runs, because the sequence reads it.

        At the end the real state is written, and a sequence that raised is
        'unknown' in memory too: it stopped somewhere in the middle.
        """
        owner = self.owner
        owner._op_paths.add(path)
        owner._persist_variables(
            {'sa_state_%d' % path: str(owner.STATE_UNKNOWN)})
        finished = False
        try:
            result = inner(gcmd, path)
            finished = True
            return result
        finally:
            owner._op_paths.discard(path)
            if not finished:
                owner.path_states[path] = owner.STATE_UNKNOWN
            owner._persist_variables(
                {'sa_state_%d' % path: str(owner.path_states[path])})

    def _park_filament_inner(self, gcmd, path):
        owner = self.owner
        motion = owner.motion

        if not owner._entry_sensor_active(path):
            gcmd.respond_info(
                "SA: No filament at entry of path %d — nothing to park." % path)
            return

        # A park starts by feeding forward, on the assumption that the tip is
        # near the gate. With the tip at the extruder or in the toolhead that
        # feeds it into the gears or into whatever stopped it, so refuse and
        # name the sequence that starts from the sensors instead.
        if owner._past_entry(path):
            gcmd.respond_info(
                "SA: Not parking path %d — its filament is past the extruder "
                "sensor, and a park feeds forward first. SA_UNLOAD TOOL=%d "
                "brings it back to the gate." % (path, path))
            return False

        self._ensure_selector(gcmd, path)
        motion.servo_engage()
        ok = self._park_filament_at_encoder(gcmd, path)
        motion.servo_disengage()
        motion.save_position()

        # Only claim the path is parked if it is: a later SA_LOAD acts on
        # 'partial'. Set unknown rather than leave what was there, because
        # the monitor writes 'partial' BEFORE queueing an auto-park.
        if not ok:
            owner.path_states[path] = owner.STATE_UNKNOWN
            return False

        owner.path_states[path] = 'partial'
        gcmd.respond_info(
            "SA: Filament parked on path %d. "
            "Run SA_LOAD TOOL=%d to load." % (path, path))
        if owner._toolhead_only(path):
            gcmd.respond_info(
                "SA: Path %d's toolhead sensor reads filament ahead of it — a "
                "piece left in the toolhead or a stuck sensor. SA_LOAD TOOL=%d "
                "force-clears it with this filament." % (path, path))
        return True

    # ═══════════════════════════════════════════════════════════════════════════
    # Drive phases (shared helpers to avoid duplication)
    # ═══════════════════════════════════════════════════════════════════════════

    def _retract_to_clear(self, gcmd, path):
        """Retract-to-clear encoder: 5mm steps until encoder goes quiet."""
        owner = self.owner
        motion = owner.motion
        enc = owner._encoder(path)
        gcmd.respond_info("SA: Clearing encoder for consistent start...")
        enc.set_direction(forward=False)
        for _ in range(20):
            enc.reset_distance()
            motion.drive_move(-5.0, speed=25.0)
            owner.reactor.pause(owner.reactor.monotonic() + 0.15)
            if abs(enc.get_distance()) < 0.5:
                break

    def _engage_check(self, gcmd, path):
        """Feed until encoder confirms grip. Returns False if grip not achieved."""
        owner = self.owner
        motion = owner.motion
        enc = owner._encoder(path)
        gcmd.respond_info("SA: Confirming grip on filament...")
        enc.set_direction(forward=True)
        enc.reset_distance()
        driven    = 0.0
        mpp       = enc.mm_per_pulse
        threshold = (mpp * 3.0) if mpp else 1.5

        while enc.get_distance() < threshold and driven < owner.engage_max_distance:
            motion.drive_move(owner.feed_step_size)
            driven += owner.feed_step_size
            owner.reactor.pause(owner.reactor.monotonic() + owner.sensor_delay)

        if enc.get_distance() < threshold:
            motion.servo_disengage()
            gcmd.respond_info(
                "SA: ERROR — encoder %d not responding after %.0fmm. "
                "Check filament position and encoder wiring." % (path, driven))
            return False

        gcmd.respond_info("SA: Grip confirmed (%.2fmm)." % enc.get_distance())
        return True

    def _blast_and_approach(self, gcmd, path, from_unknown=False):
        """Blast to the extruder sensor. Returns False on sensor miss.

        With a sensor endstop (motion.drive_to_sensor) the blast stops on the
        sensor and reports its length against the calibrated one. Without
        one: blast 98% of the calibrated length, then poll the approach.
        """
        owner = self.owner
        motion = owner.motion
        enc = owner._encoder(path)

        # No second derate: encoder_max_speed is already the sweep's safe
        # figure, 80% of the fastest speed the slowest path counted reliably.
        blast_speed = owner.blast_speed()
        target      = owner._bowden_lengths[path]

        # Sensor-stopped blast, where the path has one: the move ends when the
        # filament reaches the extruder sensor, so a park that misreported the
        # position cannot drive it into the gears. The calibrated length is
        # the yardstick rather than the distance; the cap is where the polled
        # approach below would give up anyway.
        #
        # Twice, because "Communication timeout during homing" is the failure
        # to expect: the sensor and the motor are on different boards, and the
        # host was late for an instant. The drive has stopped, and the encoder
        # says how far it got, so the second try feeds only what is left.
        res = None
        for last_try in (False, True):
            start_enc = enc.get_distance()
            # Park datum -> extruder sensor, as SA_CALIBRATE_BOWDEN measured
            # it.
            expected = target - start_enc
            if expected <= 0 or owner._extruder_sensor_active(path):
                break
            cap = target * 1.10 - start_enc
            try:
                gcmd.respond_info(
                    "SA: Blasting at %.0fmm/s until the extruder sensor "
                    "(calibrated %.1fmm, %.0fmm at most)..."
                    % (blast_speed, expected, cap))
                res = motion.drive_to_sensor(path, cap, blast_speed)
                break
            except Exception as e:
                # Catch anything, not only command_error: an exception
                # escaping a gcode handler shuts Klipper down, and the polled
                # approach is a safe fallback. A real shutdown still goes up.
                if owner.printer.is_shutdown():
                    raise
                logging.exception(
                    "Autoloader: sensor-stopped blast failed on path %d", path)
                # res stays None, not False: the move may have failed before
                # it started, so the polled blast below runs from wherever the
                # filament actually is -- measured, not assumed.
                gcmd.respond_info(
                    "SA: WARNING — the sensor-stopped blast failed (%s). %s"
                    % (e, "Finishing with the polled blast." if last_try
                       else "Trying it once more."))
        if (from_unknown and not res
                and not owner._extruder_sensor_active(path)):
            # No datum, so the polled blast below would be 98% of a Bowden
            # from an unknown point -- up to the whole length into the gears.
            # Never fall back from an unknown start, unless the sensor is
            # already reading: then the filament is AT it, which is the datum
            # (the grip check alone can carry a tip onto the sensor).
            motion.servo_disengage()
            gcmd.respond_info(
                "SA: ERROR — the sensor-stopped blast did not run, and path "
                "%d's position is unknown, so it will not blast blind. "
                "SA_UNLOAD TOOL=%d brings it back to the gate." % (path, path))
            return False
        if res and from_unknown:
            stopped, fed = res
            gcmd.respond_info(
                "SA: Blast %s after %.1fmm, from an unknown position — so the "
                "filament was about %.0fmm short of the extruder sensor "
                "(calibrated path %.1fmm)."
                % ("stopped at the extruder sensor" if stopped
                   else "ran its full length", fed, fed, target))
        elif res:
            stopped, fed = res
            seen = enc.get_distance() - start_enc
            diff = fed - expected
            gcmd.respond_info(
                "SA: Blast %s after %.1fmm — calibrated %.1fmm (%+.1fmm), "
                "encoder %.1fmm."
                % ("stopped at the extruder sensor" if stopped
                   else "ran its full length", fed, expected, diff, seen))
            margin = max(25.0, expected * 0.03)
            if stopped and diff < -margin:
                gcmd.respond_info(
                    "SA: NOTE — the filament reached the extruder sensor "
                    "%.0fmm sooner than calibrated, so it was further in than "
                    "its park said. The stop held it at the sensor; nothing "
                    "was driven into the gears." % -diff)
            elif stopped and diff > margin:
                gcmd.respond_info(
                    "SA: NOTE — the filament reached the extruder sensor "
                    "%.0fmm later than calibrated: the drive slipped, or "
                    "bowden_length_%d is short of the real tube. Recalibrate "
                    "it (SA_CALIBRATE_BOWDEN TOOL=%d) if this repeats."
                    % (diff, path, path))
        else:
            # From where the encoder says the filament is now, which after a
            # failed sensor-stopped blast is not where the park left it. Never
            # with the sensor already reading: the filament is there.
            blast_from = enc.get_distance()
            remaining = (target * 0.98) - blast_from
            if owner._extruder_sensor_active(path):
                remaining = 0.0
            if remaining > 0:
                gcmd.respond_info("SA: Blasting %.1fmm at %.0fmm/s..." % (remaining, blast_speed))
                motion.drive_move(remaining, speed=blast_speed)

            gcmd.respond_info(
                "SA: Blast complete (enc=%.1fmm). Approaching extruder sensor..."
                % enc.get_distance())
        # Ran to the cap short of the sensor, with the encoder well behind the
        # drive: the gear slipped, and the filament is short by the difference.
        slipped = False
        if res and not res[0] and not owner._extruder_sensor_active(path):
            seen = enc.get_distance() - start_enc
            slipped = seen < res[1] * 0.9
            if slipped and self._finish_slipped_blast(
                    gcmd, path, res[1], seen, cap - seen):
                res = (True, res[1])
        # The polled blast is one blind move measured from the park, so a
        # filament that was further in than its park said reaches the extruder
        # gears early and the drive slips on it for the rest -- nothing can
        # stop a queued move. It cannot be prevented there, only noticed: the
        # encoder stops short while the extruder sensor already reads filament.
        if not res and remaining > 0 and owner._extruder_sensor_active(path):
            seen = enc.get_distance() - blast_from
            if seen < remaining * 0.9:
                gcmd.respond_info(
                    "SA: WARNING — the filament reached the extruder ~%.0fmm "
                    "before the blast ended (encoder %.0f of %.0fmm), so the "
                    "drive slipped on it for the rest. It was further in than "
                    "its park said: re-park this path (SA_PARK TOOL=%d) before "
                    "trusting its position again."
                    % (remaining - seen, seen, remaining, path))

        has_sensor   = bool(owner._extruder_sensor_names[path])
        overshoot    = target * 0.10
        inched       = 0.0
        triggered    = False
        if res:
            # Stopped on the sensor: done, and trusted over the switch's own
            # reading, which can trail the endstop by a poll. Ran to the cap:
            # that is already 10% past calibrated, the same allowance the
            # approach would add, so inching on would only push harder at a
            # tube or sensor that has a fault.
            triggered = res[0] or owner._extruder_sensor_active(path)
            overshoot = 0.0

        while not triggered and inched < overshoot:
            if has_sensor and owner._extruder_sensor_active(path):
                triggered = True
                break
            if enc.get_distance() >= target and not has_sensor:
                break
            motion.drive_move(owner.feed_step_size)
            inched += owner.feed_step_size
            owner.reactor.pause(owner.reactor.monotonic() + owner.sensor_delay)

        if has_sensor and not triggered:
            motion.servo_disengage()
            if slipped:
                gcmd.respond_info(
                    "SA: ERROR — path %d's filament did not reach the "
                    "extruder. Check that its roll turns freely, its tube is "
                    "clear and the drive gear is clean. SA_UNLOAD TOOL=%d "
                    "brings it back to the gate." % (path, path))
            else:
                gcmd.respond_info(
                    "SA: ERROR — extruder sensor path %d not triggered. "
                    "Re-run SA_CALIBRATE_BOWDEN TOOL=%d." % (path, path))
            return False

        gcmd.respond_info(
            "SA: Filament at extruder (enc=%.1fmm). Releasing drive gear."
            % enc.get_distance())
        return True

    # One slow step of _finish_slipped_blast. Short, so a filament that has
    # really stopped is ground by one step and not by the whole distance left.
    SLIP_STEP = 50.0

    def _finish_slipped_blast(self, gcmd, path, fed, seen, left):
        """Feed on to the extruder sensor at feed_speed after a fast blast
        slipped. True when it got there.

        A roll that snags for a moment makes the drive gear slip, and the
        blast then runs out short of the sensor with nothing wrong at the
        head: on the Voron a 1630mm blast moved 1287mm, and the rest went in
        at the first slow push. Gives up when the encoder stops seeing motion.
        """
        owner = self.owner
        motion = owner.motion
        enc = owner._encoder(path)
        gcmd.respond_info(
            "SA: The drive slipped on path %d — it ran %.0fmm and the "
            "filament moved %.0fmm. Feeding on at %.0fmm/s..."
            % (path, fed, seen, owner.feed_speed))
        pushed = 0.0
        while pushed < left:
            was = enc.get_distance()
            try:
                res = motion.drive_to_sensor(path, self.SLIP_STEP,
                                             owner.feed_speed)
            except Exception as e:
                # As in the blast itself: an exception escaping a gcode
                # handler shuts Klipper down.
                if owner.printer.is_shutdown():
                    raise
                logging.exception(
                    "Autoloader: feeding on after a slip failed, path %d", path)
                gcmd.respond_info(
                    "SA: WARNING — could not feed on to the sensor (%s)." % e)
                return False
            if not res:
                return False
            pushed += res[1]
            if res[0] or owner._extruder_sensor_active(path):
                gcmd.respond_info(
                    "SA: NOTE — path %d reached the extruder %.0fmm later, "
                    "at the slow speed. If the drive keeps slipping on this "
                    "path, check that its roll turns freely and the drive "
                    "gear is clean." % (path, pushed))
                return True
            if enc.get_distance() - was < self.SLIP_STEP * 0.5:
                gcmd.respond_info(
                    "SA: Path %d's filament has stopped moving." % path)
                return False
        return False

    def _allow_cold_extrude(self, path, floor=0.0):
        """Temporarily lower this extruder's min_extrude_temp.

        Returns a token to hand back to _restore_extrude_floor, or None if the
        heater could not be found.

        The guard exists to stop cold filament being forced into a nozzle. Two
        places here legitimately move filament colder than that: forming a tip,
        which is the whole point of forming below the melt, and dragging an
        already-formed tip back past the gears with the heater off. Neither is
        pushing into a cold nozzle.
        """
        owner = self.owner
        try:
            heater = owner.printer.lookup_object(
                owner._extruder_names[path]).get_heater()
        except Exception:
            return None

        saved = heater.min_extrude_temp
        if floor >= saved:
            return None

        heater.min_extrude_temp = floor
        # can_extrude only refreshes on a temperature callback; set it directly
        # rather than racing the next one.
        heater.can_extrude = (heater.smoothed_temp >= floor)

        return (heater, saved)

    def _restore_extrude_floor(self, token):
        if token is None:
            return
        heater, saved = token
        heater.min_extrude_temp = saved
        heater.can_extrude = (heater.smoothed_temp >= saved)

    def _extrude_mm(self, total_mm, speed_mmm, chunk=49.0):
        """Extrude *total_mm* in ≤49mm chunks to stay under max_extrude_only_distance.

        Handles both positive (extrude) and negative (retract) values.
        """
        owner = self.owner
        remaining = abs(total_mm)
        sign = 1.0 if total_mm >= 0 else -1.0
        while remaining > 0.0:
            move = min(remaining, chunk)
            owner.gcode.run_script_from_command(
                "G1 E%.2f F%d" % (sign * move, speed_mmm))
            remaining -= move
        owner.gcode.run_script_from_command("M400")

    # Below this share of the commanded fill + purge, the extruder did not
    # push filament into the melt -- see _fill_and_purge.
    FILL_MIN_FRACTION = 0.8

    # With no toolhead sensor, how far drive and extruder push together past
    # the extruder sensor (or, with none, the calibrated end of the Bowden):
    # 10mm into the gears where SA_CALIBRATE_TOOLHEAD measured where they are, else 30mm,
    # since a flat 30 can leave a head gripped by only a few mm. Never
    # further than 15mm short of the nozzle, which the push must not reach
    # at drive speed.
    SENSORLESS_PUSH = 30.0
    SENSORLESS_PAST_GEAR = 10.0

    def sensorless_push(self, path):
        owner = self.owner
        gear = owner.th_sensor_to_gear(path)
        want = (max(self.SENSORLESS_PUSH, gear + self.SENSORLESS_PAST_GEAR)
                if gear > 0 else self.SENSORLESS_PUSH)
        return max(0.0, min(want, owner.th_nozzle_to_sensor(path) - 15.0))

    def _fill_and_purge(self, gcmd, path):
        """Fill nozzle + purge at volumetric flow rate. Extruder must be hot.

        Returns False when the path's encoder says the filament did not
        actually go in, e.g. a swollen old tip wedged short of the melt while
        the extruder slips. The encoder sits upstream on the same strand, so
        it counts whatever the extruder really pulls.
        """
        owner = self.owner
        f = max(1, int(self._extrude_speed_mmm() * self._load_speed))
        if owner._toolhead_sensor_names[path]:
            # Toolhead sensor to the melt, measured by SA_CALIBRATE_TOOLHEAD where it has been run.
            fill = owner.th_toolhead_to_nozzle(path)
        else:
            # No toolhead sensor: the push stopped sensorless_push() past the
            # extruder sensor, so the fill is the rest of nozzle_to_sensor_dist.
            fill = max(0.0, owner.th_nozzle_to_sensor(path)
                       - self.sensorless_push(path))
        purge, why = owner.purge_for_load(path)
        gcmd.respond_info(
            "SA: Filling nozzle %.1fmm + purge %.1fmm at %dmm/min — %s.%s"
            % (fill, purge, f, why,
               "" if owner.th_measured(path) else "  (config default)"))
        owner.gcode.run_script_from_command("M83")
        if not self._extrude_verified(gcmd, path, (fill, purge), f,
                                      "Fill + purge"):
            return False
        owner.note_nozzle_color(path)
        return True

    # The fill is extruded in pieces this long and each one checked, so a
    # filament that has stopped is caught after two of them instead of after
    # the whole fill + purge.
    FILL_CHECK_CHUNK = 10.0

    def _extrude_verified(self, gcmd, path, amounts, speed_mmm, what):
        """Extrude each of `amounts` in turn and prove it went in.

        True when the path's encoder saw at least FILL_MIN_FRACTION of the
        total. Otherwise the heater goes off -- a head jammed short of the
        melt only cooks filament into the heatbreak while it waits -- the
        failure is said plainly, and False tells the caller to stop.

        Watched as it goes, not only at the end, so a stopped filament
        aborts early and the load can retry. Two pieces in a row with the
        encoder seeing under a fifth of them stops it there -- the same rule
        the sync push uses. A filament that slips but still moves is left to
        the 80% total.
        """
        owner = self.owner
        enc = owner._encoder(path)
        try:
            enc.set_direction(forward=True)
            enc.reset_distance()
        except Exception:
            enc = None
        if enc is None:
            for mm in amounts:
                self._extrude_mm(mm, speed_mmm)
            return True
        asked = float(sum(amounts))
        done = 0.0
        stalled = 0
        remaining = asked
        while remaining > 0.01:
            piece = min(self.FILL_CHECK_CHUNK, remaining)
            before = enc.get_distance()
            self._extrude_mm(piece, speed_mmm)
            remaining -= piece
            done += piece
            if enc.get_distance() - before < piece * 0.2:
                stalled += 1
                if stalled >= 2:
                    break
            else:
                stalled = 0
        moved = enc.get_distance()
        frac = moved / asked if asked > 0 else 1.0
        if stalled >= 2:
            gcmd.respond_info(
                "SA: %s — STOPPED after %.0fmm of %.0fmm: the encoder saw "
                "%.1fmm, and almost nothing in the last %.0fmm."
                % (what, done, asked, moved, 2 * self.FILL_CHECK_CHUNK))
        else:
            gcmd.respond_info(
                "SA: %s — asked %.1fmm, the encoder saw %.1fmm (%.0f%%)."
                % (what, asked, moved, frac * 100.0))
        if stalled < 2 and frac >= self.FILL_MIN_FRACTION:
            return True
        owner.gcode.run_script_from_command(
            "SET_HEATER_TEMPERATURE HEATER=%s TARGET=0"
            % owner._extruder_names[path])
        # Past the toolhead sensor and short of the melt: neither parked nor
        # loaded, and 'partial' would be trusted as parked at the gate.
        owner.path_states[path] = 'unknown'
        gcmd.respond_info(
            "SA: ERROR — load FAILED on path %d: the extruder pushed only "
            "%.0f%% of it, so the filament never reached the melt. Usually "
            "an old tip swollen to the bore, wedged on the way in. Heater "
            "off. SA_UNLOAD TOOL=%d brings it back to the gate; snip the end "
            "before loading again. Aborting load."
            % (path, frac * 100.0, path))
        return False

    def _sync_feed_to_toolhead_sensor(self, gcmd, path):
        """Run drive motor and extruder together at feed_speed until toolhead sensor fires.

        Covers the dead zone between extruder sensor and extruder gear engagement
        (~20mm), then continues until filament is confirmed at the toolhead.

        Servo must be engaged before calling.  Disengages servo on return.
        Without a toolhead sensor, pushes sensorless_push() mm instead.
        """
        owner  = self.owner
        motion = owner.motion
        dn     = owner._drv_name()

        has_sensor = bool(owner._toolhead_sensor_names[path])
        sync_speed = owner.feed_speed * self._load_speed
        sync_f     = int(sync_speed * 60)
        step       = owner.feed_step_size
        # Safety ceiling: 2× toolhead-sensor-to-nozzle or 200mm, whichever
        # is larger
        max_dist   = max(owner.th_toolhead_to_nozzle(path) * 2.0, 200.0)

        # No toolhead sensor: the same push, drive and extruder together, for
        # a fixed distance that puts the tip into the extruder's gears, and
        # _fill_and_purge fills the rest of the way to the nozzle. The
        # extruder alone cannot pull the tip into its gears.
        limit = max_dist if has_sensor else self.sensorless_push(path)

        if has_sensor and owner._toolhead_sensor_active(path):
            # Every caller has just put THIS filament's tip at (or behind)
            # the extruder sensor, which is upstream of the gears -- so it
            # cannot be what the toolhead sensor is reading. That is a piece
            # left in the toolhead, or a stuck sensor (debris holding a ball
            # sensor's ball). Skipping the push would turn the extruder with
            # nothing in its gears.
            motion.servo_disengage()
            self._remnant_seen = True
            gcmd.respond_info(
                "SA: ERROR — the toolhead sensor on path %d already reads "
                "filament, but this filament has only reached the extruder "
                "sensor, upstream of the gears. So something else is in the "
                "toolhead — a piece of an old tip or string — or the sensor "
                "is stuck: debris in a ball sensor's ball passage holds it "
                "triggered. Stopped before the fill. Look at "
                "the sensor first; SA_RECOVER TOOL=%d pushes a real piece out "
                "with this filament behind it." % (path, path))
            return False

        if has_sensor:
            gcmd.respond_info(
                "SA: Sync feed — drive + extruder at %.0fmm/s until toolhead sensor (path %d)..."
                % (sync_speed, path))
        else:
            gcmd.respond_info(
                "SA: No toolhead sensor — drive + extruder together %.0fmm at "
                "%.0fmm/s, into the extruder's gears (path %d)..."
                % (limit, sync_speed, path))

        owner.gcode.run_script_from_command("M83")
        motion._cancel_timeout(dn)
        owner.gcode.run_script_from_command("MANUAL_STEPPER STEPPER=%s ENABLE=1" % dn)

        driven    = 0.0
        triggered = False
        # The encoder is on the same strand, so it says whether the filament
        # is actually going anywhere; without it a blocked tip would have the
        # drive grind for the whole limit.
        enc = owner._encoder(path)
        enc.set_direction(forward=True)
        enc.reset_distance()
        stalled = 0

        while driven < limit - 0.01:
            # SYNC=0 starts drive move immediately without waiting for the extruder queue.
            # G1 E queues right after — both execute in parallel, same distance and speed.
            # _drv_sign(): the direction flip is applied per move, not baked
            # into the stepper config, so a raw MANUAL_STEPPER must apply it.
            piece = min(step, limit - driven)
            motion.note_drive_speed(sync_speed, piece)
            before = enc.get_distance()
            owner.gcode.run_script_from_command(
                "MANUAL_STEPPER STEPPER=%s SET_POSITION=0 MOVE=%.2f SPEED=%.1f SYNC=0"
                % (dn, motion._drv_sign() * piece, sync_speed))
            owner.gcode.run_script_from_command(
                "G1 E%.2f F%d" % (piece, sync_f))
            owner.gcode.run_script_from_command("M400")
            driven += piece
            owner.reactor.pause(owner.reactor.monotonic() + owner.sensor_delay)

            if has_sensor and owner._toolhead_sensor_active(path):
                gcmd.respond_info(
                    "SA: Toolhead sensor triggered after %.1fmm sync feed on path %d."
                    % (driven, path))
                triggered = True
                break

            if enc.get_distance() - before < piece * 0.2:
                stalled += 1
                if stalled >= 2:
                    break
            else:
                stalled = 0

        motion._arm_timeout(dn)
        motion.servo_disengage()

        if not has_sensor:
            if stalled >= 2:
                gcmd.respond_info(
                    "SA: ERROR — the filament stopped on path %d after %.1fmm "
                    "of the push into the extruder's gears (encoder %.1fmm). "
                    "Something in the toolhead is blocking it. Aborting load."
                    % (path, driven, enc.get_distance()))
                return False
            gcmd.respond_info(
                "SA: Pushed %.1fmm into the extruder (encoder %.1fmm)."
                % (driven, enc.get_distance()))
            return True

        if not triggered and stalled >= 2:
            gcmd.respond_info(
                "SA: ERROR — the filament stopped on path %d: %.1fmm past the "
                "extruder sensor by the encoder, with the toolhead sensor "
                "about %.0fmm on. Something in the toolhead is blocking it. "
                "Stopped after %.0fmm of drive instead of grinding on. "
                "Aborting load."
                % (path, enc.get_distance(), owner.th_sensor_to_toolhead(path),
                   driven))
            return False

        if not triggered:
            gcmd.respond_info(
                "SA: ERROR — toolhead sensor path %d not triggered after %.0fmm. "
                "Check sensor wiring or re-run SA_CALIBRATE_BOWDEN TOOL=%d. "
                "Aborting load." % (path, max_dist, path))
            return False

        return True

    # ═══════════════════════════════════════════════════════════════════════════
    # Post-load purge prompt (state machine phase)
    # ═══════════════════════════════════════════════════════════════════════════

    def purge(self, gcmd, path, length):
        """SA_PURGE: refill a nozzle that ran short, then wait for RESUME.

        A starved stretch after a flow-watch pause leaves the melt zone part
        empty, and RESUME would print the first of it as a gap.

        The load's purge-only route without the load: park, the tool mounted,
        heat (in a pause never below the print's temperature), purge at the
        print park position, measured by the path's encoder, then clean and
        park with the print's heaters kept. A snag not really cleared shows
        as a short purge before RESUME, not as another gap. Ends on a dialog
        offering PURGE again and RESUME.
        """
        owner = self.owner
        if self._is_printing():
            raise gcmd.error("SA: A print is running. SA_PURGE is for a "
                             "paused print or an idle printer.")
        if not (owner._extruder_sensor_active(path)
                or owner._toolhead_sensor_active(path)):
            raise gcmd.error(
                "SA: Path %d has no filament at its toolhead to purge. "
                "Load it first: SA_LOAD TOOL=%d." % (path, path))
        paused = self._print_paused()
        gcmd.respond_info("SA: === PURGE path %d, %.0fmm ===" % (path, length))
        self._worklight(path)
        self._park(gcmd, False)
        self._switch_tool(gcmd, path)
        self._heat_for_load(gcmd, path)
        self._move_to_purge_position(gcmd, False)
        f = max(1, int(self._extrude_speed_mmm() * self._load_speed))
        owner.gcode.run_script_from_command("M83")
        ok = self._extrude_verified(gcmd, path, (length,), f, "Purge")
        self._worklight(path, on=False)
        if not ok:
            # _extrude_verified has said why and turned the heater off. In a
            # pause RESUME heats it back; the dialog says what is wrong.
            if paused:
                owner.show_dialog(
                    "T%d is still not feeding" % path,
                    ["The purge on T%d moved less than it should: the snag is "
                     "still there, or the extruder is not gripping." % path],
                    "Free T%d's filament, then PURGE again before RESUME."
                    % path,
                    [("PURGE", "SA_PURGE TOOL=%d" % path, "primary"),
                     ("RESUME", "RESUME", "secondary")])
            return
        self._restore_state(gcmd, path, False)
        if paused:
            owner.show_dialog(
                "Purged T%d" % path,
                ["%.0fmm went through T%d and its encoder saw it, so the "
                 "nozzle is full again." % (length, path)],
                "PURGE again for more, or RESUME to print.",
                [("RESUME", "RESUME", "primary"),
                 ("PURGE", "SA_PURGE TOOL=%d" % path, "secondary")])
        else:
            gcmd.respond_info("SA: Purged %.0fmm on path %d." % (length, path))

    # What the post-load PURGE button pushes through, in mm. The KlipperScreen
    # action panel names the figure on its button.
    PURGE_MORE = 60.0

    def _prompt_purge(self, gcmd, path):
        """Print the post-load purge-more / park prompt."""
        owner = self.owner
        n = owner.num_paths - 1
        gcmd.respond_info(
            "SA: Load complete — path %d. Filament purging at nozzle.\n"
            "\n"
            "  SA_RESPOND VALUE=more      — purge %.0fmm more\n"
            "  SA_RESPOND VALUE=park      — clean nozzle and park on cooling pad\n"
            "  SA_RESPOND VALUE=load:N    — switch to path N and load (0-%d)\n"
            "  SA_RESPOND VALUE=unload:N  — switch to path N and unload (0-%d)\n"
            "  SA_RESPOND VALUE=exit      — disengage servo, heater off, leave toolhead in place"
            % (path, self.PURGE_MORE, n, n))

    def _load_purge_respond(self, gcmd, value):
        """Handle SA_RESPOND during the load_purge state."""
        owner = self.owner
        data  = owner._cal_data
        path        = data['path']
        is_printing = data['is_printing']

        v = value.strip().lower()
        n = owner.num_paths
        if v != 'more':
            self._worklight(path, on=False)

        def _parse_target(s):
            try:
                t = int(s)
                if 0 <= t < n:
                    return t
                gcmd.respond_info(
                    "SA: Path %d out of range (0-%d)." % (t, n - 1))
            except ValueError:
                gcmd.respond_info("SA: Unknown path '%s'." % s)
            return None

        if v == 'exit':
            owner.clear_cal_state()
            owner.motion.servo_disengage()
            heat = self._heater_off_unless_paused(gcmd, path)
            gcmd.respond_info(
                "SA: Exited — servo disengaged, %s. "
                "Toolhead left in current position." % heat)
            self._exit_in_pause(gcmd)
            return
        elif v == 'more':
            f      = self._extrude_speed_mmm()
            more_l = self.PURGE_MORE
            gcmd.respond_info("SA: Purging %.0fmm more..." % more_l)
            owner.gcode.run_script_from_command("M83")
            self._extrude_mm(more_l, f)
            self._prompt_purge(gcmd, path)
        elif v.startswith('load:') or v.startswith('unload:'):
            action, _, n_str = v.partition(':')
            target = _parse_target(n_str)
            if target is not None:
                owner.clear_cal_state()
                # Not a bare TARGET=0: in a pause this path may be the
                # print's own tool.
                self._heater_off_unless_paused(gcmd, path)
                if action == 'load':
                    self.do_load(gcmd, target)
                else:
                    self.do_unload(gcmd, target)
            else:
                self._prompt_purge(gcmd, path)
        else:
            owner.clear_cal_state()
            gcmd.respond_info("SA: === LOAD COMPLETE — path %d ===" % path)
            self._restore_state(gcmd, path, is_printing)

    def _prompt_unload_park(self, gcmd, path):
        """Print the post-unload options prompt."""
        owner = self.owner
        n = owner.num_paths - 1
        gcmd.respond_info(
            "SA: Unload complete — path %d. What next?\n"
            "\n"
            "  SA_RESPOND VALUE=park        — clean nozzle and park on cooling pad\n"
            "  SA_RESPOND VALUE=load        — load new filament on path %d (same path)\n"
            "  SA_RESPOND VALUE=load:N      — load filament on path N (0-%d)\n"
            "  SA_RESPOND VALUE=unload:N    — unload filament on path N (0-%d)\n"
            "  SA_RESPOND VALUE=exit        — disengage servo, heater off, leave toolhead in place"
            % (path, path, n, n))

    def _unload_done_respond(self, gcmd, value):
        """Handle SA_RESPOND during the unload_done state."""
        owner = self.owner
        data  = owner._cal_data
        path        = data['path']
        is_printing = data['is_printing']
        owner.clear_cal_state()

        v = value.strip().lower()
        n = owner.num_paths

        def _parse_target(s):
            try:
                t = int(s)
                if 0 <= t < n:
                    return t
                gcmd.respond_info(
                    "SA: Path %d out of range (0-%d) — parking instead." % (t, n - 1))
            except ValueError:
                gcmd.respond_info("SA: Unknown response '%s' — parking instead." % s)
            return None

        if v == 'exit':
            owner.motion.servo_disengage()
            heat = self._heater_off_unless_paused(gcmd, path)
            gcmd.respond_info(
                "SA: Exited — servo disengaged, %s. "
                "Toolhead left in current position." % heat)
            self._exit_in_pause(gcmd)
            return
        elif v == 'load':
            self.do_load(gcmd, path)
        elif v.startswith('load:'):
            target = _parse_target(v[5:])
            if target is not None:
                self.do_load(gcmd, target)
            else:
                self._restore_state(gcmd, path, is_printing, after_unload=True)
        elif v.startswith('unload:'):
            target = _parse_target(v[7:])
            if target is not None:
                self.do_unload(gcmd, target)
            else:
                self._restore_state(gcmd, path, is_printing, after_unload=True)
        else:
            self._restore_state(gcmd, path, is_printing, after_unload=True)

    # ═══════════════════════════════════════════════════════════════════════════
    # Load sequence
    # ═══════════════════════════════════════════════════════════════════════════

    def do_load(self, gcmd, path):
        """Marks the path in-flight, then runs the load sequence.

        The state monitor must not act on entry-sensor readings for a
        path while it is being driven: mid-sequence the sensor goes
        clear and comes back, and a load can outlast
        material_select_timeout, which would let the monitor wipe the
        very profile the load is using.
        """
        self._close_prompt()
        return self._run_op(gcmd, path, self._do_load_inner)

    def do_unload(self, gcmd, path):
        """Marks the path in-flight, then runs the unload sequence.

        Same reasoning as do_load: transient sensor readings during the
        sequence are not runout evidence.
        """
        self._close_prompt()
        try:
            return self._run_op(gcmd, path, self._do_unload_inner)
        finally:
            # Nothing left to watch: the nozzle goes back to the animator,
            # which shows it as hot until it has cooled.
            self.owner._worklight_path = None

    def _close_prompt(self):
        """A load or unload answers the what-next dialog of the one before.

        Left open, it stays up for the whole operation naming the wrong
        path, and the next dialog is not a change, so a UI that opens on one
        never shows it.
        """
        if self.owner._cal_state in self.owner.PROMPT_STATES:
            self.owner.clear_cal_state()

    # Seconds between the recovery unload and the retry. The unload itself
    # takes ~30-45s, which is most of the rest; this is the margin.
    LOAD_RETRY_WAIT = 5.0

    # One entry per try, as a share of the normal nozzle-stage speed.
    LOAD_TRY_SPEEDS = (1.0, 0.5, 0.25)

    def _do_load_inner(self, gcmd, path):
        """A load, and if it fails at the nozzle, recover and try again --
        slower each time.

        Tries at LOAD_TRY_SPEEDS of the sync push and the fill + purge, and
        the console says which one went in: a load that only succeeds slowed
        down is a speed limit at that head, not bad luck.

        The recovery is the plain unload back to the gate. Only a failure at
        the nozzle stage retries (the fill check, or a push that stalled
        short of the toolhead sensor); anything earlier is a fault the same
        load would just meet again. After the last try it stops and says so.
        """
        owner = self.owner
        speeds = self.LOAD_TRY_SPEEDS
        try:
            for i, speed in enumerate(speeds):
                if i:
                    gcmd.respond_info(
                        "SA: Retrying the load on path %d — try %d of %d, at "
                        "%d%% speed through the toolhead."
                        % (path, i + 1, len(speeds), int(speed * 100)))
                self._load_speed = speed
                self._nozzle_failed = False
                self._load_once(gcmd, path)
                if not self._nozzle_failed:
                    if i:
                        gcmd.respond_info(
                            "SA: Path %d loaded on try %d, at %d%% speed. The "
                            "faster tries failed at the nozzle — if this "
                            "keeps happening on this head, it is a speed "
                            "limit there, not bad luck."
                            % (path, i + 1, int(speed * 100)))
                    return
                if i == len(speeds) - 1:
                    break
                gcmd.respond_info(
                    "SA: Load failed at the nozzle — recovering: unloading "
                    "path %d to the gate, then trying again slower." % path)
                if not self._recover_to_gate(gcmd, path):
                    gcmd.respond_info(
                        "SA: ERROR — the recovery unload did not park path "
                        "%d, so it will not retry. See above." % path)
                    return
                owner.reactor.pause(
                    owner.reactor.monotonic() + self.LOAD_RETRY_WAIT)
            gcmd.respond_info(
                "SA: ERROR — path %d failed to load %d times, down to %d%% "
                "speed, so slowing down did not help and it has stopped. Snip "
                "the end and look at the toolhead between the gears and the "
                "nozzle; SA_UNLOAD TOOL=%d brings it back to the gate."
                % (path, len(speeds), int(speeds[-1] * 100), path))
        finally:
            self._load_speed = 1.0

    def _recover_to_gate(self, gcmd, path):
        """Unload *path* to the gate as part of something else -- no
        what-next dialog and no RESUME. True when it ended parked."""
        owner = self.owner
        owner._suppress_unload_prompt = True
        try:
            self._do_unload_inner(gcmd, path)
        finally:
            owner._suppress_unload_prompt = False
        if owner._cal_state == 'unload_done':
            owner.clear_cal_state()
        return owner.path_states[path] == 'partial'

    def _unseen_sensors(self, gcmd, path, has_extruder, has_toolhead):
        """What a sensor the path does not HAVE would read.

        A path with no toolhead sensor cannot see filament in the nozzle, so
        the recorded state is the only witness: loaded or low means it is
        there -- and, with no extruder sensor either, at that sensor's place
        too. Otherwise an unload would pull it out with no heat and no tip
        formed, and a load would pull it back to reload it.

        The other way round, a loaded path with a toolhead sensor reading
        and no extruder sensor runs through where that sensor would be, so
        a second load does not mistake it for a remnant. Only for loaded or
        low: on any other path the reading is as likely a piece left in the
        head, which nothing without the sensor can tell apart. Returns
        (has_extruder, has_toolhead)."""
        owner = self.owner
        state = owner.path_states[path]
        if state not in ('loaded', 'low'):
            return has_extruder, has_toolhead
        no_ex = not owner._extruder_sensor_names[path]
        if (not owner._toolhead_sensor_names[path] and not has_toolhead
                and (has_extruder or no_ex)):
            has_toolhead = True
            has_extruder = True
            gcmd.respond_info(
                "SA: No toolhead sensor on path %d — it is recorded %s, so "
                "the filament is in the nozzle." % (path, state))
        elif no_ex and has_toolhead and not has_extruder:
            has_extruder = True
            gcmd.respond_info(
                "SA: No extruder sensor on path %d — it is recorded %s and "
                "the toolhead sensor reads filament, so it runs through the "
                "gears." % (path, state))
        return has_extruder, has_toolhead

    def _load_once(self, gcmd, path):
        """Full filament load sequence for *path*.

        Sensor state determines which phases are skipped:
          entry only            → park at encoder → blast → approach → heat → fill+purge
          entry + extruder      → wiggle verify → retract past extruder → heat → fill+purge
          entry + extruder + th → wiggle toolhead → heat → purge only
          entry + th, no extr.  → force clear (recover): push the remnant out
          empty / broken        → abort with message
        """
        owner  = self.owner
        motion = owner.motion

        gcmd.respond_info("SA: === LOAD path %d ===" % path)
        self._worklight(path)

        # ── Sensor state ──────────────────────────────────────────────────────
        has_entry    = owner._entry_sensor_active(path)
        has_extruder = owner._extruder_sensor_active(path)
        has_toolhead = owner._toolhead_sensor_active(path)

        gcmd.respond_info("SA: Sensors — entry:%s extruder:%s toolhead:%s" % (
            "Y" if has_entry else "N",
            "Y" if has_extruder else "N",
            "Y" if has_toolhead else "N"))
        has_extruder, has_toolhead = self._unseen_sensors(
            gcmd, path, has_extruder, has_toolhead)

        # Stale partial state: filament was parked but user pulled the roll
        if owner.path_states[path] == 'partial' and not has_entry:
            gcmd.respond_info(
                "SA: Parked filament on path %d was removed (entry sensor inactive). "
                "Setting path to empty." % path)
            owner.path_states[path] = 'empty'
            return

        if not has_entry and not has_extruder and not has_toolhead:
            gcmd.respond_info(
                "SA: No filament on path %d. Insert roll and retry." % path)
            return

        if not has_entry and (has_extruder or has_toolhead):
            gcmd.respond_info(
                "SA: ERROR — extruder/toolhead sensor active without entry on path %d. "
                "Possible broken filament piece in tube." % path)
            return

        # ══════════════════════════════════════════════════════════════════════
        # Branch D: ENTRY + TOOLHEAD, extruder clear — force clear
        # ══════════════════════════════════════════════════════════════════════
        # Continuous filament cannot read on the toolhead sensor with the
        # extruder sensor (upstream of it) clear, so the toolhead holds
        # something that is not this filament: a broken piece, an old tip, a
        # string -- or the ball sensor is stuck. The load runs SA_RECOVER's
        # push-through: the new filament to the extruder sensor in watched
        # pieces, past the gears by distance, and the column purged out at
        # the hotter of the two materials. A stuck sensor costs nothing
        # extra -- the same steps are an ordinary load. Before pre-flight
        # because recover() homes, picks the tool and moves the selector
        # itself, and refuses on temperature before any of it.
        if has_entry and not has_extruder and has_toolhead and \
                owner._extruder_sensor_names[path]:
            gcmd.respond_info(
                "SA: The toolhead sensor on path %d reads filament but the "
                "extruder sensor does not, so it is not this filament: a "
                "piece left in the toolhead, or a stuck sensor. Force "
                "clearing — the new filament goes to the gears and pushes it "
                "out through the nozzle." % path)
            if self.recover(gcmd, path):
                self._finish_load(gcmd, path, self._is_printing())
            return

        # ── Pre-flight ────────────────────────────────────────────────────────
        if not self._is_homed():
            gcmd.respond_info("SA: Printer not homed — running G28...")
            self.owner.gcode.run_script_from_command("G28")
            self.owner.gcode.run_script_from_command("M400")

        is_printing = self._is_printing()
        gcmd.respond_info("SA: Print state: %s." % ("PRINTING" if is_printing else "idle"))
        self._park(gcmd, is_printing)
        self._switch_tool(gcmd, path)
        self._ensure_selector(gcmd, path)

        # ══════════════════════════════════════════════════════════════════════
        # Branch A: ALL 3 SENSORS — filament loaded to nozzle area
        # Skip to heat + purge only
        # ══════════════════════════════════════════════════════════════════════
        if has_entry and has_extruder and has_toolhead:
            gcmd.respond_info(
                "SA: Filament already at the nozzle — heating to purge...")
            self._heat_for_load(gcmd, path)
            self._move_to_purge_position(gcmd, is_printing)
            if owner._toolhead_sensor_names[path]:
                # Without the sensor there is nothing to wiggle against; the
                # purge's encoder check below is the evidence instead.
                self._wiggle_check_toolhead(gcmd, path)

            gcmd.respond_info("SA: Purging %.1fmm..." % owner.purge_length)
            f = max(1, int(self._extrude_speed_mmm() * self._load_speed))
            owner.gcode.run_script_from_command("M83")
            if not self._extrude_verified(gcmd, path, (owner.purge_length,),
                                          f, "Purge"):
                self._nozzle_failed = True
                return

            owner.path_states[path] = 'loaded'
            gcmd.respond_info(
                "SA: === LOAD COMPLETE (resumed from nozzle) — path %d ===" % path)
            # No purge dialog on this route, so nothing else hands the work
            # light back: on a docked tool it would stay white.
            self._worklight(path, on=False)
            self._restore_state(gcmd, path, is_printing)
            return

        # ══════════════════════════════════════════════════════════════════════
        # Branch B: ENTRY + EXTRUDER — filament at extruder gears
        # Wiggle verify, retract clear of extruder sensor, then heat+fill+purge
        # ══════════════════════════════════════════════════════════════════════
        if has_entry and has_extruder and not has_toolhead:
            gcmd.respond_info("SA: Filament at extruder gears — wiggle verifying...")
            motion.servo_engage()

            if not self._wiggle_check_encoder(gcmd, path):
                if owner.path_states[path] == 'partial':
                    # Parked means the roll's tip sits before the encoder, so
                    # it cannot be what the extruder sensor reads.
                    gcmd.respond_info(
                        "SA: ERROR — path %d's extruder sensor reads "
                        "filament, but this path's filament is parked at the "
                        "gate. The sensor is stuck (dust holding a ball "
                        "sensor's ball) or a piece is left in the toolhead "
                        "above the gears. Push a piece of filament through "
                        "T%d's extruder sensor to free it, then load again."
                        % (path, path))
                else:
                    gcmd.respond_info(
                        "SA: ERROR — no encoder motion on path %d. "
                        "Filament may be broken. Check tube." % path)
                motion.servo_disengage()
                return

            # Retract until extruder sensor clears
            gcmd.respond_info("SA: Retracting to clear extruder sensor...")
            enc = owner._encoder(path)
            enc.set_direction(forward=False)
            enc.reset_distance()
            limit     = 200.0
            retracted = 0.0
            no_motion = 0

            # Sync the extruder while its sensor still reads filament. The
            # tip is IN the extruder gears here, and they grip it, so a
            # drive-only retract pulls against a closed vice and reads as a
            # jam. Same as the unload's Branch B.
            #
            # No heating: the tip is at the gears, not in the melt, which is
            # one of the two cases _allow_cold_extrude exists for.
            dn   = owner._drv_name()
            cold = None
            if owner._extruder_sensor_active(path):
                cold = self._allow_cold_extrude(path)
                owner.gcode.run_script_from_command("M83")
                motion._cancel_timeout(dn)
                owner.gcode.run_script_from_command(
                    "MANUAL_STEPPER STEPPER=%s ENABLE=1" % dn)

            try:
              while owner._extruder_sensor_active(path) and retracted < limit:
                prev = abs(enc.get_distance())
                if cold is not None:
                    # SYNC=0 starts the drive without waiting on the extruder
                    # queue; the G1 E queues behind so both run together over
                    # the same distance. _drv_sign(): the direction flip is
                    # applied per move, not baked into the stepper config, so
                    # a raw MANUAL_STEPPER must apply it.
                    motion.note_drive_speed(owner.feed_speed, owner.feed_step_size)
                    owner.gcode.run_script_from_command(
                        "MANUAL_STEPPER STEPPER=%s SET_POSITION=0 MOVE=%.3f "
                        "SPEED=%.1f SYNC=0"
                        % (dn, motion._drv_sign() * -owner.feed_step_size,
                           owner.feed_speed))
                    owner.gcode.run_script_from_command(
                        "G1 E-%.2f F%d"
                        % (owner.feed_step_size,
                           int(owner.feed_speed * 60.0)))
                    owner.gcode.run_script_from_command("M400")
                else:
                    motion.drive_move(-owner.feed_step_size,
                                      speed=owner.feed_speed)
                owner.reactor.pause(owner.reactor.monotonic() + owner.sensor_delay)
                moved = abs(enc.get_distance()) - prev
                retracted += owner.feed_step_size
                if moved < owner.feed_step_size * 0.2:
                    no_motion += 1
                    if no_motion >= 3:
                        gcmd.respond_info(
                            "SA: ERROR — encoder not moving for 3 steps on path %d "
                            "(%.0fmm driven, %.1fmm encoder). "
                            "Drive gear lost grip or filament jammed."
                            % (path, retracted, abs(enc.get_distance())))
                        motion.servo_disengage()
                        return
                else:
                    no_motion = 0

            finally:
                # Restore on every exit, the error returns inside the loop
                # included: the floor is global to that heater and leaving it
                # lowered would let a later cold extrude through silently.
                self._restore_extrude_floor(cold)

            if owner._extruder_sensor_active(path):
                gcmd.respond_info(
                    "SA: ERROR — could not clear extruder sensor after %.0fmm on path %d. "
                    "Check for jam." % (limit, path))
                motion.servo_disengage()
                return

            gcmd.respond_info(
                "SA: Confirmed — extruder sensor cleared (%.1fmm retracted). "
                "Filament tip just before extruder gears." % retracted)

            motion.servo_disengage()
            # Not 'partial': that means parked at the gate, and a load reads
            # it as the datum to blast a whole Bowden from. The tip is at the
            # extruder gears. Only the end of a load says where it finished.
            owner.path_states[path] = 'unknown'
            motion.save_position()
            # Fall through to heat + fill + purge

        # ══════════════════════════════════════════════════════════════════════
        # Branch C: ENTRY ONLY — filament in bowden (or fresh insert or parked)
        # ══════════════════════════════════════════════════════════════════════
        elif has_entry and not has_extruder and not has_toolhead:
            endstops = getattr(owner, '_ext_endstops', None) or []
            stops_on_sensor = path < len(endstops) and endstops[path] is not None
            unknown = owner.path_states[path] == 'unknown' and stops_on_sensor
            if owner.path_states[path] == 'partial':
                # Filament parked at drive gears from previous unload.
                # Skip park+clear: engage and verify grip, then blast through bowden.
                gcmd.respond_info(
                    "SA: Parked filament on path %d — engaging and verifying grip..."
                    % path)
                motion.servo_engage()
            elif unknown:
                # Somewhere between the gate and the extruder sensor, and the
                # park cannot find it from there: it retracts at most
                # park_unload_max waiting for the encoder to go quiet, which
                # a tip far down the tube never does. With the sensor
                # stopping the blast there is no datum to find: feed until
                # the sensor fires, and the length says where the filament
                # was.
                gcmd.respond_info(
                    "SA: Path %d's position is unknown — no park: the blast "
                    "runs until the extruder sensor stops it, wherever the "
                    "filament is." % path)
                motion.servo_engage()
            else:
                # Fresh filament inserted: park at encoder for consistent start.
                gcmd.respond_info(
                    "SA: Entry sensor only — parking filament for consistent start...")
                motion.servo_engage()
                if not self._park_filament_at_encoder(gcmd, path):
                    motion.servo_disengage()
                    gcmd.respond_info(
                        "SA: Not loading path %d — the park did not establish "
                        "where the filament is, and the blast is measured from "
                        "there. Aborting load." % path)
                    return
                self._retract_to_clear(gcmd, path)

            # The filament leaves the datum from here. Were this left
            # 'partial', a blast or approach that stops short would hand the
            # next load a datum the filament is no longer at -- and that load
            # blasts the whole Bowden from it.
            owner.path_states[path] = 'unknown'

            if not self._engage_check(gcmd, path):
                return

            if not self._blast_and_approach(gcmd, path, from_unknown=unknown):
                return

            # Keep servo engaged — common section needs it for sync feed
            motion.save_position()
            # Fall through to heat + sync feed + purge

        # ══════════════════════════════════════════════════════════════════════
        # Common: cooling pad → heat → fill nozzle → purge → restore
        # ══════════════════════════════════════════════════════════════════════
        if not self._load_into_nozzle(gcmd, path, is_printing):
            return
        self._finish_load(gcmd, path, is_printing)

    def _finish_load(self, gcmd, path, is_printing):
        """The end of every load that went in: LEDs, then the purge dialog."""
        owner = self.owner
        # Refresh this toolhead's status LEDs now that it's loaded —
        # _SA_LED_FROM_STATE picks ACTIVE/PARKED/UNLOADED based on
        # whether this path is currently mounted, has a color set, etc.
        owner.gcode.run_script_from_command(
            "_SA_LED_FROM_STATE TOOL=%d" % path)

        # Set up purge confirmation — _restore_state is deferred until user responds
        #
        # Unless something is driving this load as a step of its own. A
        # "Load complete — what next?" dialog in the middle of a tip-forming
        # run reads as though the run has finished, and the operator answers a
        # prompt belonging to a sequence that is still going.
        if getattr(owner, '_suppress_load_prompt', False):
            gcmd.respond_info(
                "SA: Load complete — path %d. Continuing." % path)
            return
        owner._cal_state = 'load_purge'
        owner._cal_data  = {'path': path, 'is_printing': is_printing}
        # The purge is what the operator looks at now: keep the work light
        # on through the dialog. Its answer hands the nozzle back.
        self._worklight(path)
        self._prompt_purge(gcmd, path)

    def _load_into_nozzle(self, gcmd, path, is_printing):
        """Filament at the extruder sensor -> a filled, purged nozzle.

        The load's last stage, shared with SA_TIP_CYCLE. True and 'loaded'
        when the fill went in; False, with the reason already said, when not.
        """
        owner  = self.owner
        motion = owner.motion
        # Heat (cooling pad already set by _park for no-print loads)
        self._heat_for_load(gcmd, path)
        # Move to purge position (no-print: cooling pad → load_park_x/y)
        self._move_to_purge_position(gcmd, is_printing)

        # Re-engage servo if Branch B disengaged it; Branch C is already engaged
        if not owner._servo_is_engaged:
            motion.servo_engage()

        # Sync drive + extruder together until toolhead sensor confirms grip.
        # Handles dead zone (extruder sensor → extruder gears, ~20mm) and beyond.
        # Disengages servo on return.
        self._remnant_seen = False
        if not self._sync_feed_to_toolhead_sensor(gcmd, path):
            # A remnant is not retried: unloading to the gate leaves the
            # piece where it is, and the next try meets it again.
            self._nozzle_failed = not self._remnant_seen
            # Heater off on EVERY failed load, not only the fill check's.
            owner.path_states[path] = 'unknown'
            owner.gcode.run_script_from_command(
                "SET_HEATER_TEMPERATURE HEATER=%s TARGET=0"
                % owner._extruder_names[path])
            gcmd.respond_info("SA: Heater off.")
            return False

        # Ensure servo is disengaged before extruder-only fill+purge
        motion.servo_disengage()

        # Fill to the melt, then the initial purge
        if not self._fill_and_purge(gcmd, path):
            self._nozzle_failed = True
            return False

        owner.path_states[path] = 'loaded'
        return True

    # ═══════════════════════════════════════════════════════════════════════════
    # Tip cycle test -- a formed tip, reloaded and re-formed, short travel
    # ═══════════════════════════════════════════════════════════════════════════

    def tip_cycle(self, gcmd, path, count, back, hold, ov=None,
                  recover=True):
        """SA_TIP_CYCLE: does a formed tip load and unload well, repeatedly?

        Every real reload sends an UNSNIPPED formed tip back through the
        extruder and into the melt, where a swollen tip can wedge. To test it
        without the whole Bowden each way: park the tip `back` mm behind the
        extruder sensor, where it can be seen in the tube, then load, form
        and pull back to there, `count` times, holding `hold` seconds after
        each pull.

        recover=False stops at the first failed load with the filament left
        exactly where it failed, so what happens next can be tried on that
        state.
        """
        return self._run_op(gcmd, path,
                            lambda g, p: self._tip_cycle_inner(
                                g, p, count, back, hold, ov, recover))

    def _tip_cycle_inner(self, gcmd, path, count, back, hold, ov=None,
                         recover=True):
        owner  = self.owner
        motion = owner.motion
        tag = "SA_TIP_CYCLE T%d" % path

        if owner._toolhead_sensor_active(path):
            gcmd.respond_info(
                "%s: the toolhead already has filament in it. Unload first "
                "(SA_UNLOAD TOOL=%d) -- this test starts from a formed tip "
                "outside the extruder." % (tag, path))
            return
        if not owner._entry_sensor_active(path):
            gcmd.respond_info("%s: no filament on this path." % tag)
            return
        endstops = getattr(owner, '_ext_endstops', None) or []
        if path >= len(endstops) or endstops[path] is None:
            gcmd.respond_info(
                "%s: this path's extruder sensor is not an endstop, and the "
                "test only feeds to the sensor that way -- a blind feed is "
                "what this is meant to avoid." % tag)
            return

        if not self._is_homed():
            gcmd.respond_info("SA: Printer not homed — running G28...")
            owner.gcode.run_script_from_command("G28")
            owner.gcode.run_script_from_command("M400")
        is_printing = self._is_printing()
        self._park(gcmd, is_printing)
        self._switch_tool(gcmd, path)
        self._ensure_selector(gcmd, path)
        extruder_name = owner._extruder_names[path]

        speed = owner.blast_speed()

        # ---- the start ----------------------------------------------------
        # Only a tip already AT the extruder needs moving first. One that is
        # anywhere behind it -- parked at the gate, or anywhere in the tube --
        # is fed straight in by cycle 1: the sensor stops the drive wherever
        # it started.
        if owner._extruder_sensor_active(path):
            gcmd.respond_info("%s: tip is at the extruder — pulling it back "
                              "%.0fmm past the sensor to start." % (tag, back))
            if self._retract_past_extruder_sensor(gcmd, path, back) is None:
                return
            first_cap = back + 60.0
        else:
            first_cap = owner._bowden_lengths[path] * 1.10
        owner.path_states[path] = 'unknown'
        gcmd.respond_info("%s: %d cycles; each pulls back %.0fmm past the "
                          "extruder sensor." % (tag, count, back))

        # A failed load recovers to the gate and the test carries on -- the
        # next cycle is the retry -- so a run finishes with a failure rate
        # instead of stopping at the first one. Two in a row stops it.
        next_cap    = first_cap
        failures    = 0
        failed_last = False
        for k in range(1, count + 1):
            label = "%s %d/%d" % (tag, k, count)
            # in -- the sensor stops the drive
            motion.servo_engage()
            enc = owner._encoder(path)
            enc.set_direction(forward=True)
            enc.reset_distance()
            cap = next_cap
            stopped, fed = motion.drive_to_sensor(path, cap, speed)
            if not stopped:
                gcmd.respond_info(
                    "%s: FAILED — the tip did not reach the extruder sensor "
                    "within %.0fmm (encoder %.1fmm). Stopping with it there."
                    % (label, cap, enc.get_distance()))
                motion.servo_disengage()
                return
            gcmd.respond_info(
                "%s: in — at the extruder sensor after %.1fmm (encoder "
                "%.1fmm; %s)." % (label, fed, enc.get_distance(),
                                  "from where it started" if cap > back + 60.0
                                  else "expected ~%.0f" % back))
            # load -- sync feed, fill + purge with the fill check
            if not self._load_into_nozzle(gcmd, path, is_printing):
                failures += 1
                if self._remnant_seen:
                    gcmd.respond_info(
                        "%s: stopped — a piece in the toolhead, see above. "
                        "Recovering to the gate would leave it there for the "
                        "next cycle to meet. %d of %d cycles failed."
                        % (label, failures, k))
                    return
                if not recover:
                    # The heater is already off and the path 'unknown' --
                    # _load_into_nozzle did both on the way out.
                    gcmd.respond_info(
                        "%s: FAILED on the load — RECOVER=0, so it stops "
                        "here with the filament where it failed. SA_LOAD "
                        "TOOL=%d carries on from this position; SA_UNLOAD "
                        "TOOL=%d brings it back to the gate."
                        % (label, path, path))
                    return
                if failed_last:
                    gcmd.respond_info(
                        "%s: FAILED on the load again, straight after a "
                        "recovery — stopping (one retry, then stop). %d of %d "
                        "cycles failed." % (label, failures, k))
                    return
                failed_last = True
                gcmd.respond_info(
                    "%s: FAILED on the load — recovering to the gate and "
                    "carrying on; the next cycle is the retry." % label)
                if not self._recover_to_gate(gcmd, path):
                    gcmd.respond_info(
                        "%s: the recovery did not park it — stopping." % label)
                    return
                next_cap = owner._bowden_lengths[path] * 1.10
                continue
            failed_last = False
            # form, with the standard (TEMP= may override the temperature)
            self.form_tip(gcmd, path, is_printing, ov)
            owner.gcode.run_script_from_command(
                "SET_HEATER_TEMPERATURE HEATER=%s TARGET=0" % extruder_name)
            # out -- past the sensor and back to the start
            pulled = self._retract_past_extruder_sensor(gcmd, path, back)
            if pulled is None:
                # Formed and partly pulled (perhaps a tip broken off at the
                # gears), so neither loaded nor parked.
                owner.path_states[path] = 'unknown'
                # Park what can be parked before stopping. The unload starts
                # from the sensors and, when the pull-out cannot clear a
                # sensor held by something else, finds the end by the
                # encoder instead.
                gcmd.respond_info(
                    "%s: FAILED on the pull-back — parking the filament before "
                    "stopping." % label)
                parked = self._recover_to_gate(gcmd, path)
                gcmd.respond_info(
                    "%s: stopped. %s Check T%d's extruder entry for a piece of "
                    "tip holding its sensor."
                    % (label, "The filament is parked at the gate." if parked
                       else "The filament did NOT park -- see above.", path))
                return
            owner.path_states[path] = 'unknown'
            next_cap = back + 60.0
            gcmd.respond_info(
                "%s: out — the tip is %.0fmm behind the extruder sensor. "
                "Holding %.0fs." % (label, back, hold))
            owner.reactor.pause(owner.reactor.monotonic() + hold)

        motion.servo_disengage()
        if failed_last:
            gcmd.respond_info(
                "%s: all %d cycles done, %d failed and recovered -- the last "
                "one too, so the tip is parked at the gate."
                % (tag, count, failures))
            return
        gcmd.respond_info(
            "%s: all %d cycles done, %d failed and recovered. The tip is "
            "%.0fmm behind the extruder sensor; SA_UNLOAD TOOL=%d takes it "
            "back to the gate." % (tag, count, failures, back, path))
        # 'unknown' on purpose, and the line above already says what to run.
        # The monitor's own notice would call it "a failed step or a power
        # loss", which this was not.
        owner._unknown_announced.add(path)

    # A pull out of the extruder that counts under PULL_STALL_FRACTION of
    # PULL_STALL_WINDOW mm has stopped: the drive turns, the filament does not.
    PULL_STALL_WINDOW   = 20.0
    PULL_STALL_FRACTION = 0.2
    PULL_RESEATS        = 2

    def _retract_past_extruder_sensor(self, gcmd, path, back):
        """Pull a formed tip out of the extruder until its sensor clears,
        then `back` mm further with the drive alone.

        Returns the encoder distance, or None when the sensor never cleared.
        The tip is in the gears when this starts, and they grip it, so the
        extruder runs with the drive until its sensor clears -- the same
        reasoning as the load's Branch B retract. No heat: the tip is formed
        and out of the melt, which is what _allow_cold_extrude is for.
        """
        owner  = self.owner
        motion = owner.motion
        enc = owner._encoder(path)
        enc.set_direction(forward=False)
        enc.reset_distance()
        motion.servo_engage()
        dn    = owner._drv_name()
        step  = owner.feed_step_size
        limit = 120.0
        pulled = 0.0
        # Encoder mm from before a re-seat, which zeroes the count.
        before = 0.0
        reseats = 0
        win_cmd, win_start = 0.0, 0.0
        cold = self._allow_cold_extrude(path)
        try:
            owner.gcode.run_script_from_command("M83")
            motion._cancel_timeout(dn)
            owner.gcode.run_script_from_command(
                "MANUAL_STEPPER STEPPER=%s ENABLE=1" % dn)
            while owner._extruder_sensor_active(path) and pulled < limit:
                motion.note_drive_speed(owner.feed_speed, step)
                owner.gcode.run_script_from_command(
                    "MANUAL_STEPPER STEPPER=%s SET_POSITION=0 MOVE=%.3f "
                    "SPEED=%.1f SYNC=0"
                    % (dn, motion._drv_sign() * -step, owner.feed_speed))
                owner.gcode.run_script_from_command(
                    "G1 E-%.2f F%d" % (step, int(owner.feed_speed * 60.0)))
                owner.gcode.run_script_from_command("M400")
                pulled += step
                owner.reactor.pause(owner.reactor.monotonic() + owner.sensor_delay)
                win_cmd += step
                if win_cmd < self.PULL_STALL_WINDOW:
                    continue
                counted = abs(enc.get_distance() - win_start)
                if (counted < win_cmd * self.PULL_STALL_FRACTION
                        and owner._extruder_sensor_active(path)):
                    # Seen on T1, 2026-12-12: the filament stopped 3mm short
                    # of clearing the sensor, the drive turned on for 68mm,
                    # and a second unload freed it on its first pull, with
                    # the gear seated again. Do that here, instead of
                    # grinding the filament to the end of the pull.
                    if reseats >= self.PULL_RESEATS:
                        break
                    reseats += 1
                    gcmd.respond_info(
                        "SA: Path %d's filament stopped moving %.0fmm into "
                        "the pull, still on the extruder sensor. Seating the "
                        "drive gear again and pushing 5mm forward, then "
                        "pulling again (%d of %d)."
                        % (path, pulled, reseats, self.PULL_RESEATS))
                    before += enc.get_distance()
                    motion.servo_disengage()
                    motion.servo_engage(force_seat=True)
                    motion.drive_move(5.0, speed=owner.feed_speed)
                    motion._cancel_timeout(dn)   # drive_move re-armed it
                    owner.gcode.run_script_from_command(
                        "MANUAL_STEPPER STEPPER=%s ENABLE=1" % dn)
                    # Seat and push first, zero second, as everywhere else.
                    enc.set_direction(forward=False)
                    enc.reset_distance()
                    before += 5.0
                win_cmd, win_start = 0.0, enc.get_distance()
        finally:
            self._restore_extrude_floor(cold)
            motion._arm_timeout(dn)
        moved = before + enc.get_distance()
        if owner._extruder_sensor_active(path):
            gcmd.respond_info(
                "SA: ERROR — extruder sensor path %d still reads filament after "
                "%.0fmm of pull (encoder %.1fmm). The tip may be caught in the "
                "gears." % (path, pulled, moved))
            return None
        if back > 0:
            gcmd.respond_info(
                "SA: Extruder sensor cleared after %.0fmm (encoder %.1fmm); "
                "back %.0fmm more." % (pulled, moved, back))
            motion.drive_move(-back, speed=owner.feed_speed)
        else:
            gcmd.respond_info(
                "SA: Extruder sensor cleared after %.0fmm (encoder %.1fmm)."
                % (pulled, moved))
        return moved

    # ═══════════════════════════════════════════════════════════════════════════
    # Unload sequence
    # ═══════════════════════════════════════════════════════════════════════════

    def form_tip(self, gcmd, path, is_printing, ov=None, material=None):
        """Shape the filament tip so it can be pulled back through the gears.

        Follows the ERCF / Happy Hare sequence:

            ram      optional push, to pressurize the melt
            sever    ONE fast pull, long enough to break the melt and no longer
            ease     ramped slow pull back to the cooling zone
            cool     oscillate in the cooling zone, speeding up as it stiffens
            clear    out of the melt zone, stopping inside the gear nip

        The oscillation is the part that actually forms the tip. Without it a
        hot pull just necks the melt and lets surface tension ball up whatever
        is behind it into a blob wider than the filament.

        `ov` is an optional dict of overrides so SA_FORM_TIP can sweep values
        without a config edit and a restart. `material` forces a particular
        material's values instead of the loaded profile's, so one can be tuned
        without its spool in the machine.
        """
        owner = self.owner
        ov    = dict(ov or {})

        # A tip forms at a temperature the polymer chooses, not one the
        # machine does: what parts cleanly for PLA merely stretches ASA. So
        # the loaded profile's material selects its own values, layered under
        # any explicit SA_FORM_TIP override -- a tuning sweep still wins -- and
        # over the tuned globals, which stay the fallback for a material with
        # nothing configured.
        mat_ov, mat_note = owner.tip_form_overrides(path, material)
        for k, v in mat_ov.items():
            ov.setdefault(k, v)
        gcmd.respond_info("SA: %s" % mat_note)

        def cfg(name):
            return ov.get(name, getattr(owner, 'tip_form_' + name))

        temp          = cfg('temp')
        push_length   = cfg('push_length')
        push_speed    = cfg('push_speed')
        purge_len     = cfg('purge_len')
        purge_temp    = cfg('purge_temp')
        purge_speed   = cfg('purge_speed')
        dwell         = cfg('dwell')
        sever_dist    = cfg('sever_dist')
        sever_speed   = cfg('retract_speed')
        ease_speed    = cfg('slow_speed')
        cooling_pos   = cfg('cooling_pos')
        cooling_len   = cfg('cooling_len')
        cooling_moves = int(cfg('cooling_moves'))
        cool_speed_in = cfg('cool_speed_in')
        cool_speed_out = cfg('cool_speed_out')
        dip_len       = cfg('dip_len')
        dip_speed     = cfg('dip_speed')
        dip_pause     = cfg('dip_pause')
        extruder_name = owner._extruder_names[path]
        current_temp  = self._extruder_temp(path)

        # A good tip forms below klipper's min_extrude_temp, which it enforces
        # on every E move -- and it fails part way in, once the toolhead has
        # already parked and cooled. So lower the threshold for the duration
        # and restore it in a finally.
        #
        # Dropped to a fixed floor rather than to the target: setting it equal
        # to the target leaves no margin, and the hotend rides a degree or two
        # either side of setpoint.
        heater    = None
        saved_min = None
        try:
            heater = owner.printer.lookup_object(extruder_name).get_heater()
        except Exception:
            pass
        # Within a few degrees ABOVE min_extrude_temp counts too: the heater
        # holds the forming temperature to a degree or two either side, and
        # a dip below the floor would refuse the moves part way through.
        if (heater is not None
                and temp < heater.min_extrude_temp + self.FORM_TEMP_MARGIN):
            if temp < owner.TIP_FORM_TEMP_FLOOR:
                gcmd.respond_info(
                    "SA: tip_form_temp %.0f is below the %.0f°C floor — refusing "
                    "to form that cold." % (temp, owner.TIP_FORM_TEMP_FLOOR))
                return
            form_floor = owner.TIP_FORM_TEMP_FLOOR
            saved_min = heater.min_extrude_temp
            heater.min_extrude_temp = form_floor
            # can_extrude only updates on a temperature callback; let one land
            # rather than racing the first move.
            heater.can_extrude = (heater.smoothed_temp >= form_floor)
            owner.reactor.pause(owner.reactor.monotonic() + 0.5)
            gcmd.respond_info(
                "SA: min_extrude_temp %.0f → %.0f for tip forming; restored after."
                % (saved_min, form_floor))

        try:
            self._form_tip_moves(gcmd, path, is_printing, temp, extruder_name,
                                 current_temp, push_length, push_speed,
                                 sever_dist, sever_speed, ease_speed,
                                 cooling_pos, cooling_len, cooling_moves,
                                 cool_speed_in, cool_speed_out,
                                 purge_len, purge_temp, purge_speed, dwell,
                                 dip_len, dip_speed, dip_pause)
        finally:
            if saved_min is not None:
                heater.min_extrude_temp = saved_min
                heater.can_extrude = (heater.smoothed_temp >= saved_min)
                gcmd.respond_info(
                    "SA: min_extrude_temp restored to %.0f." % saved_min)

    def _form_tip_moves(self, gcmd, path, is_printing, temp, extruder_name,
                        current_temp, push_length, push_speed, sever_dist,
                        sever_speed, ease_speed, cooling_pos, cooling_len,
                        cooling_moves, cool_speed_in, cool_speed_out,
                        purge_len=0.0, purge_temp=200.0, purge_speed=1.5,
                        dwell=None, dip_len=0.0, dip_speed=30.0,
                        dip_pause=0.0):
        """The moves themselves. Split out so form_tip can wrap them in the
        min_extrude_temp override without a long try block."""
        # The ram is paid back before any retract below counts, because what
        # it pushes in is meant to stay in. The purge is NOT: its material
        # leaves through the nozzle, so the filament still ends at the nozzle
        # afterwards. Counting it would put the cooling moves too far back
        # and run the clear move past the gear nip.
        pushed = push_length
        owner = self.owner

        # ---- temperature ------------------------------------------------
        # With a purge the forming temperature is set AFTER it instead: the
        # purge runs hot, and cooling to forming temperature first only to
        # reheat for the purge would waste both waits.
        if purge_len <= 0:
            self._hold_temp_for_forming(gcmd, extruder_name, temp, current_temp)

        self._move_to_purge_position(gcmd, is_printing)
        owner.gcode.run_script_from_command("M83")

        # ---- purge (optional, replaces the ram) --------------------------
        # A fast ram pressurizes the melt with material that cannot leave,
        # far beyond the head's volumetric flow at forming temperature, and
        # the surplus swells the tip.
        #
        # A purge is the same push at a rate the nozzle can actually pass, so
        # the material leaves instead of accumulating, and what ends up at the
        # tip is fresh rather than heat-soaked. Hotter than the forming
        # temperature on purpose: the flow has to be real for this to work.
        if purge_len > 0:
            ceiling, flow_why = self._melt_flow_speed(path)
            rate = min(purge_speed, ceiling)
            gcmd.respond_info(
                "SA: Purge before forming — heating %s to %.0f°C, then %.1fmm "
                "at %.1fmm/s (%.1fmm3/s; ceiling %.1fmm/s: %s)."
                % (extruder_name, purge_temp, purge_len, rate,
                   rate * _FILAMENT_AREA, ceiling, flow_why))
            owner.gcode.run_script_from_command(
                "SET_HEATER_TEMPERATURE HEATER=%s TARGET=%.0f"
                % (extruder_name, purge_temp))
            owner.gcode.run_script_from_command(
                "TEMPERATURE_WAIT SENSOR=%s MINIMUM=%.0f"
                % (extruder_name, purge_temp - 2))
            # Measured, not assumed. The path's encoder counts whatever the
            # extruder actually pulls through the Bowden, so an extruder skip
            # shows as a shortfall rather than going unrecorded.
            enc = owner._encoder(path)
            try:
                enc.set_direction(forward=True)
                enc.reset_distance()
            except Exception:
                enc = None
            self._extrude_mm(purge_len, max(1, int(rate * 60)))
            if enc is not None:
                moved = enc.get_distance()
                frac = moved / purge_len if purge_len else 0.0
                gcmd.respond_info(
                    "SA: Purge — asked %.1fmm, the encoder saw %.1fmm (%.0f%%)."
                    % (purge_len, moved, frac * 100.0))
                if frac < 0.8:
                    gcmd.respond_info(
                        "SA: WARNING — the extruder skipped on the purge: the "
                        "melt could not take %.1fmm3/s at %.0f°C. Lower "
                        "PURGE_SPEED= or raise PURGE_TEMP=; this tip did not "
                        "get the purge it was meant to."
                        % (rate * _FILAMENT_AREA, purge_temp))
            gcmd.respond_info(
                "SA: Purge done — the melt zone now holds fresh filament.")
            # Back down to the forming temperature before anything is formed;
            # severing at purge_temp would string.
            self._hold_temp_for_forming(gcmd, extruder_name, temp,
                                        self._extruder_temp(path))

        # ---- ram ---------------------------------------------------------
        if push_length > 0:
            gcmd.respond_info(
                "SA: Tip ram %.1fmm at %.0fmm/s..." % (push_length, push_speed))
            self._extrude_mm(push_length, int(push_speed * 60))

        # ---- sever -------------------------------------------------------
        # Everything from here is measured as distance of the tip back from the
        # nozzle, so the ram has to be paid back before any of it counts.
        to_cooling = pushed + cooling_pos
        # The sever may run PAST the cooling zone and come back to it: a
        # stretchy material can need a longer fast pull to break its string.
        # The cap keeps the tip below the toolhead sensor, which stays
        # triggered, and so far below the gear nip.
        sever_cap = pushed + max(
            0.0, owner.th_toolhead_to_nozzle(path) - self.SEVER_SENSOR_MARGIN)
        sever     = min(sever_dist, max(to_cooling, sever_cap))
        if sever < sever_dist:
            gcmd.respond_info(
                "SA: Sever capped at %.1fmm (asked %.1fmm) — %.0fmm short of "
                "T%d's toolhead sensor." % (sever, sever_dist,
                                           self.SEVER_SENSOR_MARGIN, path))
        gcmd.respond_info(
            "SA: Sever %.1fmm at %.0fmm/s (break the melt)..." % (sever, sever_speed))
        self._extrude_mm(-sever, int(sever_speed * 60))

        # ---- ease back to the cooling zone -------------------------------
        # Ramped 1.0 / 0.5 / 0.3 over 70 / 20 / 10 percent of what is left, the
        # same taper Happy Hare uses: the tip is still soft here and pulling at
        # one flat speed is what stretches the neck.
        remaining = to_cooling - sever
        if remaining < 0:
            # Pulled past the cooling zone: back down to it, gently -- the
            # point is to stop short of the melt, not to re-wet the tip.
            gcmd.respond_info(
                "SA: Back down %.1fmm to the cooling zone at %.0fmm/s..."
                % (-remaining, ease_speed))
            self._extrude_mm(-remaining, max(1, int(ease_speed * 60)))
        elif remaining > 0:
            gcmd.respond_info(
                "SA: Ease %.1fmm to cooling zone at %.0f/%.0f/%.0f mm/s..."
                % (remaining, ease_speed, ease_speed * 0.5, ease_speed * 0.3))
            for fraction, scale in ((0.7, 1.0), (0.2, 0.5), (0.1, 0.3)):
                seg = remaining * fraction
                if seg > 0:
                    self._extrude_mm(-seg, max(1, int(ease_speed * scale * 60)))

        # ---- cooling moves -----------------------------------------------
        # In and out on the spot, accelerating as the plastic stiffens. Speed
        # steps across every half-move, so a 4-move run has 8 steps.
        if cooling_moves > 0 and cooling_len > 0:
            steps = max(1, 2 * cooling_moves - 1)
            increment = (cool_speed_out - cool_speed_in) / float(steps)
            gcmd.respond_info(
                "SA: %d cooling moves of %.1fmm, %.0f→%.0f mm/s..."
                % (cooling_moves, cooling_len, cool_speed_in, cool_speed_out))
            speed = cool_speed_in
            for _ in range(cooling_moves):
                self._extrude_mm(cooling_len, max(1, int(speed * 60)))
                speed += increment
                self._extrude_mm(-cooling_len, max(1, int(speed * 60)))
                speed += increment

        # ---- skinny dip (optional) --------------------------------------
        # Back toward the melt for a moment, then out fast: the heat takes
        # the string off a stretchy plastic while the tip itself barely
        # touches the melt. Off unless tip_form_dip_len (or DIP=) asks for
        # it. Never deeper than 5mm short of the nozzle tip.
        if dip_len > 0:
            dip = min(dip_len, max(0.0, cooling_pos - 5.0))
            gcmd.respond_info(
                "SA: Skinny dip %.1fmm toward the melt at %.0fmm/s%s, out at "
                "%.0fmm/s..."
                % (dip, dip_speed,
                   (", %.1fs in it" % dip_pause) if dip_pause > 0 else "",
                   sever_speed))
            self._extrude_mm(dip, max(1, int(dip_speed * 60)))
            if dip_pause > 0:
                owner.reactor.pause(owner.reactor.monotonic() + dip_pause)
            self._extrude_mm(-dip, max(1, int(sever_speed * 60)))

        self._clear_past_gears(gcmd, path, cooling_pos, ease_speed, dwell)

    def _hold_temp_for_forming(self, gcmd, extruder_name, temp, current_temp):
        """Pin the heater at the forming temperature and wait for it.

        The target is always set, not only when the reading sits outside a
        band: a heater that is off and drifting can read in range at the start
        and fall below min_extrude_temp part way through the moves.
        """
        owner = self.owner
        owner.gcode.run_script_from_command(
            "SET_HEATER_TEMPERATURE HEATER=%s TARGET=%.0f" % (extruder_name, temp))

        if current_temp < temp - 5:
            gcmd.respond_info("SA: Heating %s %.0f → %.0f°C for tip forming..."
                              % (extruder_name, current_temp, temp))
            owner.gcode.run_script_from_command(
                "TEMPERATURE_WAIT SENSOR=%s MINIMUM=%.0f" % (extruder_name, temp - 2))
        elif current_temp > temp + 5:
            gcmd.respond_info("SA: Cooling %s %.0f → %.0f°C for tip forming..."
                              % (extruder_name, current_temp, temp))
            owner.gcode.run_script_from_command(
                "TEMPERATURE_WAIT SENSOR=%s MAXIMUM=%.0f" % (extruder_name, temp + 5))
        else:
            gcmd.respond_info("SA: %s already at %.0f°C, holding for tip forming."
                              % (extruder_name, current_temp))

    # How far inside the gear nip the tip is left. The extruder can only move
    # filament its gears grip, so stopping short of the nip is what keeps the
    # handover to the synced phase possible at all.
    NIP_MARGIN = 5.0

    # How far short of the toolhead sensor the longest sever stops; SEVER=
    # picks within it.
    SEVER_SENSOR_MARGIN = 10.0

    def _clear_past_gears(self, gcmd, path, cooling_pos, speed, dwell=None):
        """Take the finished tip out of the melt zone -- and STOP while the
        extruder still grips it.

        Despite the name, this move must NOT go past the gears. The extruder
        cannot move filament it no longer grips, so a target past the nip is
        never reached: the gear just chews the freshly formed tip while the
        motor turns.

        Two speeds, because the tip is still soft when it leaves the melt:
        fast to get it out of the heat, then slow the rest of the way so it
        firms up before anything grips it hard. Stopping cold at the fast
        speed is what leaves it bulged past 1.75mm.

        Runs with the extrude guard lifted: this pulls filament outwards rather
        than pushing it into a cold nozzle, and the hotend may already have
        fallen below the forming floor by the time it runs.
        """
        owner = self.owner

        # Where the gears are, measured by SA_CALIBRATE_TOOLHEAD. Falls back to the config
        # nozzle_distance when that path has never been measured -- and then
        # the margin is all that protects the tip, so it stays conservative.
        nip = owner.th_gear_to_nozzle(path)
        target = max(0.0, nip - self.NIP_MARGIN)
        clear = target - cooling_pos
        if clear <= 0:
            gcmd.respond_info(
                "SA: Tip already at %.0fmm, inside the gears at %.0fmm — no "
                "clearing move." % (cooling_pos, nip))
            return

        # Out of the heat first, then ease off. The melt zone ends around the
        # toolhead sensor, so that is the natural place to change gear.
        hot_end = owner.th_toolhead_to_nozzle(path)
        fast = max(0.0, min(clear, hot_end - cooling_pos))
        slow = clear - fast
        slow_speed = max(1.0, min(speed, owner.tip_form_cool_speed_out))

        gcmd.respond_info(
            "SA: Clearing to %.0fmm — %.1fmm at %.0fmm/s out of the melt, then "
            "%.1fmm at %.0fmm/s to cool. Stops %.0fmm short of the gears at "
            "%.0fmm so the extruder keeps its grip."
            % (target, fast, speed, slow, slow_speed, self.NIP_MARGIN, nip))

        enc = owner._encoder(path)
        enc.set_direction(forward=False)
        enc.reset_distance()
        token = self._allow_cold_extrude(path, 0.0)
        try:
            if fast > 0:
                self._extrude_mm(-fast, max(1, int(speed * 60)))
            if slow > 0:
                self._extrude_mm(-slow, max(1, int(slow_speed * 60)))
        finally:
            self._restore_extrude_floor(token)

        # Let it firm up before anything drags it through the nip. The clear
        # move ends SHORT of the nip, so nothing squeezes it here; the retract
        # that follows pulls it through, and the very tip may still be soft.
        # DWELL= overrides tip_form_dwell, which is only the fallback.
        if dwell is None:
            dwell = owner.tip_form_dwell
        dwell = float(dwell)
        if dwell > 0:
            gcmd.respond_info(
                "SA: Holding %.1fs short of the gears to let the tip firm up "
                "before the retract pulls it through." % dwell)
            owner.reactor.pause(owner.reactor.monotonic() + dwell)

        # Measured, not assumed: a shortfall means the gears are not gripping.
        moved = abs(enc.get_distance())
        pct = (100.0 * moved / clear) if clear > 0 else 0.0
        gcmd.respond_info(
            "SA: Clear move — asked %.1fmm, encoder saw %.1fmm (%.0f%%)."
            % (clear, moved, pct))
        if pct < 80.0:
            gcmd.respond_info(
                "SA: That is short. The tip should still be inside the gears "
                "here, so a shortfall means it is not gripping — check the "
                "toolhead geometry for this path (SA_CALIBRATE_TOOLHEAD).")


    # ══════════════════════════════════════════════════════════════════════
    # SA_RECOVER — force-feed a remnant out with the roll behind it
    # ══════════════════════════════════════════════════════════════════════

    _RECOVER_PURGE_MAX = 250.0   # hard ceiling on pushing into an obstruction

    # Jam watch. The encoder is locked to its lane and counts whatever moves,
    # so it can answer "is this still going" on every step rather than only in
    # the summary afterwards. Consecutive strikes rather than a single short
    # step, because a step is only a few pulses long, and where it lands
    # between two of them can move the reading 20% on its own. Three in a
    # row is far more than pulse phase can explain.
    _JAM_FRACTION = 0.25
    _JAM_STRIKES  = 3

    # Recovery pushes material of uncertain identity through a hot nozzle, and
    # the only thing that can absorb it is the melt. So the ceiling here is a
    # FLOW rate, not a feed rate, and it is derated because a remnant may be
    # cooked or a different polymer entirely, and a recovery that jams is
    # worse than a slower one.
    _RECOVERY_FLOW_DERATE = 0.75

    def _jam_watch(self, enc, commanded, last, strikes):
        """One step of encoder-gated jam detection.

        Returns (reading, strikes, stalled). `commanded` is what this step
        asked for; `last` is the encoder reading before it.
        """
        now = abs(enc.get_distance())
        if (now - last) < commanded * self._JAM_FRACTION:
            strikes += 1
        else:
            strikes = 0
        return now, strikes, (strikes >= self._JAM_STRIKES)

    def _melt_flow_speed(self, path):
        """Linear mm/s for pushing filament through a hot nozzle. (mm/s, why).

        Used by recovery AND by tip forming's purge. Both push material that
        has to leave through the orifice, so they run at a flow rate, not a
        feed rate.

        `purge_speed` on a filament profile is that product line's rated purge
        rate. Without a profile it falls back to `max_volumetric_flow`, the
        HOTEND's limit rather than the filament's. The log says which one is
        in force.

        `purge_speed` has no declared unit: its values are plausible as
        mm3/s or mm/s. So it is read as mm3/s AND capped at
        `max_volumetric_flow`, which can only ever make this slower. Fix the
        ambiguity by declaring the unit, not by removing the cap.
        """
        owner = self.owner
        hotend = float(owner.max_volumetric_flow)
        flow, src = 0.0, ""
        if owner._has_material_profile(path):
            rated = float(owner.path_purge_speeds[path])
            if rated > 0:
                flow = min(rated, hotend)
                src  = ("%s rated %.1f (as mm3/s), hotend %.1f — using %.1f"
                        % ((owner.path_materials[path] or "profile"),
                           rated, hotend, flow))
        if flow <= 0:
            flow = hotend
            src  = "no filament rating — hotend's %.1fmm3/s" % flow
        mms = (flow / _FILAMENT_AREA) * self._RECOVERY_FLOW_DERATE
        return mms, ("%s, derated %.0f%% -> %.1fmm/s"
                     % (src, (1.0 - self._RECOVERY_FLOW_DERATE) * 100.0, mms))

    # Length of each piece of a watched blast: how far the drive can push
    # against a blockage in the tube before the encoder check catches it.
    WATCHED_BLAST_PIECE = 50.0

    def _watched_blast(self, path, budget, speed):
        """A sensor-stopped blast in pieces, with the encoder checked after
        each one.

        Returns (outcome, fed_mm, seen_last_mm): outcome 'sensor' when the
        extruder sensor stopped it, 'jam' when the filament stopped following
        the drive, 'budget' when it ran out of length. None when the path has
        no sensor endstop, so the caller falls back to polling.
        """
        owner  = self.owner
        motion = owner.motion
        enc    = owner._encoder(path)
        fed, seen = 0.0, 0.0
        while fed < budget - 0.5:
            if owner._extruder_sensor_active(path):
                return 'sensor', fed, seen
            piece  = min(self.WATCHED_BLAST_PIECE, budget - fed)
            before = enc.get_distance()
            res = motion.drive_to_sensor(path, piece, speed)
            if res is None:
                return None
            stopped, moved = res
            fed += moved
            seen = abs(enc.get_distance() - before)
            if stopped:
                return 'sensor', fed, seen
            # Half, not 80%: a normal blast reads ~101% of the drive, so
            # anything near half is the filament not going where it is sent.
            if moved > 5.0 and seen < moved * 0.5:
                return 'jam', fed, seen
        return 'budget', fed, seen

    # Bound on a tail purge beyond the Bowden length: the tube plus the
    # toolhead, with room to spare, never an open-ended feed.
    PURGE_TAIL_MARGIN = 150.0

    def purge_tail(self, gcmd, path):
        """SA_PURGE_TAIL: push what is left of a run-out roll out through the
        nozzle until the extruder sensor clears.

        Once a roll's tail is past the drive gear the old filament can only
        leave through the nozzle, and a load over it would purge the old
        piece, which the upstream encoder cannot see. Stopping as the sensor
        clears leaves the tail in the gears, at a measured point; the next
        load then reads entry + toolhead without the extruder sensor and
        force-clears the column with the new roll (Branch D).

        Operator-started, never automatic: the same rule as docs/RECOVERY.md.
        The extruder sensor, not the encoder, is the referee here -- the
        filament being moved is downstream of the encoder.
        """
        owner = self.owner
        if not owner._extruder_sensor_names[path]:
            raise gcmd.error("SA: Path %d has no extruder sensor, so a tail "
                             "purge cannot know when to stop." % path)
        if not owner._extruder_sensor_active(path):
            gcmd.respond_info(
                "SA: Path %d's extruder sensor is already clear -- no tail "
                "to purge. Load the new roll." % path)
            return
        is_printing = self._is_printing()
        self._park(gcmd, is_printing)
        self._switch_tool(gcmd, path)
        self._heat_for_load(gcmd, path)
        self._move_to_purge_position(gcmd, is_printing)
        limit = float(owner._bowden_lengths[path]) + self.PURGE_TAIL_MARGIN
        f = max(1, int(self._extrude_speed_mmm()))
        step = 10.0
        pushed = 0.0
        gcmd.respond_info(
            "SA: Purging path %d's old filament until the extruder sensor "
            "clears -- up to %.0fmm, %.1fmm/s." % (path, limit, f / 60.))
        owner.gcode.run_script_from_command("M83")
        while owner._extruder_sensor_active(path):
            if pushed >= limit:
                raise gcmd.error(
                    "SA: The extruder sensor still reads filament after "
                    "%.0fmm of purge. Something is held there -- look at "
                    "the toolhead before going on." % pushed)
            self._extrude_mm(step, f)
            owner.gcode.run_script_from_command("M400")
            pushed += step
        owner.path_states[path] = owner.STATE_UNKNOWN
        gcmd.respond_info(
            "SA: Path %d's tail is at the gears, %.0fmm purged. Put the new "
            "roll in and run SA_LOAD TOOL=%d: it pushes the rest out with the "
            "new filament." % (path, pushed, path))
        # The run-out dialog's PURGE TAIL leads here; on the touchscreen the
        # next step needs a button too, or the chain stops at a console line.
        owner.show_dialog(
            "T%d: tail purged" % path,
            ["%.0fmm purged; the old filament's tail is in the gears." % pushed],
            "Put the new roll in T%d's entry, then press LOAD. It pushes the "
            "rest of the old filament out." % path,
            [("LOAD T%d" % path, "SA_LOAD TOOL=%d" % path, "primary")])

    def recover(self, gcmd, path):
        """Push a remnant out of the head using the filament behind it.

        See docs/RECOVERY.md. The short version: the extruder can only move
        filament its gears grip, so once a tail is past them nothing in the
        machine can drive it -- except the next filament, arriving behind it.
        The new roll is the mechanism, not a fallback.

        For the sensor state entry FILAMENT, extruder CLEAR, toolhead
        FILAMENT. That combination cannot happen with continuous filament --
        the toolhead sensor is downstream of the extruder one -- so it means a
        fragment or a long string sitting at the toolhead with the main
        filament withdrawn behind it.

        Never triggered off a sensor edge -- it heats a nozzle and pushes
        material of uncertain identity through it. SA_RECOVER runs it, and
        so does SA_LOAD in this sensor state: asking to load is consent
        enough.

        True when the path ends loaded on all three sensors, False when it
        stopped (the reason already said, the heater off).
        """
        owner = self.owner

        has_entry    = owner._entry_sensor_active(path)
        has_extruder = owner._extruder_sensor_active(path)
        has_toolhead = owner._toolhead_sensor_active(path)

        gcmd.respond_info(
            "SA RECOVER — path %d\n"
            "Sensors — entry:%s extruder:%s toolhead:%s"
            % (path, "Y" if has_entry else "N",
               "Y" if has_extruder else "N",
               "Y" if has_toolhead else "N"))

        if not has_entry:
            raise gcmd.error(
                "SA RECOVER: path %d has nothing at the entry sensor. The "
                "filament behind the remnant IS the mechanism here -- without "
                "a roll to push with there is nothing to recover with. Insert "
                "one first." % path)
        if not (has_extruder or has_toolhead):
            gcmd.respond_info(
                "SA RECOVER: path %d shows nothing at the extruder or toolhead "
                "sensor, so there is no remnant to push out. Nothing to do."
                % path)
            return False

        # Temperature is the one thing this must not guess. RECOVERY.md: too
        # cold jams the head and grinds a flat onto the new filament; too hot
        # only dirties a nozzle that is about to be purged. So the higher of
        # what we know, and an explicit TEMP= when the path has no profile.
        # `path_load_temps` is seeded with the global `load_temperature` for
        # every path at startup, so a non-zero value there is NOT evidence of
        # a profile: ask whether a profile exists.
        temp = gcmd.get_float('TEMP', None)
        prof_temp = 0.0
        if owner._has_material_profile(path):
            try:
                prof_temp = float(owner.path_load_temps[path])
            except Exception:
                prof_temp = 0.0
        # The remnant is most likely the material that was on this path
        # before -- the profile a wipe stashed when that spool came out -- and
        # the new material's temperature may be too cold to move it. The
        # stash is used without asking because it can only RAISE the
        # temperature, and hotter is the direction RECOVERY.md calls safe.
        stash = owner._stashed_profiles.get(path) or {}
        try:
            stash_temp = float(stash.get('load_temp') or 0.0)
        except (TypeError, ValueError):
            stash_temp = 0.0
        known = max(prof_temp, stash_temp)
        if temp is None:
            if known <= 0:
                raise gcmd.error(
                    "SA RECOVER: path %d has no filament profile and no "
                    "cleared one, so nothing here knows what the remnant is. "
                    "Pass TEMP= with the HIGHER of the old and new materials' "
                    "temperatures -- this routine will not pick one for you."
                    % path)
            temp = known
        asked = temp
        temp = max(temp, known)
        why = []
        if prof_temp > 0:
            why.append("%.0f°C for this path's %s" % (
                prof_temp, owner.path_materials[path] or "profile"))
        if stash_temp > 0:
            why.append("%.0f°C for %s, the last profile cleared from it" % (
                stash_temp, owner._profile_label(stash)))
        if asked > known:
            reason = " — as asked, above what the profiles say"
        elif len(why) > 1:
            reason = " — the hotter of " + " and ".join(why)
        elif why:
            reason = " — " + why[0]
        else:
            reason = ""
        gcmd.respond_info(
            "SA RECOVER: heating to %.0f°C%s. Push the remnant out with the "
            "roll behind it, then purge until the color runs clean."
            % (temp, reason))

        if not self._is_homed():
            gcmd.respond_info("SA RECOVER: printer not homed — running G28...")
            owner.gcode.run_script_from_command("G28")
        self._switch_tool(gcmd, path)
        self._ensure_selector(gcmd, path)

        extruder_name = owner._extruder_names[path]
        owner.gcode.run_script_from_command(
            "SET_HEATER_TEMPERATURE HEATER=%s TARGET=%.0f"
            % (extruder_name, temp))

        # ── get the new filament down to the extruder sensor ──────────────
        motion = owner.motion
        enc    = owner._encoder(path)
        if not owner._extruder_sensor_active(path):
            motion.servo_engage()
            if not self._engage_check(gcmd, path):
                # The heater was set above, so turn it back off -- every
                # other early stop here does.
                owner.gcode.run_script_from_command(
                    "SET_HEATER_TEMPERATURE HEATER=%s TARGET=0"
                    % extruder_name)
                gcmd.respond_info(
                    "SA RECOVER: could not confirm grip on path %d — aborted "
                    "before pushing anything; heater off." % path)
                return False
            # NOT _blast_and_approach. Its polled blast is
            # `bowden * 0.98 - encoder`, a distance-to-go only if the filament
            # started parked at the gear. Here the tail is somewhere unknown
            # between the entry and extruder sensors, and a blind blast would
            # drive the tip into the extruder gears. So the sensor is the
            # terminator and the tube length the ceiling.
            if not owner._extruder_sensor_names[path]:
                raise gcmd.error(
                    "SA RECOVER: path %d has no extruder sensor configured. "
                    "This routine feeds to that sensor and will not run "
                    "blind." % path)
            budget = owner._bowden_lengths[path] * 1.10
            step   = owner.feed_step_size
            crept  = 0.0
            # Fast, but watched. One sensor-stopped move is blind between its
            # ends: against a piece wedged in the tube nothing reaches the
            # sensor, and the drive grinds for the whole budget. So pieces of
            # WATCHED_BLAST_PIECE, each stopping on the sensor, with the
            # encoder checked between them. The creep below, at feed_speed,
            # is the fallback.
            blast_speed = owner.blast_speed()
            res = None
            try:
                gcmd.respond_info(
                    "SA RECOVER: blasting at %.0fmm/s in %.0fmm pieces until "
                    "the extruder sensor stops it (%.0fmm at most), checking "
                    "the encoder after each." % (
                        blast_speed, self.WATCHED_BLAST_PIECE, budget))
                res = self._watched_blast(path, budget, blast_speed)
            except Exception as e:
                if owner.printer.is_shutdown():
                    raise
                logging.exception(
                    "Autoloader: sensor-stopped blast failed in SA_RECOVER "
                    "on path %d", path)
                gcmd.respond_info(
                    "SA RECOVER: the sensor-stopped blast failed (%s) — "
                    "creeping instead." % e)
                res = None
            if res:
                outcome, crept, seen = res
                if outcome == 'jam':
                    motion.servo_disengage()
                    gcmd.respond_info(
                        "SA RECOVER: STOPPED — %.0fmm into the blast the "
                        "encoder stopped following the drive (it saw %.1fmm "
                        "of the last piece). Something in the tube is "
                        "blocking it. That is hand work (docs/RECOVERY.md), "
                        "not more pushing." % (crept, seen))
                    owner.gcode.run_script_from_command(
                        "SET_HEATER_TEMPERATURE HEATER=%s TARGET=0"
                        % extruder_name)
                    return False
            if not owner._extruder_sensor_active(path):
                gcmd.respond_info(
                    "SA RECOVER: creeping to the extruder sensor at %.0fmm/s "
                    "(up to %.0fmm)." % (owner.feed_speed, budget - crept))
            last, strikes, stalled = abs(enc.get_distance()), 0, False
            while crept < budget and not owner._extruder_sensor_active(path):
                motion.drive_move(step, speed=owner.feed_speed)
                crept += step
                owner.reactor.pause(
                    owner.reactor.monotonic() + owner.sensor_delay)
                last, strikes, stalled = self._jam_watch(
                    enc, step, last, strikes)
                if stalled:
                    motion.servo_disengage()
                    gcmd.respond_info(
                        "SA RECOVER: STOPPED — the encoder went quiet %.0fmm "
                        "into the creep while the drive kept pushing. That is "
                        "a jam, not a slow feed. Nothing is melted yet, so "
                        "this stops here rather than spending the remaining "
                        "%.0fmm against a blockage." % (crept, budget - crept))
                    owner.gcode.run_script_from_command(
                        "SET_HEATER_TEMPERATURE HEATER=%s TARGET=0"
                        % extruder_name)
                    return False
            if not owner._extruder_sensor_active(path):
                motion.servo_disengage()
                gcmd.respond_info(
                    "SA RECOVER: the new filament never reached the extruder "
                    "sensor on path %d after %.0fmm (encoder saw %.1fmm). It "
                    "may be obstructed by the remnant — that is the case "
                    "docs/RECOVERY.md says needs a cold pull by hand, not more "
                    "pushing." % (path, crept, abs(enc.get_distance())))
                owner.gcode.run_script_from_command(
                    "SET_HEATER_TEMPERATURE HEATER=%s TARGET=0"
                    % extruder_name)
                return False
            gcmd.respond_info(
                "SA RECOVER: at the extruder sensor after %.0fmm driven "
                "(encoder saw %.1fmm)." % (crept, abs(enc.get_distance())))
        else:
            gcmd.respond_info(
                "SA RECOVER: filament already at the extruder sensor.")

        owner.gcode.run_script_from_command(
            "TEMPERATURE_WAIT SENSOR=%s MINIMUM=%.0f" % (extruder_name, temp - 2))
        self._move_to_purge_position(gcmd, False)

        # ── past the gears, and through the nozzle ────────────────────────
        # Everything from here displaces the remnant OUT OF THE NOZZLE, so the
        # limit is the melt rate, not the tube's feed rate. Feeding faster
        # than the melt strips the new filament against a plug it cannot
        # melt through.
        flow_mms, flow_why = self._melt_flow_speed(path)
        gcmd.respond_info("SA RECOVER: melt-rate limit — %s." % flow_why)

        # The toolhead sensor may ALREADY read filament -- that is the remnant,
        # not the new tip -- so a sensor-terminated sync cannot mean here what
        # it normally means. One loop covers both: the sensor terminates it
        # when it starts clear, the measured span does when it does not.
        th_was_on = owner._toolhead_sensor_active(path)
        span = owner.th_sensor_to_toolhead(path)
        if span <= 0:
            span = owner.th_toolhead_to_nozzle(path)
        span += 20.0
        if th_was_on:
            gcmd.respond_info(
                "SA RECOVER: the toolhead sensor already reads filament, which "
                "is the remnant rather than the new tip — so this feeds %.0fmm "
                "by distance instead of waiting for a sensor that is already "
                "on." % span)
        else:
            gcmd.respond_info(
                "SA RECOVER: feeding to the toolhead sensor (up to %.0fmm)."
                % span)

        # SYNC=0 starts the drive move immediately rather than queueing it
        # behind the extruder, so both run the same distance at the same speed
        # at the same time. Driving one without the other buckles filament in
        # the tube.
        dn      = owner._drv_name()
        sync_f  = int(flow_mms * 60)
        step    = owner.feed_step_size
        enc.set_direction(forward=True)
        enc.reset_distance()
        owner.gcode.run_script_from_command("M83")
        motion._cancel_timeout(dn)
        owner.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s ENABLE=1" % dn)
        fed, last, strikes, stalled, arrived = 0.0, 0.0, 0, False, False
        try:
            while fed < span:
                motion.note_drive_speed(flow_mms, step)
                owner.gcode.run_script_from_command(
                    "MANUAL_STEPPER STEPPER=%s SET_POSITION=0 MOVE=%.2f "
                    "SPEED=%.1f SYNC=0"
                    % (dn, motion._drv_sign() * step, flow_mms))
                owner.gcode.run_script_from_command(
                    "G1 E%.2f F%d" % (step, sync_f))
                owner.gcode.run_script_from_command("M400")
                fed += step
                last, strikes, stalled = self._jam_watch(
                    enc, step, last, strikes)
                if stalled:
                    break
                if not th_was_on and owner._toolhead_sensor_active(path):
                    arrived = True
                    break
        finally:
            motion._arm_timeout(dn)
            motion.servo_disengage()

        moved = abs(enc.get_distance())
        pct   = (100.0 * moved / fed) if fed > 0 else 0.0
        gcmd.respond_info(
            "SA RECOVER: fed %.0fmm at %.1fmm/s, encoder saw %.1fmm (%.0f%%)."
            % (fed, flow_mms, moved, pct))

        if stalled:
            gcmd.respond_info(
                "SA RECOVER: STOPPED — the encoder went quiet while the drive "
                "and extruder kept pushing. The new filament is not moving, so "
                "the remnant is not passing. docs/RECOVERY.md: a remnant that "
                "will not pass is a cold pull by hand, not more pushing. "
                "Path %d left 'unknown'; heater off." % path)
            owner.path_states[path] = 'unknown'
            owner.gcode.run_script_from_command(
                "SET_HEATER_TEMPERATURE HEATER=%s TARGET=0" % extruder_name)
            return False
        if not th_was_on and not arrived:
            gcmd.respond_info(
                "SA RECOVER: the new filament did not reach the toolhead "
                "sensor on path %d after %.0fmm — aborted; heater off."
                % (path, fed))
            owner.path_states[path] = 'unknown'
            owner.gcode.run_script_from_command(
                "SET_HEATER_TEMPERATURE HEATER=%s TARGET=0" % extruder_name)
            return False

        # ── purge the column out ──────────────────────────────────────────
        # gear nip to melt is what has to be displaced for the old material to
        # be gone, plus the normal prime margin. Bounded, because pushing into
        # a blockage is the one thing here that can make matters worse.
        column = owner.th_gear_to_nozzle(path) + owner.purge_length
        column = min(column, self._RECOVER_PURGE_MAX)
        f = int(flow_mms * 60)
        gcmd.respond_info(
            "SA RECOVER: purging %.0fmm at %.1fmm/s — the gear-to-melt column "
            "plus prime. Watch the nozzle: the old color should give way to "
            "the new." % (column, flow_mms))
        owner.gcode.run_script_from_command("M83")
        self._extrude_mm(column, f)

        # ── did it work? sensors, not hope ────────────────────────────────
        ok = (owner._entry_sensor_active(path)
              and owner._extruder_sensor_active(path)
              and owner._toolhead_sensor_active(path))
        if ok:
            owner.path_states[path] = 'loaded'
            gcmd.respond_info(
                "SA RECOVER: path %d reads loaded on all three sensors. If the "
                "purge ran clean, the remnant is gone — purge more with "
                "SA_FORM_TIP-style overrides or a manual G1 E if color is "
                "still changing." % path)
        else:
            owner.path_states[path] = 'unknown'
            gcmd.respond_info(
                "SA RECOVER: path %d does NOT read loaded on all three sensors "
                "afterwards (entry:%s extruder:%s toolhead:%s). The remnant "
                "may still be in there. Do not keep pushing — docs/RECOVERY.md "
                "says a remnant that will not pass is a cold pull by hand. "
                "Heater off."
                % (path,
                   "Y" if owner._entry_sensor_active(path) else "N",
                   "Y" if owner._extruder_sensor_active(path) else "N",
                   "Y" if owner._toolhead_sensor_active(path) else "N"))
            owner.gcode.run_script_from_command(
                "SET_HEATER_TEMPERATURE HEATER=%s TARGET=0" % extruder_name)
        return ok

    def _find_at_extruder_sensor(self, gcmd, path):
        """Feed forward until the extruder sensor stops the drive, and say how
        far that was -- which is where the filament had been. True when it
        stopped on the sensor. Never past it: the sensor is an endstop here."""
        owner  = self.owner
        motion = owner.motion
        speed  = owner.blast_speed()
        bowden = owner._bowden_lengths[path]
        cap    = bowden * 1.10
        gcmd.respond_info(
            "SA: Path %d's position is unknown — finding it: feeding to the "
            "extruder sensor (it stops the drive), then a normal unload from "
            "there." % path)
        motion.servo_engage()
        enc = owner._encoder(path)
        enc.set_direction(forward=True)
        enc.reset_distance()
        try:
            res = motion.drive_to_sensor(path, cap, speed)
        except Exception as e:
            if owner.printer.is_shutdown():
                raise
            logging.exception(
                "Autoloader: finding path %d at the sensor failed", path)
            gcmd.respond_info(
                "SA: WARNING — could not feed to the sensor (%s)." % e)
            return False
        if not res or not (res[0] or owner._extruder_sensor_active(path)):
            gcmd.respond_info(
                "SA: The extruder sensor did not trigger within %.0fmm "
                "(encoder %.1fmm)." % (cap, enc.get_distance()))
            return False
        fed = res[1]
        gcmd.respond_info(
            "SA: Found — at the extruder sensor after %.1fmm (encoder %.1fmm), "
            "so the tip was about %.0fmm short of it. Bowden %.1fmm."
            % (fed, enc.get_distance(), fed, bowden))
        return True

    def _zero_at_extruder_sensor(self, gcmd, path):
        """Bring the tip forward onto the extruder sensor -- the known point the
        blast back is measured from. A sensor-stopped move where the path has
        one; 5mm polled steps otherwise. Returns True when the sensor
        confirmed it."""
        owner  = self.owner
        motion = owner.motion
        enc = owner._encoder(path)
        enc.set_direction(forward=True)
        enc.reset_distance()
        endstops = getattr(owner, '_ext_endstops', None) or []
        if path < len(endstops) and endstops[path] is not None:
            try:
                res = motion.drive_to_sensor(path, owner.sensor_retry_dist * 3,
                                             owner.feed_speed)
            except Exception as e:
                if owner.printer.is_shutdown():
                    raise
                logging.exception("Autoloader: sensor zero failed on path %d", path)
                res = None
                gcmd.respond_info(
                    "SA: WARNING — the sensor-stopped zero failed (%s); "
                    "zeroing in steps." % e)
            if res and (res[0] or owner._extruder_sensor_active(path)):
                gcmd.respond_info(
                    "SA: Zero confirmed — %.1fmm forward to sensor." % res[1])
                return True
            enc.reset_distance()
        # Polled fallback: push forward 5mm at a time until the sensor
        # re-triggers, so the blast back is still measured from a known point.
        gcmd.respond_info("SA: Zeroing — pushing forward to extruder sensor...")
        zeroed   = False
        max_zero = owner.sensor_retry_dist * 3   # 60mm at the default
        # Bounded on what the DRIVE was told, not only on what the encoder
        # saw: with the filament stuck the encoder never counts, and the
        # drive would grind the same spot indefinitely.
        pushed   = 0.0
        quiet    = 0
        while pushed < max_zero and abs(enc.get_distance()) < max_zero:
            before = enc.get_distance()
            motion.drive_move(5.0, speed=owner.tip_form_slow_speed)
            pushed += 5.0
            owner.reactor.pause(owner.reactor.monotonic() + owner.sensor_delay)
            if owner._extruder_sensor_active(path):
                zeroed = True
                gcmd.respond_info(
                    "SA: Zero confirmed — %.1fmm forward to sensor."
                    % abs(enc.get_distance()))
                break
            quiet = quiet + 1 if abs(enc.get_distance() - before) < 1.0 else 0
            if quiet >= 2:
                gcmd.respond_info(
                    "SA: WARNING — the filament is not moving on path %d "
                    "(encoder %.1fmm of %.0fmm pushed). Stopped pushing."
                    % (path, abs(enc.get_distance()), pushed))
                break
        if not zeroed:
            gcmd.respond_info(
                "SA: WARNING — extruder sensor did not re-trigger after %.0fmm "
                "forward. Proceeding with bowden_length as estimate." % max_zero)
        return zeroed

    def _blast_back_and_park(self, gcmd, path, is_printing, enc):
        """From the extruder sensor (tip at it): blast back 95% of
        the Bowden, park precisely at the encoder, and finish the unload --
        state, LEDs, and the resume or the what-next prompt.

        Branch A's ending, shared with an unload from 'unknown', which first
        feeds forward to the extruder sensor so it starts from the same
        known point."""
        owner  = self.owner
        motion = owner.motion
        # ── Fast bowden blast — pull filament 95% of bowden length ──────────
        # One fast continuous drive move brings the tip to just inside the
        # drive gear area. The entry sensor is on the roll side of the drive
        # gears, so the filament would leave the gears before the entry
        # sensor ever clears: park here and let the user remove the
        # filament. blast_speed() is already the safe figure, as in the load.
        blast_spd   = owner.blast_speed()
        bowden      = owner._bowden_lengths[path]
        blast_dist  = bowden * 0.95
        gcmd.respond_info(
            "SA: Blast retract %.0fmm at %.0fmm/s "
            "(95%% of bowden %.0fmm)..."
            % (blast_dist, blast_spd, bowden))
        enc.reset_distance()
        motion.drive_move(-blast_dist, speed=blast_spd)

        # Park precisely at drive gear encoder (servo still engaged)
        gcmd.respond_info("SA: Positioning filament precisely at drive gear...")
        parked = self._park_filament_at_encoder(gcmd, path, from_load=False)

        motion.servo_disengage()
        motion.save_position()
        if parked:
            owner.path_states[path] = 'partial'
            gcmd.respond_info(
                "SA: Filament parked at drive gear — path %d. "
                "Pull from roll end to remove." % path)
            self._warn_left_behind(gcmd, path)
        else:
            # `partial` is what the next load trusts as "at the datum" and
            # blasts from, so it is only written when the park confirmed
            # the position. Unknown makes the next load park first.
            owner.path_states[path] = 'unknown'
            gcmd.respond_info(
                "SA: Unload finished but path %d is NOT parked at a known "
                "position — see above. The next load will park it first."
                % path)

        # Toolhead is empty — force LEDs to UNLOADED (dim white logo,
        # nozzle off). The profile itself stays: the filament is still at
        # the entry sensor, and the printer wipes a profile only once the
        # entry reads empty.
        owner.gcode.run_script_from_command(
            "_SA_LED_UNLOADED TOOL=%d" % path)

        if getattr(owner, '_suppress_unload_prompt', False):
            # Part of a recovery: whatever called it decides what is next.
            return
        if is_printing:
            gcmd.respond_info("SA: Resuming print...")
            owner.gcode.run_script_from_command("RESUME")
        else:
            owner._cal_state = 'unload_done'
            owner._cal_data  = {'path': path, 'is_printing': is_printing}
            self._prompt_unload_park(gcmd, path)

    def _unload_parked(self, gcmd, path):
        """An unload of a path already parked: check the park, pull nothing.

        The tip is encoder_to_gear_distance less park_offset past the drive
        gear, 15mm as shipped, so any retract takes it off the gear, and
        nothing can feed it back. The load after it found no grip. Parking
        again feeds forward first, so the tip stays in reach, and if 'partial'
        was wrong it still ends at the gate.
        """
        owner = self.owner
        gcmd.respond_info(
            "SA: Path %d is already unloaded — checking that its filament is "
            "parked at the gate." % path)
        if self._park_filament_inner(gcmd, path):
            owner.show_dialog(
                "T%d is already unloaded" % path,
                ["T%d's filament is parked at the gate, ready to load." % path],
                "T%d's filament is parked at the gate. To take it out, pull "
                "it from the roll end." % path)
        else:
            owner.show_dialog(
                "T%d: filament not gripped" % path,
                ["T%d's filament is not in the drive gear, so it is not "
                 "parked." % path],
                "Pull T%d's filament out, then push it back in until it "
                "stops. It parks itself." % path)

    def _do_unload_inner(self, gcmd, path):
        """Full filament unload sequence for *path*.

        Sensor state determines what's done:
          toolhead active       → form tip, pull past extruder sensor, blast back, park
          entry + extruder only → wiggle verify, pull clear, blast back, park
          entry only            → already parked: check the park, pull nothing.
                                  Otherwise a stepped retract, then park (from
                                  'unknown', find the tip at the extruder
                                  sensor first)
          empty                 → nothing to do
        """
        owner  = self.owner
        motion = owner.motion

        gcmd.respond_info("SA: === UNLOAD path %d ===" % path)
        self._worklight(path)

        # ── Sensor state ──────────────────────────────────────────────────────
        has_entry    = owner._entry_sensor_active(path)
        has_extruder = owner._extruder_sensor_active(path)
        has_toolhead = owner._toolhead_sensor_active(path)
        pulled_free  = False   # set when Branch B's pull-out ran out freely

        gcmd.respond_info("SA: Sensors — entry:%s extruder:%s toolhead:%s" % (
            "Y" if has_entry else "N",
            "Y" if has_extruder else "N",
            "Y" if has_toolhead else "N"))

        has_extruder, has_toolhead = self._unseen_sensors(
            gcmd, path, has_extruder, has_toolhead)

        if not has_entry and not has_extruder and not has_toolhead:
            gcmd.respond_info("SA: Path %d appears empty — nothing to unload." % path)
            owner.path_states[path] = 'empty'
            return

        if (owner.path_states[path] == 'partial' and has_entry
                and not has_extruder and not has_toolhead):
            self._unload_parked(gcmd, path)
            return

        # ── Pre-flight ────────────────────────────────────────────────────────
        if not self._is_homed():
            gcmd.respond_info("SA: Printer not homed — running G28...")
            self.owner.gcode.run_script_from_command("G28")
            self.owner.gcode.run_script_from_command("M400")

        is_printing = self._is_printing()
        gcmd.respond_info("SA: Print state: %s." % ("PRINTING" if is_printing else "idle"))
        self._park(gcmd, is_printing)
        self._switch_tool(gcmd, path)
        self._ensure_selector(gcmd, path)

        extruder_name = owner._extruder_names[path]

        # ══════════════════════════════════════════════════════════════════════
        # Branch A: TOOLHEAD ACTIVE — filament at/near nozzle
        # Tip form → pull past extruder sensor → zero → blast back → park
        # ══════════════════════════════════════════════════════════════════════
        if has_toolhead:
            self.form_tip(gcmd, path, is_printing)

            # Out of the nozzle, not yet parked. The park below decides
            # between 'partial' and 'unknown'; an error return before it
            # leaves the honest answer.
            owner.path_states[path] = 'unknown'

            # Heater off — tip is past the heatbreak, safe to cool now
            gcmd.respond_info("SA: Heater off — filament clear of melt zone.")
            owner.gcode.run_script_from_command(
                "SET_HEATER_TEMPERATURE HEATER=%s TARGET=0" % extruder_name)

            # Engage the drive servo. The tip is still inside the extruder
            # gears, so the pull-out below runs both until its sensor clears.
            motion.servo_engage()

            enc = owner._encoder(path)
            enc.set_direction(forward=False)
            enc.reset_distance()

            # Out of the extruder, then onto the sensor, then the blast back.
            # The pull is SA_TIP_CYCLE's, at feed_speed; the zero is a
            # sensor-stopped move where the path has one.
            has_ext_sensor = bool(owner._extruder_sensor_names[path])
            if has_ext_sensor:
                if owner._extruder_sensor_active(path):
                    if self._retract_past_extruder_sensor(gcmd, path, 0.0) is None:
                        motion.servo_disengage()
                        gcmd.respond_info(
                            "SA: Clear the jam near extruder_sensor_%d by hand, "
                            "then re-run SA_UNLOAD TOOL=%d." % (path, path))
                        owner.clear_cal_state()
                        return
                else:
                    gcmd.respond_info("SA: Extruder sensor already clear.")
                self._zero_at_extruder_sensor(gcmd, path)

            self._blast_back_and_park(gcmd, path, is_printing, enc)
            return  # Branch A complete — do not fall through to entry-sensor loop

        # ══════════════════════════════════════════════════════════════════════
        # Branch B: ENTRY + EXTRUDER — filament at gears, not at nozzle
        # Wiggle verify, then Branch A's ending; stepped retract as fallback
        # ══════════════════════════════════════════════════════════════════════
        elif has_entry and has_extruder and not has_toolhead:
            gcmd.respond_info(
                "SA: Filament at extruder gears — wiggle verifying...")
            motion.servo_engage()

            if not self._wiggle_check_encoder(gcmd, path):
                gcmd.respond_info(
                    "SA: ERROR — no encoder motion on path %d. "
                    "Filament may be broken." % path)
                motion.servo_disengage()
                return

            # Same ending as Branch A: out of the extruder, onto the sensor,
            # one blast back, the precise park -- much faster than the
            # stepped retract below, which stays for when the pull-out cannot
            # clear the sensor.
            gcmd.respond_info(
                "SA: Filament confirmed — out of the extruder, then one blast "
                "back to the gate.")
            if self._retract_past_extruder_sensor(gcmd, path, 0.0) is not None:
                self._zero_at_extruder_sensor(gcmd, path)
                self._blast_back_and_park(gcmd, path, is_printing,
                                          owner._encoder(path))
                return
            # The pull-out ran out with the sensor still reading. If the
            # encoder says the filament came back freely, the sensor is held
            # by something else (a broken-off tip) and can no longer say
            # where the tip is. Then the stepped retract must not assume "a
            # Bowden from the extruder", or the tip passing the encoder early
            # reads as a jam.
            pulled_free = abs(owner._encoder(path).get_distance()) >= 60.0
            gcmd.respond_info(
                "SA: Falling back to the stepped retract to the entry sensor%s..."
                % (" -- the filament came back freely, so the sensor is held "
                   "by something else and the end is found by the encoder"
                   if pulled_free else ""))

        # ══════════════════════════════════════════════════════════════════════
        # Branch C: ENTRY ONLY — filament in bowden
        # ══════════════════════════════════════════════════════════════════════
        elif has_entry and not has_extruder and not has_toolhead:
            # Position lost: find it first. Feeding forward on the sensor
            # endstop lands the tip at the one point a normal unload starts
            # its blast from, so the fast 95% blast and the precise park
            # follow, instead of a step-at-a-time crawl down the whole tube
            # waiting for the encoder to go quiet, which stays as the
            # fallback.
            endstops = getattr(owner, '_ext_endstops', None) or []
            if (owner.path_states[path] == 'unknown'
                    and path < len(endstops) and endstops[path] is not None):
                if self._find_at_extruder_sensor(gcmd, path):
                    enc = owner._encoder(path)
                    enc.set_direction(forward=False)
                    self._blast_back_and_park(gcmd, path, is_printing, enc)
                    return
                gcmd.respond_info(
                    "SA: Could not find path %d at the extruder sensor — "
                    "retracting from wherever it is instead." % path)
            gcmd.respond_info(
                "SA: Filament in bowden only — retracting to entry sensor...")
            motion.servo_engage()

        # ── Drive retract until entry sensor clears ───────────────────────────
        enc = owner._encoder(path)
        enc.set_direction(forward=False)
        enc.reset_distance()
        retracted = 0.0
        limit     = owner._bowden_lengths[path] + 100.0
        no_motion = 0

        # Branch B arrives here with the tip still IN the extruder gears, and
        # they grip it, so a drive-only retract pulls against a closed vice.
        # The extruder runs with the drive for as long as its sensor still
        # reads filament, and stops the moment it clears -- past the gears
        # there is nothing left to sync with.
        #
        # Branch C arrives with the filament already clear of the gears, so it
        # never enters the synced case at all.
        #
        # No heating. The tip is at the gears, not in the melt, which is one
        # of the two cases _allow_cold_extrude exists for.
        dn   = owner._drv_name()
        cold = None
        if owner._extruder_sensor_active(path):
            # Say it, or the log cannot tell a synced retract from a plain one.
            gcmd.respond_info(
                "SA: Filament still in the extruder — syncing drive and "
                "extruder until its sensor clears (path %d)." % path)
            cold = self._allow_cold_extrude(path)
            owner.gcode.run_script_from_command("M83")
            motion._cancel_timeout(dn)
            owner.gcode.run_script_from_command(
                "MANUAL_STEPPER STEPPER=%s ENABLE=1" % dn)

        # Once the extruder lets go there is nothing gripping the filament and
        # nothing to sync with, so stepping feed_step_size at a time down the
        # whole tube is slow. Take it in long runs instead, and return to
        # small steps for the last stretch so the entry sensor is found
        # accurately. Capped rather than one blind run to the end, so a jam
        # costs one step and not the whole tube.
        tail = 150.0
        fast = 300.0
        # Where the tip starts decides whether "a Bowden back" means anything.
        # From the extruder (Branches A and B) the tip reaches the encoder
        # about bowden_length back, so long runs are safe until the last
        # stretch. From Branch C -- entry sensor only -- it can be ANYWHERE in
        # the tube (a failed or interrupted load, SA_TIP_CYCLE's pull-back),
        # and the encoder going quiet early would read as a jam while the
        # drive pulls the tip past the gear's reach. So from an unknown start
        # every step is short, and quiet after real motion is the end of the
        # retract. A snag that looks the same is caught by the park after.
        unknown_start = (not has_extruder and not has_toolhead) or pulled_free
        # Long runs have to be EARNED. The no-motion check is three strikes,
        # so a 300mm strike would make a blind drive (filament upstream of
        # the encoder) cost 900mm instead of 30. Stay at feed_step_size until
        # the encoder has actually shown motion once, then escalate.
        proved = False
        quiet_past = 0   # sub-pulse steps seen after the tip cleared the encoder

        try:
            while owner._entry_sensor_active(path) and retracted < limit:
                syncing = (cold is not None
                           and owner._extruder_sensor_active(path))
                if syncing or not proved or unknown_start:
                    step = owner.feed_step_size
                else:
                    remaining = owner._bowden_lengths[path] - retracted - tail
                    step = max(owner.feed_step_size, min(remaining, fast))
                    if step > owner.feed_step_size:
                        gcmd.respond_info(
                            "SA: %.0fmm back, nothing gripping — running "
                            "%.0fmm." % (retracted, step))

                prev = abs(enc.get_distance())
                if syncing:
                    # SYNC=0 starts the drive without waiting on the extruder
                    # queue; the G1 E queues right behind so both run together
                    # over the same distance. _drv_sign(): the direction flip
                    # is applied per move, not baked into the stepper config,
                    # so a raw MANUAL_STEPPER must apply it.
                    motion.note_drive_speed(owner.feed_speed, owner.feed_step_size)
                    owner.gcode.run_script_from_command(
                        "MANUAL_STEPPER STEPPER=%s SET_POSITION=0 MOVE=%.3f "
                        "SPEED=%.1f SYNC=0"
                        % (dn, motion._drv_sign() * -owner.feed_step_size,
                           owner.feed_speed))
                    owner.gcode.run_script_from_command(
                        "G1 E-%.2f F%d"
                        % (owner.feed_step_size, int(owner.feed_speed * 60.0)))
                    owner.gcode.run_script_from_command("M400")
                else:
                    motion.drive_move(-step)
                owner.reactor.pause(owner.reactor.monotonic() + owner.sensor_delay)
                moved = abs(enc.get_distance()) - prev
                retracted += owner.feed_step_size if syncing else step

                # The encoder only counts while filament is ON it. Once the tip
                # has retreated past it -- roughly a bowden length back, since
                # it sits encoder_to_gear_distance from the gear -- it goes
                # blind, and a blind encoder is not a lost grip.
                was_proved = proved
                if moved >= step * 0.2:
                    proved = True
                if (retracted > owner._bowden_lengths[path]
                        or (unknown_start and was_proved)):
                    no_motion = 0
                    # The tip is past the encoder now, which is the whole point
                    # of this retract. Stop: going on only moves it further
                    # from the drive gear, beyond the park's search.
                    if moved < step * 0.2:
                        quiet_past += 1
                        if quiet_past >= 2:
                            gcmd.respond_info(
                                "SA: Tip is past the encoder after %.0fmm — "
                                "stopping here so it stays within the drive "
                                "gear's reach (path %d)." % (retracted, path))
                            break
                    else:
                        quiet_past = 0
                elif moved < step * 0.2:
                    no_motion += 1
                    if no_motion >= 3:
                        total = abs(enc.get_distance())
                        # EXACTLY zero is a different fault from "stopped".
                        # A jam has filament ON the encoder and then stopping,
                        # so it always leaves a reading. Nothing at all means
                        # the tip is upstream of the encoder, or the drive has
                        # no grip. Either way this retract has now pulled it
                        # off the gear, so 'partial' would be a guess a load
                        # acts on: the park says which.
                        if total <= 0.0:
                            gcmd.respond_info(
                                "SA: Path %d — the encoder never saw filament "
                                "at all in %.0fmm, so there is nothing in the "
                                "tube to pull. Trying to park it."
                                % (path, retracted))
                            motion.servo_disengage()
                            owner.path_states[path] = 'unknown'
                            self._park_filament_inner(gcmd, path)
                            return
                        gcmd.respond_info(
                            "SA: ERROR — encoder stopped after %.1fmm on path %d "
                            "(%.0fmm driven). Drive gear lost grip or filament "
                            "jammed." % (total, path, retracted))
                        motion.servo_disengage()
                        owner.path_states[path] = 'unknown'
                        return
                else:
                    no_motion = 0
        finally:
            # Restore on every exit, including the error returns above: the
            # floor is global to that heater and leaving it lowered would let
            # a later cold extrude through silently.
            self._restore_extrude_floor(cold)

        # The entry sensor sits on the ROLL side of the drive gears, so with a
        # spool still attached it cannot clear -- the filament exits the gears
        # long before the tail reaches it. As in Branch A, park at the
        # encoder and ask the operator to pull; this is not a jam.
        if owner._entry_sensor_active(path):
            gcmd.respond_info(
                "SA: Retracted %.0fmm on path %d — the filament is clear of "
                "the gears. The entry sensor is on the roll side and stays "
                "triggered until the spool is pulled, so this is the end of "
                "the retract, not a fault." % (retracted, path))
            owner.path_states[path] = 'partial'
            parked = False
            try:
                parked = bool(self._park_filament_at_encoder(gcmd, path))
            except Exception:
                logging.exception(
                    "Autoloader: could not park path %d after retract", path)
            motion.servo_disengage()
            motion.save_position()
            if parked:
                gcmd.respond_info(
                    "SA: Filament parked at drive gear — path %d. "
                    "Pull from roll end to remove." % path)
                self._warn_left_behind(gcmd, path)
            else:
                # Never say "parked" after the park reported failure: the
                # operator reads the last line.
                owner.path_states[path] = 'unknown'
                gcmd.respond_info(
                    "SA: Path %d retracted but NOT parked — see the reason "
                    "above. The filament is out of the toolhead either way; "
                    "push it in until it stops and run SA_PARK TOOL=%d."
                    % (path, path))
            return

        motion.servo_disengage()
        owner.path_states[path] = 'empty'
        motion.save_position()
        gcmd.respond_info(
            "SA: Drive retract complete — path %d (%.1fmm retracted)."
            % (path, abs(enc.get_distance())))

        # Path is empty — force LEDs to UNLOADED. Same rationale as the
        # Branch A path above.
        owner.gcode.run_script_from_command(
            "_SA_LED_UNLOADED TOOL=%d" % path)

        if getattr(owner, '_suppress_unload_prompt', False):
            # Part of a recovery: whatever called it decides what is next.
            return
        if is_printing:
            gcmd.respond_info("SA: Resuming print...")
            owner.gcode.run_script_from_command("RESUME")
        else:
            owner._cal_state = 'unload_done'
            owner._cal_data  = {'path': path, 'is_printing': is_printing}
            self._prompt_unload_park(gcmd, path)
