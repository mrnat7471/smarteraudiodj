"""Unit tests for the pure cue-aware transition scheduler."""

from decimal import Decimal

from django.test import SimpleTestCase

from .transitions import (
    ENGINE_MARGIN_MS, MixingSettings, TrackCues, item_role, liquidsoap_annotations,
    ms_to_seconds, plan_transition, schedule_overlay_transition, to_ms, transition_window_ms,
)


def sched(a, b, j, **mixing):
    return schedule_overlay_transition(to_ms(a), to_ms(b), to_ms(j), MixingSettings(**mixing))


class RequiredTimingTableTests(SimpleTestCase):
    # A outro | B intro | Jingle | jingle starts | B starts | jingle ends
    TABLE = [
        (5, 6, 15, 0, 9, 15),
        (15, 5, 10, 10, 15, 20),
        (10, 10, 20, 0, 10, 20),
        (8, 7, 10, 5, 8, 15),
        (3, 2, 12, 0, 10, 12),
    ]

    def test_table(self):
        for a, b, j, js, bs, je in self.TABLE:
            with self.subTest(a=a, b=b, j=j):
                s = sched(a, b, j)
                self.assertEqual(s.jingle_start_ms, js * 1000)
                self.assertEqual(s.song_b_start_ms, bs * 1000)
                self.assertEqual(s.jingle_end_ms, je * 1000)
                self.assertEqual(s.song_b_vocal_ms, s.jingle_end_ms)
                self.assertEqual(s.song_a_end_ms, a * 1000)

    def test_example_a_gap_filled_by_jingle(self):
        s = sched(5, 6, 15)
        self.assertEqual(s.gap_ms, 4000)
        self.assertEqual(s.case, "jingle_longer_than_overlap")
        labels = [(e["at"], e["label"]) for e in s.events()]
        self.assertIn(("5.000", "Only the jingle is playing"), labels)
        self.assertIn(("9.000", "Song B starts at reduced volume"), labels)

    def test_example_b_jingle_delayed_not_at_outro_start(self):
        s = sched(15, 5, 10)
        self.assertEqual(s.jingle_start_ms, 10000)
        self.assertEqual(s.gap_ms, 0)
        self.assertEqual(s.case, "jingle_shorter_than_overlap")
        # Song A plays at normal volume until the jingle starts.
        self.assertEqual(s.song_a_envelope.gain_at(9999), 1.0)
        self.assertAlmostEqual(s.song_a_envelope.gain_at(10350), 0.2)

    def test_example_c_exact_fit(self):
        s = sched(10, 10, 20)
        self.assertEqual((s.jingle_start_ms, s.song_b_start_ms, s.gap_ms), (0, 10000, 0))
        self.assertEqual(s.case, "exact_fit")


class SchedulingRuleTests(SimpleTestCase):
    def grid(self):
        values = [0, 1, 250, 999, 1000, 2345, 5000, 7500, 15000]
        for a in values:
            for b in values:
                for j in [1, 50, 100, 1000, 3210, 9999, 20000]:
                    yield a, b, j

    def test_invariants_hold_for_all_combinations(self):
        for a, b, j in self.grid():
            s = schedule_overlay_transition(a, b, j)
            self.assertGreaterEqual(s.jingle_start_ms, 0)                 # never before the outro cue
            self.assertGreaterEqual(s.song_b_start_ms, s.song_a_end_ms)   # songs never overlap
            self.assertEqual(s.song_b_vocal_ms, s.jingle_end_ms)          # vocal cue on jingle end
            self.assertEqual(s.jingle_end_ms - s.jingle_start_ms, j)      # jingle in full
            self.assertEqual(s.gap_ms, max(0, j - a - b))                 # no unnecessary silence
            # The jingle is as late as possible: starting it later would push
            # the vocal cue (and Song B) later or overlap the songs.
            if s.jingle_start_ms > 0:
                self.assertEqual(s.song_b_start_ms, s.song_a_end_ms)

    def test_zero_outro(self):
        s = sched(0, 6, 4)
        self.assertEqual((s.jingle_start_ms, s.song_b_start_ms, s.jingle_end_ms), (2000, 0, 6000))

    def test_zero_intro(self):
        s = sched(6, 0, 4)
        self.assertEqual((s.jingle_start_ms, s.song_b_start_ms, s.jingle_end_ms), (2000, 6000, 6000))
        self.assertEqual(s.song_b_envelope.points, [(6000, 1.0)])  # nothing to duck: full at once

    def test_zero_outro_and_intro(self):
        s = sched(0, 0, 4)
        self.assertEqual((s.jingle_start_ms, s.song_b_start_ms, s.gap_ms), (0, 4000, 4000))

    def test_jingle_equal_to_both_cues(self):
        s = sched(4, 6, 10)
        self.assertEqual((s.jingle_start_ms, s.song_b_start_ms, s.gap_ms), (0, 4000, 0))

    def test_jingle_shorter_than_either_cue(self):
        s = sched(8, 7, 3)
        # Starts 4 s after Song B, ends on Song B's vocal cue.
        self.assertEqual((s.jingle_start_ms, s.song_b_start_ms, s.jingle_end_ms), (12000, 8000, 15000))
        # Song A is never ducked: the jingle starts after it has finished.
        self.assertEqual(s.song_a_envelope.points, [(0, 1.0)])
        # Song B starts at full level and ducks only under the jingle.
        self.assertEqual(s.song_b_envelope.gain_at(8000), 1.0)
        self.assertAlmostEqual(s.song_b_envelope.gain_at(13000), 0.2)
        self.assertEqual(s.song_b_envelope.gain_at(15000), 1.0)

    def test_very_short_jingle_keeps_full_length(self):
        s = sched(5, 5, 0.05)
        self.assertEqual(s.jingle_end_ms - s.jingle_start_ms, 50)
        # Fades shrink to fit inside the jingle rather than lengthening it.
        times = [t for t, _ in s.jingle_envelope.points]
        self.assertEqual(times[0], s.jingle_start_ms)
        self.assertEqual(times[-1], s.jingle_end_ms)
        self.assertEqual(times, sorted(times))

    def test_sub_second_precision(self):
        s = sched("2.345", "1.678", "3.210")
        self.assertEqual(s.jingle_start_ms, 813)
        self.assertEqual(s.song_b_start_ms, 2345)
        self.assertEqual(s.jingle_end_ms, 4023)
        self.assertEqual(s.to_dict()["timeline"]["jingle_start"], "0.813")

    def test_float_inputs_are_rounded_deterministically(self):
        self.assertEqual(to_ms(0.1 + 0.2), 300)
        self.assertEqual(to_ms(Decimal("1.0005")), 1001)
        self.assertEqual(to_ms("12.345"), 12345)
        self.assertEqual(ms_to_seconds(-1500), "-1.500")

    def test_rejects_invalid_values(self):
        with self.assertRaises(ValueError):
            schedule_overlay_transition(1000, 1000, 0)
        with self.assertRaises(ValueError):
            schedule_overlay_transition(-1, 1000, 1000)
        with self.assertRaises(TypeError):
            schedule_overlay_transition(1.5, 1000, 1000)
        with self.assertRaises(ValueError):
            to_ms("nan")


class EnvelopeTests(SimpleTestCase):
    def test_song_b_reaches_full_volume_exactly_at_vocal_cue(self):
        for a, b, j in [(5, 6, 15), (15, 5, 10), (10, 10, 20), (8, 7, 10), (3, 2, 12), (1, 0.3, 4)]:
            s = sched(a, b, j)
            env = s.song_b_envelope
            self.assertEqual(env.gain_at(s.song_b_vocal_ms), 1.0)
            self.assertLess(env.gain_at(s.song_b_vocal_ms - 1), 1.0)
            rise = min(500, s.song_b_intro_ms)
            # The rise starts early enough: half way up halfway through it.
            self.assertAlmostEqual(env.gain_at(s.song_b_vocal_ms - rise / 2), 0.6, places=2)

    def test_short_intro_shortens_rise(self):
        s = sched(5, 0.2, 10)
        self.assertEqual(s.song_b_envelope.points, [(9800, 0.2), (10000, 1.0)])

    def test_levels_change_smoothly(self):
        """Every level change is a ramp: no two points at the same instant
        with different gains, and time always moves forward."""
        for a, b, j in [(5, 6, 15), (15, 5, 10), (8, 7, 3), (2.345, 1.678, 3.21), (0.1, 0.1, 0.15)]:
            s = sched(a, b, j)
            for name, env in (("A", s.song_a_envelope), ("B", s.song_b_envelope), ("J", s.jingle_envelope)):
                for (t0, g0), (t1, g1) in zip(env.points, env.points[1:]):
                    with self.subTest(case=(a, b, j), envelope=name, at=t0):
                        self.assertGreaterEqual(t1, t0)
                        if g0 != g1:
                            self.assertGreater(t1, t0)

    def test_configurable_levels(self):
        s = sched(10, 5, 8, song_a_under_jingle_volume=0.3, song_b_under_jingle_volume=0.1,
                  jingle_volume=0.9, song_a_duck_fade_ms=1000, song_b_rise_ms=2000)
        self.assertEqual(s.song_a_envelope.points, [(7000, 1.0), (8000, 0.3)])
        self.assertEqual(s.song_b_envelope.points, [(10000, 0.1), (13000, 0.1), (15000, 1.0)])
        self.assertEqual(s.jingle_envelope.gain_at(10000), 0.9)

    def test_jingle_fades_stay_inside_jingle(self):
        s = sched(5, 6, 15)
        self.assertEqual(s.jingle_envelope.points[0], (0, 0.0))
        self.assertEqual(s.jingle_envelope.points[-1], (15000, 0.0))
        self.assertEqual(s.jingle_envelope.gain_at(100), 1.0)
        self.assertEqual(s.jingle_envelope.gain_at(14900), 1.0)


class MetadataFallbackTests(SimpleTestCase):
    def cues(self, **kw):
        base = dict(duration=200, cue_in=0, cue_out=200, outro_start=190, vocal_start=12)
        base.update(kw)
        return TrackCues.from_seconds(**base)

    def test_valid_cues(self):
        s = plan_transition(self.cues(), self.cues(), 15000)
        self.assertEqual((s.song_a_outro_ms, s.song_b_intro_ms), (10000, 12000))
        self.assertEqual(s.fallbacks, [])

    def test_missing_cue_records_never_overlap_unknown_audio(self):
        s = plan_transition(None, None, 8000)
        self.assertEqual((s.song_a_outro_ms, s.song_b_intro_ms), (0, 0))
        self.assertEqual(s.fallbacks, ["missing_cues:no_outro_overlap", "missing_cues:no_intro_overlap"])
        self.assertEqual((s.jingle_start_ms, s.song_b_start_ms, s.gap_ms), (0, 8000, 8000))

    def test_missing_individual_cues(self):
        s = plan_transition(self.cues(outro_start=None), self.cues(vocal_start=None), 5000)
        self.assertEqual(s.fallbacks, ["missing_outro:no_outro_overlap", "missing_vocal:no_intro_overlap"])

    def test_invalid_cues_fall_back_with_warnings(self):
        s = plan_transition(self.cues(outro_start=250), self.cues(vocal_start=-1), 5000)
        self.assertEqual((s.song_a_outro_ms, s.song_b_intro_ms), (0, 0))
        self.assertTrue(any("outro start" in w for w in s.warnings))
        s = plan_transition(self.cues(cue_out=300), self.cues(), 5000)
        self.assertIn("invalid_cues:no_outro_overlap", s.fallbacks)

    def test_respects_cue_in_and_trailing_silence(self):
        # Trailing silence is excluded by cue_out; a late cue_in shortens the intro.
        s = plan_transition(self.cues(cue_out=195, outro_start=190), self.cues(cue_in=3, vocal_start=12), 20000)
        self.assertEqual((s.song_a_outro_ms, s.song_b_intro_ms), (5000, 9000))

    def test_instrumental_uses_configured_intro(self):
        mixing = MixingSettings(instrumental_intro_ms=7000)
        s = plan_transition(self.cues(), self.cues(has_vocals=False), 10000, mixing)
        self.assertEqual(s.song_b_intro_ms, 7000)
        self.assertEqual(s.fallbacks, ["instrumental:standard_intro"])
        short = plan_transition(self.cues(), self.cues(duration=4, cue_out=4, has_vocals=False), 10000, mixing)
        self.assertEqual(short.song_b_intro_ms, 4000)

    def test_auto_default_cues_mean_no_overlap(self):
        """Uploads start with vocal_start=cue_in and outro_start=cue_out."""
        s = plan_transition(self.cues(outro_start=200), self.cues(vocal_start=0), 6000)
        self.assertEqual((s.song_a_outro_ms, s.song_b_intro_ms, s.gap_ms), (0, 0, 6000))

    def test_window_limit_caps_without_clashing_vocals(self):
        s = plan_transition(self.cues(outro_start=150), self.cues(vocal_start=40), 20000,
                            window_limit_ms=10000 + ENGINE_MARGIN_MS)
        self.assertEqual((s.song_a_outro_ms, s.song_b_intro_ms), (10000, 10000))
        self.assertEqual(len(s.warnings), 2)


class EngineWindowTests(SimpleTestCase):
    def test_window_covers_outro_and_intro(self):
        a = TrackCues.from_seconds(duration=200, cue_in=0, cue_out=200, outro_start=195)
        b = TrackCues.from_seconds(duration=200, cue_in=0, cue_out=200, vocal_start=12)
        self.assertEqual(transition_window_ms(a, b), 12000 + ENGINE_MARGIN_MS)
        self.assertEqual(transition_window_ms(a, b, overlay_follows=False), 5000 + ENGINE_MARGIN_MS)

    def test_window_capped_to_half_of_short_tracks(self):
        a = TrackCues.from_seconds(duration=200, cue_in=0, cue_out=200, outro_start=195)
        b = TrackCues.from_seconds(duration=10, cue_in=0, cue_out=10, vocal_start=6)
        # Clearly under half of Song B (Liquidsoap stops above half).
        self.assertEqual(transition_window_ms(a, b), 4750)

    def test_speech_segments_need_no_start_buffer_and_stay_under_half(self):
        from .transitions import segment_windows
        self.assertEqual(segment_windows(36000), (100, 100))
        self.assertEqual(segment_windows(36000, overlay_window_ms=8100), (100, 8100))
        # The 9.48 s shoutout that used to be dropped: a tiny start buffer;
        # the end buffer can cover the rest of it for a jingle into Song B.
        self.assertEqual(segment_windows(9482, overlay_window_ms=8100), (100, 8100))
        self.assertEqual(segment_windows(5000, overlay_window_ms=8100), (100, 4650))
        self.assertEqual(segment_windows(400), (0, 100))

    def test_annotations_are_relative_to_engine_window(self):
        s = sched(5, 6, 15)
        meta = liquidsoap_annotations(s, 6100, "/app/media/j.mp3", "J", "A")
        self.assertEqual(meta["sad_window"], "6.100")
        self.assertEqual(meta["liq_cross_start_duration"], "6.100")
        # The transition starts 1.1 s before Song A's outro.
        self.assertEqual(meta["sad_jingle_at"], "1.100")
        self.assertEqual(meta["sad_song_b_at"], "10.100")
        self.assertEqual(meta["sad_vocal_at"], "16.100")
        self.assertEqual(meta["sad_env_b"], "0.000:0.2000;5.500:0.2000;6.000:1.0000")


class ItemRoleTests(SimpleTestCase):
    def test_roles(self):
        self.assertEqual(item_role("track"), "music")
        self.assertEqual(item_role("jingle"), "overlay")
        self.assertEqual(item_role("presenter"), "overlay")
        self.assertEqual(item_role("traffic"), "overlay")
        self.assertEqual(item_role("emergency"), "segment")
        self.assertEqual(item_role("unknown"), "segment")
