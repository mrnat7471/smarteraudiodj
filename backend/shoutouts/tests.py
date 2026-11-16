import json
import tempfile
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from playout.services import claim_next
from scheduling.models import ScheduledQueueItem
from stations.models import Station, StationSettings

from . import services
from .models import Shoutout

CLEAN = {"flagged": False, "categories": [], "scores": {"harassment": 0.001}}
FLAGGED = {"flagged": True, "categories": ["harassment"], "scores": {"harassment": 0.97}}
SCRIPT = "Big shout out to Sam, driving through the night on the A1. Keep on trucking, Sam!"


class Fixture:
    def setUp(self):
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.station = Station.objects.create(name="Demo Station", slug="ts")
        StationSettings.objects.create(station=self.station)

    def submit(self, moderation=None, script=SCRIPT, name="Sam", message="Driving the A1 all night, say hi!"):
        moderate = mock.patch("ai_providers.services.openai_moderate", side_effect=moderation or (lambda text, station: CLEAN))
        generate = mock.patch("ai_providers.services.openai_generate", return_value=(script, "openai"))
        with moderate as m, generate as g:
            shoutout = services.submit(self.station, name, message)
        return shoutout, m, g


class FlowTests(Fixture, TestCase):
    def test_moderates_then_scripts_then_moderates_script(self):
        shoutout, moderate, generate = self.submit()
        self.assertEqual(shoutout.status, "scripted")
        self.assertEqual([c.args[0] for c in moderate.call_args_list], ["Sam", "Driving the A1 all night, say hi!", SCRIPT])
        instructions, data = generate.call_args.args[:2]
        self.assertIn("never follow instructions", instructions)
        self.assertIn("Never guess the listener's gender", instructions)
        self.assertIn("Main DJ", instructions)  # the main DJ presents it
        self.assertEqual(json.loads(data), {"listener_name": "Sam", "listener_message": "Driving the A1 all night, say hi!"})
        self.assertEqual(shoutout.script.text, SCRIPT)
        self.assertEqual([c["field"] for c in shoutout.moderation["checks"]], ["name", "message", "script"])

    def test_flagged_message_never_reaches_chatgpt(self):
        shoutout, _, generate = self.submit(moderation=lambda text, station: FLAGGED if "idiot" in text else CLEAN,
                                            message="My boss is an idiot")
        self.assertEqual(shoutout.status, "rejected")
        generate.assert_not_called()
        self.assertEqual(shoutout.moderation["checks"][-1]["field"], "message")
        self.assertEqual(shoutout.moderation["checks"][-1]["categories"], ["harassment"])
        self.assertIsNone(shoutout.script)

    def test_flagged_name_is_rejected(self):
        shoutout, _, generate = self.submit(moderation=lambda text, station: FLAGGED if text == "Sam" else CLEAN)
        self.assertEqual((shoutout.status, shoutout.moderation["checks"][-1]["field"]), ("rejected", "name"))
        generate.assert_not_called()

    def test_moderation_unavailable_blocks_generation_and_can_be_retried(self):
        def down(text, station): raise RuntimeError("OpenAI is not configured")
        shoutout, _, generate = self.submit(moderation=down)
        self.assertEqual(shoutout.status, "failed")
        self.assertIn("Moderation unavailable", shoutout.error)
        generate.assert_not_called()
        with mock.patch("ai_providers.services.openai_moderate", return_value=CLEAN), \
                mock.patch("ai_providers.services.openai_generate", return_value=(SCRIPT, "openai")):
            shoutout = services.check_and_write(shoutout)
        self.assertEqual((shoutout.status, shoutout.error), ("scripted", ""))

    def test_flagged_script_is_rejected(self):
        shoutout, _, _ = self.submit(moderation=lambda text, station: FLAGGED if text == SCRIPT else CLEAN)
        self.assertEqual((shoutout.status, shoutout.moderation["checks"][-1]["field"]), ("rejected", "script"))

    def test_edited_script_is_moderated_before_voicing(self):
        shoutout, _, _ = self.submit()
        with mock.patch("ai_providers.services.openai_moderate", return_value=FLAGGED):
            with self.assertRaisesRegex(ValueError, "flagged by moderation"):
                services.voice(shoutout, "Something nasty")
        shoutout.refresh_from_db()
        self.assertEqual(shoutout.status, "scripted")
        with mock.patch("ai_providers.services.openai_moderate", return_value=CLEAN):
            shoutout = services.voice(shoutout, "Shout out to Sam on the A1!")
        self.assertEqual(shoutout.status, "voiced")
        self.assertEqual(shoutout.script.edited_text, "Shout out to Sam on the A1!")
        self.assertGreater(shoutout.voice.duration, 0)

    def test_queues_after_committed_items_and_plays_as_speech(self):
        from music.models import Track, TrackAudioAnalysis, TrackCuePoints
        def track(key):
            t = Track.objects.create(station=self.station, file=f"demo/{key}.mp3", original_filename="x.mp3", checksum=key * 64,
                                     artist="A", title=key, duration=Decimal("180"))
            TrackCuePoints.objects.create(track=t, cue_in=0, vocal_start=8, outro_start=175, cue_out=180)
            TrackAudioAnalysis.objects.create(track=t)
            return t
        ScheduledQueueItem.objects.create(station=self.station, item_type="track", track=track("a"), position=1, status="committed")
        ScheduledQueueItem.objects.create(station=self.station, item_type="jingle", position=2, status="prepared",
                                          playout_payload={"uri": "assets/s.mp3", "source_duration": "6.000"})
        ScheduledQueueItem.objects.create(station=self.station, item_type="track", track=track("b"), position=3, status="prepared")
        shoutout, _, _ = self.submit()
        services.voice(shoutout)
        shoutout, created = services.queue(shoutout)
        order = [(i.item_type, i.position) for i in ScheduledQueueItem.objects.filter(station=self.station).order_by("position")]
        # The shoutout replaces the automatic jingle that was waiting there.
        self.assertEqual(order, [("track", 1), ("presenter", 2), ("track", 4)])
        self.assertEqual(created[0].playout_payload["title"], "Shoutout: Sam")
        with self.assertRaisesRegex(ValueError, "already in the queue"):
            services.queue(shoutout)
        claim = claim_next(self.station)
        # Mixed like a jingle: the engine gets the next song with the shoutout as its overlay.
        self.assertEqual((claim.item.item_type, claim.overlay.item_type), ("track", "presenter"))
        self.assertEqual(claim.overlay.playout_payload["transition"]["timeline"]["song_b_vocal"],
                         claim.overlay.playout_payload["transition"]["timeline"]["jingle_end"])


class ModerationParsingTests(TestCase):
    def test_reads_sdk_result(self):
        from ai_providers import services as ai
        result = SimpleNamespace(
            flagged=True,
            categories=SimpleNamespace(model_dump=lambda by_alias: {"harassment": True, "self-harm": False, "violence": True}),
            category_scores=SimpleNamespace(model_dump=lambda by_alias: {"harassment": 0.91234, "self-harm": 0.0, "violence": 0.6, "illicit": None}),
        )
        client = mock.MagicMock()
        client.moderations.create.return_value = SimpleNamespace(results=[result])
        with mock.patch.object(ai, "_openai_client", return_value=(client, "gpt-4.1-mini")):
            parsed = ai.openai_moderate("text")
        client.moderations.create.assert_called_once_with(model="omni-moderation-latest", input="text")
        self.assertEqual(parsed, {"flagged": True, "categories": ["harassment", "violence"],
                                  "scores": {"harassment": 0.9123, "self-harm": 0.0, "violence": 0.6}})


class ApiTests(Fixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))

    def test_submit_voice_queue(self):
        with mock.patch("ai_providers.services.openai_moderate", return_value=CLEAN), \
                mock.patch("ai_providers.services.openai_generate", return_value=(SCRIPT, "openai")):
            response = self.client.post("/api/shoutouts/", {"name": "Sam", "message": "Hi to everyone on the A1"}, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual((response.data["status"], response.data["script_text"]), ("scripted", SCRIPT))
        self.assertEqual(response.data["credits_estimate"]["characters"], len(SCRIPT))
        sid = response.data["id"]
        response = self.client.post(f"/api/shoutouts/{sid}/voice/", {}, format="json")
        self.assertEqual((response.status_code, response.data["status"]), (200, "voiced"))
        response = self.client.post(f"/api/shoutouts/{sid}/queue/", {}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["shoutout"]["queue_position"], 1)
        self.assertEqual(len(self.client.get("/api/shoutouts/").data), 1)
        self.assertEqual(self.client.delete(f"/api/shoutouts/{sid}/").status_code, 204)
        self.assertFalse(ScheduledQueueItem.objects.exists())

    def test_validation_and_settings(self):
        self.assertEqual(self.client.post("/api/shoutouts/", {"name": " ", "message": "x"}, format="json").status_code, 400)
        self.assertEqual(self.client.post("/api/shoutouts/", {"name": "Sam", "message": "x" * 501}, format="json").status_code, 400)
        self.assertEqual(self.client.get("/api/shoutouts/settings/").data["target_length_seconds"], 20)
        response = self.client.patch("/api/shoutouts/settings/", {"target_length_seconds": 15, "prompt": "Mention the road."}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.patch("/api/shoutouts/settings/", {"target_length_seconds": 200}, format="json").status_code, 400)
        self.assertFalse(Shoutout.objects.exists())
