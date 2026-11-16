"""Cue-aware transition scheduling.

This module is deliberately free of Django imports. The same code is used by
the playout service, the REST preview endpoint and the Liquidsoap render test
(``liquidsoap/tests/render_transitions.py``), so the timeline that is unit
tested is exactly the timeline that is rendered.

Time model
----------
All arithmetic is done in **integer milliseconds**. Cue points are stored as
``Decimal`` seconds with three decimal places, so the conversion is exact and
no floating-point rounding can move a cue. Seconds are produced only when the
schedule is serialised.

Timeline origin
---------------
``t = 0`` is the start of Song A's (effective) outro::

    A = available outro of Song A    (song_a_end - song_a_outro_start)
    B = instrumental intro of Song B (song_b_vocal_start - song_b_cue_in)
    J = full jingle duration

    jingle_start = max(0, A + B - J)
    jingle_end   = jingle_start + J
    song_b_start = jingle_end - B         (>= A, so the songs never overlap)

Overlay roles
-------------
Queue items are classified by ``ITEM_ROLES``. ``music`` items are played
sequentially; ``overlay`` items are not played in sequence but are mixed over
the transition between the surrounding music items using an
``OverlayPolicy``; ``segment`` items (presenter links, traffic, adverts) keep
their own sequential transition rules. New overlay kinds (station imaging,
AI presenter talk-ups over intros) are added by registering a policy rather
than by changing the scheduler.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

MS = 1000
# Liquidsoap's `cross` buffers one audio frame (about 20 ms) less than it is
# asked for. The engine window is requested with this margin so Song B's
# buffered head always outlasts the overlay, and the transition re-anchors
# its offsets to the measured buffer length.
ENGINE_MARGIN_MS = 100
# Liquidsoap's `cross` stops producing audio when a start buffer exceeds half
# of the incoming item; decoded MP3 length can be slightly shorter than the
# probed duration, so stay clearly below half.
HALF_LENGTH_SAFETY_MS = 250


def half_length_cap(playable_ms: int) -> int:
    return max(0, playable_ms // 2 - HALF_LENGTH_SAFETY_MS)

# --------------------------------------------------------------------------
# Queue item roles
# --------------------------------------------------------------------------

ROLE_MUSIC = "music"
ROLE_OVERLAY = "overlay"
ROLE_SEGMENT = "segment"

ITEM_ROLES = {
    "track": ROLE_MUSIC,
    # Mixed across a song transition: over the outgoing outro, ending on the
    # incoming song's vocal cue, with the music ducked underneath.
    "jingle": ROLE_OVERLAY,
    "presenter": ROLE_OVERLAY,   # shoutouts / AI presenter links
    "traffic": ROLE_OVERLAY,
    "emergency": ROLE_SEGMENT,
    "advert": ROLE_SEGMENT,      # played whole, back to back, never crossfaded
}


def item_role(item_type: str) -> str:
    return ITEM_ROLES.get(item_type, ROLE_SEGMENT)


@dataclass(frozen=True)
class OverlayPolicy:
    """How an overlay item is placed across a music transition.

    ``end_on_vocal``: the overlay finishes exactly on Song B's vocal cue (the
    jingle rule). Future policies (for example a presenter talk-up that must
    *start* on the outro cue) are added here and implemented in
    ``schedule_overlay_transition``.
    """

    alignment: str = "end_on_vocal"
    duck_song_a: bool = True
    duck_song_b: bool = True


OVERLAY_POLICIES = {
    "jingle": OverlayPolicy(),
    "presenter": OverlayPolicy(),
    "traffic": OverlayPolicy(),
}


# --------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------


def to_ms(seconds) -> int:
    """Convert seconds (Decimal/str/int/float) to integer milliseconds.

    Decimal and string inputs are converted exactly; floats are rounded half-up
    to the nearest millisecond via their shortest decimal representation.
    """
    if seconds is None:
        raise ValueError("A time value is required.")
    value = seconds if isinstance(seconds, Decimal) else Decimal(str(seconds))
    if not value.is_finite():
        raise ValueError(f"Invalid time value: {seconds!r}")
    return int((value * MS).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def ms_to_seconds(ms: int) -> str:
    """Serialise integer milliseconds as a fixed three-decimal seconds string."""
    sign = "-" if ms < 0 else ""
    ms = abs(ms)
    return f"{sign}{ms // MS}.{ms % MS:03d}"


@dataclass(frozen=True)
class MixingSettings:
    """Relative amplitude gains and fade lengths for overlay transitions."""

    jingle_volume: float = 1.0
    song_a_normal_volume: float = 1.0
    song_a_under_jingle_volume: float = 0.20
    song_b_under_jingle_volume: float = 0.20
    song_b_normal_volume: float = 1.0
    song_a_duck_fade_ms: int = 350
    song_b_rise_ms: int = 500
    jingle_fade_in_ms: int = 100
    jingle_fade_out_ms: int = 100
    # Fallback intro used when Song B is flagged as having no vocals.
    instrumental_intro_ms: int = 5000
    # Upper bound for the outro/intro buffered by the audio engine.
    max_window_ms: int = 30000
    # Smallest transition window handed to the engine, so a transition with a
    # zero-length outro and intro still reaches the overlay mixer.
    min_window_ms: int = 1000

    @classmethod
    def from_mapping(cls, data) -> "MixingSettings":
        def sec(name, default_ms):
            value = data.get(name)
            return default_ms if value is None else to_ms(value)

        def gain(name, default):
            value = data.get(name)
            return default if value is None else float(value)

        defaults = cls()
        return cls(
            jingle_volume=gain("jingle_volume", defaults.jingle_volume),
            song_a_normal_volume=gain("song_a_normal_volume", defaults.song_a_normal_volume),
            song_a_under_jingle_volume=gain("song_a_under_jingle_volume", defaults.song_a_under_jingle_volume),
            song_b_under_jingle_volume=gain("song_b_under_jingle_volume", defaults.song_b_under_jingle_volume),
            song_b_normal_volume=gain("song_b_normal_volume", defaults.song_b_normal_volume),
            song_a_duck_fade_ms=sec("song_a_duck_fade_seconds", defaults.song_a_duck_fade_ms),
            song_b_rise_ms=sec("song_b_rise_seconds", defaults.song_b_rise_ms),
            jingle_fade_in_ms=sec("jingle_fade_in_seconds", defaults.jingle_fade_in_ms),
            jingle_fade_out_ms=sec("jingle_fade_out_seconds", defaults.jingle_fade_out_ms),
            instrumental_intro_ms=sec("instrumental_intro_seconds", defaults.instrumental_intro_ms),
            max_window_ms=sec("transition_max_window_seconds", defaults.max_window_ms),
        )


@dataclass(frozen=True)
class TrackCues:
    """Cue metadata for one track. ``None`` means the value is unknown."""

    duration_ms: Optional[int]
    cue_in_ms: Optional[int] = None
    cue_out_ms: Optional[int] = None
    outro_start_ms: Optional[int] = None
    vocal_start_ms: Optional[int] = None
    has_vocals: bool = True

    @classmethod
    def from_seconds(cls, duration=None, cue_in=None, cue_out=None, outro_start=None,
                     vocal_start=None, has_vocals=True) -> "TrackCues":
        conv = lambda v: None if v is None else to_ms(v)
        return cls(conv(duration), conv(cue_in), conv(cue_out), conv(outro_start), conv(vocal_start), has_vocals)


@dataclass
class ResolvedCue:
    """A validated cue duration plus an explanation of any fallback applied."""

    value_ms: int
    fallback: Optional[str] = None
    warnings: list = field(default_factory=list)


def _playable_range(cues: TrackCues, warnings: list, label: str):
    """Return (cue_in, cue_out) or None when the playable range is unusable."""
    if cues.duration_ms is None or cues.duration_ms <= 0:
        warnings.append(f"{label}: track duration is unknown.")
        return None
    cue_in = 0 if cues.cue_in_ms is None else cues.cue_in_ms
    cue_out = cues.duration_ms if cues.cue_out_ms is None else cues.cue_out_ms
    if not (0 <= cue_in < cue_out <= cues.duration_ms):
        warnings.append(f"{label}: cue in/out ({ms_to_seconds(cue_in)}s-{ms_to_seconds(cue_out)}s) "
                        f"is outside the {ms_to_seconds(cues.duration_ms)}s track.")
        return None
    return cue_in, cue_out


def resolve_outro(cues: Optional[TrackCues]) -> ResolvedCue:
    """Song A's available outro (A).

    Fallback policy: when the outro cue is missing or invalid, A is treated as
    **0 s** — the jingle is not allowed over any part of Song A whose content
    is unknown, so it can never clash with Song A's vocals. Song A is never
    shortened to compensate; it plays to its cue out.
    """
    warnings: list = []
    if cues is None:
        return ResolvedCue(0, "missing_cues:no_outro_overlap", ["Song A has no cue metadata; jingle will not overlap it."])
    playable = _playable_range(cues, warnings, "Song A")
    if playable is None:
        return ResolvedCue(0, "invalid_cues:no_outro_overlap", warnings)
    cue_in, cue_out = playable
    if cues.outro_start_ms is None:
        return ResolvedCue(0, "missing_outro:no_outro_overlap", ["Song A has no outro cue; jingle will not overlap it."])
    if not (cue_in <= cues.outro_start_ms <= cue_out):
        warnings.append(f"Song A: outro start {ms_to_seconds(cues.outro_start_ms)}s is outside the playable range.")
        return ResolvedCue(0, "invalid_outro:no_outro_overlap", warnings)
    return ResolvedCue(cue_out - cues.outro_start_ms, None, warnings)


def resolve_intro(cues: Optional[TrackCues], mixing: MixingSettings) -> ResolvedCue:
    """Song B's instrumental intro before vocals (B).

    Fallback policy:
    * missing/invalid vocal cue -> **0 s**: Song B starts at full volume as
      the jingle ends, so the jingle never covers unknown content;
    * track flagged ``has_vocals=False`` -> the station's
      ``instrumental_intro_seconds`` (capped to the playable length), i.e. the
      jingle ends that far into the instrumental.
    """
    warnings: list = []
    if cues is None:
        return ResolvedCue(0, "missing_cues:no_intro_overlap", ["Song B has no cue metadata; jingle will end as it starts."])
    playable = _playable_range(cues, warnings, "Song B")
    if playable is None:
        return ResolvedCue(0, "invalid_cues:no_intro_overlap", warnings)
    cue_in, cue_out = playable
    if not cues.has_vocals:
        value = min(mixing.instrumental_intro_ms, cue_out - cue_in)
        return ResolvedCue(value, "instrumental:standard_intro", warnings)
    if cues.vocal_start_ms is None:
        return ResolvedCue(0, "missing_vocal:no_intro_overlap", ["Song B has no vocal cue; jingle will end as it starts."])
    if not (cue_in <= cues.vocal_start_ms <= cue_out):
        warnings.append(f"Song B: vocal start {ms_to_seconds(cues.vocal_start_ms)}s is outside the playable range.")
        return ResolvedCue(0, "invalid_vocal:no_intro_overlap", warnings)
    return ResolvedCue(cues.vocal_start_ms - cue_in, None, warnings)


# --------------------------------------------------------------------------
# Schedule
# --------------------------------------------------------------------------


@dataclass
class Envelope:
    """Piecewise-linear gain envelope: ``[(time_ms, gain), ...]`` on the
    transition timeline. Before the first point the first gain applies, after
    the last point the last gain applies."""

    points: list

    def gain_at(self, t_ms: float) -> float:
        pts = self.points
        if not pts:
            return 1.0
        if t_ms <= pts[0][0]:
            return pts[0][1]
        for (t0, g0), (t1, g1) in zip(pts, pts[1:]):
            if t_ms <= t1:
                if t1 == t0:
                    return g1
                return g0 + (g1 - g0) * (t_ms - t0) / (t1 - t0)
        return pts[-1][1]

    def shifted(self, offset_ms: int) -> "Envelope":
        return Envelope([(t - offset_ms, g) for t, g in self.points])

    def to_spec(self) -> str:
        """Liquidsoap wire format: ``seconds:gain;seconds:gain``."""
        return ";".join(f"{ms_to_seconds(t)}:{g:.4f}" for t, g in self.points)


def _dedupe(points):
    out = []
    for t, g in points:
        if out and out[-1][0] == t and out[-1][1] == g:
            continue
        out.append((t, g))
    return out


@dataclass
class TransitionSchedule:
    # Inputs actually used (after validation, fallback and window capping).
    song_a_outro_ms: int
    song_b_intro_ms: int
    jingle_ms: int
    # Timeline, relative to the start of Song A's outro.
    song_a_end_ms: int
    jingle_start_ms: int
    jingle_end_ms: int
    song_b_start_ms: int
    song_b_vocal_ms: int
    gap_ms: int
    song_a_envelope: Envelope
    jingle_envelope: Envelope
    song_b_envelope: Envelope
    case: str
    fallbacks: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    # Music bed under speech (traffic): where it starts, how much of it plays,
    # and its gain envelope on the transition timeline. None without a bed.
    bed_start_ms: Optional[int] = None
    bed_play_ms: Optional[int] = None
    bed_envelope: Optional[Envelope] = None

    def check_invariants(self):
        """Raise AssertionError if any scheduling rule is violated. Integer
        milliseconds make these exact comparisons."""
        assert self.jingle_start_ms >= 0, "jingle starts before Song A's outro cue"
        assert self.song_b_start_ms >= self.song_a_end_ms, "Song B starts before Song A ends"
        assert self.song_b_vocal_ms == self.jingle_end_ms, "Song B's vocal cue does not meet the jingle end"
        assert self.jingle_end_ms - self.jingle_start_ms == self.jingle_ms, "jingle is not played in full"
        assert self.gap_ms == max(0, self.song_b_start_ms - self.song_a_end_ms)
        if self.bed_envelope is None:
            # No unnecessary silence: a gap only exists when the jingle is longer
            # than the available outro + intro, and then it is exactly the excess.
            assert self.gap_ms == max(0, self.jingle_ms - self.song_a_outro_ms - self.song_b_intro_ms)
        else:
            assert self.bed_start_ms >= 0, "bed starts before Song A's outro cue"
            assert self.bed_start_ms <= self.jingle_start_ms, "speech starts before the bed"
            assert self.bed_play_ms > 0
        # Song B reaches full volume exactly at the vocal cue.
        assert self.song_b_envelope.points[-1][0] <= self.song_b_vocal_ms
        return self

    def to_dict(self) -> dict:
        s = ms_to_seconds
        bed = None
        if self.bed_envelope is not None:
            bed = {"start": s(self.bed_start_ms), "end": s(self.bed_start_ms + self.bed_play_ms),
                   "envelope": [[s(t), round(g, 4)] for t, g in self.bed_envelope.points]}
        return {
            "case": self.case,
            "bed": bed,
            "inputs": {
                "song_a_outro": s(self.song_a_outro_ms),
                "song_b_intro": s(self.song_b_intro_ms),
                "jingle_duration": s(self.jingle_ms),
            },
            "timeline": {
                "song_a_end": s(self.song_a_end_ms),
                "jingle_start": s(self.jingle_start_ms),
                "jingle_end": s(self.jingle_end_ms),
                "song_b_start": s(self.song_b_start_ms),
                "song_b_vocal": s(self.song_b_vocal_ms),
                "gap_between_songs": s(self.gap_ms),
            },
            "envelopes": {
                "song_a": [[s(t), round(g, 4)] for t, g in self.song_a_envelope.points],
                "jingle": [[s(t), round(g, 4)] for t, g in self.jingle_envelope.points],
                "song_b": [[s(t), round(g, 4)] for t, g in self.song_b_envelope.points],
            },
            "events": self.events(),
            "fallbacks": list(self.fallbacks),
            "warnings": list(self.warnings),
        }

    def events(self) -> list:
        """Human-readable, time-ordered transition timeline."""
        s = lambda ms: f"{ms_to_seconds(ms)}s"
        ev = [(0, 0, "Song A outro begins")]
        if self.bed_envelope is not None:
            ev.append((self.bed_start_ms, 1, "Bed starts"))
            ev.append((self.song_b_start_ms, 5, "Bed fades out as Song B's intro starts"))
            ev.append((self.bed_start_ms + self.bed_play_ms, 6, "Bed finishes"))
        ev.append((self.jingle_start_ms, 1, "Speech starts" if self.bed_envelope is not None else "Jingle starts"))
        if self.jingle_start_ms < self.song_a_end_ms:
            ev.append((self.jingle_start_ms, 2, "Song A ducks under the jingle"))
        ev.append((self.song_a_end_ms, 3, "Song A finishes"))
        if self.gap_ms:
            ev.append((self.song_a_end_ms, 4, "Only the jingle is playing"))
        ev.append((self.song_b_start_ms, 5, "Song B starts" + (" at reduced volume" if self.song_b_intro_ms else "")))
        ev.append((self.jingle_end_ms, 6, "Jingle finishes"))
        ev.append((self.song_b_vocal_ms, 7, "Song B reaches its vocal cue at full volume"))
        return [{"at": s(t)[:-1], "label": label} for t, _, label in sorted(ev)]


def schedule_overlay_transition(
    song_a_outro_ms: int,
    song_b_intro_ms: int,
    jingle_ms: int,
    mixing: MixingSettings = MixingSettings(),
    policy: OverlayPolicy = OVERLAY_POLICIES["jingle"],
) -> TransitionSchedule:
    """Compute the full timeline and gain envelopes for Song A -> overlay -> Song B."""
    for name, value in (("song_a_outro", song_a_outro_ms), ("song_b_intro", song_b_intro_ms), ("jingle", jingle_ms)):
        if not isinstance(value, int) or isinstance(value, bool):
            raise TypeError(f"{name} must be integer milliseconds")
        if value < 0:
            raise ValueError(f"{name} cannot be negative")
    if jingle_ms <= 0:
        raise ValueError("The jingle duration must be greater than zero.")
    if policy.alignment != "end_on_vocal":
        raise NotImplementedError(f"Overlay alignment {policy.alignment!r} is not implemented.")

    A, B, J = song_a_outro_ms, song_b_intro_ms, jingle_ms
    jingle_start = max(0, A + B - J)
    jingle_end = jingle_start + J
    song_b_start = jingle_end - B
    gap = max(0, song_b_start - A)
    if A + B < J:
        case = "jingle_longer_than_overlap"
    elif A + B > J:
        case = "jingle_shorter_than_overlap"
    else:
        case = "exact_fit"

    m = mixing
    # --- Jingle: full length, short click-guard fades inside its own span.
    fade_in, fade_out = m.jingle_fade_in_ms, m.jingle_fade_out_ms
    if fade_in + fade_out > J:  # very short jingle: shrink fades proportionally
        total = fade_in + fade_out
        fade_in = J * fade_in // total
        fade_out = J * fade_out // total
    jv = m.jingle_volume
    jingle_env = Envelope(_dedupe([
        (jingle_start, 0.0 if fade_in else jv),
        (jingle_start + fade_in, jv),
        (jingle_end - fade_out, jv),
        (jingle_end, 0.0 if fade_out else jv),
    ]))

    # --- Song A: normal until the jingle, then a smooth duck held to its end.
    a_norm, a_under = m.song_a_normal_volume, m.song_a_under_jingle_volume
    if policy.duck_song_a and jingle_start < A:
        duck = min(m.song_a_duck_fade_ms, A - jingle_start)
        song_a_env = Envelope(_dedupe([(jingle_start, a_norm), (jingle_start + duck, a_under)]))
    else:
        song_a_env = Envelope([(0, a_norm)])

    # --- Song B: under the jingle while overlapping it, rising to full volume
    # so that full volume is reached exactly at the vocal cue.
    b_norm, b_under = m.song_b_normal_volume, m.song_b_under_jingle_volume
    if not policy.duck_song_b or B == 0:
        song_b_env = Envelope([(song_b_start, b_norm)])
    else:
        rise = min(m.song_b_rise_ms, B)
        rise_start = jingle_end - rise
        if song_b_start >= jingle_start:
            # Normal case: Song B enters under an already-playing jingle.
            pts = [(song_b_start, b_under), (rise_start, b_under), (jingle_end, b_norm)]
        else:
            # Jingle shorter than Song B's intro: Song B starts straight after
            # Song A at normal level and ducks only while the jingle plays.
            rise = min(rise, J // 2)
            rise_start = jingle_end - rise
            duck = min(m.song_a_duck_fade_ms, rise_start - jingle_start)
            pts = [(song_b_start, b_norm), (jingle_start, b_norm), (jingle_start + duck, b_under),
                   (rise_start, b_under), (jingle_end, b_norm)]
        song_b_env = Envelope(_dedupe(pts))

    return TransitionSchedule(
        song_a_outro_ms=A, song_b_intro_ms=B, jingle_ms=J,
        song_a_end_ms=A, jingle_start_ms=jingle_start, jingle_end_ms=jingle_end,
        song_b_start_ms=song_b_start, song_b_vocal_ms=song_b_start + B, gap_ms=gap,
        song_a_envelope=song_a_env, jingle_envelope=jingle_env, song_b_envelope=song_b_env,
        case=case,
    ).check_invariants()


@dataclass(frozen=True)
class BedSettings:
    """A music bed under a speech overlay (traffic).

    Timeline: Song A plays out; the bed starts ``start_offset_ms`` after Song
    A's end (negative: over Song A's last moments); after ``lead_ms`` of bed
    the speech starts with the bed ducked under it; Song B's intro starts so
    that the speech ends exactly on Song B's vocal cue, and the bed fades out
    over ``fade_out_ms`` as Song B's intro comes in.
    """

    bed_ms: int
    start_offset_ms: int = 0
    lead_ms: int = 2000
    lead_volume: float = 1.0
    under_voice_volume: float = 0.35
    fade_out_ms: int = 1500
    intro_volume: float = 0.6
    duck_ms: int = 350


def schedule_bed_transition(song_a_outro_ms: int, song_b_intro_ms: int, speech_ms: int, bed: BedSettings,
                            mixing: MixingSettings = MixingSettings()) -> TransitionSchedule:
    """Song A -> bed -> speech over the bed -> Song B intro (bed fades), speech
    ending on Song B's vocal cue. Same time origin as the jingle schedule."""
    A, B, J = song_a_outro_ms, song_b_intro_ms, speech_ms
    if J <= 0:
        raise ValueError("The speech duration must be greater than zero.")
    if bed.bed_ms <= 0:
        raise ValueError("The bed duration must be greater than zero.")
    warnings = []
    bed_start = max(0, A + bed.start_offset_ms)  # negative offsets overlap Song A's end
    speech_earliest = bed_start + bed.lead_ms
    # Speech longer than the intro: the intro starts under the end of the
    # speech. Shorter: the intro starts after the lead-in and the speech
    # comes in later, still ending on the vocal cue.
    song_b_start = max(A, speech_earliest + max(0, J - B))
    speech_end = song_b_start + B
    speech_start = speech_end - J
    case = "bed"
    fade = bed.fade_out_ms
    needed = song_b_start + fade - bed_start
    play = min(needed, bed.bed_ms)
    if bed.bed_ms < needed:
        warnings.append(f"The bed ({ms_to_seconds(bed.bed_ms)}s) is shorter than the {ms_to_seconds(needed)}s it "
                        "should cover; it ends early.")

    m = mixing
    # Bed: lead-in level, ducked under the speech, faded out as Song B starts.
    pts = [(bed_start, bed.lead_volume)]
    level = bed.lead_volume
    if speech_start < song_b_start:
        duck = min(bed.duck_ms, speech_start - bed_start)
        pts += [(speech_start - duck, bed.lead_volume), (speech_start, bed.under_voice_volume)]
        level = bed.under_voice_volume
    pts += [(song_b_start, level), (song_b_start + fade, 0.0)]
    bed_env = Envelope(_dedupe(pts))

    # Speech: full length with click-guard fades.
    fade_in, fade_out = m.jingle_fade_in_ms, m.jingle_fade_out_ms
    if fade_in + fade_out > J:
        total = fade_in + fade_out
        fade_in, fade_out = J * fade_in // total, J * fade_out // total
    jv = m.jingle_volume
    speech_env = Envelope(_dedupe([(speech_start, 0.0 if fade_in else jv), (speech_start + fade_in, jv),
                                   (speech_end - fade_out, jv), (speech_end, 0.0 if fade_out else jv)]))

    # Song A plays out; if the bed starts over its end, Song A fades under it.
    if bed_start < A:
        song_a_env = Envelope(_dedupe([(bed_start, m.song_a_normal_volume), (A, 0.0)]))
    else:
        song_a_env = Envelope([(0, m.song_a_normal_volume)])

    # Song B: its intro under the end of the speech, full volume at the vocals.
    b_norm, b_under = m.song_b_normal_volume, bed.intro_volume
    if B == 0:
        song_b_env = Envelope([(song_b_start, b_norm)])
    else:
        rise = min(m.song_b_rise_ms, B, max(1, J // 2))
        if speech_start <= song_b_start:
            pts = [(song_b_start, b_under), (speech_end - rise, b_under), (speech_end, b_norm)]
        else:
            duck = min(m.song_a_duck_fade_ms, max(0, speech_end - rise - speech_start))
            pts = [(song_b_start, b_norm), (speech_start, b_norm), (speech_start + duck, b_under),
                   (speech_end - rise, b_under), (speech_end, b_norm)]
        song_b_env = Envelope(_dedupe(pts))

    return TransitionSchedule(
        song_a_outro_ms=A, song_b_intro_ms=B, jingle_ms=J,
        song_a_end_ms=A, jingle_start_ms=speech_start, jingle_end_ms=speech_end,
        song_b_start_ms=song_b_start, song_b_vocal_ms=speech_end, gap_ms=max(0, song_b_start - A),
        song_a_envelope=song_a_env, jingle_envelope=speech_env, song_b_envelope=song_b_env,
        case=case, warnings=warnings, bed_start_ms=bed_start, bed_play_ms=play, bed_envelope=bed_env,
    ).check_invariants()


def plan_transition(
    song_a: Optional[TrackCues],
    song_b: Optional[TrackCues],
    jingle_ms: int,
    mixing: MixingSettings = MixingSettings(),
    window_limit_ms: Optional[int] = None,
    policy: OverlayPolicy = OVERLAY_POLICIES["jingle"],
    bed: Optional[BedSettings] = None,
) -> TransitionSchedule:
    """Validate cue metadata, apply fallbacks and the engine window, then
    schedule. ``window_limit_ms`` is the transition window the engine was
    told to buffer for Song A's end (see ``transition_window_ms``)."""
    outro = resolve_outro(song_a)
    intro = resolve_intro(song_b, mixing)
    a, b = outro.value_ms, intro.value_ms
    warnings = outro.warnings + intro.warnings
    limit = mixing.max_window_ms
    if window_limit_ms is not None:
        limit = min(limit, max(0, window_limit_ms - ENGINE_MARGIN_MS))
    if a > limit:
        warnings.append(f"Song A outro {ms_to_seconds(a)}s exceeds the {ms_to_seconds(limit)}s transition window; "
                        f"only its final {ms_to_seconds(limit)}s are used for the jingle.")
        a = limit
    if b > limit:
        warnings.append(f"Song B intro {ms_to_seconds(b)}s exceeds the {ms_to_seconds(limit)}s transition window; "
                        f"the jingle will end {ms_to_seconds(intro.value_ms - limit)}s before the vocals.")
        b = limit
    if bed is not None:
        # Song B's buffered head must outlast the bed fade and the speech.
        if bed.fade_out_ms > limit:
            bed = replace(bed, fade_out_ms=limit)
            warnings.append(f"Bed fade shortened to the {ms_to_seconds(limit)}s transition window.")
        schedule = schedule_bed_transition(a, b, jingle_ms, bed, mixing)
        warnings = warnings + schedule.warnings
    else:
        schedule = schedule_overlay_transition(a, b, jingle_ms, mixing, policy)
    schedule.fallbacks = [f for f in (outro.fallback, intro.fallback) if f]
    schedule.warnings = warnings
    return schedule


def _playable_ms(cues: Optional[TrackCues]) -> Optional[int]:
    if cues is None or not cues.duration_ms:
        return None
    cue_in = cues.cue_in_ms or 0
    cue_out = cues.cue_out_ms if cues.cue_out_ms is not None else cues.duration_ms
    return cue_out - cue_in if cue_out > cue_in else None


def transition_window_ms(song_a: Optional[TrackCues], next_track: Optional[TrackCues],
                         mixing: MixingSettings = MixingSettings(), overlay_follows: bool = True,
                         min_ms: int = 0) -> int:
    """How much of Song A's end (and Song B's start) the engine must buffer.

    The engine plays a transition inside a window of W ms ending at Song A's
    cue out. W must cover both Song A's outro and Song B's intro so the whole
    overlay fits. The returned value includes ``ENGINE_MARGIN_MS`` and is
    capped to:

    * the station maximum (``transition_max_window_seconds``);
    * half the playable length of each song. Liquidsoap 2.3's ``cross``
      stops producing audio when a start buffer exceeds half of the incoming
      track (verified with liquidsoap/tests/render_transitions.py), and an
      end buffer may not reach into the previous transition.

    ``plan_transition`` then fits the overlay into the window, so a cap can
    only make the jingle end earlier in Song B's intro, never over vocals.
    """
    outro = resolve_outro(song_a).value_ms
    window = outro
    if overlay_follows:
        window = max(window, resolve_intro(next_track, mixing).value_ms, mixing.min_window_ms, min_ms)
    window = min(window, mixing.max_window_ms) + ENGINE_MARGIN_MS
    for cues in (song_a, next_track):
        playable = _playable_ms(cues)
        if playable is not None:
            window = min(window, half_length_cap(playable))
    return max(window, 0)


def segment_windows(duration_ms: Optional[int], overlay_window_ms: Optional[int] = None):
    """(start, end) engine buffers for a speech segment (traffic, shoutout).

    Speech is never mixed with music, so it needs no start buffer: it
    follows the previous item's last sample. The start buffer is the one
    Liquidsoap limits to under half an item (half_length_cap). The end
    buffer is only large when an overlay (jingle) follows and runs into the
    next song's intro; it may cover the rest of the segment.
    """
    start = ENGINE_MARGIN_MS
    end = overlay_window_ms if overlay_window_ms else ENGINE_MARGIN_MS
    if duration_ms:
        start = min(start, half_length_cap(duration_ms))
        end = min(end, max(0, duration_ms - start - HALF_LENGTH_SAFETY_MS))
    return start, end


def liquidsoap_annotations(schedule: TransitionSchedule, window_ms: int, overlay_uri: str,
                           overlay_item: str = "", transition_from: str = "", bed_uri: str = "") -> dict:
    """Metadata the Liquidsoap transition consumes (attached to Song B).

    Offsets are relative to the start of the engine's transition, which begins
    ``window_ms`` before Song A's cue out. Envelopes are relative to the start
    of each individual source. The transition re-anchors every offset to the
    measured buffer length, so a frame-rounded buffer cannot move Song B
    ahead of Song A's end.
    """
    lead = window_ms - schedule.song_a_outro_ms  # transition start -> outro origin
    if lead < 0:
        raise ValueError("Transition window is shorter than the scheduled outro.")
    origin = -lead  # timeline position of the transition start
    s = ms_to_seconds
    bed = {}
    if schedule.bed_envelope is not None and bed_uri:
        bed = {"sad_bed_uri": bed_uri, "sad_bed_at": s(schedule.bed_start_ms - origin),
               "sad_bed_duration": s(schedule.bed_play_ms),
               "sad_env_bed": schedule.bed_envelope.shifted(schedule.bed_start_ms).to_spec()}
    return {
        **bed,
        "sad_overlay_uri": overlay_uri,
        "sad_overlay_item": overlay_item,
        "sad_transition_from": transition_from,
        "sad_window": s(window_ms),
        "sad_jingle_at": s(schedule.jingle_start_ms - origin),
        "sad_jingle_duration": s(schedule.jingle_ms),
        "sad_song_b_at": s(schedule.song_b_start_ms - origin),
        "sad_vocal_at": s(schedule.song_b_vocal_ms - origin),
        "sad_env_a": schedule.song_a_envelope.shifted(origin).to_spec(),
        "sad_env_jingle": schedule.jingle_envelope.shifted(schedule.jingle_start_ms).to_spec(),
        "sad_env_b": schedule.song_b_envelope.shifted(schedule.song_b_start_ms).to_spec(),
        "liq_cross_start_duration": s(window_ms),
    }
