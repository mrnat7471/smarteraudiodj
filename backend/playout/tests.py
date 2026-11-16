from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from music.models import Track, TrackAudioAnalysis, TrackCuePoints
from production.models import AudioAsset
from scheduling.models import ScheduledQueueItem
from stations.models import Station, StationSettings

from .services import claim_next, record_event
from .transitions import ENGINE_MARGIN_MS


class TransitionFixture:
    def setUp(self):
        self.station = Station.objects.create(name="Test", slug="test")
        StationSettings.objects.create(station=self.station)
        # Song A: 180 s, outro starts at 173 s (A = 7 s).
        self.song_a = self.make_track("a", outro_start="173.000", vocal_start="8.000")
        # Song B: 180 s, vocals at 10 s (B = 10 s).
        self.song_b = self.make_track("b", outro_start="170.000", vocal_start="10.000")
        self.position = 0

    def make_track(self, key, outro_start, vocal_start, duration="180.000", cue_in="0.000", has_vocals=True):
        track = Track.objects.create(
            station=self.station, file=f"demo/{key}.mp3", original_filename=f"{key}.mp3",
            checksum=key * 64, artist="Artist", title=f"Track {key}", duration=Decimal(duration),
        )
        TrackCuePoints.objects.create(
            track=track, cue_in=Decimal(cue_in), vocal_start=Decimal(vocal_start),
            outro_start=Decimal(outro_start), cue_out=Decimal(duration), has_vocals=has_vocals,
        )
        TrackAudioAnalysis.objects.create(track=track)
        return track

    def queue(self, item_type, track=None, duration="180.000", **payload):
        self.position += 1
        return ScheduledQueueItem.objects.create(
            station=self.station, item_type=item_type, track=track, position=self.position,
            estimated_duration=Decimal(duration), status="prepared", playout_payload=payload,
        )

    def jingle(self, duration):
        return self.queue("jingle", duration=duration, uri="assets/sweeper.mp3", source_duration=duration,
                          title="Sweeper")


@override_settings(PLAYOUT_COMMIT_LEASE_SECONDS=1800)
class OverlayClaimTests(TransitionFixture, TestCase):
    def claim_transition(self, jingle_duration):
        a = self.queue("track", self.song_a)
        j = self.jingle(jingle_duration)
        b = self.queue("track", self.song_b)
        first = claim_next(self.station)
        second = claim_next(self.station)
        return a, j, b, first, second

    def test_jingle_travels_with_song_b_not_as_its_own_track(self):
        a, j, b, first, second = self.claim_transition("14.000")
        self.assertEqual(first.item, a)
        self.assertIsNone(first.overlay)
        self.assertEqual(second.item, b)
        self.assertEqual(second.overlay, j)
        j.refresh_from_db()
        self.assertEqual(j.status, "committed")
        self.assertEqual(j.playout_payload["carrier"], str(b.id))
        self.assertIsNone(claim_next(self.station))

    def test_song_a_buffers_enough_for_outro_and_intro(self):
        _, _, _, first, _ = self.claim_transition("14.000")
        # max(outro 7 s, intro 10 s) + engine margin
        self.assertEqual(first.metadata["liq_cross_duration"], "10.100")
        self.assertEqual(first.metadata["sad_outro"], "7.000")
        self.assertEqual(first.metadata["liq_cue_out"], "180.000")

    def test_short_jingle_ends_on_vocal_without_gap(self):
        _, j, _, _, second = self.claim_transition("14.000")
        m = second.metadata
        # Timeline from Song A's outro start: jingle 3-17 s, Song B 7 s, vocal 17 s.
        # The engine window starts 3.1 s before the outro (10.1 - 7).
        self.assertEqual(m["sad_window"], "10.100")
        self.assertEqual(m["liq_cross_start_duration"], "10.100")
        self.assertEqual(m["sad_jingle_at"], "6.100")
        self.assertEqual(m["sad_song_b_at"], "10.100")
        self.assertEqual(m["sad_vocal_at"], "20.100")
        self.assertEqual(m["sad_overlay_uri"], "/app/media/assets/sweeper.mp3")
        self.assertEqual(m["sad_overlay_item"], str(j.id))
        j.refresh_from_db()
        timeline = j.playout_payload["transition"]["timeline"]
        self.assertEqual(timeline["gap_between_songs"], "0.000")
        self.assertEqual(timeline["jingle_start"], "3.000")

    def test_long_jingle_plays_in_full_with_jingle_only_gap(self):
        _, j, _, _, second = self.claim_transition("20.000")
        j.refresh_from_db()
        timeline = j.playout_payload["transition"]["timeline"]
        self.assertEqual(timeline["jingle_start"], "0.000")
        self.assertEqual(timeline["jingle_end"], "20.000")
        self.assertEqual(timeline["song_b_start"], "10.000")
        self.assertEqual(timeline["gap_between_songs"], "3.000")
        # The jingle is never trimmed: its full duration is handed to the engine.
        self.assertEqual(second.metadata["sad_jingle_duration"], "20.000")

    def test_plain_transition_keeps_outgoing_window_for_incoming_start(self):
        self.queue("track", self.song_a)
        self.queue("track", self.song_b)
        first, second = claim_next(self.station), claim_next(self.station)
        self.assertEqual(first.metadata["liq_cross_duration"], "7.100")
        # Song B's own (end) window must not shrink the A -> B transition.
        self.assertEqual(second.metadata["liq_cross_start_duration"], "7.100")
        self.assertNotIn("sad_overlay_uri", second.metadata)

    def test_stale_overlay_after_carrier_started_is_skipped_not_replayed(self):
        a, j, b, _, _ = self.claim_transition("14.000")
        record_event(self.station, b.id, "started")  # e.g. engine restarted onto Song B
        ScheduledQueueItem.objects.filter(pk=j.pk).update(updated_at="2000-01-01T00:00:00Z")
        self.queue("track", self.make_track("c", outro_start="170.000", vocal_start="5.000"))
        claim = claim_next(self.station)
        j.refresh_from_db()
        self.assertEqual(j.status, "skipped")
        self.assertNotEqual(claim.item, j)

    def test_overlay_without_following_song_plays_standalone(self):
        self.queue("track", self.song_a)
        j = self.jingle("8.000")
        claim_next(self.station)
        claim = claim_next(self.station)
        self.assertEqual(claim.item, j)
        self.assertIsNone(claim.overlay)

    def test_overlay_with_unknown_duration_is_dropped_not_guessed(self):
        a = self.queue("track", self.song_a)
        j = self.queue("jingle", duration="0", uri="assets/x.mp3", source_duration="0")
        b = self.queue("track", self.song_b)
        claim_next(self.station)
        claim = claim_next(self.station)
        self.assertEqual(claim.item, b)
        self.assertIsNone(claim.overlay)
        j.refresh_from_db()
        self.assertEqual(j.status, "failed")

    def test_missing_cues_use_no_overlap_fallback(self):
        self.song_b.cue_points.delete()
        self.song_b.refresh_from_db()
        _, j, _, _, second = self.claim_transition("6.000")
        j.refresh_from_db()
        plan = j.playout_payload["transition"]
        self.assertIn("missing_vocal:no_intro_overlap", plan["fallbacks"])
        self.assertEqual(plan["timeline"]["jingle_end"], plan["timeline"]["song_b_start"])

    def test_invalid_cue_range_is_not_used_for_playback(self):
        cues = self.song_b.cue_points
        cues.cue_out = Decimal("999.000")
        cues.save()
        _, _, _, _, second = self.claim_transition("6.000")
        self.assertNotIn("liq_cue_out", second.metadata)

    def test_events_keep_overlay_alive_until_it_finishes(self):
        a, j, b, _, _ = self.claim_transition("14.000")
        record_event(self.station, a.id, "started")
        record_event(self.station, j.id, "overlay_started")
        record_event(self.station, b.id, "started")
        j.refresh_from_db(); a.refresh_from_db()
        self.assertEqual(a.status, "played")
        self.assertEqual(j.status, "playing")
        record_event(self.station, j.id, "overlay_finished")
        j.refresh_from_db()
        self.assertEqual(j.status, "played")

    def test_engine_restart_releases_reservations_instead_of_replaying_later(self):
        a, j, b, _, _ = self.claim_transition("14.000")
        record_event(self.station, a.id, "started")
        record_event(self.station, None, "engine_started")
        statuses = {x.pk: x.status for x in ScheduledQueueItem.objects.all()}
        self.assertEqual((statuses[a.pk], statuses[j.pk], statuses[b.pk]), ("played", "prepared", "prepared"))
        # The fresh engine gets the jingle + Song B again, once.
        claim = claim_next(self.station)
        self.assertEqual((claim.item, claim.overlay), (b, j))
        self.assertIsNone(claim_next(self.station))

    def test_reserved_items_are_not_handed_out_twice_during_a_long_song(self):
        from datetime import timedelta
        from django.utils import timezone
        self.claim_transition("14.000")
        # Ten minutes later (a long song) the reservations are still valid.
        ScheduledQueueItem.objects.filter(status="committed").update(updated_at=timezone.now() - timedelta(minutes=10))
        self.queue("track", self.make_track("c", outro_start="170.000", vocal_start="5.000"))
        claim = claim_next(self.station)
        self.assertEqual(claim.item.track.title, "Track c")

    def test_song_b_starting_first_does_not_skip_its_overlay(self):
        """Jingle shorter than the intro: Song B is audible before the jingle."""
        a, j, b, _, _ = self.claim_transition("2.000")
        record_event(self.station, a.id, "started")
        record_event(self.station, b.id, "started")
        j.refresh_from_db()
        self.assertEqual(j.status, "committed")


class TransitionScheduleApiTests(TransitionFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))

    def test_requires_operator(self):
        response = APIClient().post("/api/station/transitions/schedule/", {}, format="json")
        self.assertEqual(response.status_code, 401)

    def post(self, body):
        return self.client.post("/api/station/transitions/schedule/", body, format="json")

    def test_raw_values(self):
        response = self.post({"song_a_outro": "5", "song_b_intro": "6", "jingle_duration": "15"})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["timeline"]["song_b_start"], "9.000")
        self.assertEqual(response.data["timeline"]["gap_between_songs"], "4.000")

    def test_tracks_and_jingle_asset(self):
        asset = AudioAsset.objects.create(station=self.station, name="Sweeper", asset_type="jingle",
                                          file="assets/s.mp3", duration=Decimal("14.000"))
        response = self.post({"song_a": str(self.song_a.id), "song_b": str(self.song_b.id), "jingle": str(asset.id)})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["timeline"]["jingle_start"], "3.000")
        self.assertEqual(response.data["engine_window"], ms(10000 + ENGINE_MARGIN_MS))

    def test_mixing_override(self):
        response = self.post({"song_a_outro": "15", "song_b_intro": "5", "jingle_duration": "10",
                              "mixing": {"song_a_under_jingle_volume": "0.3"}})
        self.assertEqual(response.data["envelopes"]["song_a"][-1], ["10.350", 0.3])

    def test_validation(self):
        self.assertEqual(self.post({"song_a_outro": "5", "song_b_intro": "6"}).status_code, 400)
        self.assertEqual(self.post({"song_a_outro": "5", "song_b_intro": "6", "jingle_duration": "0"}).status_code, 400)
        self.assertEqual(self.post({"jingle_duration": "5"}).status_code, 400)


class StationMixingSettingsApiTests(TransitionFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        user = get_user_model().objects.create_user("op", password="pw")
        self.client.force_authenticate(user)

    def test_read_and_update_mixing(self):
        data = self.client.get("/api/station/settings/").data
        self.assertEqual(data["mixing"]["song_a_under_jingle_volume"], "0.20")
        self.assertEqual(data["mixing"]["song_b_rise_seconds"], "0.500")
        response = self.client.patch("/api/station/settings/", {"mixing": {"song_b_rise_seconds": "0.750"}}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.station.settings.refresh_from_db()
        self.assertEqual(self.station.settings.song_b_rise_seconds, Decimal("0.750"))

    def test_rejects_under_level_louder_than_normal(self):
        response = self.client.patch("/api/station/settings/", {"mixing": {"song_a_under_jingle_volume": "1.5"}}, format="json")
        self.assertEqual(response.status_code, 400)


def ms(value):
    from .transitions import ms_to_seconds
    return ms_to_seconds(value)
