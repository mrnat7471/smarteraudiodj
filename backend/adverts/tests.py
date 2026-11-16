from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from music.azuracast import is_advert
from playout.services import claim_next
from playout.tests import TransitionFixture
from production.models import AudioAsset
from scheduling.models import ScheduledQueueItem

from . import services
from .models import AdBreak


class AdFixture(TransitionFixture):
    def setUp(self):
        super().setUp()
        # Local files: the missing-audio guard only checks AzuraCast paths.
        self.ads = [AudioAsset.objects.create(station=self.station, asset_type="advert", name=name, file=f"demo/{name}.mp3",
                                              duration=Decimal(d), azuracast_media_id=i)
                    for i, (name, d) in enumerate((("Ad one", "30.000"), ("Ad two", "20.000")), start=50)]
        self.open_j = AudioAsset.objects.create(station=self.station, asset_type="jingle", name="Ad break in", azuracast_path="Jingles/in.mp3", duration=Decimal("6"))
        self.close_j = AudioAsset.objects.create(station=self.station, asset_type="jingle", name="Back to music", azuracast_path="Jingles/out.mp3", duration=Decimal("8"))

    def song_queue(self):
        self.a = self.queue("track", self.song_a)
        ScheduledQueueItem.objects.filter(pk=self.a.pk).update(status="playing")
        self.auto_jingle = self.jingle("6.000")
        self.b = self.queue("track", self.song_b)
        self.c = self.queue("track", self.make_track("c", outro_start="170.000", vocal_start="5.000"))

    def jingles_on(self):
        s = services.settings_for(self.station)
        s.opening_jingle, s.closing_jingle = self.open_j, self.close_j
        s.save()

    def order(self):
        return [(i.item_type, (i.track.title if i.track else i.playout_payload.get("title")))
                for i in ScheduledQueueItem.objects.filter(station=self.station).exclude(status="cancelled").order_by("position")]


@override_settings(PLAYOUT_COMMIT_LEASE_SECONDS=1800)
class BreakTests(AdFixture, TestCase):
    def test_break_with_jingles_replaces_the_automatic_jingle(self):
        self.jingles_on()
        self.song_queue()
        ad_break = services.make_now(self.station)
        self.assertEqual(self.order(), [("track", "Track a"), ("jingle", "Ad break in"), ("advert", "Ad one"), ("advert", "Ad two"),
                                        ("jingle", "Back to music"), ("track", "Track b"), ("track", "Track c")])
        self.assertEqual([a["name"] for a in ad_break.adverts], ["Ad one", "Ad two"])
        self.assertEqual(ad_break.before_song, "Artist - Track b")

    def test_engine_plan_hard_cuts_between_adverts_jingles_mix_with_songs(self):
        self.jingles_on()
        self.song_queue()
        services.make_now(self.station)
        first = claim_next(self.station)
        # Opening jingle rides into the first advert: over Song A's outro (7 s),
        # ending as the advert starts (the advert has no intro).
        self.assertEqual((first.item.item_type, first.overlay.playout_payload["title"]), ("advert", "Ad break in"))
        m = first.metadata
        self.assertEqual(m["item_type"], "advert")
        self.assertEqual(m["media_id"], "50")
        self.assertAlmostEqual(float(m["sad_song_b_at"]) - float(m["sad_jingle_at"]), 6.0, places=3)  # advert starts as the jingle ends
        self.assertEqual(first.overlay.playout_payload["transition"]["inputs"]["song_b_intro"], "0.000")
        second = claim_next(self.station)
        self.assertEqual((second.item.item_type, second.overlay), ("advert", None))
        self.assertNotIn("sad_overlay_uri", second.metadata)                          # advert -> advert: no mixing
        self.assertEqual(second.metadata["liq_cross_start_duration"], "0.100")
        third = claim_next(self.station)
        # Closing jingle starts as the last advert ends and finishes on Song B's vocal.
        self.assertEqual((third.item.track, third.overlay.playout_payload["title"]), (self.song_b, "Back to music"))
        self.assertIn("after_segment:no_overlap_with_speech", third.overlay.playout_payload["transition"]["fallbacks"])
        timeline = third.overlay.playout_payload["transition"]["timeline"]
        self.assertEqual(timeline["song_b_vocal"], timeline["jingle_end"])              # ends on Song B's vocals
        self.assertEqual(timeline["song_a_end"], "0.000")                               # nothing mixed over the advert

    def test_break_without_jingles_is_sequential(self):
        self.song_queue()
        services.make_now(self.station)
        self.assertEqual([t for t, _ in self.order()], ["track", "advert", "advert", "track", "track"])
        first = claim_next(self.station)
        self.assertEqual((first.item.item_type, first.overlay), ("advert", None))

    def test_every_advert_plays_rotating_the_start(self):
        self.song_queue()
        names = lambda b: [a["name"] for a in b.adverts]
        b1 = services.make_now(self.station)
        ScheduledQueueItem.objects.filter(station=self.station, item_type="advert").update(status="cancelled")
        b2 = services.make_now(self.station)
        self.assertEqual((names(b1), names(b2)), (["Ad one", "Ad two"], ["Ad two", "Ad one"]))

    def test_break_jingles_can_come_from_the_beds_folder(self):
        stinger = AudioAsset.objects.create(station=self.station, asset_type="traffic_bed", name="into ads", file="demo/in.mp3", duration=Decimal("5"))
        s = services.settings_for(self.station)
        s.opening_jingle = stinger
        s.save()
        self.song_queue()
        services.make_now(self.station)
        self.assertEqual(self.order()[1], ("jingle", "into ads"))
        self.assertEqual(claim_next(self.station).overlay.playout_payload["title"], "into ads")

    def test_non_rotation_jingles_open_breaks_but_never_rotate(self):
        from scheduling.services import replenish_station
        AudioAsset.objects.filter(asset_type="jingle").delete()
        stinger = AudioAsset.objects.create(station=self.station, asset_type="jingle_nonrotation", name="into ads", file="demo/in.mp3", duration=Decimal("5"))
        r = APIClient()
        r.force_authenticate(get_user_model().objects.create_user("op2", password="pw"))
        choices = r.get("/api/adverts/").data["jingle_choices"]
        self.assertIn({"id": str(stinger.id), "name": "into ads", "duration": 5.0, "folder": "Non-rotation jingles"}, choices)
        s = self.station.settings
        s.jingle_interval_songs, s.auto_schedule_enabled = 1, True
        s.save()
        self.song_queue()
        ScheduledQueueItem.objects.filter(item_type="jingle").delete()
        replenish_station(self.station)
        self.assertFalse(ScheduledQueueItem.objects.filter(item_type="jingle").exists())  # never in the rotation

    def test_no_adverts(self):
        AudioAsset.objects.filter(asset_type="advert").delete()
        self.song_queue()
        with self.assertRaisesRegex(ValueError, "no adverts"):
            services.make_now(self.station)

    def test_links_and_traffic_keep_off_the_break(self):
        from scheduling.services import change_is_taken, open_song_changes
        self.song_queue()
        services.make_now(self.station)
        taken = {n.track.title: change_is_taken(between) for _, n, _, between in open_song_changes(self.station)}
        self.assertEqual(taken, {"Track b": True, "Track c": False})

    def test_removing_a_break(self):
        self.song_queue()
        ad_break = services.make_now(self.station)
        services.remove_break(ad_break)
        self.assertFalse(ScheduledQueueItem.objects.filter(item_type="advert").exists())


class ScheduleTests(AdFixture, TestCase):
    def test_times_past_the_hour_queued_ahead_at_the_nearest_change(self):
        self.song_queue()
        s = services.settings_for(self.station)
        now = datetime(2026, 11, 16, 10, 5, tzinfo=dt_timezone.utc)  # 10:05 UTC = 10:05 London
        s.schedule_enabled, s.schedule_minutes = True, "0,20,40"
        s.last_scheduled_slot = now.replace(minute=0)  # the 10:00 break was handled
        s.save()
        start = now - timedelta(seconds=60)
        with mock.patch("django.utils.timezone.now", return_value=now):
            from scheduling.models import ScheduledQueueItem as Q
            from playout.models import PlaybackEvent
            PlaybackEvent.objects.create(station=self.station, queue_item=Q.objects.get(pk=self.a.pk), event="started", occurred_at=start)
            # 10:20 slot: Song B starts ~10:07, Song C ~10:10 (nearest, and within the 15-minute lead).
            ad_break = services.run_schedule(self.station, now)
        self.assertIsNotNone(ad_break)
        self.assertEqual(ad_break.scheduled_for, datetime(2026, 11, 16, 10, 20, tzinfo=dt_timezone.utc))
        self.assertEqual(ad_break.before_song, "Artist - Track c")  # the change nearest 10:20
        self.assertIsNone(services.run_schedule(self.station, now))  # 10:40 is too far off to place yet
        self.assertEqual(AdBreak.objects.count(), 1)

    def test_cleared_by_a_restart_the_break_is_placed_again(self):
        from playout.models import PlaybackEvent
        from playout.services import clear_queue
        self.song_queue()
        now = datetime(2026, 11, 16, 10, 5, tzinfo=dt_timezone.utc)
        s = services.settings_for(self.station)
        s.schedule_enabled, s.schedule_minutes, s.last_scheduled_slot = True, "0,20,40", now.replace(minute=0)
        s.save()
        PlaybackEvent.objects.create(station=self.station, queue_item=self.a, event="started", occurred_at=now - timedelta(seconds=60))
        first = services.run_schedule(self.station, now)
        with mock.patch("django.utils.timezone.now", return_value=now):
            clear_queue(self.station)
        first.refresh_from_db()
        self.assertEqual(first.status, "removed")
        # A fresh queue, then the scheduler runs again: the 10:20 break comes back.
        self.position += 10
        a = self.queue("track", self.song_a)
        ScheduledQueueItem.objects.filter(pk=a.pk).update(status="playing")
        PlaybackEvent.objects.create(station=self.station, queue_item=a, event="started", occurred_at=now - timedelta(seconds=60))
        self.queue("track", self.song_b)
        self.queue("track", self.make_track("d", outro_start="170.000", vocal_start="5.000"))
        again = services.run_schedule(self.station, now)
        self.assertIsNotNone(again)
        self.assertEqual(again.scheduled_for, first.scheduled_for)

    def test_sync_recognises_the_adverts_folder(self):
        self.assertTrue(is_advert({"path": "Adverts/ads.mp3", "playlists": []}))
        self.assertFalse(is_advert({"path": "Music/song.mp3", "playlists": []}))


class ApiTests(AdFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))

    def test_settings_and_break_now(self):
        data = self.client.get("/api/adverts/").data
        self.assertEqual((data["schedule_minutes"], data["break_seconds"], len(data["adverts"])), ("0,20,40", 50.0, 2))
        r = self.client.patch("/api/adverts/", {"schedule_enabled": True, "schedule_mode": "interval", "schedule_interval_minutes": 30,
                                                "schedule_minutes": "", "opening_jingle": str(self.open_j.id)}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual((r.data["schedule_mode"], r.data["schedule_interval_minutes"], r.data["opening_jingle"]), ("interval", 30, self.open_j.id))
        self.assertEqual(self.client.patch("/api/adverts/", {"schedule_mode": "times", "schedule_minutes": "x"}, format="json").status_code, 400)
        self.assertEqual(self.client.post("/api/adverts/break-now/").status_code, 409)  # no songs yet
        self.song_queue()
        r = self.client.post("/api/adverts/break-now/")
        self.assertEqual(r.status_code, 201, r.data)
        b = AdBreak.objects.get()
        self.assertEqual(self.client.get("/api/adverts/").data["breaks"][0]["status"], "queued")
        self.assertEqual(self.client.delete(f"/api/adverts/breaks/{b.id}/").status_code, 204)
