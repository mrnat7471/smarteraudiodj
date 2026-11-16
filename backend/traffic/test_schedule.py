import tempfile
from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest import mock
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings

from music.models import Track, TrackCuePoints
from playout.models import PlaybackEvent
from presenters.models import PresenterLink
from scheduling.models import ScheduledQueueItem
from stations.models import Station, StationSettings

from . import schedule, services
from .models import TrafficSource
from .tests import KRASHNZ

LONDON = ZoneInfo("Europe/London")


def at(h, m, day=16):
    return datetime(2026, 11, day, h, m, tzinfo=LONDON)


class SlotTests(TestCase):
    def setUp(self):
        self.station = Station.objects.create(name="S", slug="s", timezone="Europe/London")
        self.settings = services.settings_for(self.station)
        self.settings.schedule_enabled = True
        self.settings.save()

    def test_minutes_past_the_hour_within_active_hours(self):
        self.assertEqual(schedule.next_slot(self.settings, self.station, now=at(5, 50)), at(6, 15))     # starts 06:00
        self.assertEqual(schedule.next_slot(self.settings, self.station, now=at(12, 20)), at(12, 15))   # 5 min late still counts
        self.assertEqual(schedule.next_slot(self.settings, self.station, now=at(12, 31)), at(12, 45))   # too late: skipped
        self.assertEqual(schedule.next_slot(self.settings, self.station, now=at(21, 50)), at(21, 45))   # still within 15 min
        self.assertEqual(schedule.next_slot(self.settings, self.station, now=at(22, 1)), at(6, 15, day=17))  # ends 22:00

    def test_handled_slot_is_not_repeated(self):
        self.settings.last_scheduled_slot = at(12, 15)
        self.assertEqual(schedule.next_slot(self.settings, self.station, now=at(12, 20)), at(12, 45))

    def test_interval_overnight_and_days(self):
        s = self.settings
        s.schedule_mode, s.schedule_interval_minutes = "interval", 40
        s.schedule_start_time, s.schedule_end_time = time(22, 0), time(2, 0)
        self.assertEqual(schedule.next_slot(s, self.station, now=at(23, 30)), at(23, 20))
        self.assertEqual(schedule.next_slot(s, self.station, now=at(23, 36)), at(0, 0, day=17))
        self.assertEqual(schedule.next_slot(s, self.station, now=at(3, 0)), at(22, 0))
        s.schedule_days = "6"  # Sundays only; 2026-11-16 is a Monday
        self.assertEqual(schedule.next_slot(s, self.station, now=at(12, 0)).date().isoformat(), "2026-11-22")

    def test_disabled(self):
        self.settings.schedule_enabled = False
        self.assertIsNone(schedule.next_slot(self.settings, self.station, now=at(12, 0)))


class RunScheduleTests(TestCase):
    def setUp(self):
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.station = Station.objects.create(name="S", slug="s", timezone="Europe/London")
        StationSettings.objects.create(station=self.station)
        TrafficSource.objects.create(station=self.station, name="ETS2", url="https://traffic.example/top.json")
        s = services.settings_for(self.station)
        s.schedule_enabled, s.schedule_minutes = True, "15"
        s.save()
        self.pos = 0
        # Song on air since 12:06 (4 minutes), then 4-minute songs s0..s4:
        # changes now->s0 12:10, s0->s1 12:14, s1->s2 12:18, s2->s3 12:22, s3->s4 12:26.
        self.playing = self.queue(self.track("now"), "playing")
        PlaybackEvent.objects.create(station=self.station, queue_item=self.playing, event="started", occurred_at=at(12, 6))
        self.songs = [self.queue(self.track(f"s{i}")) for i in range(5)]

    def track(self, key):
        t = Track.objects.create(station=self.station, original_filename="x.mp3", checksum=key.ljust(64, "0"), artist="A", title=key,
                                 duration=Decimal("240"), file="demo/x.mp3")
        TrackCuePoints.objects.create(track=t, cue_in=0, vocal_start=8, outro_start=230, cue_out=240)
        return t

    def queue(self, track, status="prepared", item_type="track", **payload):
        self.pos += 1
        return ScheduledQueueItem.objects.create(station=self.station, item_type=item_type, track=track, position=self.pos,
                                                 status=status, estimated_duration=Decimal("240"), playout_payload=payload)

    def test_nearest_song_change_to_the_scheduled_time(self):
        previous, nxt, eta = schedule.nearest_transition(self.station, at(12, 15), now=at(12, 7))
        self.assertEqual((nxt.track.title, eta), ("s1", at(12, 14)))  # 12:14 is nearer 12:15 than 12:18

    @mock.patch.object(services, "fetch_source", return_value=KRASHNZ)
    def test_far_off_slot_is_not_placed_early_on_a_short_queue(self, _fetch):
        # 12:45 is 30 minutes off, but the queue ends at 12:30: the nearest change
        # (12:26) is within the lead time at 12:20 and must still not be used.
        s = services.settings_for(self.station)
        s.schedule_minutes = "45"
        s.save()
        self.assertIsNone(schedule.run_schedule(self.station, now=at(12, 20)))
        _fetch.assert_not_called()

    @mock.patch.object(services, "fetch_source", return_value=KRASHNZ)
    def test_waits_until_shortly_before(self, _fetch):
        s = services.settings_for(self.station)
        s.schedule_minutes = "45"
        s.save()
        # The nearest change to 12:45 is the last one queued (12:26): still too far ahead.
        self.assertIsNone(schedule.run_schedule(self.station, now=at(12, 7)))

    @mock.patch.object(services, "fetch_source", return_value=KRASHNZ)
    def test_queues_once_in_front_of_that_song(self, _fetch):
        report = schedule.run_schedule(self.station, now=at(12, 7))                # 12:14 is within 10 minutes
        self.assertEqual((report.status, report.scheduled_for), ("queued", at(12, 15)))
        order = [(i.item_type, i.track.title if i.track else "") for i in ScheduledQueueItem.objects.order_by("position")]
        self.assertEqual(order[1:4], [("track", "s0"), ("traffic", ""), ("track", "s1")])
        self.assertIsNone(schedule.run_schedule(self.station, now=at(12, 8)))      # once per scheduled time

    @mock.patch.object(services, "fetch_source", return_value=KRASHNZ)
    def test_cleared_by_a_restart_it_is_placed_again_reusing_the_audio(self, _fetch):
        from playout.services import clear_queue
        from scheduling.services import replenish_station
        report = schedule.run_schedule(self.station, now=at(12, 7))
        voice = report.reporter_voice_id
        with mock.patch("django.utils.timezone.now", return_value=at(12, 8)):
            clear_queue(self.station)
        report.refresh_from_db()
        self.assertEqual(report.status, "ready")
        # Fresh queue (as after the restart), then the scheduler runs again.
        self.playing = self.queue(self.track("fresh-now"), "playing")
        PlaybackEvent.objects.create(station=self.station, queue_item=self.playing, event="started", occurred_at=at(12, 6))
        for i in range(3):
            self.queue(self.track(f"fresh{i}"))
        calls = _fetch.call_count
        again = schedule.run_schedule(self.station, now=at(12, 8))
        self.assertEqual((again.pk, again.status, again.reporter_voice_id), (report.pk, "queued", voice))
        self.assertEqual(_fetch.call_count, calls)  # nothing fetched or written again

    @mock.patch.object(services, "fetch_source", return_value=KRASHNZ)
    def test_replaces_an_automatic_dj_link_at_that_song_change(self, _fetch):
        s1 = self.songs[1]
        ScheduledQueueItem.objects.filter(position__gte=s1.position).update(position=models_F("position") + 1)
        link_item = ScheduledQueueItem.objects.create(station=self.station, item_type="presenter", position=s1.position,
                                                      status="prepared", playout_payload={"kind": "dj_link"})
        link = PresenterLink.objects.create(station=self.station, queue_item=link_item, status="queued")
        self.assertIsNotNone(schedule.run_schedule(self.station, now=at(12, 7)))
        link.refresh_from_db()
        self.assertEqual(link.status, "skipped")
        self.assertFalse(ScheduledQueueItem.objects.filter(pk=link_item.pk).exists())

    @mock.patch.object(services, "fetch_source", side_effect=services.SourceError("down"))
    def test_failure_is_logged_once_and_not_retried(self, _fetch):
        self.assertIsNone(schedule.run_schedule(self.station, now=at(12, 7)))
        self.assertIsNone(schedule.run_schedule(self.station, now=at(12, 8)))
        from core.models import SystemEvent
        self.assertEqual(SystemEvent.objects.filter(category="traffic", message__contains="12:15").count(), 1)


def models_F(name):
    from django.db.models import F
    return F(name)


class ScheduleApiTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from rest_framework.test import APIClient
        from stations.models import StationSettings
        self.station = Station.objects.create(name="S", slug="s", timezone="Europe/London")
        StationSettings.objects.create(station=self.station)
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))

    def test_times_mode_ignores_the_hidden_interval_and_allows_top_of_the_hour(self):
        r = self.client.patch("/api/traffic/settings/", {"schedule_enabled": True, "schedule_mode": "times",
                                                         "schedule_minutes": "0, 30", "schedule_interval_minutes": 0}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["schedule_minutes"], "0,30")
        from datetime import datetime, timezone as tz
        from zoneinfo import ZoneInfo
        settings = services.settings_for(self.station)
        start = datetime(2026, 11, 16, 9, 50, tzinfo=tz.utc)
        slots = schedule.slots_between(settings, ZoneInfo("Europe/London"), start, start.replace(hour=11))
        self.assertIn(datetime(2026, 11, 16, 10, 0, tzinfo=tz.utc), slots)
        r = self.client.patch("/api/traffic/settings/", {"schedule_mode": "interval", "schedule_interval_minutes": 5}, format="json")
        self.assertEqual(r.status_code, 400)  # still validated in interval mode
