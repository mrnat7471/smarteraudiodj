import hashlib
import tempfile
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from music.models import Track, TrackCuePoints
from playout.services import claim_next
from scheduling.models import ScheduledQueueItem
from stations.models import Station, StationSettings

from . import links
from .models import PresenterLink

SCRIPT = "That was Band Aid 20 with Do They Know It's Christmas. Here's Bing Crosby with The Little Drummer Boy."
CLEAN = {"flagged": False, "categories": [], "scores": {}}


class Fixture:
    def setUp(self):
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.station = Station.objects.create(name="Demo Station", slug="ts")
        StationSettings.objects.create(station=self.station)
        self.pos = 0
        self.ai = [mock.patch("ai_providers.services.openai_generate", return_value=(SCRIPT, "openai")),
                   mock.patch("ai_providers.services.openai_moderate", return_value=CLEAN),
                   mock.patch("ai_providers.services.elevenlabs_configured", return_value=True)]
        self.mocks = [p.start() for p in self.ai]
        for p in self.ai:
            self.addCleanup(p.stop)

    def track(self, artist, title):
        t = Track.objects.create(station=self.station, original_filename="x.mp3", checksum=hashlib.sha256(f"{artist}|{title}".encode()).hexdigest(),
                                 artist=artist, title=title, duration=Decimal("200"), file="demo/x.mp3")
        TrackCuePoints.objects.create(track=t, cue_in=0, vocal_start=8, outro_start=190, cue_out=200)
        return t

    def queue(self, item_type, track=None, status="prepared", **payload):
        self.pos += 1
        return ScheduledQueueItem.objects.create(station=self.station, item_type=item_type, track=track, position=self.pos,
                                                 status=status, estimated_duration=Decimal("200"), playout_payload=payload)

    def enable(self, **kw):
        s = links.settings_for(self.station)
        s.enabled = True
        for k, v in {"every_n_songs": 2, "max_per_hour": 6, **kw}.items():
            setattr(s, k, v)
        s.save()
        return s


class ScriptTests(Fixture, TestCase):
    def test_instructions_carry_context_names_and_length(self):
        settings = self.enable(target_length_seconds=12, context="Say: that was {previous_artist} with {previous_title}, next {next_artist}.")
        a, b = self.track("Band Aid 20", "Do They Know It's Christmas?"), self.track("Bing Crosby", "The Little Drummer Boy")
        text, provider, presenter, context = links.write_script(self.station, a, b, settings)
        instructions, data = self.mocks[0].call_args.args[:2]
        self.assertIn("Say: that was Band Aid 20 with Do They Know It's Christmas?, next Bing Crosby.", instructions)
        self.assertIn("at most 30 words", instructions)
        self.assertIn("Do not invent facts", instructions)
        self.assertIn('"title": "The Little Drummer Boy"', data)
        self.assertEqual(self.mocks[0].call_args.kwargs["purpose"], "dj_link")
        self.assertEqual(text, SCRIPT)

    def test_overlong_script_is_cut_at_a_sentence(self):
        long = "First sentence here. " + " ".join(["word"] * 60) + ". Last sentence."
        self.assertEqual(links.trim_to_budget(long, 10), "First sentence here.")
        self.assertEqual(links.trim_to_budget("Short one.", 10), "Short one.")

    def test_flagged_script_is_refused(self):
        self.mocks[1].return_value = {"flagged": True, "categories": ["harassment"], "scores": {}}
        with self.assertRaisesRegex(links.LinkError, "flagged"):
            links.write_script(self.station, None, self.track("A", "B"))


class PlanningTests(Fixture, TestCase):
    def build_queue(self):
        self.queue("track", self.track("A", "a"), status="played")
        self.playing = self.queue("track", self.track("B", "b"), status="playing")
        self.c = self.queue("track", self.track("C", "c"))
        self.j = self.queue("jingle", uri="assets/j.mp3", source_duration="6.000")
        self.d = self.queue("track", self.track("D", "d"))
        self.e = self.queue("track", self.track("E", "e"))

    def order(self):
        return [(i.item_type, (i.track.title if i.track else "")) for i in ScheduledQueueItem.objects.filter(
            station=self.station, status__in=("prepared", "playing")).order_by("position")]

    def test_due_link_goes_in_front_of_the_right_song_replacing_the_jingle(self):
        self.enable(every_n_songs=2)
        self.build_queue()
        link = links.plan_next_link(self.station)
        self.assertEqual(link.status, "queued", link.error)
        # 1 played (A) + B on air -> transition B->C would be the 2nd, but the
        # very next song is left alone; C->D is the first one far enough ahead.
        self.assertEqual((link.previous_track.title, link.next_track.title), ("c", "d"))
        self.assertEqual(self.order(), [("track", "b"), ("track", "c"), ("presenter", ""), ("track", "d"), ("track", "e")])
        self.assertEqual(link.queue_item.playout_payload["link_between"], [str(self.c.track_id), str(self.d.track_id)])

    def test_limits_and_switches(self):
        self.build_queue()
        self.assertIsNone(links.plan_next_link(self.station))          # disabled by default
        self.enable(every_n_songs=10)
        self.assertIsNone(links.plan_next_link(self.station))          # not due yet
        self.enable(every_n_songs=1, max_per_hour=1)
        PresenterLink.objects.create(station=self.station, status="played")
        self.assertIsNone(links.plan_next_link(self.station))          # hourly limit reached
        PresenterLink.objects.all().delete()
        self.mocks[2].return_value = False
        self.assertIsNone(links.plan_next_link(self.station))          # never the robot voice on air

    def test_budget_holds_back_automatic_links(self):
        from ai_providers.models import AIBudget, AIUsage
        from core.models import SystemEvent
        self.enable(every_n_songs=1)
        self.build_queue()
        AIBudget.objects.create(station=self.station, openai_monthly_usd=Decimal("1.00"))
        AIUsage.objects.create(station=self.station, purpose="dj_link", cost_usd=Decimal("1.00"))
        self.assertIsNone(links.plan_next_link(self.station))
        self.assertFalse(PresenterLink.objects.exists())
        self.assertTrue(SystemEvent.objects.filter(category="ai_dj", message__contains="budget").exists())
        AIBudget.objects.filter(station=self.station).update(openai_payg=True)
        self.assertEqual(links.plan_next_link(self.station).status, "queued")

    def test_queue_shows_when_the_link_starts(self):
        from datetime import datetime, timedelta
        from scheduling.services import overlay_timings
        self.enable(every_n_songs=1)
        self.build_queue()
        link = links.plan_next_link(self.station)
        timing = overlay_timings(self.station)[str(link.queue_item_id)]
        self.assertEqual((timing["previous"], timing["next"]), ("C - c", "D - d"))
        starts, next_song = datetime.fromisoformat(timing["starts_at"]), datetime.fromisoformat(timing["next_song_at"])
        # Ends on D's vocal cue (8s in): D starts 8s before the link ends.
        self.assertAlmostEqual((datetime.fromisoformat(timing["ends_at"]) - next_song).total_seconds(), 8, delta=0.1)
        self.assertLess(starts, next_song + timedelta(seconds=8))
        self.assertAlmostEqual((datetime.fromisoformat(timing["ends_at"]) - starts).total_seconds(), timing["duration"], delta=0.1)

    def test_link_mixed_into_transition_and_dropped_if_songs_change(self):
        self.enable(every_n_songs=1)
        self.build_queue()
        link = links.plan_next_link(self.station)
        ScheduledQueueItem.objects.filter(pk=self.playing.pk).update(status="played")
        ScheduledQueueItem.objects.filter(pk=self.c.pk).update(status="playing")
        claim = claim_next(self.station)
        self.assertEqual((claim.item.track.title, claim.overlay.item_type), ("d", "presenter"))
        # Same again, but the song after the link was swapped meanwhile.
        ScheduledQueueItem.objects.filter(pk=claim.item.pk).update(status="prepared")
        ScheduledQueueItem.objects.filter(pk=claim.overlay.pk).update(status="prepared")
        ScheduledQueueItem.objects.filter(pk=self.d.pk).update(track=self.e.track)
        claim = claim_next(self.station)
        self.assertIsNone(claim.overlay)
        link.refresh_from_db()
        self.assertEqual(link.status, "skipped")
        self.assertIn("changed", link.error)


class LinkApiTests(Fixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))

    def test_settings_validation(self):
        data = self.client.get("/api/links/settings/").data
        self.assertEqual((data["every_n_songs"], data["max_per_hour"], data["target_length_seconds"]), (3, 6, 15))
        self.assertIn("{previous_artist}", data["context"])
        self.assertEqual(self.client.patch("/api/links/settings/", {"max_per_hour": 0}, format="json").status_code, 400)
        self.assertEqual(self.client.patch("/api/links/settings/", {"target_length_seconds": 90}, format="json").status_code, 400)
        r = self.client.patch("/api/links/settings/", {"enabled": True, "max_per_hour": 4, "target_length_seconds": 20}, format="json")
        self.assertEqual((r.status_code, r.data["word_budget"]), (200, 50))

    def test_test_is_text_only(self):
        self.queue("track", self.track("A", "a"), status="playing")
        self.queue("track", self.track("B", "b"))
        r = self.client.post("/api/links/test/", {"settings": {"target_length_seconds": 10}}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual((r.data["text"], r.data["word_budget"]), (SCRIPT, 25))
        self.assertFalse(PresenterLink.objects.exists())
        self.assertFalse(ScheduledQueueItem.objects.filter(item_type="presenter").exists())

    def test_make_now_and_delete(self):
        self.queue("track", self.track("A", "a"), status="playing")
        self.queue("track", self.track("B", "b"))
        r = self.client.post("/api/links/make-now/")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual((r.data["previous"], r.data["next"], r.data["status"]), ("A - a", "B - b", "queued"))
        self.assertEqual(self.client.get("/api/links/").data[0]["id"], r.data["id"])
        self.assertEqual(self.client.delete(f"/api/links/{r.data['id']}/").status_code, 204)
        self.assertFalse(ScheduledQueueItem.objects.filter(item_type="presenter").exists())


class QueueTimesTests(Fixture, TestCase):
    build_queue = PlanningTests.build_queue

    def test_every_queued_item_gets_an_estimated_start(self):
        from datetime import datetime
        self.enable(every_n_songs=1)
        self.build_queue()
        link = links.plan_next_link(self.station)
        client = APIClient()
        client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))
        rows = {r["id"]: r for r in client.get("/api/station/queue/").data}
        upcoming = [rows[str(i.pk)] for i in (self.c, link.queue_item, self.d, self.e)]
        self.assertTrue(all(r["estimated_start"] for r in upcoming), upcoming)
        times = [datetime.fromisoformat(r["estimated_start"]) for r in upcoming]
        c, link_start, d, e = times
        self.assertTrue(c < d < e)
        self.assertTrue(c < link_start < e)  # over C's end or D's intro
        self.assertEqual(rows[str(link.queue_item_id)]["estimated_start"], rows[str(link.queue_item_id)]["overlay_timing"]["starts_at"])
