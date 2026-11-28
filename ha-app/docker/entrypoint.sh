#!/bin/sh
# Draai als root, zorg dat /data van de applicatiegebruiker is en drop privileges.
set -eu

DATA_DIR="${HEMS_DATA_DIR:-/data}"
mkdir -p "$DATA_DIR/exports" "$DATA_DIR/logs"

if [ "$(id -u)" = "0" ]; then
    chown -R hems:hems "$DATA_DIR" 2>/dev/null || true
    exec setpriv --reuid=1000 --regid=1000 --clear-groups "$@"
fi

exec "$@"
