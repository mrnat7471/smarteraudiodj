#!/usr/bin/env python3
"""Mix preview renderer (the `mixpreview` service).

Renders Song A -> overlay -> Song B through the *same* transitions.liq,
`cross` set-up and loudness normalisation as radio.liq, faster than real
time, to an MP3 in the shared media volume. The backend computes the plan and
annotations exactly as it does for live playout and POSTs them here:

    POST /render  {"name": "...", "a_uri": "...", "a_meta": {...},
                   "b_uri": "...", "b_meta": {...}}
    -> {"path": "previews/<name>.mp3"}

Separate from the live engine, so a preview can never disturb the stream.
"""

import json
import os
import re
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MEDIA = "/app/media"
OUT_DIR = os.path.join(MEDIA, "previews")
ALLOWED_ROOTS = (MEDIA + "/", "/azuracast/stations/")
TOKEN = os.getenv("LIQUIDSOAP_CALLBACK_TOKEN", "")

LIQ = r'''
settings.init.allow_root := true
settings.log.stdout := true
settings.log.level := 3
settings.frame.duration := 0.02
%include "/app/transitions.liq"
pending = ref([
  request.create("annotate:{meta_a}:{a}"),
  request.create("annotate:{meta_b}:{b}")
])
def next() =
  if list.is_empty(pending()) then null() else
    r = list.hd(default=request.create(""), pending())
    pending := list.tl(pending())
    r
  end
end
q = request.dynamic(synchronous=true, next)
# As radio.liq: cross with the same transition, then loudness normalisation.
s = cross(duration=3., fun (a, b) -> sad_transition(a, b), q)
s = normalize(target=-14.0, s)
clock.assign_new(sync="none", [s])
output.file(%mp3(bitrate=192, samplerate=44100, stereo=true), fallible=true, on_stop=shutdown, "{out}", s)
'''


def liq_string(value):
    """Escape for a Liquidsoap double-quoted string."""
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def annotate(meta):
    # annotate:key="value",...: inside a Liquidsoap string literal.
    return ",".join(f'{k}=\\"{liq_string(liq_string(v))}\\"' for k, v in meta.items() if re.fullmatch(r"[a-z_]+", k))


def allowed(path):
    real = os.path.realpath(path)
    return any(real.startswith(root) for root in ALLOWED_ROOTS) and os.path.isfile(real)


def render(job):
    name = job.get("name", "")
    if not re.fullmatch(r"[a-f0-9]{16,64}", name):
        raise ValueError("bad name")
    for key in ("a_uri", "b_uri"):
        if not allowed(job[key]):
            raise ValueError(f"{key} is not a readable media file: {job[key]}")
    for key in ("sad_overlay_uri", "sad_bed_uri"):
        uri = job["b_meta"].get(key)
        if uri and not allowed(uri):
            raise ValueError(f"{key} is not a readable media file: {uri}")
    os.makedirs(OUT_DIR, exist_ok=True)
    final = os.path.join(OUT_DIR, name + ".mp3")
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "out.mp3")
        script = os.path.join(tmp, "render.liq")
        with open(script, "w") as fh:
            fh.write(LIQ.format(meta_a=annotate(job["a_meta"]), meta_b=annotate(job["b_meta"]),
                                a=liq_string(job["a_uri"]), b=liq_string(job["b_uri"]), out=liq_string(out)))
        proc = subprocess.run(["liquidsoap", script], capture_output=True, text=True, timeout=150)
        if proc.returncode != 0 or not os.path.exists(out):
            raise RuntimeError("Liquidsoap could not render the preview:\n" + (proc.stdout + proc.stderr)[-1500:])
        plan_lines = [l for l in proc.stdout.splitlines() if "Overlay plan" in l]
        try:
            os.replace(out, final)
        except OSError:  # different filesystem
            _copy(out, final)
    return {"path": "previews/" + name + ".mp3", "engine_log": plan_lines[-1].split("] ", 1)[-1] if plan_lines else ""}


def _copy(src, dst):
    import shutil
    shutil.copyfile(src, dst + ".part")
    os.replace(dst + ".part", dst)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/render" or not TOKEN or self.headers.get("X-Playout-Token") != TOKEN:
            return self.reply(403, {"detail": "forbidden"})
        try:
            job = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            self.reply(200, render(job))
        except (ValueError, KeyError) as exc:
            self.reply(400, {"detail": str(exc)})
        except Exception as exc:  # noqa: BLE001 - reported to the backend
            self.reply(500, {"detail": str(exc)[-1500:]})

    def reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        print("preview:", fmt % args, flush=True)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8099), Handler).serve_forever()
