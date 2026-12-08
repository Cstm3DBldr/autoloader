#!/bin/bash
# Restart the Klipper service through Moonraker, which reloads Python extras.
#
# Usage:
#   bash ~/autoloader/scripts/klipper_service_restart.sh        # on the printer
#   SA_HOST=your-printer.local bash scripts/klipper_service_restart.sh   # from a dev box
#
# FIRMWARE_RESTART re-reads printer.cfg and its includes and resets the MCU,
# but the running klippy process keeps every Python extra it imported at
# startup, so an edited klipper/extras/*.py does not take effect. `sudo
# systemctl restart klipper` needs a password; Moonraker's
# /machine/services/restart has a passwordless PolicyKit grant, so a script
# can use it without a prompt.
#
# Use this after changing klipper/extras/*.py or moonraker/sa_moonraker.py.
# For .cfg-only changes, FIRMWARE_RESTART is enough and faster.

# Refuse under a hot heater or a running operation -- see can_restart.py for
# why each one matters. SA_FORCE=1 overrides both.
HOST="${SA_HOST:-localhost}"
if [ "${SA_FORCE:-0}" != "1" ]; then
    REASON=$(python3 "$(dirname "$0")/can_restart.py" "$HOST")
    if [ $? -ne 0 ]; then
        echo "REFUSING to restart Klipper: $REASON"
        echo "  A toolhead MCU shuts down when the host goes away with its"
        echo "  heater on, and only FIRMWARE_RESTART clears that."
        echo "  Wait, or TURN_OFF_HEATERS, or re-run with SA_FORCE=1."
        exit 1
    fi
fi

curl -s -X POST "http://$HOST:7125/machine/services/restart" \
    -H 'Content-Type: application/json' \
    -d '{"service":"klipper"}'
echo
