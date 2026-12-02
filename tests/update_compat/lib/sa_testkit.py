# sa_testkit.py -- TEST ENVIRONMENT ONLY. Never installed on a printer.
#
# Klipper's file-output mode (`klippy.py -o ... -d dict`) runs the whole host
# against MCU dictionaries instead of boards: every move is planned, step-
# compressed and encoded, but nothing answers. Queries get zero-filled
# responses, homing moves "hit" at their end time, and no temperature or
# button report ever arrives. That is a good simulator for host-side code and
# a blind one for anything that waits on hardware. This extra supplies the
# few hardware answers the autoloader's code paths need, and nothing else:
#
#   endstop model   the selector endstop reads TRIGGERED while the selector
#                   stands within 0.5mm of zero, which is where homing puts
#                   it: a homing move here always "hits" at its end, and
#                   SA_HOME then sets that spot to 0. Backing off clears it.
#                   So SA_HOME can prove itself and the sweep can back off.
#   heaters         every heater reads its target (ambient 25C when off), so
#                   a heat-and-wait finishes instead of hanging forever
#   sensors         SA_TESTKIT_SENSOR flips a filament_switch_sensor
#   docked tools    every tool probe but T0's reads TRIGGERED (pressed by its
#                   dock), so klipper-toolchanger detects T0 as mounted. With
#                   every probe open it detects nothing, and then QUERY_ENDSTOPS
#                   -- which the autoloader reads the selector endstop through
#                   -- fails with "no active tool probe".
#
# and three checks that need Python rather than G-code:
#
#   SA_TESTKIT_DRIVE_TO_SENSOR   drive_to_sensor (a raw HomingMove on the drive)
#                                followed by an ordinary drive move -- the pair
#                                Klipper 57c2e0c9 broke without a sync
#   SA_TESTKIT_RACE              SAVE_VARIABLE and _persist_variables at the
#                                same time, deterministically, and checks both
#                                writes survive (Klipper 332fbf23 threading)
#   SA_TESTKIT_STOP_FORM         which STOP_ON_ENDSTOP form sa_motion chose
import ast
import configparser
import logging
import threading
import time


class SATestkit:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        self.fake_heaters = config.getboolean('fake_heaters', True)
        self.endstop_model = config.getboolean('endstop_model', True)
        self.mounted_tool = config.getint('mounted_tool', 0)
        self._endstop_triggered = None   # None = follow the position model
        self.printer.register_event_handler("klippy:ready", self._ready)
        self.printer.register_event_handler("homing:homing_move_begin",
                                            self._home_begin)
        self.printer.register_event_handler("homing:homing_move_end",
                                            self._home_end)
        self._quiet_canbus_stats()
        for name, fn in [
                ('SA_TESTKIT_SENSOR', self.cmd_SENSOR),
                ('SA_TESTKIT_DRIVE_TO_SENSOR', self.cmd_DRIVE_TO_SENSOR),
                ('SA_TESTKIT_RACE', self.cmd_RACE),
                ('SA_TESTKIT_STOP_FORM', self.cmd_STOP_FORM),
                ('SA_TESTKIT_ENDSTOP', self.cmd_ENDSTOP)]:
            self.gcode.register_command(name, fn)

    # ── models ───────────────────────────────────────────────────────────────
    @staticmethod
    def _quiet_canbus_stats():
        """Stop canbus_stats polling each CAN board once a second.

        In file-output mode the query gets a zero-filled dummy reply, and on
        Klipper newer than the printer's (seen at b13ae529a) zero is not a
        member of the canbus_bus_state enumeration: the encode raises inside a
        reactor timer and klippy exits. A batch-mode artifact -- a real board
        always answers with a valid state -- so the poll is simply not run.
        """
        try:
            import importlib
            cs = importlib.import_module('extras.canbus_stats')
        except ImportError:
            return
        cs.PrinterCANBusStats.query_event = (
            lambda self, eventtime: self.reactor.NEVER)
        logging.info("sa_testkit: canbus_stats polling disabled")

    def _ready(self):
        if self.endstop_model:
            self._patch_selector_endstop()
        if self.fake_heaters:
            self.reactor.register_timer(self._heater_tick, self.reactor.NOW)
        probes = self.printer.lookup_objects('tool_probe')
        if probes:
            for name, obj in probes:
                docked = not name.endswith(' T%d' % self.mounted_tool)
                obj.mcu_probe.query_endstop = (
                    lambda print_time, v=int(docked): v)
            self.reactor.register_callback(self._detect_tool)

    def _detect_tool(self, eventtime):
        try:
            self.gcode.run_script("DETECT_ACTIVE_TOOL_PROBE")
            logging.info("sa_testkit: T%d detected as mounted", self.mounted_tool)
        except Exception:
            logging.exception("sa_testkit: tool detection")

    def _selector_endstops(self):
        out = []
        for name, obj in self.printer.lookup_objects('manual_stepper'):
            if not name.endswith('sa_selector'):
                continue
            rail = getattr(obj, 'rail', None)
            if rail is None:
                continue
            for es, _n in rail.get_endstops():
                out.append(es)
        return out

    def _patch_selector_endstop(self):
        for name, obj in self.printer.lookup_objects('manual_stepper'):
            if not name.endswith('sa_selector'):
                continue
            for es, _n in obj.rail.get_endstops():
                es.query_endstop = (lambda print_time, ms=obj:
                                    self._selector_triggered(ms))
                logging.info("sa_testkit: selector endstop model installed")

    def _selector_triggered(self, ms):
        if self._endstop_triggered is not None:
            return self._endstop_triggered
        return int(abs(ms.get_position()[0]) < 0.5)

    def _home_begin(self, hmove):
        pass

    def _home_end(self, hmove):
        pass

    _heater_clock = 0.

    def _heater_tick(self, eventtime):
        # In file-output mode the estimated print time does not advance, so a
        # reading stamped with it arrives with zero elapsed time and the
        # heater's smoothing never moves (seen: every heater stuck at 0C).
        # Stamp readings on a clock of our own and set the smoothed value
        # outright -- this is a model of a heater that is simply at target.
        try:
            pheaters = self.printer.lookup_object('heaters')
            self._heater_clock += 0.25
            for name in pheaters.get_all_heaters():
                h = pheaters.lookup_heater(name)
                target = h.get_status(eventtime).get('target', 0.) or 0.
                temp = target if target > 0 else 25.
                h.temperature_callback(self._heater_clock, temp)
                with h.lock:
                    h.smoothed_temp = temp
                    h.can_extrude = temp >= h.min_extrude_temp
        except Exception:
            logging.exception("sa_testkit: heater model")
        return eventtime + 0.25

    # ── commands ─────────────────────────────────────────────────────────────
    def cmd_SENSOR(self, gcmd):
        name = gcmd.get('NAME')
        present = gcmd.get_int('PRESENT')
        obj = self.printer.lookup_object('filament_switch_sensor ' + name)
        obj.runout_helper.note_filament_present(self.reactor.monotonic(),
                                                bool(present))
        gcmd.respond_info("sa_testkit: %s -> %s" % (
            name, "FILAMENT" if present else "CLEAR"))

    def cmd_ENDSTOP(self, gcmd):
        v = gcmd.get_int('TRIGGERED', -1)
        self._endstop_triggered = None if v < 0 else v
        gcmd.respond_info("sa_testkit: selector endstop = %d"
                          % self._endstop_triggered)

    def cmd_STOP_FORM(self, gcmd):
        owner = self.printer.lookup_object('autoloader')
        motion = owner.motion
        form = (motion.stop_on_endstop()
                if hasattr(motion, 'stop_on_endstop') else '1 (hard-coded)')
        gcmd.respond_info("sa_testkit: STOP_ON_ENDSTOP form = %s" % form)

    def cmd_DRIVE_TO_SENSOR(self, gcmd):
        tool = gcmd.get_int('TOOL', 0)
        dist = gcmd.get_float('DIST', 40.)
        speed = gcmd.get_float('SPEED', 50.)
        owner = self.printer.lookup_object('autoloader')
        res = owner.motion.drive_to_sensor(tool, dist, speed)
        if res is None:
            raise gcmd.error("sa_testkit: path %d has no sensor endstop" % tool)
        stopped, fed = res
        # Where the drive stepper's own clock stands against the toolhead's
        # once the homing move is over. Klipper 57c2e0c9 stopped drip_move
        # syncing it, so a caller that bypasses do_homing_move (as
        # drive_to_sensor does) leaves next_cmd_time wherever the move began.
        dn = owner._drv_name()
        ms = self.printer.lookup_object('manual_stepper %s' % dn)
        lag = None
        try:
            th = self.printer.lookup_object('toolhead')
            lag = th.get_last_move_time() - ms.next_cmd_time
        except Exception:
            pass
        # The move that follows is the point: after the homing move the
        # stepper's next_cmd_time must have caught up, or this is queued in
        # the past.
        self.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s SET_POSITION=0" % dn)
        self.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s MOVE=-10 SPEED=%.1f" % (dn, speed))
        self.gcode.run_script_from_command(
            "MANUAL_STEPPER STEPPER=%s MOVE=0 SPEED=%.1f" % (dn, speed))
        self.gcode.run_script_from_command("M400")
        gcmd.respond_info("sa_testkit: drive_to_sensor stopped=%s fed=%.2f, "
                          "stepper clock %s the toolhead's after it, "
                          "then two drive moves ok" % (
                              stopped, fed,
                              "unknown vs" if lag is None else
                              ("%.3fs behind" % lag if lag > 1e-6 else "level with")))

    def cmd_RACE(self, gcmd):
        """SAVE_VARIABLE and _persist_variables overlapping, made certain.

        On a Klipper whose save_variables writes from a worker thread, the
        worker is held for half a second so SAVE_VARIABLE's write sits in its
        queue -- what a slow SD card does on its own -- and _persist_variables
        runs from a reactor timer inside that window, the way the state
        monitor calls it. Both values must be in the file and in memory
        afterwards. Where save_variables is synchronous the overlap cannot
        happen, and the check only proves both writes land.
        """
        sv = self.printer.lookup_object('save_variables')
        owner = self.printer.lookup_object('autoloader')
        executor = getattr(sv, 'executor', None)
        token = "%d" % int(time.time() * 1000)
        a_key, b_key = 'sa_testkit_gcode', 'sa_testkit_persist'
        done = {}
        if executor is not None:
            hold = threading.Event()
            executor._queue.put_nowait(
                (self.reactor.completion(), hold.wait, (5.0,), {}))
            now = self.reactor.monotonic()

            def persist(et):
                owner._persist_variables({b_key: 'b' + token})
                done['persist'] = True

            def release(et):
                hold.set()
            self.reactor.register_callback(persist, now + 0.2)
            self.reactor.register_callback(release, now + 0.5)
        else:
            owner._persist_variables({b_key: 'b' + token})
            done['persist'] = True
        self.gcode.run_script_from_command(
            "SAVE_VARIABLE VARIABLE=%s VALUE=\"'a%s'\"" % (a_key, token))
        deadline = self.reactor.monotonic() + 5.
        while 'persist' not in done and self.reactor.monotonic() < deadline:
            self.reactor.pause(self.reactor.monotonic() + 0.1)
        self.reactor.pause(self.reactor.monotonic() + 0.5)
        f = configparser.ConfigParser()
        f.read(sv.filename)
        disk = {k: ast.literal_eval(v) for k, v in f.items('Variables')}
        mem = sv.allVariables
        res = {
            'threaded': executor is not None,
            'disk_gcode': disk.get(a_key) == 'a' + token,
            'disk_persist': disk.get(b_key) == 'b' + token,
            'mem_gcode': mem.get(a_key) == 'a' + token,
            'mem_persist': mem.get(b_key) == 'b' + token,
        }
        ok = all(v for k, v in res.items() if k != 'threaded')
        msg = "sa_testkit: race %s %s" % ("OK" if ok else "LOST", res)
        if not ok:
            raise gcmd.error(msg)
        gcmd.respond_info(msg)


def load_config(config):
    return SATestkit(config)
