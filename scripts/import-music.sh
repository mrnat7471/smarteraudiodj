#!/bin/sh
set -eu

if [ "$#" -ne 1 ]; then
  echo "Usage: $0 /absolute/path/to/music" >&2
  exit 2
fi

MUSIC_DIR=$1
if [ ! -d "$MUSIC_DIR" ]; then
  echo "Music directory does not exist: $MUSIC_DIR" >&2
  exit 2
fi

docker compose run --rm \
  -e RUN_MIGRATIONS=0 \
  -e SEED_DEMO=0 \
  -v "$MUSIC_DIR:/imports:ro" \
  backend python manage.py import_music /imports

docker compose exec -T backend python manage.py shell -c \
  'from scheduling.services import replenish_station; from stations.models import Station; print({s.slug: replenish_station(s) for s in Station.objects.filter(active=True)})'
