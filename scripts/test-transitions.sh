#!/bin/sh
# Render cue-aware jingle transitions through the pinned Liquidsoap engine
# and verify the rendered audio timeline. Requires the Compose images to be
# built (`docker compose build liquidsoap`). Pass scenario names to run a
# subset, or --keep to keep the rendered WAV files.
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
exec docker compose -f "$ROOT/compose.yaml" run --rm --no-deps -T \
  --entrypoint python3 \
  -v "$ROOT/backend:/backend:ro" \
  -v "$ROOT/liquidsoap:/app-src:ro" \
  liquidsoap /app-src/tests/render_transitions.py --backend /backend --liq /app-src/transitions.liq "$@"
