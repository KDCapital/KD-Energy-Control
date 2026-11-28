#!/usr/bin/env bash
# Stage een complete, zelfstandig bouwbare Home Assistant App op basis van deze repo.
# Gebruik: scripts/stage_ha_app.sh [doelmap]
#   standaard: dist/kd_energy_control
#   Home Assistant OS: scripts/stage_ha_app.sh /addons/kd_energy_control
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="${1:-$ROOT/dist/kd_energy_control}"
mkdir -p "$TARGET" "$TARGET/docker"

# Config zonder registry-image: Supervisor bouwt lokaal uit de staged context.
grep -v '^image:' "$ROOT/ha-app/config.yaml" > "$TARGET/config.yaml"
cp "$ROOT/ha-app/Dockerfile" "$TARGET/Dockerfile"
cp "$ROOT/ha-app/icon.png" "$TARGET/icon.png"
cp "$ROOT/ha-app/logo.png" "$TARGET/logo.png"
cp "$ROOT/ha-app/README.md" "$TARGET/README.md" 2>/dev/null || true
cp "$ROOT/docker/entrypoint.sh" "$TARGET/docker/entrypoint.sh"

for item in hems web pyproject.toml uv.lock README.md; do
  rm -rf "${TARGET:?}/$item"
  cp -a "$ROOT/$item" "$TARGET/$item"
done
cp "$ROOT/ha-app/README.md" "$TARGET/README.md" 2>/dev/null || true

find "$TARGET/hems" -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
find "$TARGET/hems" -type f -name '*.pyc' -delete 2>/dev/null || true

echo "Home Assistant App gestaged in: $TARGET"
echo "Kopieer deze map naar /addons op Home Assistant OS, of voeg de bovenliggende map toe als lokale add-on-repository."
