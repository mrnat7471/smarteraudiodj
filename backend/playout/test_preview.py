from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from presenters.models import GeneratedScript, GeneratedVoiceAsset, PresenterLink, PresenterProfile
from production.models import AudioAsset
from traffic.services import settings_for

from .preview import build_job
from .tests import TransitionFixture


class PreviewJobTests(TransitionFixture, TestCase):
    def test_job_matches_live_annotations_and_trims_the_songs(self):
        job, info = build_job(self.station, self.song_a, self.song_b, "generated/voice/x.mp3", Decimal("14"), "presenter")
        a, b = job["a_meta"], job["b_meta"]
        # Song A (180 s, 7 s outro, 10.1 s window): only its last 2 x 10.1 + 1 = 21.2 s.
        self.assertEqual((a["liq_cue_in"], a["liq_cue_out"], a["liq_cross_duration"]), ("158.800", "180.000", "10.100"))
        self.assertEqual(b["sad_overlay_uri"], "/app/media/generated/voice/x.mp3")
        self.assertEqual(b["liq_cross_start_duration"], "10.100")
        self.assertEqual(b["liq_cue_out"], "21.200")  # vocal at 10 s + 8 s tail, but > 2x window
        labels = [m["label"] for m in info["markers"]]
        self.assertEqual(labels[0], "Speech starts")      # 14 s over 7 s outro + 10 s intro starts in the outro
        self.assertIn("Speech ends · Song B vocals", labels)
        vocal = next(m["at"] for m in info["markers"] if "vocals" in m["label"])
        self.assertAlmostEqual(vocal, 21.2 + 10, places=2)  # Song A ends at 21.2 s, vocal 10 s into Song B

    def test_traffic_preview_includes_the_bed(self):
        bed = AudioAsset.objects.create(station=self.station, asset_type="traffic_bed", name="Bed",
                                        azuracast_path="Beds/traffic_bed.mp3", duration=Decimal("60"))
        s = settings_for(self.station)
        s.bed_enabled, s.bed_asset = True, bed
        s.save()
        job, info = build_job(self.station, self.song_a, self.song_b, "generated/voice/t.mp3", Decimal("15"), "traffic")
        self.assertTrue(job["b_meta"]["sad_bed_uri"].endswith("Beds/traffic_bed.mp3"))
        self.assertTrue(info["bed"])
        at = {m["label"]: m["at"] for m in info["markers"]}
        self.assertAlmostEqual(at["Bed starts"], at["Song A ends"], places=2)
        self.assertAlmostEqual(at["Traffic starts"] - at["Bed starts"], 2, places=2)


class PreviewApiTests(TransitionFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))
        presenter = PresenterProfile.objects.create(station=self.station, name="John", voice_id="pYDLV125o4CgqP8i49Lg")
        script = GeneratedScript.objects.create(station=self.station, presenter=presenter, provider="openai", text="Hi")
        voice = GeneratedVoiceAsset.objects.create(script=script, file="generated/voice/x.mp3", checksum="x", duration=Decimal("9"))
        self.link = PresenterLink.objects.create(station=self.station, previous_track=self.song_a, next_track=self.song_b,
                                                 voice=voice, status="queued")

    @mock.patch("playout.preview_views.render", return_value={"url": "/media/previews/abc.mp3", "markers": []})
    def test_link_preview_uses_its_songs(self, render):
        r = self.client.post("/api/preview/", {"kind": "link", "id": str(self.link.id)}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        args = render.call_args.args
        self.assertEqual((args[1], args[2], args[3], args[5]), (self.song_a, self.song_b, "generated/voice/x.mp3", "presenter"))
        self.assertEqual(r.data["url"], "/media/previews/abc.mp3")

    def test_nothing_to_preview_without_audio(self):
        PresenterLink.objects.filter(pk=self.link.pk).update(voice=None)
        r = self.client.post("/api/preview/", {"kind": "link", "id": str(self.link.id)}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.post("/api/preview/", {"kind": "x", "id": "1"}, format="json").status_code, 400)
