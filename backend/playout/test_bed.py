from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from production.models import AudioAsset
from traffic.services import settings_for

from .services import claim_next
from .tests import TransitionFixture
from .transitions import BedSettings, MixingSettings, plan_transition, schedule_bed_transition, TrackCues


class BedScheduleTests(SimpleTestCase):
    """Times in ms from the start of Song A's outro (A = Song A's end)."""

    def test_speech_longer_than_intro(self):
        # A ends at 5 s; bed at 5 s; speech 7-22 s; Song B (6 s intro) at 16 s.
        p = schedule_bed_transition(5000, 6000, 15000, BedSettings(bed_ms=60000))
        self.assertEqual((p.bed_start_ms, p.jingle_start_ms, p.song_b_start_ms, p.jingle_end_ms), (5000, 7000, 16000, 22000))
        self.assertEqual(p.song_b_vocal_ms, p.jingle_end_ms)          # speech ends on the vocal
        self.assertEqual(p.bed_play_ms, 16000 + 1500 - 5000)          # until the fade-out ends
        self.assertEqual(p.gap_ms, 11000)
        self.assertEqual(p.bed_envelope.points, [(5000, 1.0), (6650, 1.0), (7000, 0.35), (16000, 0.35), (17500, 0.0)])
        self.assertEqual(p.song_b_envelope.points[0], (16000, 0.6))   # intro under the speech
        self.assertEqual(p.song_b_envelope.points[-1], (22000, 1.0))

    def test_speech_shorter_than_intro(self):
        # Song B starts after the 2 s lead-in; the speech comes in later and
        # still ends on the vocal cue.
        p = schedule_bed_transition(5000, 10000, 4000, BedSettings(bed_ms=60000))
        self.assertEqual((p.song_b_start_ms, p.jingle_start_ms, p.jingle_end_ms), (7000, 13000, 17000))
        self.assertEqual(p.bed_envelope.points, [(5000, 1.0), (7000, 1.0), (8500, 0.0)])

    def test_custom_settings(self):
        bed = BedSettings(bed_ms=60000, start_offset_ms=-1000, lead_ms=3000, under_voice_volume=0.2, fade_out_ms=2500)
        p = schedule_bed_transition(5000, 6000, 12000, bed)
        self.assertEqual((p.bed_start_ms, p.jingle_start_ms), (4000, 7000))
        self.assertEqual(p.song_a_envelope.points, [(4000, 1.0), (5000, 0.0)])  # Song A fades under the bed
        self.assertEqual(p.bed_envelope.points[-1], (p.song_b_start_ms + 2500, 0.0))
        self.assertIn((7000, 0.2), p.bed_envelope.points)

    def test_short_bed_warns(self):
        p = schedule_bed_transition(5000, 6000, 30000, BedSettings(bed_ms=10000))
        self.assertEqual(p.bed_play_ms, 10000)
        self.assertTrue(any("shorter" in w for w in p.warnings))

    def test_plan_fits_the_engine_window(self):
        a = TrackCues.from_seconds(duration=180, cue_in=0, cue_out=180, outro_start=175)
        b = TrackCues.from_seconds(duration=180, cue_in=0, cue_out=180, vocal_start=6)
        p = plan_transition(a, b, 15000, MixingSettings(), window_limit_ms=1100, bed=BedSettings(bed_ms=60000))
        # Window of 1 s: intro capped to 1 s, bed fade capped to 1 s.
        self.assertEqual(p.song_b_intro_ms, 1000)
        self.assertEqual(p.bed_envelope.points[-1][0] - p.song_b_start_ms, 1000)


@override_settings(PLAYOUT_COMMIT_LEASE_SECONDS=1800)
class BedClaimTests(TransitionFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.bed = AudioAsset.objects.create(station=self.station, asset_type="traffic_bed", name="TSR traffic bed",
                                             azuracast_path="Beds/traffic_bed.mp3", duration=Decimal("60.029"))
        s = settings_for(self.station)
        s.bed_enabled, s.bed_asset = True, self.bed
        s.save()

    def claim(self, item_type="traffic"):
        a = self.queue("track", self.song_a)
        t = self.queue(item_type, duration="15.000", uri="generated/voice/t.mp3", source_duration="15.000", title="Traffic update")
        self.queue("track", self.song_b)
        first, second = claim_next(self.station), claim_next(self.station)
        return first, second, t

    def test_traffic_carries_the_bed(self):
        first, second, t = self.claim()
        m = second.metadata
        self.assertTrue(m["sad_bed_uri"].endswith("Beds/traffic_bed.mp3"))
        window = float(m["sad_window"])
        # Song A ends at the end of the window; the bed starts there, speech 2 s later.
        self.assertAlmostEqual(float(m["sad_bed_at"]), window, places=3)
        self.assertAlmostEqual(float(m["sad_jingle_at"]), window + 2, places=3)
        self.assertAlmostEqual(float(m["sad_vocal_at"]) - float(m["sad_jingle_at"]), 15, places=3)
        self.assertAlmostEqual(float(m["sad_bed_duration"]), float(m["sad_song_b_at"]) + 1.5 - float(m["sad_bed_at"]), places=3)
        t.refresh_from_db()
        self.assertEqual(t.playout_payload["transition"]["case"], "bed")

    def test_jingles_and_disabled_bed_have_none(self):
        s = settings_for(self.station)
        s.bed_enabled = False
        s.save()
        _, second, _ = self.claim()
        self.assertNotIn("sad_bed_uri", second.metadata)
        s.bed_enabled = True
        s.save()
        self.queue("track", self.song_a)  # fresh transition with a presenter link: no bed
        _, second, _ = self.claim(item_type="presenter")
        self.assertNotIn("sad_bed_uri", second.metadata)


class BedSettingsApiTests(TransitionFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))

    def test_choose_and_validate(self):
        bed = AudioAsset.objects.create(station=self.station, asset_type="traffic_bed", name="Bed", duration=Decimal("60"))
        r = self.client.patch("/api/traffic/settings/", {"bed_enabled": True}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("bed_asset", r.data)
        r = self.client.patch("/api/traffic/settings/", {"bed_enabled": True, "bed_asset": str(bed.id), "bed_lead_seconds": "2.5",
                                                         "bed_under_voice_volume": "0.3"}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual((r.data["bed_lead_seconds"], r.data["bed_choices"][0]["name"]), ("2.50", "Bed"))
        self.assertEqual(self.client.patch("/api/traffic/settings/", {"bed_lead_volume": "1.5"}, format="json").status_code, 400)
