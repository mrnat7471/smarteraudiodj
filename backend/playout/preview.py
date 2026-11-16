"""Mix previews: hear Song A -> AI DJ link / shoutout / traffic -> Song B
exactly as the live engine will mix it.

The plan and the engine annotations are built with the same functions live
playout uses (transition window, plan_transition, liquidsoap_annotations,
the traffic bed). The `mixpreview` service renders them through the same
transitions.liq and loudness normalisation as radio.liq. Only the songs are
trimmed: Song A starts PREROLL seconds before the transition and Song B stops
TAIL seconds after its vocal cue.
"""

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from django.conf import settings

from .services import (
    MEDIA_ROOT_IN_ENGINE, mixing_for_station, station_bed, track_cues, track_uri,
)
from .transitions import (
    liquidsoap_annotations, ms_to_seconds, plan_transition, resolve_outro, to_ms, transition_window_ms,
)

PREROLL_MS = 8000   # of Song A before the transition window
TAIL_MS = 8000      # of Song B after its vocal cue
KEEP_SECONDS = 24 * 3600
RENDERER = os.getenv("MIX_PREVIEW_URL", "http://mixpreview:8099/render")


class PreviewError(RuntimeError):
    pass


def _range(track):
    cues = track_cues(track)
    duration = to_ms(track.duration or 0)
    cue_in = cues.cue_in_ms if cues and cues.cue_in_ms is not None else 0
    cue_out = cues.cue_out_ms if cues and cues.cue_out_ms is not None else duration
    if not (0 <= cue_in < cue_out):
        cue_in, cue_out = 0, duration
    return cues, cue_in, cue_out


def build_job(station, song_a, song_b, voice_file, voice_seconds, item_type):
    """The render job and a timeline of what you will hear (seconds into the preview)."""
    if song_a is None or song_b is None:
        raise PreviewError("A preview needs a song before and a song after.")
    mixing = mixing_for_station(station)
    bed, bed_uri = station_bed(station) if item_type == "traffic" else (None, "")
    a_cues, a_in, a_out = _range(song_a)
    b_cues, b_in, b_out = _range(song_b)
    window = transition_window_ms(a_cues, b_cues, mixing, min_ms=bed.fade_out_ms if bed else 0)
    plan = plan_transition(a_cues, b_cues, to_ms(voice_seconds), mixing, window_limit_ms=window, bed=bed)
    overlay_uri = MEDIA_ROOT_IN_ENGINE + voice_file
    annotations = liquidsoap_annotations(plan, window, overlay_uri, "preview", "A", bed_uri=bed_uri if bed else "")

    # Song A: only its last part; long enough that its end buffer is under half of it.
    a_start = max(a_in, a_out - max(window + PREROLL_MS, 2 * window + 1000))
    # Song B: until TAIL after its vocal cue, again more than twice the window.
    vocal_rel = plan.song_b_vocal_ms - plan.song_b_start_ms
    b_end = min(b_out, b_in + max(vocal_rel + TAIL_MS, 2 * window + 1000))
    a_meta = {"item_type": "track", "queue_item": "A", "liq_cue_in": ms_to_seconds(a_start), "liq_cue_out": ms_to_seconds(a_out),
              "liq_cross_duration": ms_to_seconds(window), "sad_outro": ms_to_seconds(resolve_outro(a_cues).value_ms)}
    b_meta = {"item_type": "track", "queue_item": "B", "liq_cue_in": ms_to_seconds(b_in), "liq_cue_out": ms_to_seconds(b_end),
              "liq_cross_duration": "1.000", **annotations}

    # Timeline in preview seconds: the transition starts `window` before Song A ends.
    a_end = (a_out - a_start) / 1000
    origin = a_end - plan.song_a_outro_ms / 1000   # plan t=0 (Song A outro start)
    at = lambda ms: round(origin + ms / 1000, 2)
    markers = [{"at": at(plan.song_a_end_ms), "label": "Song A ends"}]
    if plan.bed_envelope is not None:
        markers.append({"at": at(plan.bed_start_ms), "label": "Bed starts"})
    label = {"traffic": "Traffic", "presenter": "Speech"}.get(item_type, "Overlay")
    markers += [{"at": at(plan.jingle_start_ms), "label": f"{label} starts"},
                {"at": at(plan.song_b_start_ms), "label": "Song B starts"},
                {"at": at(plan.song_b_vocal_ms), "label": f"{label} ends · Song B vocals"}]
    job = {"a_uri": track_uri(song_a), "a_meta": a_meta, "b_uri": track_uri(song_b), "b_meta": b_meta}
    info = {
        "markers": sorted(markers, key=lambda m: m["at"]),
        "song_a": f"{song_a.artist} - {song_a.title}", "song_b": f"{song_b.artist} - {song_b.title}",
        "bed": bool(plan.bed_envelope is not None), "warnings": plan.warnings, "fallbacks": plan.fallbacks,
        "length": round(a_end + (plan.song_b_start_ms - plan.song_a_end_ms) / 1000 + (b_end - b_in) / 1000, 2),
    }
    return job, info


def render(station, song_a, song_b, voice_file, voice_seconds, item_type):
    job, info = build_job(station, song_a, song_b, voice_file, voice_seconds, item_type)
    name = hashlib.sha256(json.dumps(job, sort_keys=True).encode()).hexdigest()[:32]
    folder = Path(settings.MEDIA_ROOT) / "previews"
    target = folder / f"{name}.mp3"
    if not target.exists():  # same plan, same audio: reuse
        _cleanup(folder)
        request = urllib.request.Request(RENDERER, data=json.dumps({"name": name, **job}).encode(), method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "X-Playout-Token": os.getenv("LIQUIDSOAP_CALLBACK_TOKEN", "")})
        try:
            with urllib.request.urlopen(request, timeout=110) as response:
                json.load(response)
        except urllib.error.HTTPError as exc:
            detail = json.loads(exc.read() or b"{}").get("detail", str(exc))
            raise PreviewError(f"The preview could not be rendered: {detail[-400:]}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise PreviewError("The preview renderer is not running (mixpreview service).") from exc
    return {"url": f"{settings.MEDIA_URL.rstrip('/')}/previews/{name}.mp3", **info}


def _cleanup(folder):
    if not folder.exists():
        return
    cutoff = time.time() - KEEP_SECONDS
    for f in folder.glob("*.mp3"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass
