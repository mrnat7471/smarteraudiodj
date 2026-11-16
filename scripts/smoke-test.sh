#!/bin/sh
set -eu
API=${API_URL:-http://localhost:8001/api}
STREAM=${STREAM_URL:-http://localhost:8000/radio.mp3}
curl -fsS "$API/system/health/"
curl -fsS "$API/station/status/"
tmp_file=$(mktemp "${TMPDIR:-/tmp}/smarteraudiodj-stream.XXXXXX.mp3")
trap 'rm -f "$tmp_file"' EXIT
curl -fsS --max-time 12 "$STREAM" -o "$tmp_file" || test -s "$tmp_file"
ffprobe -v error -show_entries stream=codec_name,sample_rate,channels -of json "$tmp_file" | grep -q 'mp3'
echo "SMARTERaudiodj smoke test passed: API healthy and stream contains decodable MP3 audio."

