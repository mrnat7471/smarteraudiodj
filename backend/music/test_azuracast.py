import tempfile
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from playout.services import claim_next
from production.models import AudioAsset
from scheduling.models import ScheduledQueueItem
from stations.models import Station, StationSettings

from . import azuracast
from .models import Track, TrackAudioAnalysis, TrackCuePoints

ENV = {"AZURACAST_URL": "http://azuracast:8090", "AZURACAST_API_KEY": "k", "AZURACAST_STATION": "demo_station",
       "AZURACAST_STATIONS_DIR": "/azuracast/stations", "AZURACAST_JINGLE_PLAYLIST": "Jingles"}


class FakeAzuraCast:
    """In-memory stand-in for the AzuraCast API client."""

    def __init__(self):
        self.media, self.lists, self.fields, self.updates = {}, [], [], []
        self.next_id = 100

    def ensure_custom_fields(self): self.fields = list(azuracast.CUSTOM_FIELDS)

    def ensure_playlist(self, name, **settings):
        for p in self.lists:
            if p["name"] == name: return p
        self.lists.append({"id": len(self.lists) + 1, "name": name, **settings})
        return self.lists[-1]

    def files(self): return list(self.media.values())

    def file(self, media_id): return self.media[media_id]

    def upload(self, path, data):
        self.next_id += 1
        self.media[self.next_id] = {"id": self.next_id, "unique_id": f"u{self.next_id}", "song_id": f"s{self.next_id}",
                                    "path": path, "length": 200.0, "artist": "Uploaded", "title": path.rsplit("/", 1)[-1],
                                    "extra_metadata": {}, "custom_fields": {}, "playlists": []}
        return self.media[self.next_id]

    def update_file(self, media_id, data):
        self.updates.append((media_id, data))
        m = self.media[media_id]
        m["extra_metadata"].update(data.get("extra_metadata", {}))
        m["custom_fields"].update(data.get("custom_fields", {}))
        if "playlists" in data:
            m["playlists"] = [next(p for p in self.lists if p["id"] == x["id"]) for x in data["playlists"]]
        return m


@mock.patch.dict("os.environ", ENV)
class AzuraCastTests(TestCase):
    def setUp(self):
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.station = Station.objects.create(name="Demo Station", slug="ts")
        StationSettings.objects.create(station=self.station)
        self.fake = FakeAzuraCast()

    def local_track(self, title="Song"):
        t = Track(station=self.station, original_filename="s.mp3", checksum=title[0] * 64, artist="Artist", title=title, duration=Decimal("200"))
        t.file.save("s.mp3", ContentFile(b"ID3" + b"\0" * 64), save=False)
        t.save()
        TrackCuePoints.objects.create(track=t, cue_in=Decimal("0.5"), vocal_start=Decimal("12.25"),
                                      outro_start=Decimal("190"), cue_out=Decimal("198"), manually_verified=True)
        TrackAudioAnalysis.objects.create(track=t)
        return t

    def test_cue_mapping(self):
        t = self.local_track()
        self.assertEqual(azuracast.cue_payload(t), {
            "extra_metadata": {"cue_in": 0.5, "cue_out": 198.0, "cross_start_next": 190.0},
            "custom_fields": {"vocal_start": "12.250", "has_vocals": "1"}})

    def test_migrate_uploads_links_and_writes_cues(self):
        t = self.local_track()
        jingle = AudioAsset(station=self.station, name="Sleigh Radio", asset_type="jingle", duration=Decimal("8.4"))
        jingle.file.save("j.mp3", ContentFile(b"ID3" + b"\0" * 64), save=False)
        jingle.save()
        report = azuracast.migrate_library(self.station, client=self.fake)
        self.assertEqual(report.errors, [])
        self.assertEqual(sorted(report.uploaded), ["Jingles/Sleigh Radio.mp3", "Music/Artist - Song.mp3"])
        self.assertEqual([p["name"] for p in self.fake.lists], ["SMARTERaudiodj Music", "Jingles"])
        self.assertTrue(self.fake.lists[1]["is_jingle"])
        t.refresh_from_db(); jingle.refresh_from_db()
        media = self.fake.media[t.azuracast_media_id]
        self.assertEqual((t.azuracast_path, t.azuracast_song_id), ("Music/Artist - Song.mp3", media["song_id"]))
        self.assertEqual(media["extra_metadata"]["cross_start_next"], 190.0)
        self.assertEqual(media["custom_fields"]["vocal_start"], "12.250")
        self.assertEqual(jingle.azuracast_path, "Jingles/Sleigh Radio.mp3")
        # Running again uploads nothing twice.
        self.assertEqual(azuracast.migrate_library(self.station, client=self.fake).uploaded, [])

    def test_sync_mirrors_library_and_takes_cues_edited_in_azuracast(self):
        self.fake.ensure_playlist("Jingles", is_jingle=True)
        song = self.fake.upload("Music/New.mp3", b"x")
        song.update({"artist": "Band", "title": "New", "extra_metadata": {"cue_in": 1.0, "cue_out": 195.0, "cross_start_next": 185.0},
                     "custom_fields": {"vocal_start": "9.5", "has_vocals": "1"}})
        j = self.fake.upload("Jingles/Ident.mp3", b"x")
        j.update({"title": "Ident", "length": 7.5, "playlists": [self.fake.lists[0]]})
        report = azuracast.sync_library(self.station, client=self.fake)
        self.assertEqual(len(report.created), 2)
        track = Track.objects.get(azuracast_media_id=song["id"])
        self.assertEqual((track.artist, track.title, track.azuracast_path), ("Band", "New", "Music/New.mp3"))
        c = track.cue_points
        self.assertEqual((c.cue_in, c.vocal_start, c.outro_start, c.cue_out), (Decimal("1.000"), Decimal("9.500"), Decimal("185.000"), Decimal("195.000")))
        asset = AudioAsset.objects.get(azuracast_media_id=j["id"])
        self.assertEqual((asset.asset_type, asset.name, asset.duration), ("jingle", "Ident", Decimal("7.500")))
        # An edit made in AzuraCast comes back on the next sync.
        song["extra_metadata"]["cross_start_next"] = 180.0
        report = azuracast.sync_library(self.station, client=self.fake)
        self.assertIn("outro_start", report.updated[0])
        self.assertEqual(Track.objects.get(pk=track.pk).cue_points.outro_start, Decimal("180.000"))
        # Removed from AzuraCast: disabled here, never deleted.
        del self.fake.media[song["id"]]
        azuracast.sync_library(self.station, client=self.fake)
        self.assertFalse(Track.objects.get(pk=track.pk).enabled)

    def test_cue_edit_here_is_pushed_to_azuracast(self):
        t = self.local_track()
        azuracast.migrate_library(self.station, client=self.fake)
        client = APIClient()
        client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))
        with mock.patch("music.azuracast.Client", return_value=self.fake):
            response = client.patch(f"/api/music/tracks/{t.id}/cue-points/", {"vocal_start": "14.000"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        media_id, data = self.fake.updates[-1]
        self.assertEqual((media_id, data["custom_fields"]["vocal_start"]), (Track.objects.get(pk=t.pk).azuracast_media_id, "14.000"))

    def test_engine_plays_azuracast_file_and_reports_its_ids(self):
        t = self.local_track()
        azuracast.migrate_library(self.station, client=self.fake)
        t.refresh_from_db()
        ScheduledQueueItem.objects.create(station=self.station, item_type="track", track=t, position=1, status="prepared")
        with mock.patch("playout.services._missing_audio", return_value=None):  # file presence is tested separately
            claim = claim_next(self.station)
        self.assertEqual(claim.metadata["media_id"], str(t.azuracast_media_id))
        self.assertEqual(claim.metadata["song_id"], t.azuracast_song_id)
        from playout.services import track_uri
        self.assertEqual(track_uri(t), "/azuracast/stations/demo_station/media/Music/Artist - Song.mp3")


# AZURACAST_STATIONS_DIR is set per test (a temporary folder) in setUp.
@mock.patch.dict("os.environ", {k: v for k, v in ENV.items() if k != "AZURACAST_STATIONS_DIR"})
class LibraryApiTests(TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        os_env = mock.patch.dict("os.environ", {"AZURACAST_STATIONS_DIR": self.root.name})
        os_env.start(); self.addCleanup(os_env.stop)
        import os
        os.makedirs(f"{self.root.name}/demo_station/media/Music")
        open(f"{self.root.name}/demo_station/media/Music/a.mp3", "wb").write(b"0123456789")
        self.station = Station.objects.create(name="Demo Station", slug="ts")
        StationSettings.objects.create(station=self.station)
        self.track = Track.objects.create(station=self.station, original_filename="a.mp3", checksum="a" * 64, artist="A", title="T",
                                          duration=Decimal("200"), azuracast_media_id=7, azuracast_path="Music/a.mp3")
        TrackCuePoints.objects.create(track=self.track, cue_out=200, outro_start=200)
        TrackAudioAnalysis.objects.create(track=self.track)
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))

    def test_audio_preview_supports_ranges_and_stays_inside_library(self):
        response = self.client.get(f"/api/music/tracks/{self.track.id}/audio/", HTTP_RANGE="bytes=2-5")
        self.assertEqual((response.status_code, b"".join(response.streaming_content)), (206, b"2345"))
        self.track.azuracast_path = "../../../etc/passwd"
        self.track.save()
        self.assertEqual(self.client.get(f"/api/music/tracks/{self.track.id}/audio/").status_code, 404)

    def test_jingles_list_toggle_and_preview(self):
        import os
        os.makedirs(f"{self.root.name}/demo_station/media/Jingles")
        open(f"{self.root.name}/demo_station/media/Jingles/j.mp3", "wb").write(b"jingle")
        j = AudioAsset.objects.create(station=self.station, name="Ident", asset_type="jingle", duration=Decimal("7.5"), azuracast_path="Jingles/j.mp3")
        AudioAsset.objects.create(station=self.station, name="Bed", asset_type="traffic_bed", duration=Decimal("20"))
        data = self.client.get("/api/library/jingles/").data
        self.assertEqual([x["name"] for x in data], ["Ident"])
        self.assertEqual(self.client.patch(f"/api/library/jingles/{j.id}/", {"enabled": False}, format="json").data["enabled"], False)
        self.assertEqual(b"".join(self.client.get(f"/api/library/jingles/{j.id}/audio/").streaming_content), b"jingle")

    def test_bulk_actions_and_summary(self):
        fake = FakeAzuraCast()
        fake.media[7] = {"id": 7, "path": "Music/a.mp3", "extra_metadata": {}, "custom_fields": {}, "playlists": []}
        with mock.patch("music.azuracast.Client", return_value=fake):
            r = self.client.post("/api/music/tracks/bulk/", {"ids": [str(self.track.id)], "action": "instrumental"}, format="json")
        self.assertEqual(r.data, {"updated": 1})
        self.assertFalse(Track.objects.get(pk=self.track.pk).cue_points.has_vocals)
        self.assertEqual(fake.updates[-1][1]["custom_fields"]["has_vocals"], "0")
        self.client.post("/api/music/tracks/bulk/", {"ids": [str(self.track.id)], "action": "disable"}, format="json")
        summary = self.client.get("/api/music/tracks/summary/").data
        self.assertEqual((summary["songs"], summary["enabled"], summary["instrumental"], summary["needs_cues"]), (1, 0, 1, 1))
        self.assertEqual(self.client.post("/api/music/tracks/bulk/", {"ids": [], "action": "explode"}, format="json").status_code, 400)

    def test_sync_records_playlists(self):
        fake = FakeAzuraCast()
        fake.ensure_playlist("Christmas")
        m = fake.upload("Music/b.mp3", b"x"); m["playlists"] = [fake.lists[0]]
        azuracast.sync_library(self.station, client=fake)
        self.assertEqual(Track.objects.get(azuracast_media_id=m["id"]).azuracast_playlists, ["Christmas"])


@mock.patch.dict("os.environ", {**ENV, "AZURACAST_STATIONS_DIR": "/nonexistent-library"})
class MissingFileTests(TestCase):
    def test_missing_library_file_is_skipped_not_handed_to_the_engine(self):
        station = Station.objects.create(name="S", slug="s")
        StationSettings.objects.create(station=station)
        def track(n, path):
            t = Track.objects.create(station=station, original_filename="x.mp3", checksum=n * 64, artist="A", title=n,
                                     duration=Decimal("200"), azuracast_media_id=ord(n), azuracast_path=path)
            TrackCuePoints.objects.create(track=t, cue_out=200, outro_start=200)
            return t
        missing = track("m", "Music/gone.mp3")
        local = Track.objects.create(station=station, original_filename="l.mp3", checksum="l" * 64, artist="A", title="local", duration=Decimal("200"))
        TrackCuePoints.objects.create(track=local, cue_out=200, outro_start=200)
        a = ScheduledQueueItem.objects.create(station=station, item_type="track", track=missing, position=1, status="prepared")
        b = ScheduledQueueItem.objects.create(station=station, item_type="track", track=local, position=2, status="prepared")
        claim = claim_next(station)
        self.assertEqual(claim.item, b)
        a.refresh_from_db()
        self.assertEqual(a.status, "failed")
        self.assertIn("was not found", a.error)


@mock.patch.dict("os.environ", ENV)
class AnnounceAndUpcomingTests(TestCase):
    def setUp(self):
        self.station = Station.objects.create(name="Demo Station", slug="ts")
        StationSettings.objects.create(station=self.station)
        self.pos = 0

    def track(self, key, media_id=None):
        t = Track.objects.create(station=self.station, original_filename="x.mp3", checksum=key * 64, artist="A", title=key,
                                 duration=Decimal("200"), azuracast_media_id=media_id, azuracast_song_id=f"song-{key}" if media_id else "",
                                 azuracast_path=f"Music/{key}.mp3" if media_id else "")
        TrackCuePoints.objects.create(track=t, cue_out=200, outro_start=190, vocal_start=8)
        return t

    def queue(self, item_type, track=None, status="prepared", **payload):
        self.pos += 1
        return ScheduledQueueItem.objects.create(station=self.station, item_type=item_type, track=track, position=self.pos,
                                                 status=status, estimated_duration=Decimal("12"), playout_payload=payload)

    def claim_overlay(self):
        from playout.services import claim_next
        with mock.patch("playout.services._missing_audio", return_value=None):
            claim_next(self.station)
            return claim_next(self.station)

    def test_overlay_metadata_follows_the_toggles(self):
        jingle = AudioAsset.objects.create(station=self.station, name="Ident", asset_type="jingle", duration=Decimal("6"), azuracast_media_id=55)
        self.queue("track", self.track("a", 1))
        self.queue("jingle", uri="assets/i.mp3", title="Ident", artist="Demo Station", asset_id=str(jingle.id), source_duration="6.000")
        self.queue("track", self.track("b", 2))
        claim = self.claim_overlay()
        self.assertEqual(claim.metadata["sad_overlay_announce"], "0")  # off by default
        ScheduledQueueItem.objects.update(status="prepared")
        self.station.settings.announce_jingles = True
        self.station.settings.save()
        claim = self.claim_overlay()
        self.assertEqual((claim.metadata["sad_overlay_announce"], claim.metadata["sad_overlay_title"], claim.metadata["sad_overlay_media_id"]),
                         ("1", "Ident", "55"))

    def test_speech_on_its_own_respects_the_toggle(self):
        from playout.services import claim_next
        self.queue("traffic", title="Traffic update", artist="Alex", uri="generated/voice/x.mp3")
        self.assertEqual(claim_next(self.station).metadata["sad_announce"], "0")
        ScheduledQueueItem.objects.update(status="prepared")
        self.station.settings.announce_traffic = True
        self.station.settings.save()
        self.assertEqual(claim_next(self.station).metadata["sad_announce"], "1")

    def test_upcoming_endpoint_lists_on_air_then_next_songs(self):
        from django.conf import settings as dj
        self.queue("track", self.track("a", 1), status="playing")
        self.queue("traffic", title="Traffic update")
        self.queue("track", self.track("b", 2), status="committed")
        self.queue("track", self.track("c", 3))
        client = APIClient()
        self.assertEqual(client.get("/api/playout/upcoming/").status_code, 403)
        songs = client.get("/api/playout/upcoming/", HTTP_X_PLAYOUT_TOKEN=dj.LIQUIDSOAP_CALLBACK_TOKEN).data["songs"]
        self.assertEqual([(s["title"], s["media_id"], s["song_id"]) for s in songs],
                         [("a", 1, "song-a"), ("b", 2, "song-b"), ("c", 3, "song-c")])

    def test_azuracast_queue_is_cleared_only_when_it_drifts(self):
        self.queue("track", self.track("a", 1), status="playing")
        self.queue("track", self.track("b", 2))
        self.queue("track", self.track("c", 3))
        client = mock.MagicMock()
        client.queue.return_value = [{"is_played": False, "song": {"id": "song-b"}, "links": {"self": "http://x/api/station/1/queue/9"}}]
        self.assertFalse(azuracast.sync_upcoming_queue(self.station, client=client))
        client.delete_queue_item.assert_not_called()
        # Real AzuraCast rows have no "id": it is only in links.self.
        client.queue.return_value = [
            {"is_played": False, "song": {"id": "song-c"}, "links": {"self": "http://azuracast:8090/api/station/1/queue/9"}},
            {"is_played": False, "song": {"id": "song-x"}, "links": {"self": "http://azuracast:8090/api/station/1/queue/10"}}]
        self.assertTrue(azuracast.sync_upcoming_queue(self.station, client=client))
        self.assertEqual([c.args[0] for c in client.delete_queue_item.call_args_list], [9, 10])


@mock.patch.dict("os.environ", ENV)
class LibraryFolderTests(TestCase):
    def setUp(self):
        self.station = Station.objects.create(name="Demo Station", slug="ts")
        StationSettings.objects.create(station=self.station)
        self.fake = FakeAzuraCast()
        for path in ("Music/A.mp3", "Music/Xmas/B.mp3", "Jingles/J.mp3", "Beds/Bed.mp3", "Adverts/Ad.mp3", "Other/Stray.mp3", "Loose.mp3",
                     "Non Rotation Jingles/In.mp3"):
            self.fake.upload(path, b"x")
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))

    def kinds(self):
        tracks = {t.azuracast_path: "track" for t in Track.objects.filter(enabled=True)}
        assets = {a.azuracast_path: a.asset_type for a in AudioAsset.objects.filter(enabled=True)}
        return {**tracks, **assets}

    def test_only_the_music_folder_is_music(self):
        azuracast.sync_library(self.station, client=self.fake)
        self.assertEqual(self.kinds(), {"Music/A.mp3": "track", "Music/Xmas/B.mp3": "track", "Jingles/J.mp3": "jingle",
                                        "Beds/Bed.mp3": "traffic_bed", "Adverts/Ad.mp3": "advert",
                                        "Non Rotation Jingles/In.mp3": "jingle_nonrotation"})

    def test_changing_folders_moves_files_and_hides_old_songs_from_the_library(self):
        azuracast.sync_library(self.station, client=self.fake)
        s = self.station.settings
        s.music_folder, s.adverts_folder = "Music/Xmas", "Other"
        s.save()
        azuracast.sync_library(self.station, client=self.fake)
        self.assertEqual(self.kinds(), {"Music/Xmas/B.mp3": "track", "Jingles/J.mp3": "jingle", "Beds/Bed.mp3": "traffic_bed",
                                        "Other/Stray.mp3": "advert", "Non Rotation Jingles/In.mp3": "jingle_nonrotation"})
        self.assertEqual([t.azuracast_path for t in azuracast.music_tracks(self.station)], ["Music/Xmas/B.mp3"])
        s.music_folder = ""  # blank: everything not in another folder ("Adverts" is now ordinary)
        s.save()
        azuracast.sync_library(self.station, client=self.fake)
        self.assertEqual(sorted(p for p, k in self.kinds().items() if k == "track"),
                         ["Adverts/Ad.mp3", "Loose.mp3", "Music/A.mp3", "Music/Xmas/B.mp3"])

    def test_settings_validate_and_list_folders(self):
        bad = self.client.patch("/api/station/settings/", {"beds_folder": "Music/Beds"}, format="json")
        self.assertEqual(bad.status_code, 400)  # inside the music folder
        self.assertEqual(self.client.patch("/api/station/settings/", {"jingles_folder": ""}, format="json").status_code, 400)
        with mock.patch("music.azuracast.Client", return_value=self.fake):
            r = self.client.patch("/api/station/settings/", {"adverts_folder": "/Other/"}, format="json")
            self.assertEqual((r.status_code, r.data["adverts_folder"]), (200, "Other"))
            self.assertTrue(AudioAsset.objects.filter(azuracast_path="Other/Stray.mp3", asset_type="advert").exists())  # re-synced
            folders = self.client.get("/api/library/folders/").data["folders"]
        self.assertEqual([f["path"] for f in folders], ["Adverts", "Beds", "Jingles", "Music", "Music/Xmas", "Non Rotation Jingles", "Other"])
        self.assertEqual(next(f["files"] for f in folders if f["path"] == "Music"), 2)
