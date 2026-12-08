# Autoloader Moonraker component: the filament database, and finishing updates
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# Endpoints, used by the Mainsail panel's filament picker:
#   GET /machine/autoloader/brands
#   GET /machine/autoloader/filaments?brand=<path>&material=<type>
#
# Config (optional):
#   [sa_moonraker]
#   auto_sync: True    finish an update by itself (see _sync_after_update)

from __future__ import annotations
import asyncio
import glob
import hashlib
import logging
import os
import sys

logger = logging.getLogger('moonraker.sa_moonraker')

# The repository this file is symlinked from. realpath, not abspath: the
# symlink lives in Moonraker's components directory.
_REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))

# The database module is shared with the KlipperScreen panels.
sys.path.insert(0, os.path.join(_REPO, "KlipperScreen"))
try:
    import sa_filament_db as _db
except ImportError:
    _db = None
    logger.warning("sa_moonraker: sa_filament_db not found, "
                   "brand endpoints unavailable")


class AutoloaderComponent:
    def __init__(self, config):
        self.server = config.get_server()
        self.server.register_endpoint(
            "/machine/autoloader/brands", ['GET'], self._handle_brands)
        self.server.register_endpoint(
            "/machine/autoloader/filaments", ['GET'], self._handle_filaments)
        self.server.register_event_handler(
            "server:klippy_ready", self._on_klippy_ready)

        self.auto_sync = config.getboolean('auto_sync', True)
        self._syncing = False
        args = self.server.get_app_args()
        data_path = args.get('data_path') or os.path.expanduser('~/printer_data')
        self.config_dir = os.path.join(data_path, 'config')
        if not os.path.isdir(self.config_dir) and args.get('config_file'):
            self.config_dir = os.path.dirname(args['config_file'])
        # The copy post_update.sh keeps, which is also where a user adds a
        # brand of their own and what the touchscreen reads; the repository's
        # own copy until the first update has made it.
        self.brands_dir = os.path.join(
            self.config_dir, 'autoloader', 'filament_profiles')
        if not os.path.isdir(self.brands_dir):
            self.brands_dir = os.path.join(_REPO, "filaments", "brands")

    async def component_init(self):
        if self.auto_sync:
            # Later, not now: post_update.sh talks to Moonraker (the Mainsail
            # panel registration), which is not serving yet during init.
            self.server.get_event_loop().delay_callback(
                15., self._sync_after_update)

    async def _on_klippy_ready(self):
        if self.auto_sync:
            # Scheduled, not awaited: post_update.sh may take a minute and
            # may restart Klipper, which must not happen inside this event.
            self.server.get_event_loop().delay_callback(
                2., self._sync_after_update)

    # ── Finish an update ──────────────────────────────────────────────────────
    #
    # The Update Manager pulls the repository and restarts the entry's
    # managed_services, but it has no step that runs a script afterwards. The
    # Klipper extras and this component are symlinks, so they are current at
    # once; the config files, the touchscreen panels and the Mainsail panel
    # are copies, and only post_update.sh refreshes them. So at every
    # Moonraker start, and every time Klipper comes back ready: if the
    # checkout is not the version post_update.sh last ran for, run it now.
    # Then, if it changed the config Klipper reads, restart Klipper -- never
    # during a print or with a heater on -- and restart KlipperScreen for the
    # new panels.
    #
    # Klipper ready as well as Moonraker start, because an install made with
    # `managed_services: klipper` restarts Klipper on update and never
    # Moonraker. Klipper ready after the sync's own restart finds the stamp
    # current and does nothing.

    async def _sync_after_update(self):
        if self._syncing:
            return
        self._syncing = True
        try:
            rc, head = await self._run('git', '-C', _REPO, 'rev-parse', 'HEAD',
                                       timeout=20.)
            if rc != 0:
                return
            stamp = os.path.join(self.config_dir, 'autoloader', '.post_update_rev')
            try:
                with open(stamp) as f:
                    done = f.read().strip()
            except OSError:
                done = ''
            if done == head:
                return
            logger.info("sa_moonraker: checkout is %s, files were synced for %s -- "
                        "running post_update.sh", head[:7], done[:7] or 'nothing')
            before = self._cfg_digest()
            env = dict(os.environ, SA_REPO=_REPO, SA_CONFIG=self.config_dir)
            rc, out = await self._run(
                'bash', os.path.join(_REPO, 'post_update.sh'), env=env)
            for line in out.splitlines()[-40:]:
                logger.info("sa_moonraker: %s", line)
            if rc != 0:
                self.server.add_warning(
                    "Autoloader: finishing the update failed (post_update.sh "
                    "exit %d). See moonraker.log, or run "
                    "~/autoloader/post_update.sh by hand." % rc)
                return
            if self._cfg_digest() != before:
                await self._restart_klipper_when_safe()
            await self._restart_service('KlipperScreen')
        except Exception:
            logger.exception("sa_moonraker: sync after update failed")
        finally:
            self._syncing = False

    async def _run(self, *cmd, env=None, timeout=300.):
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, env=env)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return 124, "timed out"
        return proc.returncode, out.decode(errors='replace').strip()

    def _cfg_digest(self):
        h = hashlib.sha256()
        pattern = os.path.join(self.config_dir, 'autoloader', '*.cfg')
        for path in sorted(glob.glob(pattern)):
            try:
                with open(path, 'rb') as f:
                    h.update(path.encode() + f.read())
            except OSError:
                pass
        return h.hexdigest()

    async def _restart_klipper_when_safe(self):
        rc, why = await self._run(
            sys.executable, os.path.join(_REPO, 'scripts', 'can_restart.py'),
            timeout=30.)
        if rc != 0:
            self.server.add_warning(
                "Autoloader updated. Restart Klipper when the printer is free "
                "to load its new config (not restarted now: %s)." % why)
            return
        try:
            kapi = self.server.lookup_component('klippy_apis')
            await kapi.do_restart("RESTART")
            logger.info("sa_moonraker: restarted Klipper for the updated config")
        except Exception as e:
            logger.warning("sa_moonraker: RESTART failed: %s", e)

    async def _restart_service(self, name):
        try:
            machine = self.server.lookup_component('machine')
            await machine.do_service_action('restart', name)
        except Exception as e:
            logger.info("sa_moonraker: could not restart %s: %s", name, e)

    # ── Filament database ─────────────────────────────────────────────────────

    async def _handle_brands(self, web_request):
        if _db is None:
            raise self.server.error("sa_filament_db not available", 503)
        return {'brands': [{'display_name': name, 'filepath': path}
                           for name, path in _db.scan_brands(self.brands_dir)]}

    async def _handle_filaments(self, web_request):
        if _db is None:
            raise self.server.error("sa_filament_db not available", 503)
        brand_path = os.path.realpath(web_request.get_str('brand', ''))
        material = web_request.get_str('material', '')
        # Only a brand file from the list /brands gave: the path comes from
        # the client, and nothing else on the host is ours to read.
        if (os.path.dirname(brand_path) != os.path.realpath(self.brands_dir)
                or not os.path.isfile(brand_path)):
            raise self.server.error("brand must be a file /brands listed", 400)
        brand = _db.load_brand(brand_path)
        keys = ('display_name', 'material', 'description', 'load_temp',
                'purge_speed', 'purge_length', 'bed_temp', 'notes', 'colors')
        lines = [dict({'line_id': line_id}, **{k: pl[k] for k in keys})
                 for line_id, pl in _db.get_product_lines(brand, material or None)]
        return {'brand': brand['display_name'], 'product_lines': lines}


def load_component(config):
    return AutoloaderComponent(config)
