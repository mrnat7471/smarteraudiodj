from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from presenters.models import GeneratedScript, GeneratedVoiceAsset, PresenterLink, PresenterProfile
from scheduling.models import ScheduledQueueItem
from shoutouts.models import Shoutout

from .services import clear_queue
from .tests import TransitionFixture


class RestartTests(TransitionFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))
        self.on_air = self.queue("track", self.song_a)
        self.reserved = self.queue("track", self.song_b)
        ScheduledQueueItem.objects.filter(pk=self.on_air.pk).update(status="playing")
        ScheduledQueueItem.objects.filter(pk=self.reserved.pk).update(status="committed")
        presenter = PresenterProfile.objects.create(station=self.station, name="John", voice_id="v")
        script = GeneratedScript.objects.create(station=self.station, presenter=presenter, provider="openai", text="Hi")
        voice = GeneratedVoiceAsset.objects.create(script=script, file="v.mp3", checksum="c", duration=Decimal("9"))
        self.link_item = self.queue("presenter", duration="9.000", uri="v.mp3", kind="dj_link")
        self.link = PresenterLink.objects.create(station=self.station, voice=voice, queue_item=self.link_item, status="queued")
        self.shout_item = self.queue("presenter", duration="9.000", uri="v.mp3")
        self.shout = Shoutout.objects.create(station=self.station, name="Sam", message="Hi", status="queued", voice=voice,
                                             queue_item=self.shout_item)
        self.played = self.queue("track", self.song_a)
        ScheduledQueueItem.objects.filter(pk=self.played.pk).update(status="played")

    def test_clear_queue_keeps_history_and_reusable_audio(self):
        self.assertEqual(clear_queue(self.station), 4)
        status = lambda item: ScheduledQueueItem.objects.get(pk=item.pk).status
        self.assertEqual([status(i) for i in (self.on_air, self.reserved, self.link_item, self.played)],
                         ["skipped", "cancelled", "cancelled", "played"])
        self.link.refresh_from_db()
        self.shout.refresh_from_db()
        self.assertEqual((self.link.status, self.shout.status, self.shout.queue_item), ("skipped", "voiced", None))

    @mock.patch("playout.services.engine_command", return_value="Restarting\nBye!")
    def test_restart_clears_rebuilds_and_restarts(self, command):
        s = self.station.settings
        s.auto_schedule_enabled = True
        s.save()
        r = self.client.post("/api/station/engine/restart/")
        self.assertEqual(r.status_code, 202, r.data)
        command.assert_called_once_with("sad.restart")
        self.assertEqual((r.data["cleared"], r.data["engine"]), (4, "restarting"))
        self.assertFalse(ScheduledQueueItem.objects.filter(station=self.station, status__in=("playing", "committed")).exists())
        self.assertTrue(ScheduledQueueItem.objects.filter(station=self.station, status="prepared").exists())  # fresh queue

    @mock.patch("playout.services.engine_command", side_effect=OSError("connection refused"))
    def test_unreachable_engine_is_reported(self, _):
        r = self.client.post("/api/station/engine/restart/")
        self.assertEqual(r.status_code, 503)
        self.assertIn("not reachable", r.data["detail"])
        self.assertFalse(ScheduledQueueItem.objects.filter(station=self.station, status="playing").exists())
