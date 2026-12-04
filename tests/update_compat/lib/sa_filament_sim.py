# sa_filament_sim.py -- TEST ENVIRONMENT ONLY. Never installed on a printer.
#
# The machine the autoloader drives, modelled closely enough that its real
# code can run against it in Klipper's file-output mode (see sa_testkit.py
# for what that mode does and does not answer).
#
# Filament. Each path is one rigid strand with a leading end (`tip`) and a
# trailing end (`tail`), both measured in mm along the path from the path's
# encoder: the entry sensor and drive gear are upstream (negative), the
# extruder sensor sits a Bowden length downstream, then the extruder's gear
# nip, the toolhead sensor and the nozzle. Every sensor and the encoder are
# derived from where the strand is, never set on their own:
#   - a sensor reads FILAMENT while the strand spans its position;
#   - the encoder emits one edge per mm_per_pulse of strand moving past it.
# What moves the strand:
#   - the drive, when the servo holds the gear engaged AND the selector
#     carriage stands on this path AND the strand reaches the gear;
#   - the path's extruder, when the strand reaches its gear nip, scaled by
#     the path's `grip` (1.0 healthy; T5 measured 0.24 at high flow);
#   - nothing else. A drive and an extruder both acting on one strand (the
#     sync push) move it by the drive alone: the gear is the stronger grip.
# Material pushed past the nozzle is extruded: the tip stays at the nozzle
# and the tail advances. A `jam` position stops the tip. A finite spool
# (`remaining`) puts the tail at a real position, so a print can run a roll
# out and the entry sensor clears when the tail passes it.
#
# Moves are seen as they are commanded: in file-output mode a move is
# complete as soon as the host has planned it (toolhead.wait_moves returns at
# once), so the model is updated inside the move call and is always current
# when the code reads a sensor or an encoder afterwards.
#
# Sensor-stopped drive moves (drive_to_sensor, a HomingMove on the extruder
# sensor) cannot be stopped by a pin here, so the drip_move of such a homing
# move is shortened to where the model says the sensor will fire. Klipper
# then reports the trigger at the end of the (shortened) move, which is what
# a real board reports.
#
# The toolhead. Every toolhead.move is recorded with the mounted tool, the
# physical nozzle height (raw Z minus that tool's gcode_z_offset), and
# whether Tap crash detection was active. The brush is on the gantry, so it
# moves with the toolhead in Z: a nozzle inside the brush box is in the
# bristles at ANY height (Mike, 2026-12-03). With brush_triggers_tap set, the
# bristles read as a Tap trigger and fire tool_probe_endstop's crash path for
# real if crash detection is active, as crash_gcode would on the printer. It
# defaults off: in every saved Klipper log the printer's crash_gcode has never
# fired, across ~130 loads that ended with the autoloader's brush wipe. The
# checks read the crash-detection flag on the brush moves instead.
#
# Docked-tool probes follow the tool actually on the shuttle, so tool changes
# and DETECT_ACTIVE_TOOL_PROBE work across a whole print.
#
# The tool offset calibration pin (`[tools_calibrate]`, CALIBRATE_TOOL_OFFSETS).
# A vertical cylinder at `cal_pin` (x, y, top z) of `cal_pin_radius`. Each
# tool's nozzle tip sits SIM_NOZZLE's (x, y, z) from T0's, so the toolhead
# stands at the tip plus that offset. A tools_calibrate probing move is cut
# short where the tip meets the pin, exactly as a drive move is cut at its
# sensor, so the calibration measures the offsets it was given. SIM_CALPIN
# DRIFT_*= moves the pin a little after every touch: a sensor or frame that
# is still settling.
import json
import logging
import math

INF = float('inf')


class Strand:
    __slots__ = ('tip', 'tail', 'grip', 'jam', 'enc_acc', 'enc_state',
                 'pulses', 'flow_limit', 'remnant')

    def __init__(self):
        self.tip = None        # None = no filament in the path at all
        self.tail = -INF
        self.grip = 1.0
        self.jam = None
        self.flow_limit = 0.   # mm3/s the nozzle passes; 0 = no limit
        # A loose piece left in the toolhead, [lo, hi] along the path: a
        # broken end, an old tip. Sensors see it; the extruder grips it only
        # while it spans the gear nip; the strand behind pushes it.
        self.remnant = None
        self.enc_acc = 0.
        self.enc_state = 0
        self.pulses = 0

    def spans(self, s):
        return self.tip is not None and self.tail < s <= self.tip


class FilamentSim:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        self.brush_box = [float(v) for v in
                          config.get('brush_box', '36,74,344,356').split(',')]
        self.brush_triggers_tap = config.getboolean('brush_triggers_tap', False)
        # entry sensor, mm upstream of the drive gear
        self.entry_offset = config.getfloat('entry_offset', -30.)
        self.paths = []
        self.owner = None
        self.trace = []
        self.trace_on = False
        self.crash_active = False
        self.tap_pressed = False
        self.events = []
        self._mounted = config.getint('mounted_tool', 0)
        self._homing_path = None
        self._drive_engaged = False
        self.cal_pin = [float(v) for v in
                        config.get('cal_pin', '230.4,342.7,4.2').split(',')]
        self.cal_pin_r = config.getfloat('cal_pin_radius', 2.0)
        self.cal_drift = [0., 0., 0.]
        self.cal_touches = 0
        self.nozzle = {}
        self._cal_axis = None
        self.printer.register_event_handler("klippy:ready", self._ready)
        self.printer.register_event_handler("homing:homing_move_begin",
                                            self._home_begin)
        self.printer.register_event_handler("homing:homing_move_end",
                                            self._home_end)
        for name, fn in [('SIM_FILAMENT', self.cmd_FILAMENT),
                         ('SIM_TRACE', self.cmd_TRACE),
                         ('SIM_MARK', self.cmd_MARK),
                         ('SIM_STATE', self.cmd_STATE),
                         ('SIM_SLEEP', self.cmd_SLEEP),
                         ('SIM_NOZZLE', self.cmd_NOZZLE),
                         ('SIM_CALPIN', self.cmd_CALPIN)]:
            self.gcode.register_command(name, fn)

    # ── geometry, read from the autoloader at use (calibrations can change) ──
    def geom(self, p):
        o = self.owner
        bow = float(o._bowden_lengths[p])
        try:
            es_ts = float(o.th_sensor_to_toolhead(p)) or 20.
            ts_nz = float(o.th_toolhead_to_nozzle(p)) or 40.
            es_gear = float(o.th_sensor_to_gear(p)) or 10.
        except Exception:
            es_ts, ts_nz, es_gear = 20., 40., 10.
        gear_up = -float(getattr(o, 'encoder_to_gear_distance', 20.))
        return {'entry': gear_up + self.entry_offset, 'gear': gear_up,
                'encoder': 0., 'ext_sensor': bow, 'nip': bow + es_gear,
                'th_sensor': bow + es_ts, 'nozzle': bow + es_ts + ts_nz}

    # ── setup ────────────────────────────────────────────────────────────────
    def _ready(self):
        self.owner = self.printer.lookup_object('autoloader')
        self._instant_heaters()
        # After the autoloader's own _init_hardware callback, which restores
        # the path states this model starts from.
        self.reactor.register_callback(self._late_init,
                                       self.reactor.monotonic() + 1.0)

    def _instant_heaters(self):
        """A heater reaches its target the moment it is set.

        sa_testkit's model ticks every 0.25s, but in file-output mode M109 and
        TEMPERATURE_WAIT return at once, so a print's first extrusion lands
        before the tick and is refused as cold. Setting the reading inside
        set_temp closes that gap."""
        pheaters = self.printer.lookup_object('heaters')
        for name in pheaters.get_all_heaters():
            h = pheaters.lookup_heater(name)
            orig = h.set_temp

            def set_temp(degrees, h=h, orig=orig):
                orig(degrees)
                temp = degrees if degrees > 0 else 25.
                with h.lock:
                    h.smoothed_temp = temp
                    h.can_extrude = temp >= h.min_extrude_temp
            h.set_temp = set_temp

    initialized = False

    def _late_init(self, eventtime):
        n = self.owner.num_paths
        self.paths = [Strand() for _ in range(n)]
        for p in range(n):
            st = self.owner.path_states[p]
            g = self.geom(p)
            if st == 'loaded':
                self.paths[p].tip = g['nozzle']
            elif st in ('partial', 'unknown', 'low'):
                self.paths[p].tip = g['encoder']
            else:
                self.paths[p].tip = None
        self._wrap_toolhead()
        self._wrap_steppers()
        self._wrap_commands()
        self._dynamic_probes()
        for p in range(n):
            self._update_sensors(p)
        self.initialized = True
        logging.info("sa_filament_sim: ready, paths %s",
                     [self.describe(p) for p in range(n)])

    def _wrap_toolhead(self):
        th = self.printer.lookup_object('toolhead')
        orig = th.move
        orig_drip = th.drip_move

        def move(newpos, speed):
            old = list(th.get_position())
            orig(newpos, speed)
            self._on_toolhead_move(old, list(newpos), speed)
        th.move = move

        def drip_move(newpos, speed, drip_completion):
            if self._cal_axis is not None:
                newpos = self._cal_contact(list(th.get_position()),
                                           list(newpos))
            return orig_drip(newpos, speed, drip_completion)
        th.drip_move = drip_move

    def _wrap_steppers(self):
        o = self.owner
        drv = self.printer.lookup_object('manual_stepper %s' % o._drv_name())
        sel = self.printer.lookup_object('manual_stepper %s' % o._sel_name())
        self._sel = sel
        for ms, kind in ((drv, 'drive'), (sel, 'selector')):
            self._wrap_ms(ms, kind)

    def _wrap_ms(self, ms, kind):
        orig_move, orig_drip = ms.do_move, ms.drip_move

        def do_move(movepos, speed, accel, sync=True):
            start = ms.get_position()[0]
            orig_move(movepos, speed, accel, sync)
            if kind == 'drive':
                self._on_drive(movepos - start)

        def drip_move(newpos, speed, drip_completion):
            start = ms.get_position()[0]
            target = newpos[0]
            if kind == 'drive' and self._homing_path is not None:
                target = self._shorten_to_sensor(start, target)
                newpos = [target] + list(newpos[1:])
            orig_drip(newpos, speed, drip_completion)
            if kind == 'drive':
                self._on_drive(target - start)
        ms.do_move, ms.drip_move = do_move, drip_move

    def _wrap_commands(self):
        def wrap(cmd, after):
            old = self.gcode.register_command(cmd, None)
            if old is None:
                return

            def handler(gcmd, old=old):
                old(gcmd)
                after(gcmd)
            self.gcode.register_command(cmd, handler)
        wrap('SET_SERVO', self._on_servo)
        wrap('START_TOOL_PROBE_CRASH_DETECTION',
             lambda g: self._crash(True))
        wrap('STOP_TOOL_PROBE_CRASH_DETECTION',
             lambda g: self._crash(False))
        for c in ('PAUSE', 'RESUME', 'M84', 'TURN_OFF_HEATERS'):
            wrap(c, lambda g, c=c: self._event(c))

    def _dynamic_probes(self):
        """Docked tools press their probe; the tool on the shuttle does not."""
        tc = self.printer.lookup_object('toolchanger', None)
        for name, obj in self.printer.lookup_objects('tool_probe'):
            num = int(name.split()[-1].lstrip('Tt'))
            obj.mcu_probe.query_endstop = (
                lambda print_time, num=num: int(num != self.mounted()))
        self._tc = tc

    def mounted(self):
        tc = getattr(self, '_tc', None)
        if tc is not None and tc.active_tool is not None:
            self._mounted = tc.active_tool.tool_number
        return self._mounted

    # ── what moves the strands ───────────────────────────────────────────────
    def _carriage_path(self):
        pos = self._sel.get_position()[0]
        for p, sp in enumerate(self.owner._selector_positions):
            if abs(abs(pos) - abs(sp)) < 1.0:
                return p
        return None

    def _on_servo(self, gcmd):
        o = self.owner
        width = gcmd.get_float('WIDTH', None)
        angle = gcmd.get_float('ANGLE', None)
        if angle is not None:
            self._drive_engaged = abs(angle - o.servo_engaged_angle) < 15.
        elif width is not None and width == 0.:
            # PWM cut: the spring returns the arm to neutral -- unless it is
            # being held engaged, which only an ANGLE command does.
            if not getattr(o, '_servo_is_engaged', False):
                self._drive_engaged = False

    def _drive_sign(self):
        try:
            return self.owner.motion._drv_sign()
        except Exception:
            return 1.

    def _on_drive(self, motor_delta):
        if not motor_delta or not self._drive_engaged:
            return
        p = self._carriage_path()
        if p is None:
            return
        s = self.paths[p]
        g = self.geom(p)
        if not s.spans(g['gear']):
            return                    # the gear has nothing to grip
        self._move_strand(p, motor_delta * self._drive_sign(), 'drive')

    def _extruder_paths(self, ename):
        return [p for p, n in enumerate(self.owner._extruder_names)
                if n == ename]

    @staticmethod
    def _e_rate(old, new, speed):
        """Filament speed (mm/s) of a move: E over the move's duration."""
        de = abs(new[3] - old[3])
        xyz = math.sqrt(sum((new[i] - old[i]) ** 2 for i in range(3)))
        t = (xyz if xyz > 1e-9 else de) / max(speed, 1e-9)
        return de / t if t > 0 else 0.

    def _on_toolhead_move(self, old, new, speed):
        de = new[3] - old[3]
        tool = self.mounted()
        ename = None
        try:
            ename = self.printer.lookup_object(
                'toolhead').get_extruder().get_name()
        except Exception:
            pass
        if de and ename:
            for p in self._extruder_paths(ename):
                s = self.paths[p]
                g = self.geom(p)
                if not s.spans(g['nip']):
                    r = s.remnant
                    if r is not None and r[0] < g['nip'] <= r[1]:
                        if de > 0:
                            self._push_remnant(p, de)   # it grips the piece
                        else:
                            # pulls the piece back up the tube, until it lets
                            # go of it or the piece meets the strand behind
                            d = max(de, (g['nip'] - 0.5) - r[1])
                            if s.tip is not None:
                                d = max(d, s.tip - r[0])
                            r[0] += d
                            r[1] += d
                            self._update_sensors(p)
                    continue          # the extruder's gears hold no strand
                if self._drive_engaged and self._carriage_path() == p:
                    continue          # sync push: the drive sets the motion
                if de > 0:
                    d = de * s.grip   # slip shows up under load
                    # Past what the nozzle can melt, the gears slip: the
                    # strand moves at the limit, not at the command. T5,
                    # 2026-12-03: 0.94 / 0.88 / 0.24 at 4.8 / 9.6 / 14.4.
                    if s.flow_limit > 0.:
                        flow = self._e_rate(old, new, speed) * 2.405
                        if flow > s.flow_limit:
                            d *= s.flow_limit / flow
                else:
                    # pulling back, the gears let go once the tip is past them
                    d = max(de, (g['nip'] - 0.5) - s.tip)
                self._move_strand(p, d, 'extruder')
        self._note_toolhead(old, new, speed, de, tool)

    def _move_strand(self, p, delta, source):
        s = self.paths[p]
        g = self.geom(p)
        if s.tip is None:
            return
        old_tip, old_tail = s.tip, s.tail
        new_tip = s.tip + delta
        if s.jam is not None and new_tip > s.jam and delta > 0:
            new_tip = max(s.tip, s.jam)
        moved = new_tip - s.tip
        if s.remnant is not None and delta > 0 and new_tip > s.remnant[0]:
            # the strand reaches the piece and pushes it ahead of itself
            self._push_remnant(p, new_tip - s.remnant[0])
        if new_tip > g['nozzle']:
            # pushed out of the nozzle: extruded, the strand gets shorter
            extruded = new_tip - g['nozzle']
            s.tip = g['nozzle']
            s.tail = s.tail + moved
            del extruded
        else:
            s.tip = new_tip
            s.tail = s.tail + moved
        if s.tail >= s.tip:
            s.tip, s.tail = None, -INF     # the strand has gone through
        # The encoder counts the strand that crosses its position (0): moving
        # forward by m, the points that started in (-m, 0]; back by m, the
        # points that started in (0, m]. Intersected with the strand.
        if moved > 0:
            lo, hi = max(old_tail, -moved), min(old_tip, 0.)
        else:
            lo, hi = max(old_tail, 0.), min(old_tip, -moved)
        if hi > lo:
            self._pulse(p, hi - lo)
        self._update_sensors(p)

    def _push_remnant(self, p, d):
        s = self.paths[p]
        g = self.geom(p)
        lo, hi = s.remnant[0] + d, min(s.remnant[1] + d, g['nozzle'])
        s.remnant = None if lo >= g['nozzle'] else [lo, hi]
        if s.remnant is None:
            self._event('remnant_cleared', path=p)

    def _pulse(self, p, dist):
        s = self.paths[p]
        try:
            enc = self.owner._encoder(p)
        except Exception:
            return
        mpp = enc.mm_per_pulse or 1.0
        s.enc_acc += dist
        now = self.reactor.monotonic()
        while s.enc_acc >= mpp:
            s.enc_acc -= mpp
            s.enc_state ^= 1
            s.pulses += 1
            enc._pulse_callback(now, s.enc_state)

    def _sensor_obj(self, name):
        if not name:
            return None
        try:
            return self.printer.lookup_object(name)
        except Exception:
            return None

    def _update_sensors(self, p):
        s = self.paths[p]
        g = self.geom(p)
        now = self.reactor.monotonic()
        for names, pos in ((self.owner._entry_sensor_names, g['entry']),
                           (self.owner._extruder_sensor_names, g['ext_sensor']),
                           (self.owner._toolhead_sensor_names, g['th_sensor'])):
            obj = self._sensor_obj(names[p])
            if obj is None:
                continue
            want = bool(s.spans(pos)) or (
                s.remnant is not None and s.remnant[0] < pos <= s.remnant[1])
            rh = obj.runout_helper
            if bool(rh.filament_present) != want:
                rh.note_filament_present(now, want)

    # ── sensor-stopped drive moves ───────────────────────────────────────────
    def _home_begin(self, hmove):
        self._homing_path = None
        self._cal_axis = None
        o = self.owner
        eps = getattr(o, '_ext_endstops', []) or []
        cal = self.printer.lookup_object('tools_calibrate', None)
        cal_probes = cal.probe_multi_axis.mcu_probe if cal is not None else []
        for es, _name in hmove.endstops:
            for p, e in enumerate(eps):
                if e is es:
                    self._homing_path = p
            for axis, e in enumerate(cal_probes):
                if e is es:
                    self._cal_axis = axis

    def _home_end(self, hmove):
        self._homing_path = None
        if self._cal_axis is not None:
            self.cal_touches += 1
            self.cal_pin = [self.cal_pin[i] + self.cal_drift[i]
                            for i in range(3)]
        self._cal_axis = None

    # ── the tool offset calibration pin ──────────────────────────────────────
    def _cal_contact(self, start, target):
        """Where a tools_calibrate probing move from *start* to *target*
        (toolhead coordinates, one axis) meets the pin. A miss raises what the
        printer would (Klipper's homing turns it into "Error during homing
        move"); already touching stops at once, which Klipper reports as
        triggered before movement."""
        a = self._cal_axis
        d = target[a] - start[a]
        if not d:
            return target
        n = self.nozzle.get(self.mounted(), [0., 0., 0.])
        tip = [start[i] - n[i] for i in range(3)]
        px, py, pz = self.cal_pin
        r = self.cal_pin_r
        miss = self.printer.command_error(
            "sim: T%d's nozzle missed the calibration pin" % self.mounted())
        if a == 2:
            if d > 0 or math.hypot(tip[0] - px, tip[1] - py) > r:
                raise miss
            hit = pz + n[2]
        else:
            centre = (px, py)
            o = 1 - a
            off = tip[o] - centre[o]
            if abs(off) >= r or tip[2] >= pz:
                raise miss
            half = math.sqrt(r * r - off * off)
            hit = (centre[a] - half if d > 0 else centre[a] + half) + n[a]
        if (hit - start[a]) * d < 0:
            hit = start[a]
        if abs(hit - start[a]) > abs(d):
            raise miss
        out = list(target)
        out[a] = hit
        return out

    def _shorten_to_sensor(self, start, target):
        p = self._homing_path
        s = self.paths[p]
        g = self.geom(p)
        motor = target - start
        sign = self._drive_sign()
        if (not self._drive_engaged or self._carriage_path() != p
                or s.tip is None or motor * sign <= 0):
            return target
        need = g['ext_sensor'] - s.tip + 0.01
        if s.jam is not None and s.jam < g['ext_sensor']:
            return target            # never arrives: runs its whole length
        if need <= 0:
            return start             # already there
        if need < abs(motor):
            return start + math.copysign(need, motor)
        return target

    # ── the toolhead ─────────────────────────────────────────────────────────
    def _tool_z_offset(self, tool):
        try:
            return float(self.printer.lookup_object(
                'tool T%d' % tool).gcode_z_offset)
        except Exception:
            return 0.

    def _crash(self, active):
        self.crash_active = active
        self._event('crash_detection_%s' % ('on' if active else 'off'))

    def _event(self, name, **kw):
        rec = dict(kind='event', name=name, **kw)
        self.events.append(rec)
        if self.trace_on:
            self.trace.append(rec)

    def _in_brush(self, x, y):
        x0, x1, y0, y1 = self.brush_box
        return x0 <= x <= x1 and y0 <= y <= y1

    def _note_toolhead(self, old, new, speed, de, tool):
        off = self._tool_z_offset(tool)
        zphys = new[2] - off
        in_brush = self._in_brush(new[0], new[1])
        if self.brush_triggers_tap and in_brush != self.tap_pressed:
            self.tap_pressed = in_brush
            self._tap(in_brush)
        if not self.trace_on:
            return
        ps = None
        try:
            ps = self.printer.lookup_object('print_stats').get_status(
                self.reactor.monotonic()).get('state')
        except Exception:
            pass
        self.trace.append(dict(
            kind='move', x=round(new[0], 3), y=round(new[1], 3),
            z=round(new[2], 4), zp=round(zphys, 4),
            x0=round(old[0], 3), y0=round(old[1], 3), z0p=round(old[2] - off, 4),
            e=round(de, 4), f=round(speed, 2), tool=tool,
            crash=self.crash_active, brush=in_brush, print=ps))

    def _tap(self, pressed):
        # Recorded, not fired: crash_gcode waits crash_mintime of real time
        # with the probe still pressed, and here a whole wipe passes in no
        # time at all. A press while crash detection is active is what
        # matters, and the checks read exactly that.
        self._event('tap_%s' % ('pressed' if pressed else 'released'),
                    crash_active=self.crash_active)

    # ── commands ─────────────────────────────────────────────────────────────
    def describe(self, p):
        s = self.paths[p]
        if s.tip is None:
            return 'empty'
        return 'tip %.1f tail %s grip %.2f' % (
            s.tip, 'spool' if s.tail == -INF else '%.1f' % s.tail, s.grip)

    def cmd_FILAMENT(self, gcmd):
        """SIM_FILAMENT TOOL=n [STATE=loaded|parked|gate|empty]
        [REMAINING=mm] [GRIP=x] [FLOW_LIMIT=mm3/s] [JAM_AT=mm|none] [TIP=mm]"""
        p = gcmd.get_int('TOOL')
        s = self.paths[p]
        g = self.geom(p)
        if gcmd.get_int('OLD_TO_REMNANT', 0) and s.tip is not None:
            # A run-out roll: what is left of the old strand becomes a loose
            # piece in the path (nothing behind it), and the path is free for
            # a new roll -- STATE= below puts one in.
            s.remnant = [max(s.tail, g['entry']), s.tip]
            s.tip, s.tail = None, -INF
        state = gcmd.get('STATE', None)
        if state:
            # gate: inserted past the entry sensor and into the drive gear,
            # short of the encoder -- where a hand-fed spool stops
            where = {'loaded': g['nozzle'], 'parked': g['encoder'],
                     'gate': g['gear'] + 5., 'empty': None}
            if state not in where:
                raise gcmd.error("STATE must be one of %s" % sorted(where))
            s.tip, s.tail = where[state], -INF
        tip = gcmd.get_float('TIP', None)
        if tip is not None:
            s.tip = tip
        rem = gcmd.get_float('REMAINING', None)
        if rem is not None and s.tip is not None:
            s.tail = g['entry'] - rem
        s.grip = gcmd.get_float('GRIP', s.grip)
        s.flow_limit = gcmd.get_float('FLOW_LIMIT', s.flow_limit)
        rem = gcmd.get_float('REMNANT', None)
        if rem is not None:
            # a piece this long, ending at the nozzle
            s.remnant = None if rem <= 0 else [g['nozzle'] - rem, g['nozzle']]
        rem_th = gcmd.get_float('REMNANT_FROM_TH', None)
        if rem_th is not None:
            # a piece from this far above the toolhead sensor to the nozzle
            s.remnant = [g['th_sensor'] - rem_th, g['nozzle']]
        jam = gcmd.get('JAM_AT', None)
        if jam is not None:
            s.jam = None if jam.lower() == 'none' else float(jam)
        self._update_sensors(p)
        gcmd.respond_info("sim: path %d %s" % (p, self.describe(p)))

    def cmd_TRACE(self, gcmd):
        """SIM_TRACE ON=1|0 [FILE=path]"""
        on = gcmd.get_int('ON', None)
        if on is not None:
            if on:
                self.trace = []
            self.trace_on = bool(on)
        fn = gcmd.get('FILE', None)
        if fn:
            with open(fn, 'w') as f:
                for rec in self.trace:
                    f.write(json.dumps(rec) + '\n')
            gcmd.respond_info("sim: trace %d records -> %s"
                              % (len(self.trace), fn))

    def cmd_SLEEP(self, gcmd):
        """SIM_SLEEP S=seconds -- wall time, inside a print.

        In file-output mode a print runs as fast as the host can plan it and
        never yields long enough for a 1 Hz timer such as the autoloader's
        state monitor to see it. Dropped between layers, this gives the
        monitor real seconds of printing to watch."""
        s = gcmd.get_float('S', 1.0, minval=0., maxval=30.)
        self.reactor.pause(self.reactor.monotonic() + s)

    def cmd_MARK(self, gcmd):
        self._event('mark', text=gcmd.get('TEXT', ''))

    def cmd_NOZZLE(self, gcmd):
        """SIM_NOZZLE TOOL=n [X=] [Y=] [Z=] -- where tool n's nozzle tip
        really is, from T0's: the offset a calibration should find."""
        t = gcmd.get_int('TOOL')
        cur = self.nozzle.get(t, [0., 0., 0.])
        self.nozzle[t] = [gcmd.get_float(k, cur[i]) for i, k in
                          enumerate('XYZ')]
        gcmd.respond_info("sim: T%d nozzle at %s from T0's" % (t, self.nozzle[t]))

    def cmd_CALPIN(self, gcmd):
        """SIM_CALPIN [X=] [Y=] [Z=] [DRIFT_X=] [DRIFT_Y=] [DRIFT_Z=] -- move
        the calibration pin; DRIFT_* moves it that far after every touch."""
        self.cal_pin = [gcmd.get_float(k, self.cal_pin[i]) for i, k in
                        enumerate('XYZ')]
        self.cal_drift = [gcmd.get_float('DRIFT_' + k, self.cal_drift[i])
                          for i, k in enumerate('XYZ')]
        gcmd.respond_info("sim: pin %s, drift per touch %s"
                          % (self.cal_pin, self.cal_drift))

    def cmd_STATE(self, gcmd):
        out = {}
        for p in range(len(self.paths)):
            s = self.paths[p]
            out[p] = {'tip': s.tip, 'tail': None if s.tail == -INF else s.tail,
                      'grip': s.grip, 'jam': s.jam, 'pulses': s.pulses,
                      'remnant': s.remnant}
        out['mounted'] = self.mounted()
        out['drive_engaged'] = self._drive_engaged
        out['carriage_path'] = self._carriage_path()
        gcmd.respond_info("sim_state " + json.dumps(out))

    def get_status(self, eventtime):
        if not self.initialized:
            return {'initialized': False}
        return {'initialized': True, 'mounted': self.mounted(),
                'drive_engaged': self._drive_engaged,
                'paths': [{'tip': s.tip,
                           'tail': None if s.tail == -INF else s.tail,
                           'pulses': s.pulses, 'remnant': s.remnant}
                          for s in self.paths]}


def load_config(config):
    return FilamentSim(config)
