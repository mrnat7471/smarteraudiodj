import hashlib
import json
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from music.models import Track, TrackCuePoints
from scheduling.models import ScheduledQueueItem

from . import services
from .models import Shoutout
from .tests import CLEAN, FLAGGED, SCRIPT, Fixture

BATCH_SCRIPT = "Shoutouts now: Sam on the A1, Jo in Leeds and Kim heading to Dover. Drive safe, all of you!"


class AutoFixture(Fixture):
    def setUp(self):
        super().setUp()
        s = services.settings_for(self.station)
        s.auto_enabled, s.batch_size = True, 3
        s.save()
        self.pos = 0
        self.patches = [mock.patch("ai_providers.services.openai_moderate", side_effect=lambda text, station: FLAGGED if "idiot" in text else CLEAN),
                        mock.patch("ai_providers.services.openai_generate", return_value=(BATCH_SCRIPT, "openai")),
                        mock.patch("shoutouts.tasks.process_shoutouts.delay")]
        self.moderate, self.generate, self.delay = [p.start() for p in self.patches]
        for p in self.patches:
            self.addCleanup(p.stop)

    def track(self, title, status="prepared"):
        t = Track.objects.create(station=self.station, original_filename="x.mp3", checksum=hashlib.sha256(title.encode()).hexdigest(),
                                 artist="Artist", title=title, duration=Decimal("200"), file="demo/x.mp3")
        TrackCuePoints.objects.create(track=t, cue_in=0, vocal_start=8, outro_start=190, cue_out=200)
        self.pos += 1
        return ScheduledQueueItem.objects.create(station=self.station, item_type="track", track=t, position=self.pos, status=status,
                                                 estimated_duration=Decimal("200"))

    def build_queue(self):
        self.track("on air", status="playing")
        self.reserved = self.track("reserved", status="committed")
        self.open = self.track("open")
        self.later = self.track("later")


class AutoTests(AutoFixture, TestCase):
    def test_waits_for_the_batch_then_makes_one_link_asap(self):
        self.build_queue()
        names = ["Sam", "Jo", "Kim"]
        for name in names[:2]:
            self.assertEqual(services.submit(self.station, name, f"Hi from {name}").status, "waiting")
        self.assertEqual(services.process_batch(self.station), [])  # 2 of 3: keep waiting
        self.generate.assert_not_called()
        services.submit(self.station, "Kim", "Heading to Dover")
        group = services.process_batch(self.station)
        self.assertEqual([s.name for s in group], names)
        instructions, data = self.generate.call_args.args[:2]
        self.assertIn("giving shoutouts to 3 listeners", instructions)
        self.assertIn("Mention every listener by name", instructions)
        self.assertEqual([l["listener_name"] for l in json.loads(data)["listeners"]], names)
        # One shared link in front of the first song the engine has not reserved.
        shoutouts = list(Shoutout.objects.order_by("created_at"))
        self.assertEqual({s.status for s in shoutouts}, {"queued"})
        self.assertEqual(len({s.queue_item_id for s in shoutouts}), 1)
        item = shoutouts[0].queue_item
        self.assertEqual((item.item_type, item.playout_payload["title"]), ("presenter", "Shoutout: Sam, Jo & Kim"))
        self.assertLess(self.reserved.position, item.position)
        self.open.refresh_from_db()
        self.assertEqual(item.position + 1, self.open.position)

    def test_sends_what_it_has_after_the_max_wait(self):
        from datetime import timedelta
        from django.utils import timezone
        self.build_queue()
        s = services.settings_for(self.station)
        s.max_wait_minutes = 10
        s.save()
        services.submit(self.station, "Sam", "Hi")
        self.assertEqual(services.process_batch(self.station), [])        # 1 of 3, just arrived
        Shoutout.objects.update(created_at=timezone.now() - timedelta(minutes=10, seconds=5))
        (sent,) = services.process_batch(self.station)                     # waited 10 minutes: send it alone
        self.assertEqual((sent.status, sent.queue_item.playout_payload["title"]), ("queued", "Shoutout: Sam"))
        self.assertIn("a short on-air shoutout to a listener", self.generate.call_args.args[0])

    def test_no_max_wait_means_wait_for_the_full_batch(self):
        from datetime import timedelta
        from django.utils import timezone
        self.build_queue()
        s = services.settings_for(self.station)
        s.max_wait_minutes = 0
        s.save()
        services.submit(self.station, "Sam", "Hi")
        Shoutout.objects.update(created_at=timezone.now() - timedelta(hours=5))
        self.assertEqual(services.process_batch(self.station), [])

    def test_flagged_submissions_never_join_a_batch(self):
        self.assertEqual(services.submit(self.station, "Al", "My boss is an idiot").status, "rejected")
        self.assertEqual(services.waiting(self.station), [])

    def test_failure_keeps_them_waiting_with_the_reason(self):
        s = services.settings_for(self.station)
        s.batch_size = 1
        s.save()
        services.submit(self.station, "Sam", "Hi")  # no songs in the queue
        self.assertEqual(services.process_batch(self.station), [])
        waiting = Shoutout.objects.get()
        self.assertEqual(waiting.status, "waiting")
        self.assertIn("no open song change", waiting.error)

    def test_batch_replaces_an_automatic_dj_link_but_not_traffic(self):
        self.build_queue()
        s = services.settings_for(self.station)
        s.batch_size = 1
        s.save()
        ScheduledQueueItem.objects.filter(station=self.station, position__gte=self.open.position).update(position=models_f() + 1)
        ScheduledQueueItem.objects.create(station=self.station, item_type="traffic", position=self.open.position, status="prepared",
                                          estimated_duration=Decimal("20"), playout_payload={"uri": "t.mp3"})
        self.open.refresh_from_db()
        services.submit(self.station, "Sam", "Hi")
        (shoutout,) = services.process_batch(self.station)
        self.later.refresh_from_db()
        self.assertEqual(shoutout.queue_item.position + 1, self.later.position)  # skipped the traffic transition


def models_f():
    from django.db.models import F
    return F("position")


class AutoApiTests(AutoFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))

    def test_settings_submit_send_now_and_delete_together(self):
        r = self.client.patch("/api/shoutouts/settings/", {"batch_size": 9}, format="json")
        self.assertEqual(r.status_code, 400)
        r = self.client.get("/api/shoutouts/settings/")
        self.assertEqual((r.data["auto_enabled"], r.data["batch_size"], r.data["max_wait_minutes"], r.data["waiting"], r.data["send_by"]),
                         (True, 3, 10, 0, None))
        self.build_queue()
        for name in ("Sam", "Jo"):
            r = self.client.post("/api/shoutouts/", {"name": name, "message": "Hello"}, format="json")
            self.assertEqual(r.data["status"], "waiting")
        self.assertEqual(self.delay.call_count, 2)
        self.assertEqual(self.client.get("/api/shoutouts/settings/").data["waiting"], 2)
        r = self.client.post("/api/shoutouts/send-now/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual([s["batch_names"] for s in r.data["queued"]], [["Sam", "Jo"], ["Sam", "Jo"]])
        self.assertEqual(self.client.post("/api/shoutouts/send-now/").status_code, 409)
        first = Shoutout.objects.order_by("created_at").first()
        self.assertEqual(self.client.delete(f"/api/shoutouts/{first.id}/").status_code, 204)
        self.assertFalse(Shoutout.objects.exists())  # the whole combined link went
        self.assertFalse(ScheduledQueueItem.objects.filter(item_type="presenter").exists())

    def test_manual_mode_unchanged(self):
        s = services.settings_for(self.station)
        s.auto_enabled = False
        s.save()
        self.generate.return_value = (SCRIPT, "openai")
        r = self.client.post("/api/shoutouts/", {"name": "Sam", "message": "Hello"}, format="json")
        self.assertEqual(r.data["status"], "scripted")
        self.delay.assert_not_called()
