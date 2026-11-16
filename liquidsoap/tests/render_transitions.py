#!/usr/bin/env python3
"""Render real transitions through Liquidsoap and measure the audio.

Runs inside the Liquidsoap image (Python standard library only):

    ./scripts/test-transitions.sh

For each scenario:
  1. synthesise Song A, a jingle and Song B as pure tones at different
     frequencies. Song B changes frequency exactly at its vocal cue, which
     works as a "speech marker";
  2. schedule the transition with the production scheduler
     (backend/playout/transitions.py);
  3. render Song A -> Song B through liquidsoap/transitions.liq using the
     same `cross` set-up as radio.liq, faster than real time, to WAV;
  4. measure onsets, offsets and levels of every source with Goertzel
     filters and compare them with the schedule.

The frequencies are multiples of 50 Hz and the analysis window is 20 ms, so
each filter sees whole cycles and the tones do not leak into each other.
"""

import argparse
import importlib.util
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import wave

FREQ_A, FREQ_JINGLE, FREQ_B_INTRO, FREQ_B_VOCAL = 400, 1000, 1600, 2500
FREQ_SPEECH = 3200
FREQ_BED = 600
FREQ_AD1, FREQ_AD2 = 3200, 2000
TONE = 0.5          # source amplitude before mixing gains
WINDOW = 0.020      # analysis window (s)
HOP = 0.005         # analysis hop (s)
TOLERANCE = 0.030   # timing tolerance (s): one 20 ms engine frame + analysis
SONG_A_LENGTH = 40.0  # long enough that the half-length window cap stays clear
SONG_B_TAIL = 30.0    # Song B audio after its vocal cue

SCENARIOS = [
    # name,             A outro, B intro, jingle, extra options
    ("table-1",           5.0,  6.0, 15.0, {}),
    ("table-2",          15.0,  5.0, 10.0, {}),
    ("table-3",          10.0, 10.0, 20.0, {}),
    ("table-4",           8.0,  7.0, 10.0, {}),
    ("table-5",           3.0,  2.0, 12.0, {}),
    ("zero-outro-intro",  0.0,  0.0,  4.0, {}),
    ("jingle-shorter-than-intro", 4.0, 8.0, 3.0, {}),
    ("sub-second",        2.345, 1.678, 3.21, {}),
    ("mixed-formats",     6.0,  4.0,  7.5, {"jingle_rate": 48000, "jingle_channels": 1, "b_rate": 22050}),
    # Song B only 10 s long: the engine window is capped to half of it, so
    # the jingle must end early in the intro rather than over the vocals.
    ("short-song-b",      3.0,  6.0,  5.0, {"b_tail": 4.0}),
    # Shoutouts and traffic are mixed like jingles (mono speech voices).
    ("speech-overlay-long",  7.0, 10.0, 28.7,  {"jingle_channels": 1}),
    ("speech-overlay-short", 15.0, 8.0, 9.482, {"jingle_channels": 1}),
    # "Send metadata" on: the overlay is announced, then Song B on its vocals.
    ("announce-overlay",      5.0, 6.0, 15.0, {"announce": True}),
    ("announce-short-jingle", 4.0, 8.0, 3.0,  {"announce": True}),
    # No jingle: plain music crossfade anchored on Song A's outro cue.
    ("no-jingle-crossfade", 5.0, 6.0, 0.0, {"no_overlay": True}),
    ("no-jingle-no-outro",  0.0, 6.0, 0.0, {"no_overlay": True}),
    # Speech segments (traffic, shoutouts): the 9.48 s shoutout that the
    # engine used to drop, without and with a jingle after it.
    ("speech-segment",      5.0, 6.0, 0.0, {"speech": 9.482}),
    ("speech-then-jingle",  5.0, 6.0, 6.0, {"speech": 9.482}),
    # Emergency audio (no metadata at all) followed by speech: the case
    # where a traffic report was cut short live.
    ("plain-then-speech",   0.0, 6.0, 0.0, {"speech": 28.7, "plain_a": True}),
    # Traffic with a music bed: bed after Song A, 2 s lead-in, speech over the
    # ducked bed, Song B's intro under the end of the speech (bed fades out),
    # speech ending on the vocal cue.
    ("bed-long-speech",     5.0, 6.0, 15.0, {"bed": {}}),
    ("bed-short-speech",    5.0, 10.0, 4.0, {"bed": {}}),
    ("bed-over-song-a-end", 5.0, 6.0, 12.0, {"bed": {"start_offset_ms": -1000, "lead_ms": 3000}}),
    ("bed-no-intro",        5.0, 0.0, 8.0, {"bed": {}}),
    # Ad breaks: opening jingle over Song A's outro ending as the first advert
    # starts, adverts back to back with hard cuts, closing jingle from the last
    # advert into Song B's vocal cue. (jingle column = opening jingle)
    ("ad-break",              5.0, 6.0, 4.0, {"ads": (16.0, 12.0), "close": 8.0}),
    ("ad-break-long-opener",  5.0, 6.0, 8.0, {"ads": (16.0, 12.0), "close": 3.0}),
    ("ad-break-no-jingles",   5.0, 6.0, 0.0, {"ads": (16.0, 12.0), "close": 0.0}),
]

LIQ_LIST = r'''
settings.init.allow_root := true
settings.log.stdout := true
settings.log.level := 3
%include "{liq_lib}"
pending = ref([{requests}])
def next() =
  if list.is_empty(pending()) then null() else
    r = list.hd(default=request.create(""), pending())
    pending := list.tl(pending())
    r
  end
end
q = request.dynamic(synchronous=true, next)
s = cross(duration=3., fun (a, b) -> sad_transition(a, b), q)
clock.assign_new(sync="none", [s])
s.on_metadata(fun (m) -> print("METADATA #{{source.time(s)}} #{{list.assoc(default=list.assoc(default='', 'title', m), 'queue_item', m)}}"))
output.file(%wav(stereo=true), fallible=true, on_stop=shutdown, "{out}", s)
'''


def run_speech(sched, liq_lib, d, name, a_outro, b_intro, jingle, opts):
    """Song A -> speech segment -> (optional jingle overlay) -> Song B."""
    speech = opts["speech"]
    a_path, s_path, j_path, b_path, out = (os.path.join(d, n) for n in ("a.wav", "s.wav", "jingle.wav", "b.wav", "out.wav"))
    write_tone(s_path, [(speech, FREQ_SPEECH)], channels=1)  # voices are mono
    b_len = b_intro + SONG_B_TAIL
    song_a = sched.TrackCues.from_seconds(duration=SONG_A_LENGTH, cue_in=0, cue_out=SONG_A_LENGTH, outro_start=SONG_A_LENGTH - a_outro)
    song_b = sched.TrackCues.from_seconds(duration=b_len, cue_in=0, cue_out=b_len, vocal_start=b_intro)
    mixing = sched.MixingSettings()
    # Exactly what playout/services.py sends.
    a_window = sched.transition_window_ms(song_a, None, mixing, overlay_follows=False)
    overlay_window = sched.transition_window_ms(None, song_b, mixing) if jingle else None
    start, end = sched.segment_windows(sched.to_ms(speech), overlay_window)
    meta_a = {"item_type": "track", "queue_item": "A", "liq_cross_duration": sched.ms_to_seconds(a_window), "sad_outro": sched.ms_to_seconds(sched.to_ms(a_outro))}
    if opts.get("plain_a"):
        meta_a = {"title": "Emergency"}  # next_track.py's fallback carries no metadata
    meta_s = {"item_type": "presenter", "queue_item": "S", "liq_cross_duration": sched.ms_to_seconds(end),
              "liq_cross_start_duration": sched.ms_to_seconds(start), "sad_outro": "0.000"}
    meta_b = {"item_type": "track", "queue_item": "B", "liq_cross_duration": "1.000",
              "liq_cross_start_duration": sched.ms_to_seconds(min(end, sched.half_length_cap(sched.to_ms(b_len))))}
    plan = None
    if jingle:
        window = min(sched.transition_window_ms(None, song_b, mixing), end)
        plan = sched.plan_transition(None, song_b, sched.to_ms(jingle), mixing, window_limit_ms=window)
        meta_b.update(sched.liquidsoap_annotations(plan, window, j_path, "J", "S"))
    requests = ",\n  ".join(f'request.create("annotate:{annotate(m)}:{p}")' for m, p in ((meta_a, a_path), (meta_s, s_path), (meta_b, b_path)))
    script = os.path.join(d, "render.liq")
    with open(script, "w") as fh:
        fh.write(LIQ_LIST.format(liq_lib=liq_lib, requests=requests, out=out))
    proc = subprocess.run(["liquidsoap", script], capture_output=True, text=True, timeout=300)
    if proc.returncode != 0 or not os.path.exists(out):
        raise RuntimeError(f"{name}: Liquidsoap failed\n{proc.stdout[-3000:]}")
    rate, x = read_wav(out)
    a_end = SONG_A_LENGTH
    lo, hi = a_end - 1.0, a_end + speech + (jingle or 0) + b_intro + 2.0
    freqs = (FREQ_A, FREQ_SPEECH, FREQ_JINGLE, FREQ_B_INTRO, FREQ_B_VOCAL)
    frames = [(t + lo, a) for t, a in analyse(rate, x[int(lo * rate):int(hi * rate)], freqs)]
    failures = []
    # Mono speech is up-mixed with an equal-power law (-3 dB).
    s_level = TONE / math.sqrt(2) / 2
    s_on, s_off = first_above(frames, FREQ_SPEECH, s_level), last_above(frames, FREQ_SPEECH, s_level)
    a_off = last_above(frames, FREQ_A, 0.02)
    if s_on is None:
        return [f"the speech segment never played"], "speech missing"
    if abs(s_on - a_end) > TOLERANCE: failures.append(f"speech should start as Song A ends ({a_end:.3f}s), measured {s_on:.3f}s")
    if a_off is not None and a_off > s_on + TOLERANCE: failures.append(f"Song A ({a_off:.3f}s) overlaps the speech ({s_on:.3f}s)")
    if abs((s_off - s_on) - speech) > 2 * TOLERANCE: failures.append(f"speech played {s_off - s_on:.3f}s of {speech}s")
    check_metadata(failures, proc.stdout, "S", a_end)
    if plan is None:
        b_on = first_above(frames, FREQ_B_INTRO, 0.1)
        if b_on is None or abs(b_on - (s_on + speech)) > TOLERANCE: failures.append(f"Song B should follow the speech at {s_on + speech:.3f}s, measured {b_on!r}")
        expected_total = a_end + speech + b_len
        check_metadata(failures, proc.stdout, "B", a_end + speech)
        summary = f"speech {s_on - a_end:.3f}-{s_off - a_end:.3f}s after Song A, Song B at {fmt(b_on, a_end)}"
    else:
        j_on, j_off = first_above(frames, FREQ_JINGLE, 0.02), last_above(frames, FREQ_JINGLE, 0.02)
        vocal = first_above(frames, FREQ_B_VOCAL, TONE / 2)
        seg_end = s_on + speech
        if j_on is None or j_on < seg_end - TOLERANCE: failures.append(f"jingle must not overlap the speech (jingle {j_on!r}, speech ends {seg_end:.3f}s)")
        if j_off is not None and vocal is not None and abs(vocal - j_off) > TOLERANCE: failures.append(f"vocal {vocal:.3f}s should meet the jingle end {j_off:.3f}s")
        expected_total = seg_end + plan.song_b_start_ms / 1000 + b_len
        summary = f"speech {s_on - a_end:.3f}-{s_off - a_end:.3f}s, jingle {fmt(j_on, a_end)}-{fmt(j_off, a_end)}, vocal {fmt(vocal, a_end)} (rel. Song A end)"
    silent = [t for t, a in frames if a_end - 0.5 <= t <= hi - 0.5 and max(a.values()) < 0.01]
    if silent: failures.append(f"silence at {silent[0]:.3f}s ({len(silent)} windows)")
    total = len(x) / rate
    if abs(total - expected_total) > 3 * TOLERANCE: failures.append(f"programme length {total:.3f}s, expected {expected_total:.3f}s")
    return failures, summary


def load_scheduler(backend):
    path = os.path.join(backend, "playout", "transitions.py")
    spec = importlib.util.spec_from_file_location("sad_transitions", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations via sys.modules
    spec.loader.exec_module(module)
    return module


def write_tone(path, segments, rate=44100, channels=2):
    """segments: [(seconds, frequency)] at amplitude TONE, sample-exact."""
    frames = bytearray()
    for seconds, freq in segments:
        n = int(round(seconds * rate))
        for i in range(n):
            v = int(TONE * 32767 * math.sin(2 * math.pi * freq * i / rate)) if freq else 0
            frames += struct.pack("<h", v) * channels
    with wave.open(path, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))


def read_wav(path):
    """Read Liquidsoap's streamed WAV (its header length may be a placeholder)."""
    raw = open(path, "rb").read()
    channels, rate = struct.unpack("<HI", raw[22:28])
    data = raw[raw.index(b"data") + 8:]
    n = len(data) // (2 * channels)
    samples = struct.unpack("<%dh" % (n * channels), data[: n * channels * 2])
    return rate, [samples[i * channels] / 32768.0 for i in range(n)]


def analyse(rate, x, freqs):
    """Return [(centre_time, {freq: amplitude})] for sliding windows."""
    win, hop = int(rate * WINDOW), int(rate * HOP)
    coeffs = {f: 2 * math.cos(2 * math.pi * f / rate) for f in freqs}
    out = []
    for start in range(0, len(x) - win, hop):
        seg = x[start:start + win]
        amps = {}
        for f, k in coeffs.items():
            s1 = s2 = 0.0
            for v in seg:
                s0 = v + k * s1 - s2
                s2, s1 = s1, s0
            amps[f] = 2 * math.sqrt(max(s1 * s1 + s2 * s2 - k * s1 * s2, 0.0)) / win
        out.append(((start + win / 2) / rate, amps))
    return out


def first_above(frames, freq, threshold, after=0.0):
    for t, a in frames:
        if t >= after and a[freq] >= threshold:
            return t
    return None


def last_above(frames, freq, threshold):
    found = None
    for t, a in frames:
        if a[freq] >= threshold:
            found = t
    return found


def level_at(frames, freq, t):
    best = min(frames, key=lambda f: abs(f[0] - t))
    return best[1][freq]


LIQ = r'''
settings.init.allow_root := true
settings.log.stdout := true
settings.log.level := 3
%include "{liq_lib}"
# Synchronous resolution: with an unsynced (faster than real time) clock an
# asynchronously prefetched queue could be momentarily unready and stop the
# fallible output.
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
s = cross(duration=3., fun (a, b) -> sad_transition(a, b), q)
clock.assign_new(sync="none", [s])
s.on_metadata(fun (m) -> print("METADATA #{{source.time(s)}} #{{list.assoc(default=list.assoc(default='', 'title', m), 'queue_item', m)}}"))
output.file(%wav(stereo=true), fallible=true, on_stop=shutdown, "{out}", s)
'''


def annotate(meta):
    """Annotate prefix, escaped for embedding in a Liquidsoap string literal."""
    return ",".join(f'{k}=\\"{v}\\"' for k, v in meta.items())


def run_scenario(sched, liq_lib, workdir, name, a_outro, b_intro, jingle, opts):
    d = os.path.join(workdir, name)
    os.makedirs(d)
    a_path, j_path, b_path, out = (os.path.join(d, n) for n in ("a.wav", "jingle.wav", "b.wav", "out.wav"))
    write_tone(a_path, [(SONG_A_LENGTH, FREQ_A)])
    write_tone(j_path, [(jingle, FREQ_JINGLE)], rate=opts.get("jingle_rate", 44100), channels=opts.get("jingle_channels", 2))
    b_tail = opts.get("b_tail", SONG_B_TAIL)
    write_tone(b_path, [(b_intro, FREQ_B_INTRO), (b_tail, FREQ_B_VOCAL)], rate=opts.get("b_rate", 44100))

    mixing = sched.MixingSettings()
    if "ads" in opts:
        return run_ad_break(sched, liq_lib, d, name, a_outro, b_intro, jingle, opts)
    if "bed" in opts:
        return run_bed(sched, liq_lib, d, name, a_outro, b_intro, jingle, opts)
    if "speech" in opts:
        return run_speech(sched, liq_lib, d, name, a_outro, b_intro, jingle, opts)
    if opts.get("no_overlay"):
        return run_crossfade(sched, liq_lib, d, name, a_outro, b_intro, opts)
    song_a = sched.TrackCues.from_seconds(duration=SONG_A_LENGTH, cue_in=0, cue_out=SONG_A_LENGTH,
                                          outro_start=SONG_A_LENGTH - a_outro)
    b_len = b_intro + b_tail
    song_b = sched.TrackCues.from_seconds(duration=b_len, cue_in=0, cue_out=b_len, vocal_start=b_intro)
    window = sched.transition_window_ms(song_a, song_b, mixing)
    plan = sched.plan_transition(song_a, song_b, sched.to_ms(jingle), mixing, window_limit_ms=window)
    meta_a = {"item_type": "track", "queue_item": "A", "liq_cross_duration": sched.ms_to_seconds(window),
              "sad_outro": sched.ms_to_seconds(plan.song_a_outro_ms)}
    meta_b = {"item_type": "track", "queue_item": "B", "liq_cross_duration": "1.000",
              **sched.liquidsoap_annotations(plan, window, j_path, "J", "A")}
    if opts.get("announce"):
        meta_b.update({"sad_overlay_announce": "1", "sad_overlay_title": "JINGLE", "sad_overlay_artist": "Station"})
    script = os.path.join(d, "render.liq")
    with open(script, "w") as fh:
        fh.write(LIQ.format(liq_lib=liq_lib, meta_a=annotate(meta_a), meta_b=annotate(meta_b), a=a_path, b=b_path, out=out))
    proc = subprocess.run(["liquidsoap", script], capture_output=True, text=True, timeout=300)
    if proc.returncode != 0 or not os.path.exists(out):
        raise RuntimeError(f"{name}: Liquidsoap failed\n{proc.stdout[-3000:]}\n{proc.stderr[-3000:]}")

    rate, x = read_wav(out)
    origin = SONG_A_LENGTH - plan.song_a_outro_ms / 1000  # outro start in output time
    sec = lambda ms: origin + ms / 1000
    true_vocal = sec(plan.song_b_start_ms) + b_intro       # where the marker really is
    capped = plan.song_b_intro_ms != round(b_intro * 1000)
    # Analyse only the transition region (pure Python is slow).
    lo = max(0.0, origin - 1.0)
    hi = min(len(x) / rate, true_vocal + 3.0)
    frames = [(t + lo, a) for t, a in analyse(rate, x[int(lo * rate):int(hi * rate)],
                                              (FREQ_A, FREQ_JINGLE, FREQ_B_INTRO, FREQ_B_VOCAL))]
    m = mixing
    failures = []

    def check(label, measured, expected, tol=TOLERANCE):
        ok = measured is not None and abs(measured - expected) <= tol
        if not ok:
            failures.append(f"{label}: measured {measured!r} expected {expected:.3f}±{tol}")
        return measured

    def check_level(label, measured, expected, rel=0.15):
        if abs(measured - expected) > max(rel * expected, 0.01):
            failures.append(f"{label}: level {measured:.3f} expected {expected:.3f}")

    # Timing: half-level crossings of each source's starting level.
    a_end = check("Song A end", last_above(frames, FREQ_A, 0.02), sec(plan.song_a_end_ms))
    j_on = check("jingle start", first_above(frames, FREQ_JINGLE, 0.02), sec(plan.jingle_start_ms))
    j_off = check("jingle end", last_above(frames, FREQ_JINGLE, 0.02), sec(plan.jingle_end_ms))
    b_first_gain = plan.song_b_envelope.points[0][1]
    b_freq = FREQ_B_INTRO if plan.song_b_intro_ms else FREQ_B_VOCAL
    b_on = check("Song B start", first_above(frames, b_freq, TONE * b_first_gain / 2), sec(plan.song_b_start_ms))
    vocal = check("Song B vocal", first_above(frames, FREQ_B_VOCAL, TONE / 2), true_vocal)

    if a_end is not None and b_on is not None and b_on + TOLERANCE < a_end:
        failures.append(f"Songs overlap: Song B at {b_on:.3f}s before Song A ends at {a_end:.3f}s")
    if j_on is not None and j_off is not None:
        check("jingle played in full", j_off - j_on, jingle, tol=2 * TOLERANCE)
    if vocal is not None and j_off is not None:
        if capped:
            if j_off > vocal + TOLERANCE:
                failures.append(f"capped window: jingle ends {j_off:.3f}s after the vocal cue {vocal:.3f}s")
        else:
            check("vocal cue meets jingle end", vocal - j_off, 0.0)

    # Levels.
    js, je, bs = sec(plan.jingle_start_ms), sec(plan.jingle_end_ms), sec(plan.song_b_start_ms)
    if js - origin > 0.1 and js < sec(plan.song_a_end_ms):
        check_level("Song A before jingle", level_at(frames, FREQ_A, js - 0.05), TONE * m.song_a_normal_volume)
    duck_done = js + m.song_a_duck_fade_ms / 1000 + 0.03
    if duck_done < sec(plan.song_a_end_ms) - 0.03:
        check_level("Song A ducked", level_at(frames, FREQ_A, duck_done), TONE * m.song_a_under_jingle_volume)
    if je - js > 0.4:
        # Liquidsoap up-mixes mono to stereo with an equal-power (-3 dB) law.
        pan = 1 / math.sqrt(2) if opts.get("jingle_channels", 2) == 1 else 1.0
        check_level("jingle level", level_at(frames, FREQ_JINGLE, (js + je) / 2), TONE * m.jingle_volume * pan)
    rise_start = plan.song_b_envelope.points[-2][0] / 1000 + origin if len(plan.song_b_envelope.points) > 1 else None
    if plan.song_b_intro_ms and rise_start and rise_start - max(bs, js) > 0.06:
        check_level("Song B under jingle", level_at(frames, FREQ_B_INTRO, rise_start - 0.03), TONE * m.song_b_under_jingle_volume)
    check_level("Song B at vocal", level_at(frames, FREQ_B_VOCAL, true_vocal + 0.03), TONE * m.song_b_normal_volume)
    if plan.song_b_intro_ms >= 200:
        # Just before the first "syllable" Song B must already be near full.
        before = level_at(frames, FREQ_B_INTRO, true_vocal - 0.02)
        if before < 0.8 * TONE * m.song_b_normal_volume:
            failures.append(f"Song B only at {before:.3f} 20 ms before its vocal cue")

    # Continuity: Song B plays without interruption through the hand-back
    # from the transition to the rest of the track.
    b_frames = [(t, a) for t, a in frames if bs + 0.03 <= t <= hi - 0.03]
    holes = [t for t, a in b_frames if a[FREQ_B_INTRO] < 0.03 and a[FREQ_B_VOCAL] < 0.03]
    if holes:
        failures.append(f"Song B drops out at {holes[0]:.3f}s ({len(holes)} windows)")
    # The whole programme length proves nothing was dropped or repeated.
    expected_total = sec(plan.song_b_start_ms) + b_len
    total = len(x) / rate
    if abs(total - expected_total) > 2 * TOLERANCE:
        failures.append(f"programme length {total:.3f}s, expected {expected_total:.3f}s")
    # No unnecessary silence anywhere in the transition.
    silent = [t for t, a in frames if origin <= t <= bs + 1 and max(a.values()) < 0.01]
    if silent:
        failures.append(f"silence at {silent[0]:.3f}s ({len(silent)} windows)")

    if opts.get("announce"):
        events = sorted((t, name) for name, times in metadata_times(proc.stdout).items() for t in times if name in ("B", "JINGLE"))
        expected = [("JINGLE", sec(plan.jingle_start_ms)), ("B", sec(plan.song_b_vocal_ms))]
        if plan.song_b_start_ms < plan.jingle_start_ms:
            expected.insert(0, ("B", sec(plan.song_b_start_ms)))
        got = [name for _, name in events]
        if got != [n for n, _ in expected] or any(abs(t - e) > 0.1 for (t, _), (_, e) in zip(events, expected)):
            failures.append(f"announcements {[(n, round(t, 3)) for t, n in events]}, expected {[(n, round(e, 3)) for n, e in expected]}")
    else:
        check_metadata(failures, proc.stdout, "B", sec(plan.song_b_start_ms))
    summary = (f"A={a_outro:g}s B={b_intro:g}s J={jingle:g}s -> jingle {plan.jingle_start_ms/1000:g}-{plan.jingle_end_ms/1000:g}s, "
               f"B starts {plan.song_b_start_ms/1000:g}s, gap {plan.gap_ms/1000:g}s | measured (rel. outro): "
               f"A end {fmt(a_end, origin)}, jingle {fmt(j_on, origin)}-{fmt(j_off, origin)}, "
               f"B {fmt(b_on, origin)}, vocal {fmt(vocal, origin)}")
    return failures, summary


def run_bed(sched, liq_lib, d, name, a_outro, b_intro, speech, opts):
    """Song A -> bed + traffic speech -> Song B, as playout/services.py plans it."""
    a_path, s_path, bed_path, b_path, out = (os.path.join(d, n) for n in ("a.wav", "s.wav", "bed.wav", "b.wav", "out.wav"))
    write_tone(s_path, [(speech, FREQ_JINGLE)], channels=1)  # voices are mono
    write_tone(bed_path, [(60.0, FREQ_BED)])
    b_len = b_intro + SONG_B_TAIL
    song_a = sched.TrackCues.from_seconds(duration=SONG_A_LENGTH, cue_in=0, cue_out=SONG_A_LENGTH, outro_start=SONG_A_LENGTH - a_outro)
    song_b = sched.TrackCues.from_seconds(duration=b_len, cue_in=0, cue_out=b_len, vocal_start=b_intro)
    mixing = sched.MixingSettings()
    bed = sched.BedSettings(bed_ms=60000, **opts["bed"])
    window = sched.transition_window_ms(song_a, song_b, mixing, min_ms=bed.fade_out_ms)
    plan = sched.plan_transition(song_a, song_b, sched.to_ms(speech), mixing, window_limit_ms=window, bed=bed)
    meta_a = {"item_type": "track", "queue_item": "A", "liq_cross_duration": sched.ms_to_seconds(window),
              "sad_outro": sched.ms_to_seconds(plan.song_a_outro_ms)}
    meta_b = {"item_type": "track", "queue_item": "B", "liq_cross_duration": "1.000",
              **sched.liquidsoap_annotations(plan, window, s_path, "T", "A", bed_uri=bed_path)}
    script = os.path.join(d, "render.liq")
    with open(script, "w") as fh:
        fh.write(LIQ.format(liq_lib=liq_lib, meta_a=annotate(meta_a), meta_b=annotate(meta_b), a=a_path, b=b_path, out=out))
    proc = subprocess.run(["liquidsoap", script], capture_output=True, text=True, timeout=300)
    if proc.returncode != 0 or not os.path.exists(out):
        raise RuntimeError(f"{name}: Liquidsoap failed\n{proc.stdout[-3000:]}\n{proc.stderr[-3000:]}")
    rate, x = read_wav(out)
    origin = SONG_A_LENGTH - plan.song_a_outro_ms / 1000
    sec = lambda ms: origin + ms / 1000
    a_end, bed_on, bs = sec(plan.song_a_end_ms), sec(plan.bed_start_ms), sec(plan.song_b_start_ms)
    ss, se = sec(plan.jingle_start_ms), sec(plan.jingle_end_ms)
    true_vocal = bs + b_intro
    lo, hi = max(0.0, origin - 1.0), min(len(x) / rate, true_vocal + 3.0)
    freqs = (FREQ_A, FREQ_JINGLE, FREQ_BED, FREQ_B_INTRO, FREQ_B_VOCAL)
    frames = [(t + lo, a) for t, a in analyse(rate, x[int(lo * rate):int(hi * rate)], freqs)]
    failures = []

    def check(label, measured, expected, tol=TOLERANCE):
        if measured is None or abs(measured - expected) > tol:
            failures.append(f"{label}: measured {measured!r} expected {expected:.3f}±{tol}")
        return measured

    def check_level(label, measured, expected, rel=0.15):
        if abs(measured - expected) > max(rel * expected, 0.01):
            failures.append(f"{label}: level {measured:.3f} expected {expected:.3f}")

    if bed_on < a_end:
        # Song A fades to silence under the bed: gone by its end, not before the fade.
        a_off = last_above(frames, FREQ_A, 0.02)
        if a_off is None or not (a_end - 0.1 <= a_off <= a_end + TOLERANCE):
            failures.append(f"Song A should fade out by {a_end:.3f}s, last heard {a_off!r}")
    else:
        check("Song A end", last_above(frames, FREQ_A, 0.02), a_end)
    check("bed start", first_above(frames, FREQ_BED, 0.02), bed_on)
    s_on = check("speech start", first_above(frames, FREQ_JINGLE, 0.02), ss)
    s_off = check("speech end", last_above(frames, FREQ_JINGLE, 0.02), se)
    b_gain = plan.song_b_envelope.points[0][1]
    b_freq = FREQ_B_INTRO if b_intro else FREQ_B_VOCAL
    b_on = check("Song B start", first_above(frames, b_freq, TONE * b_gain / 2), bs)
    vocal = check("Song B vocal", first_above(frames, FREQ_B_VOCAL, TONE / 2), true_vocal)
    # The bed has faded out fade_out_ms after Song B starts (threshold 0.02 is
    # reached a little before the end of the linear fade).
    bed_off = last_above(frames, FREQ_BED, 0.02)
    fade = bed.fade_out_ms / 1000
    if bed_off is None or not (bs + fade * 0.5 - TOLERANCE <= bed_off <= bs + fade + TOLERANCE):
        failures.append(f"bed should fade out over {fade}s from Song B's start {bs:.3f}s, last heard {bed_off!r}")
    if s_on and s_off:
        check("speech played in full", s_off - s_on, speech, tol=2 * TOLERANCE)
    if vocal and s_off:
        check("vocal cue meets speech end", vocal - s_off, 0.0)
    if b_on is not None and b_on + TOLERANCE < a_end:
        failures.append(f"Songs overlap: Song B at {b_on:.3f}s before Song A ends at {a_end:.3f}s")
    # Levels: bed alone during the lead-in, ducked under the speech.
    lead_mid = (max(bed_on, a_end) + min(ss, bs)) / 2
    if min(ss, bs) - max(bed_on, a_end) > 0.6:
        check_level("bed lead-in", level_at(frames, FREQ_BED, lead_mid), TONE * bed.lead_volume)
    if min(se, bs) - ss > 0.8:
        check_level("bed under speech", level_at(frames, FREQ_BED, ss + bed.duck_ms / 1000 + 0.1), TONE * bed.under_voice_volume)
        check_level("speech level", level_at(frames, FREQ_JINGLE, ss + 0.4), TONE * mixing.jingle_volume / math.sqrt(2))
    if b_intro and se - max(bs, ss) > 1.0:
        check_level("Song B intro under speech", level_at(frames, FREQ_B_INTRO, se - 0.6), TONE * bed.intro_volume)
    holes = [t for t, a in frames if bs + 0.03 <= t <= hi - 0.03 and a[FREQ_B_INTRO] < 0.03 and a[FREQ_B_VOCAL] < 0.03]
    if holes:
        failures.append(f"Song B drops out at {holes[0]:.3f}s ({len(holes)} windows)")
    silent = [t for t, a in frames if origin <= t <= bs + 1 and max(a.values()) < 0.01]
    if silent:
        failures.append(f"silence at {silent[0]:.3f}s ({len(silent)} windows)")
    total, expected_total = len(x) / rate, bs + b_len
    if abs(total - expected_total) > 2 * TOLERANCE:
        failures.append(f"programme length {total:.3f}s, expected {expected_total:.3f}s")
    check_metadata(failures, proc.stdout, "B", bs)
    rel = lambda v: fmt(v, a_end)
    summary = (f"rel. Song A end: bed {rel(first_above(frames, FREQ_BED, 0.02))}-{rel(bed_off)}, speech {rel(s_on)}-{rel(s_off)}, "
               f"Song B {rel(b_on)}, vocal {rel(vocal)}")
    return failures, summary


def run_ad_break(sched, liq_lib, d, name, a_outro, b_intro, opening, opts):
    """Song A -> [opening jingle] -> advert 1 -> advert 2 -> [closing jingle] -> Song B,
    with the metadata playout/services.py sends for each item."""
    (ad1, ad2), closing = opts["ads"], opts["close"]
    paths = {n: os.path.join(d, n + ".wav") for n in ("a", "open", "ad1", "ad2", "close", "b", "out")}
    write_tone(paths["a"], [(SONG_A_LENGTH, FREQ_A)])
    write_tone(paths["ad1"], [(ad1, FREQ_AD1)])
    write_tone(paths["ad2"], [(ad2, FREQ_AD2)])
    if opening:
        write_tone(paths["open"], [(opening, FREQ_JINGLE)])
    if closing:
        write_tone(paths["close"], [(closing, FREQ_JINGLE)])
    b_len = b_intro + SONG_B_TAIL
    write_tone(paths["b"], [(b_intro, FREQ_B_INTRO), (SONG_B_TAIL, FREQ_B_VOCAL)])
    ms, sec_s = sched.to_ms, sched.ms_to_seconds
    advert = lambda length: sched.TrackCues(duration_ms=ms(length), cue_in_ms=0, cue_out_ms=ms(length), outro_start_ms=ms(length), vocal_start_ms=0)
    song_a = sched.TrackCues.from_seconds(duration=SONG_A_LENGTH, cue_in=0, cue_out=SONG_A_LENGTH, outro_start=SONG_A_LENGTH - a_outro)
    song_b = sched.TrackCues.from_seconds(duration=b_len, cue_in=0, cue_out=b_len, vocal_start=b_intro)
    mixing = sched.MixingSettings()
    a_window = sched.transition_window_ms(song_a, advert(ad1), mixing, overlay_follows=bool(opening))
    meta_a = {"item_type": "track", "queue_item": "A", "liq_cross_duration": sec_s(a_window), "sad_outro": sec_s(ms(a_outro))}
    s1, e1 = sched.segment_windows(ms(ad1), None)
    meta_1 = {"item_type": "advert", "queue_item": "AD1", "liq_cross_duration": sec_s(e1), "liq_cross_start_duration": sec_s(s1), "sad_outro": "0.000"}
    open_plan = None
    if opening:
        window = min(sched.transition_window_ms(song_a, advert(ad1), mixing), a_window)
        open_plan = sched.plan_transition(song_a, advert(ad1), ms(opening), mixing, window_limit_ms=window)
        meta_1.update(sched.liquidsoap_annotations(open_plan, window, paths["open"], "JO", "A"))
    overlay_window = sched.transition_window_ms(None, song_b, mixing) if closing else None
    s2, e2 = sched.segment_windows(ms(ad2), overlay_window)
    meta_2 = {"item_type": "advert", "queue_item": "AD2", "liq_cross_duration": sec_s(e2), "liq_cross_start_duration": sec_s(s2), "sad_outro": "0.000"}
    meta_b = {"item_type": "track", "queue_item": "B", "liq_cross_duration": "1.000",
              "liq_cross_start_duration": sec_s(min(e2, sched.half_length_cap(ms(b_len))))}
    close_plan = None
    if closing:
        window = min(sched.transition_window_ms(None, song_b, mixing), e2)
        close_plan = sched.plan_transition(None, song_b, ms(closing), mixing, window_limit_ms=window)
        meta_b.update(sched.liquidsoap_annotations(close_plan, window, paths["close"], "JC", "AD2"))
    requests = ",\n  ".join(f'request.create("annotate:{annotate(m)}:{p}")' for m, p in
                            ((meta_a, paths["a"]), (meta_1, paths["ad1"]), (meta_2, paths["ad2"]), (meta_b, paths["b"])))
    script = os.path.join(d, "render.liq")
    with open(script, "w") as fh:
        fh.write(LIQ_LIST.format(liq_lib=liq_lib, requests=requests, out=paths["out"]))
    proc = subprocess.run(["liquidsoap", script], capture_output=True, text=True, timeout=300)
    if proc.returncode != 0 or not os.path.exists(paths["out"]):
        raise RuntimeError(f"{name}: Liquidsoap failed\n{proc.stdout[-3000:]}")
    rate, x = read_wav(paths["out"])
    a_end = SONG_A_LENGTH
    lo, hi = a_end - a_outro - 1.0, a_end + (opening or 0) + ad1 + ad2 + (closing or 0) + b_intro + 3.0
    freqs = (FREQ_A, FREQ_JINGLE, FREQ_AD1, FREQ_AD2, FREQ_B_INTRO, FREQ_B_VOCAL)
    frames = [(t + lo, a) for t, a in analyse(rate, x[int(lo * rate):int(hi * rate)], freqs)]
    failures = []

    def check(label, measured, expected, tol=TOLERANCE):
        if measured is None or abs(measured - expected) > tol:
            failures.append(f"{label}: measured {measured!r} expected {expected:.3f}±{tol}")
        return measured

    on = lambda f, after=0.0: first_above(frames, f, 0.1, after)
    off = lambda f: last_above(frames, f, 0.1)
    check("Song A end", last_above(frames, FREQ_A, 0.02), a_end)
    ad1_at = a_end
    if open_plan:
        origin = a_end - open_plan.song_a_outro_ms / 1000
        ad1_at = origin + open_plan.song_b_start_ms / 1000
        check("opening jingle start", first_above(frames, FREQ_JINGLE, 0.02), origin + open_plan.jingle_start_ms / 1000)
        j_off = last_above([f for f in frames if f[0] < ad1_at + 1], FREQ_JINGLE, 0.1)
        check("opening jingle ends as advert 1 starts", j_off, ad1_at)
    a1_on, a1_off = check("advert 1 start", on(FREQ_AD1), ad1_at), off(FREQ_AD1)
    if a1_on and a1_off:
        check("advert 1 played in full", a1_off - a1_on, ad1, tol=2 * TOLERANCE)
    a2_on, a2_off = on(FREQ_AD2), off(FREQ_AD2)
    if a1_off is not None:
        check("advert 2 starts as advert 1 ends (hard cut)", a2_on, a1_off)
    if a2_on and a2_off:
        check("advert 2 played in full", a2_off - a2_on, ad2, tol=2 * TOLERANCE)
    # No crossfade: never two adverts, or an advert and a song, at once.
    # A hard cut can share one 20 ms engine frame, plus the 20 ms analysis
    # window straddling it; anything longer is a crossfade.
    overlap = [t for t, a in frames if (a[FREQ_AD1] > 0.05) + (a[FREQ_AD2] > 0.05) + (a[FREQ_A] > 0.05) + (a[FREQ_B_INTRO] > 0.05) > 1]
    runs, start = [], None
    for prev, t in zip([None] + overlap, overlap):
        if prev is None or t - prev > HOP * 1.5:
            start = t
            runs.append([start, t])
        else:
            runs[-1][1] = t
    long_runs = [(a, b) for a, b in runs if b - a > 0.045]
    if long_runs:
        failures.append(f"adverts crossfade with other audio at {long_runs[0][0]:.3f}s for {long_runs[0][1] - long_runs[0][0]:.3f}s")
    vocal = first_above(frames, FREQ_B_VOCAL, TONE / 2)
    if close_plan and a2_off is not None:
        # From the advert's end: at once, or later in the intro when the jingle is shorter than it.
        c_on = check("closing jingle start", on(FREQ_JINGLE, after=a2_off - 0.5), a2_off + close_plan.jingle_start_ms / 1000)
        c_off = off(FREQ_JINGLE)
        check("closing jingle ends on Song B's vocal", vocal, c_off if c_off else 0)
        if c_on and c_off:
            check("closing jingle played in full", c_off - c_on, closing, tol=2 * TOLERANCE)
    elif a2_off is not None:
        check("Song B follows advert 2", on(FREQ_B_INTRO), a2_off)
    silent = [t for t, a in frames if a_end - a_outro <= t <= (vocal or hi) and max(a.values()) < 0.01]
    if silent:
        failures.append(f"silence at {silent[0]:.3f}s ({len(silent)} windows)")
    rel = lambda v: fmt(v, a_end)
    summary = (f"rel. Song A end: advert 1 {rel(a1_on)}-{rel(a1_off)}, advert 2 {rel(a2_on)}-{rel(a2_off)}, Song B vocal {rel(vocal)}"
               + (f", opening jingle from {rel(on(FREQ_JINGLE))}" if open_plan else ""))
    return failures, summary


def run_crossfade(sched, liq_lib, d, name, a_outro, b_intro, opts):
    a_path, b_path, out = (os.path.join(d, n) for n in ("a.wav", "b.wav", "out.wav"))
    b_len = b_intro + SONG_B_TAIL
    song_a = sched.TrackCues.from_seconds(duration=SONG_A_LENGTH, cue_in=0, cue_out=SONG_A_LENGTH,
                                          outro_start=SONG_A_LENGTH - a_outro)
    song_b = sched.TrackCues.from_seconds(duration=b_len, cue_in=0, cue_out=b_len, vocal_start=b_intro)
    window = sched.transition_window_ms(song_a, song_b, overlay_follows=False)
    meta_a = {"item_type": "track", "queue_item": "A", "liq_cross_duration": sched.ms_to_seconds(window),
              "sad_outro": sched.ms_to_seconds(sched.resolve_outro(song_a).value_ms)}
    # As the backend does: B's own short end window must not shrink the start buffer.
    meta_b = {"item_type": "track", "queue_item": "B", "liq_cross_duration": "1.000",
              "liq_cross_start_duration": sched.ms_to_seconds(window)}
    script = os.path.join(d, "render.liq")
    with open(script, "w") as fh:
        fh.write(LIQ.format(liq_lib=liq_lib, meta_a=annotate(meta_a), meta_b=annotate(meta_b), a=a_path, b=b_path, out=out))
    proc = subprocess.run(["liquidsoap", script], capture_output=True, text=True, timeout=300)
    if proc.returncode != 0 or not os.path.exists(out):
        raise RuntimeError(f"{name}: Liquidsoap failed\n{proc.stdout[-3000:]}")
    rate, x = read_wav(out)
    origin = SONG_A_LENGTH - a_outro
    lo, hi = max(0.0, origin - 1.0), origin + b_intro + 2.0
    frames = [(t + lo, a) for t, a in analyse(rate, x[int(lo * rate):int(hi * rate)], (FREQ_A, FREQ_B_INTRO, FREQ_B_VOCAL))]
    failures = []
    b_on = first_above(frames, FREQ_B_INTRO, 0.02)
    a_off = last_above(frames, FREQ_A, 0.02)
    # Song B fades in from silence over 0.5 s, so the detection threshold is
    # crossed ~20 ms after its first sample.
    if b_on is None or not (origin - TOLERANCE <= b_on <= origin + TOLERANCE + 0.025):
        failures.append(f"Song B should enter at the outro cue {origin:.3f}s, measured {b_on!r}")
    fade = 1.0 if a_outro else 0.0
    if a_off is None or a_off > origin + fade + TOLERANCE:
        failures.append(f"Song A should be gone by {origin + fade:.3f}s, measured {a_off!r}")
    silent = [t for t, a in frames if origin - 0.5 <= t <= hi - 0.1 and max(a.values()) < 0.01]
    if silent:
        failures.append(f"silence at {silent[0]:.3f}s")
    total, expected = len(x) / rate, origin + b_len
    if abs(total - expected) > 2 * TOLERANCE:
        failures.append(f"programme length {total:.3f}s, expected {expected:.3f}s")
    check_metadata(failures, proc.stdout, "B", origin)
    return failures, f"crossfade A outro {a_outro:g}s | measured B in {fmt(b_on, origin)}, A out {fmt(a_off, origin)}"


def metadata_times(stdout):
    """{queue_item: [output seconds]} from the render's METADATA lines."""
    seen = {}
    for line in stdout.splitlines():
        if line.startswith("METADATA "):
            _, t, item = (line.split(" ", 2) + [""])[:3]
            seen.setdefault(item.strip(), []).append(float(t))
    return seen


def check_metadata(failures, stdout, item, audible_at):
    """The incoming item's title must be announced when it becomes audible."""
    times = metadata_times(stdout).get(item, [])
    if not any(abs(t - audible_at) <= 0.1 for t in times):
        failures.append(f"metadata for {item} at {times or 'never'}, expected when it becomes audible ({audible_at:.3f}s)")


def fmt(value, origin):
    return "n/a" if value is None else f"{value - origin:.3f}"


def main():
    parser = argparse.ArgumentParser()
    here = os.path.dirname(os.path.abspath(__file__))
    parser.add_argument("--backend", default="/backend")
    parser.add_argument("--liq", default=os.path.join(os.path.dirname(here), "transitions.liq"))
    parser.add_argument("--keep", action="store_true", help="keep rendered audio")
    parser.add_argument("scenarios", nargs="*")
    args = parser.parse_args()
    sched = load_scheduler(args.backend)
    workdir = tempfile.mkdtemp(prefix="sad-transitions-")
    failed = 0
    try:
        for name, a, b, j, opts in SCENARIOS:
            if args.scenarios and name not in args.scenarios:
                continue
            failures, summary = run_scenario(sched, args.liq, workdir, name, a, b, j, opts)
            status = "PASS" if not failures else "FAIL"
            print(f"{status} {name}: {summary}")
            for f in failures:
                print(f"     - {f}")
            failed += bool(failures)
    finally:
        if args.keep:
            print(f"Rendered audio kept in {workdir}")
        else:
            shutil.rmtree(workdir, ignore_errors=True)
    print(f"{len([s for s in SCENARIOS if not args.scenarios or s[0] in args.scenarios]) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
