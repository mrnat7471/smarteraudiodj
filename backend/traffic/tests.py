import tempfile
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from music.models import Track, TrackAudioAnalysis, TrackCuePoints
from playout.services import claim_next
from presenters.models import PresenterProfile
from production.models import AudioAsset
from scheduling.models import ScheduledQueueItem
from scheduling.services import replenish_station
from stations.models import Station, StationSettings

from . import services
from .models import TrafficReport, TrafficSource

KRASHNZ = {"error": False, "response": {"offline": False, "server": {"name": "Simulation 1", "game": "ets2"}, "top": [
    {"id": 18, "name": "Frankfurt am Main (City)", "country": "Germany", "severity": "Moderate", "players": 29},
    {"id": 1263, "name": "Frankfurt - Prague (Road)", "country": "Germany", "severity": "Low", "players": 22},
    {"id": 52, "name": "Prague (City)", "country": "Czech Republic", "severity": "Low", "players": 11},
]}}
PUBLIC_DNS = [(2, 1, 6, "", ("104.21.0.1", 443))]


class TrafficFixture:
    def setUp(self):
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        override = override_settings(MEDIA_ROOT=self.media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.station = Station.objects.create(name="Demo Station", slug="ts")
        StationSettings.objects.create(station=self.station)
        self.presenter = PresenterProfile.objects.create(station=self.station, name="Alex", role="traffic")
        self.source = TrafficSource.objects.create(station=self.station, name="ETS2 Sim 1",
                                                   url="https://traffic.krashnz.com/api/v2/public/server/ets2/sim1/top.json")
        self.position = 0

    def track(self, key, vocal="8.000"):
        t = Track.objects.create(station=self.station, file=f"demo/{key}.mp3", original_filename=f"{key}.mp3",
                                 checksum=key * 64, artist="Artist", title=f"Track {key}", duration=Decimal("180"))
        TrackCuePoints.objects.create(track=t, cue_in=0, vocal_start=Decimal(vocal), outro_start=Decimal("175"), cue_out=Decimal("180"))
        TrackAudioAnalysis.objects.create(track=t)
        return t

    def queue(self, item_type, track=None, status="prepared", manual=False, **payload):
        self.position += 1
        return ScheduledQueueItem.objects.create(station=self.station, item_type=item_type, track=track, position=self.position,
                                                 estimated_duration=Decimal("180"), status=status, manual=manual,
                                                 playout_payload=payload)

    def jingle_asset(self, seconds="6.000"):
        return AudioAsset.objects.create(station=self.station, name="Sweeper", asset_type="jingle",
                                         file="assets/sweeper.mp3", duration=Decimal(seconds))

    def report(self):
        with mock.patch.object(services, "fetch_source", return_value=KRASHNZ):
            return services.generate_report(self.station)


class FetchTests(TrafficFixture, TestCase):
    def test_reads_rows_from_any_json_shape(self):
        rows = services.summarise_rows(KRASHNZ)
        self.assertEqual(rows[0], {"name": "Frankfurt am Main (City)", "country": "Germany", "severity": "Moderate", "players": 29})
        self.assertEqual(len(rows), 3)
        self.assertEqual(services.summarise_rows({"nothing": [1, 2]}), [])

    def test_rejects_private_and_non_http_urls(self):
        for url, dns in (("ftp://example.com/x.json", PUBLIC_DNS), ("http://localhost:8000/", [(2, 1, 6, "", ("127.0.0.1", 80))]),
                         ("http://internal/", [(2, 1, 6, "", ("10.0.0.5", 80))])):
            with self.subTest(url=url), mock.patch("socket.getaddrinfo", return_value=dns):
                with self.assertRaises(services.SourceError):
                    services.validate_source_url(url)
        with mock.patch("socket.getaddrinfo", return_value=PUBLIC_DNS):
            services.validate_source_url(self.source.url)

    def test_fetch_source_validates_json_and_size(self):
        response = mock.MagicMock(status_code=200)
        response.__enter__.return_value = response
        response.raw.read.return_value = b"not json"
        with mock.patch("socket.getaddrinfo", return_value=PUBLIC_DNS), mock.patch("requests.get", return_value=response):
            with self.assertRaisesRegex(services.SourceError, "not valid JSON"):
                services.fetch_source(self.source)
            response.raw.read.return_value = b"x" * (services.MAX_RESPONSE_BYTES + 1)
            with self.assertRaisesRegex(services.SourceError, "larger than 1 MB"):
                services.fetch_source(self.source)
            response.raw.read.return_value = b'{"ok": 1}'
            self.assertEqual(services.fetch_source(self.source), {"ok": 1})

    def test_snapshot_uses_working_sources_and_reports_failures(self):
        broken = TrafficSource.objects.create(station=self.station, name="Broken", url="https://example.com/x.json")
        def fake(source):
            if source == broken: raise services.SourceError("HTTP 500")
            return KRASHNZ
        with mock.patch.object(services, "fetch_source", side_effect=fake):
            snapshot = services.fetch_snapshot(self.station)
        self.assertTrue(snapshot.fresh)
        self.assertIn("Broken: HTTP 500", snapshot.error)
        broken.refresh_from_db()
        self.assertEqual(broken.last_error, "HTTP 500")
        self.assertEqual(snapshot.parsed_locations[0]["source"], "ETS2 Sim 1")


class GenerateTests(TrafficFixture, TestCase):
    def test_offline_report_uses_intro_outro_and_only_supplied_data(self):
        report = self.report()
        self.assertEqual(report.provider, "offline")
        self.assertEqual(report.handover_text, "Time for a look at the roads on Demo Station.")
        self.assertEqual(report.return_text, "That's your Demo Station traffic update. Drive safe!")
        self.assertIn("Frankfurt am Main (City), moderate traffic, 29 drivers", report.report_text)
        self.assertTrue(report.script.text.startswith(report.handover_text))
        self.assertTrue(report.script.text.endswith(report.return_text))
        self.assertGreater(report.duration, 0)
        self.assertEqual(report.status, "ready")

    def test_ai_prompt_carries_length_operator_prompt_and_data(self):
        settings = services.settings_for(self.station)
        settings.prompt = "Mention the server name. Keep it upbeat."
        settings.target_length_seconds = 40
        settings.intro_text = "{presenter} here."
        settings.save()
        with mock.patch("ai_providers.services.openai_generate", return_value=("Frankfurt is busy.", "openai")) as ai:
            report = self.report()
        instructions, data = ai.call_args.args[:2]
        self.assertIn("Write about 89 words", instructions)       # 40 s * 2.5 = 100, minus 3 + 8 intro/outro words
        self.assertIn("Mention the server name. Keep it upbeat.", instructions)
        self.assertIn("Never invent", instructions)
        self.assertIn('"Frankfurt am Main (City)"', data)
        self.assertEqual(report.provider, "openai")
        self.assertEqual(report.script.text, "Main DJ here. Frankfurt is busy. That's your Demo Station traffic update. Drive safe!")

    def test_refuses_without_fresh_data(self):
        with mock.patch.object(services, "fetch_source", side_effect=services.SourceError("down")):
            with self.assertRaisesRegex(ValueError, "will not be invented"):
                services.generate_report(self.station)
        TrafficSource.objects.all().delete()
        with self.assertRaisesRegex(ValueError, "No traffic data sources"):
            services.generate_report(self.station)


class QueueTests(TrafficFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.a = self.queue("track", self.track("a"), status="committed")

    def order(self):
        return [(i.item_type, i.status) for i in ScheduledQueueItem.objects.filter(station=self.station).order_by("position")]

    def jingle_after(self, value=True):
        settings = services.settings_for(self.station)
        settings.jingle_after = value
        settings.save()

    def test_report_replaces_the_waiting_jingle_by_default(self):
        self.queue("jingle", uri="assets/sweeper.mp3", asset_id=str(self.jingle_asset().id), source_duration="6.000")
        self.queue("track", self.track("b"))
        created = services.queue_report(self.report())
        self.assertEqual(self.order(), [("track", "committed"), ("traffic", "prepared"), ("track", "prepared")])
        self.assertEqual(len(created), 1)

    def test_operator_added_jingle_is_kept(self):
        self.queue("jingle", manual=True, uri="assets/sweeper.mp3", source_duration="6.000")
        self.queue("track", self.track("b"))
        services.queue_report(self.report())
        self.assertEqual(self.order(), [("track", "committed"), ("traffic", "prepared"), ("jingle", "prepared"), ("track", "prepared")])

    def test_no_jingle_after_traffic_removes_automatic_one(self):
        settings = services.settings_for(self.station)
        settings.jingle_after = False
        settings.save()
        self.queue("jingle", uri="assets/sweeper.mp3", source_duration="6.000")
        self.queue("track", self.track("b"))
        services.queue_report(self.report())
        self.assertEqual(self.order(), [("track", "committed"), ("traffic", "prepared"), ("track", "prepared")])

    def test_cannot_queue_twice(self):
        report = self.report()
        services.queue_report(report)
        with self.assertRaisesRegex(ValueError, "already in the queue"):
            services.queue_report(report)

    def test_traffic_is_mixed_into_the_next_transition_like_a_jingle(self):
        b = self.queue("track", self.track("b", vocal="8.000"))
        report = self.report()
        services.queue_report(report)
        claim = claim_next(self.station)
        # The engine gets Song B with the report as its overlay.
        self.assertEqual((claim.item, claim.overlay.item_type), (b, "traffic"))
        self.assertTrue(claim.metadata["sad_overlay_uri"].endswith(report.reporter_voice.file.name))
        plan = claim.overlay.playout_payload["transition"]
        timeline = plan["timeline"]
        # Song A's 5 s outro and Song B's 8 s intro are shorter than the
        # report, so it starts on the outro cue and ends on the vocal cue.
        self.assertEqual(timeline["jingle_start"], "0.000")
        self.assertEqual(timeline["song_b_vocal"], timeline["jingle_end"])
        self.assertEqual(plan["inputs"]["song_a_outro"], "5.000")
        self.assertEqual(plan["inputs"]["jingle_duration"], f"{report.reporter_voice.duration:.3f}")

    def test_speech_at_the_end_of_the_queue_plays_on_its_own(self):
        services.queue_report(self.report())
        claim = claim_next(self.station)
        self.assertEqual(claim.item.item_type, "traffic")
        self.assertIsNone(claim.overlay)
        self.assertEqual(claim.metadata["liq_cross_start_duration"], "0.100")

    def test_stacked_jingle_is_skipped_not_played_alone(self):
        b = self.queue("track", self.track("b"))
        services.queue_report(self.report())
        jingle = ScheduledQueueItem.objects.create(station=self.station, item_type="jingle", manual=True, status="prepared",
                                                   position=b.position, playout_payload={"uri": "assets/s.mp3", "source_duration": "6.000"})
        ScheduledQueueItem.objects.filter(pk=b.pk).update(position=b.position + 1)
        claim = claim_next(self.station)
        self.assertEqual((claim.item.pk, claim.overlay.item_type), (b.pk, "traffic"))
        jingle.refresh_from_db()
        self.assertEqual(jingle.status, "skipped")
    def test_rotation_does_not_add_an_automatic_jingle_after_traffic(self):
        self.station.settings.jingle_interval_songs = 1
        self.station.settings.target_queue_minutes = 1
        self.station.settings.save()
        settings = services.settings_for(self.station)
        settings.jingle_after = False
        settings.save()
        self.jingle_asset()
        self.queue("track", self.track("b"))
        services.queue_report(self.report())
        replenish_station(self.station, reset_jingles=True)
        types = [t for t, _ in self.order()]
        traffic_at = types.index("traffic")
        self.assertEqual(types[traffic_at + 1], "track")


class TrafficApiTests(TrafficFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))

    def test_settings_round_trip_and_validation(self):
        data = self.client.get("/api/traffic/settings/").data
        self.assertEqual(data["target_length_seconds"], 30)
        response = self.client.patch("/api/traffic/settings/", {"target_length_seconds": 45, "prompt": "Be brief.",
                                                                "jingle_after": False}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.client.patch("/api/traffic/settings/", {"target_length_seconds": 5}, format="json").status_code, 400)

    def test_sources_crud_rejects_private_urls(self):
        with mock.patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 80))]):
            self.assertEqual(self.client.post("/api/traffic/sources/", {"name": "x", "url": "http://localhost/x"}, format="json").status_code, 400)
        with mock.patch("socket.getaddrinfo", return_value=PUBLIC_DNS):
            response = self.client.post("/api/traffic/sources/", {"name": "ETS2 Sim 2", "url": "https://traffic.krashnz.com/api/v2/public/server/ets2/sim2/top.json"}, format="json")
        self.assertEqual(response.status_code, 201, response.data)

    def test_source_test_action_previews_rows(self):
        with mock.patch("core.views.fetch_source", return_value=KRASHNZ):
            response = self.client.post(f"/api/traffic/sources/{self.source.id}/test/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["rows"][0]["name"], "Frankfurt am Main (City)")

    def test_script_test_is_text_only_and_uses_unsaved_settings(self):
        self.queue("track", self.track("a"), status="committed")
        with mock.patch.object(services, "fetch_source", return_value=KRASHNZ), \
                mock.patch("ai_providers.services.openai_generate", side_effect=RuntimeError("Incorrect API key provided")):
            response = self.client.post("/api/traffic/", {"action": "test_script", "settings": {
                "intro_text": "Roads check on {station}.", "target_length_seconds": 20, "prompt": "Only cities."}}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        data = response.data
        self.assertEqual(data["provider"], "offline")
        self.assertEqual(data["ai_error"], "Incorrect API key provided")
        self.assertEqual(data["intro"], "Roads check on Demo Station.")
        self.assertIn("Only cities.", data["instructions"])
        self.assertIn("Frankfurt", data["input"])
        self.assertEqual(data["target_length_seconds"], 20)
        self.assertEqual(data["credits_estimate"]["characters"], len(data["text"]))
        self.assertEqual(data["credits_estimate"]["credits"], len(data["text"]))  # 1 credit/char on the default model
        # Nothing saved, voiced or queued.
        self.assertEqual(TrafficReport.objects.count(), 0)
        self.assertEqual(services.settings_for(self.station).intro_text, "Time for a look at the roads on {station}.")
        self.assertFalse(ScheduledQueueItem.objects.filter(item_type="traffic").exists())

    def test_generate_and_queue(self):
        self.queue("track", self.track("a"), status="committed")
        with mock.patch.object(services, "fetch_source", return_value=KRASHNZ):
            response = self.client.post("/api/traffic/", {"action": "generate", "queue": True}, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["report"]["status"], "queued")
        self.assertEqual(response.data["queued"][0]["item_type"], "traffic")
        self.assertEqual(TrafficReport.objects.get().scheduledqueueitem_set.get().position, 2)


class VoiceTests(TrafficFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))

    def test_main_dj_reads_traffic_by_default_with_default_voice(self):
        data = self.client.get("/api/traffic/settings/").data
        self.assertEqual(data["main_dj"]["voice_id"], "pYDLV125o4CgqP8i49Lg")
        self.assertTrue(data["reporter"]["is_main_dj"])
        self.assertEqual(self.report().reporter.voice_id, "pYDLV125o4CgqP8i49Lg")

    def test_different_voice_needs_a_reporter_name(self):
        response = self.client.patch("/api/traffic/settings/", {"reporter_voice_id": "JBFqnCBsd6RMkjVDRZzb"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("What should the traffic reporter be called", str(response.data["reporter_name"]))
        response = self.client.patch("/api/traffic/settings/", {"reporter_voice_id": "JBFqnCBsd6RMkjVDRZzb", "reporter_name": "Main DJ"}, format="json")
        self.assertEqual(response.status_code, 400)
        response = self.client.patch("/api/traffic/settings/", {"reporter_voice_id": "JBFqnCBsd6RMkjVDRZzb", "reporter_name": "Sam"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["reporter"], {"name": "Sam", "voice_id": "JBFqnCBsd6RMkjVDRZzb", "is_main_dj": False})
        report = self.report()
        self.assertEqual((report.reporter.name, report.reporter.voice_id), ("Sam", "JBFqnCBsd6RMkjVDRZzb"))
        self.assertTrue(report.script.text.startswith("Time for a look"))

    def test_same_voice_as_dj_means_dj_reads(self):
        response = self.client.patch("/api/traffic/settings/", {"reporter_voice_id": "pYDLV125o4CgqP8i49Lg"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["reporter"]["is_main_dj"])

    def test_rejects_malformed_voice_id(self):
        response = self.client.patch("/api/traffic/settings/", {"reporter_voice_id": "not a voice!", "reporter_name": "Sam"}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_main_dj_endpoint(self):
        data = self.client.get("/api/station/main-dj/").data
        self.assertEqual((data["name"], data["voice_id"]), ("Main DJ", "pYDLV125o4CgqP8i49Lg"))
        response = self.client.patch("/api/station/main-dj/", {"presenter": str(self.presenter.id), "name": "Alex Rivers",
                                                              "voice_id": "JBFqnCBsd6RMkjVDRZzb"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.station.settings.refresh_from_db()
        self.assertEqual(self.station.settings.main_presenter, self.presenter)
        self.presenter.refresh_from_db()
        self.assertEqual((self.presenter.name, self.presenter.voice_id, self.presenter.role), ("Alex Rivers", "JBFqnCBsd6RMkjVDRZzb", "dj"))
        self.assertEqual(self.client.patch("/api/station/main-dj/", {"name": "Main DJ"}, format="json").status_code, 400)

    def test_voices_reviewed_script_exactly_without_rewriting(self):
        with mock.patch.object(services, "fetch_source", return_value=KRASHNZ):
            tested = services.test_script(self.station)
        with mock.patch("ai_providers.services.openai_generate") as ai:
            response = self.client.post("/api/traffic/", {"action": "generate", "script": {
                "intro": tested["intro"], "body": "Edited middle.", "outro": tested["outro"], "snapshot": tested["snapshot"]}}, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        ai.assert_not_called()
        self.assertEqual(response.data["report"]["report_text"], "Edited middle.")
        self.assertEqual(response.data["report"]["voice_provider"], "mock")
        estimate = response.data["report"]["credits_estimate"]
        text = " ".join([tested["intro"], "Edited middle.", tested["outro"]])
        self.assertEqual((estimate["characters"], estimate["credits"]), (len(text), len(text)))


class ElevenLabsTests(TrafficFixture, TestCase):
    def configure(self):
        from ai_providers.models import AIProviderConfiguration
        from ai_providers.services import encrypt_secret
        AIProviderConfiguration.objects.create(station=self.station, kind="elevenlabs", enabled=True,
                                               model="eleven_multilingual_v2", encrypted_api_key=encrypt_secret("xi-test"))

    def test_request_shape_and_audio(self):
        import pathlib
        from ai_providers.services import elevenlabs_speech
        self.configure()
        out = pathlib.Path(self.media.name) / "x.mp3"
        usage = {}
        with mock.patch("requests.post", return_value=mock.MagicMock(status_code=200, content=b"ID3audio", headers={"character-cost": "5"})) as post:
            self.assertEqual(elevenlabs_speech("Hello", "pYDLV125o4CgqP8i49Lg", out, self.station, usage=usage), "elevenlabs")
        self.assertEqual(usage, {"model": "eleven_multilingual_v2", "characters": 5, "credits_used": 5, "credits_source": "header"})
        url = post.call_args.args[0]
        self.assertEqual(url, "https://api.elevenlabs.io/v1/text-to-speech/pYDLV125o4CgqP8i49Lg")
        self.assertEqual(post.call_args.kwargs["params"], {"output_format": "mp3_44100_128"})
        self.assertEqual(post.call_args.kwargs["headers"]["xi-api-key"], "xi-test")
        self.assertEqual(post.call_args.kwargs["json"], {"text": "Hello", "model_id": "eleven_multilingual_v2"})
        self.assertEqual(out.read_bytes(), b"ID3audio")

    def test_errors_are_reported_not_replaced_by_robot_voice(self):
        import pathlib
        from ai_providers.services import SpeechError, elevenlabs_speech
        self.configure()
        bad = mock.MagicMock(status_code=401, reason="Unauthorized")
        bad.json.return_value = {"detail": {"status": "invalid_api_key", "message": "Invalid API key"}}
        with mock.patch("requests.post", return_value=bad):
            with self.assertRaisesRegex(SpeechError, "ElevenLabs 401: Invalid API key"):
                elevenlabs_speech("Hello", "pYDLV125o4CgqP8i49Lg", pathlib.Path(self.media.name) / "x.mp3", self.station)

    def test_generate_returns_voice_error_to_operator(self):
        self.configure()
        client = APIClient()
        client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))
        bad = mock.MagicMock(status_code=404, reason="Not Found")
        bad.json.return_value = {"detail": {"status": "voice_not_found", "message": "A voice with that ID was not found."}}
        with mock.patch.object(services, "fetch_source", return_value=KRASHNZ), mock.patch("requests.post", return_value=bad):
            response = client.post("/api/traffic/", {"action": "generate"}, format="json")
        self.assertEqual(response.status_code, 502)
        self.assertIn("voice with that ID was not found", response.data["detail"])

    def test_placeholder_audio_is_not_reused_once_elevenlabs_is_configured(self):
        from presenters.services import synthesise
        from presenters.models import GeneratedScript
        dj = services.main_dj(self.station)
        script = GeneratedScript.objects.create(station=self.station, presenter=dj, text="Same words.")
        placeholder = synthesise(script)
        self.assertEqual(placeholder.provider, "mock")
        self.configure()
        with mock.patch("ai_providers.services.elevenlabs_speech", side_effect=lambda text, voice, out, station, **kw: (out.write_bytes(placeholder.file.open("rb").read()), "elevenlabs")[1]), \
                mock.patch("presenters.services.elevenlabs_speech", side_effect=lambda text, voice, out, station, **kw: (out.write_bytes(open(placeholder.file.path, "rb").read()), "elevenlabs")[1]):
            real = synthesise(script)
        self.assertNotEqual(real.pk, placeholder.pk)
        self.assertEqual(real.provider, "elevenlabs")


class UsageTests(TrafficFixture, TestCase):
    def configure(self, model="eleven_multilingual_v2"):
        from ai_providers.models import AIProviderConfiguration
        from ai_providers.services import encrypt_secret
        return AIProviderConfiguration.objects.create(station=self.station, kind="elevenlabs", enabled=True,
                                                      model=model, encrypted_api_key=encrypt_secret("xi-test"))

    def test_estimate_when_no_cost_header_and_half_rate_models(self):
        from ai_providers.services import estimate_credits
        self.assertEqual(estimate_credits("x" * 100, "eleven_multilingual_v2"), 100)
        self.assertEqual(estimate_credits("x" * 100, "eleven_v3"), 100)
        self.assertEqual(estimate_credits("x" * 100, "eleven_flash_v2_5"), 50)
        import pathlib
        from ai_providers.services import elevenlabs_speech
        self.configure("eleven_turbo_v2_5")
        usage = {}
        with mock.patch("requests.post", return_value=mock.MagicMock(status_code=200, content=b"ID3", headers={})):
            elevenlabs_speech("Twelve chars", "pYDLV125o4CgqP8i49Lg", pathlib.Path(self.media.name) / "x.mp3", self.station, usage=usage)
        self.assertEqual((usage["credits_used"], usage["credits_source"]), (6, "estimate"))

    def test_summary_minutes_left_from_history(self):
        from ai_providers.services import elevenlabs_usage_summary
        from presenters.models import GeneratedScript, GeneratedVoiceAsset
        self.configure()
        dj = services.main_dj(self.station)
        script = GeneratedScript.objects.create(station=self.station, presenter=dj, text="x")
        # 900 credits for 30 s of audio = 1800 credits per minute.
        GeneratedVoiceAsset.objects.create(script=script, provider="elevenlabs", checksum="c" * 64, duration=Decimal("30"),
                                           characters=900, credits_used=900, credits_source="header", file="x.mp3")
        sub = mock.MagicMock(status_code=200)
        sub.json.return_value = {"tier": "creator", "status": "active", "character_count": 10000,
                                 "character_limit": 100000, "next_character_count_reset_unix": 1800000000}
        with mock.patch("requests.get", return_value=sub) as get:
            summary = elevenlabs_usage_summary(self.station)
            elevenlabs_usage_summary(self.station)  # cached for 60 s
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args.args[0], "https://api.elevenlabs.io/v1/user/subscription")
        self.assertEqual(summary["credits_remaining"], 90000)
        self.assertEqual(summary["credits_per_minute"], 1800)
        self.assertEqual(summary["minutes_left"], 50.0)
        self.assertIn("1 generation", summary["estimate_basis"])

    def test_summary_without_history_uses_typical_rate_and_reports_errors(self):
        from ai_providers.services import elevenlabs_usage_summary
        self.configure()
        denied = mock.MagicMock(status_code=401, reason="Unauthorized")
        denied.json.return_value = {"detail": {"status": "missing_permissions", "message": "The API key is missing the permission user_read."}}
        with mock.patch("requests.get", return_value=denied):
            summary = elevenlabs_usage_summary(self.station)
        self.assertIn("user_read", summary["error"])
        self.assertEqual(summary["credits_per_minute"], 900)
        self.assertIsNone(summary["minutes_left"])

    def test_not_configured(self):
        from ai_providers.services import elevenlabs_usage_summary
        self.assertEqual(elevenlabs_usage_summary(self.station), {"configured": False})
