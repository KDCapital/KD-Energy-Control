#!/usr/bin/env bash
# Houd de broncode in ha-app/src gelijk aan de root-bron.
# Gebruik: scripts/sync_ha_app_src.sh [--check]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/ha-app/src"
CHECK=0
[ "${1:-}" = "--check" ] && CHECK=1

if [ "$CHECK" = "1" ]; then
  for item in hems web pyproject.toml uv.lock README.md; do
    if ! diff -r -q \
      --exclude='__pycache__' --exclude='*.pyc' \
      "$ROOT/$item" "$SRC/$item" >/dev/null 2>&1; then
      echo "HA App-bron is niet synchroon: $item" >&2
      echo "Voer scripts/sync_ha_app_src.sh uit." >&2
      exit 1
    fi
  done
  echo "HA App-bron is synchroon."
  exit 0
fi

mkdir -p "$SRC"
for item in hems web pyproject.toml uv.lock README.md; do
  rm -rf "${SRC:?}/$item"
  cp -a "$ROOT/$item" "$SRC/$item"
done
find "$SRC" -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
find "$SRC" -name '*.pyc' -delete 2>/dev/null || true
echo "HA App-bron gesynchroniseerd naar $SRC"
