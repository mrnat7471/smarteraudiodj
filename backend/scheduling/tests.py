from decimal import Decimal
from django.test import TestCase
from stations.models import Station,StationSettings
from music.models import Track,TrackCuePoints,TrackAudioAnalysis
from production.models import AudioAsset
from .services import replenish_station

class SchedulerTests(TestCase):
    def setUp(self):
        self.station=Station.objects.create(name="Test",slug="test")
        StationSettings.objects.create(station=self.station,target_queue_minutes=1)
        for i in range(3):
            track=Track.objects.create(station=self.station,file=f"demo/{i}.mp3",original_filename=f"{i}.mp3",checksum=str(i)*64,artist=f"Artist {i}",title=f"Track {i}",duration=Decimal("30"))
            TrackCuePoints.objects.create(track=track,cue_out=30,outro_start=25)
            TrackAudioAnalysis.objects.create(track=track)
    def test_replenishes_target_without_duplicate_tracks(self):
        self.assertEqual(replenish_station(self.station),2)
        ids=list(self.station.queue_items.values_list("track_id",flat=True))
        self.assertEqual(len(ids),len(set(ids)))

    def test_inserts_enabled_jingle_at_configured_song_interval(self):
        self.station.settings.jingle_interval_songs = 1
        self.station.settings.save(update_fields=["jingle_interval_songs"])
        AudioAsset.objects.create(
            station=self.station,
            name="Station sweeper",
            asset_type="jingle",
            file="assets/sweeper.mp3",
            duration=Decimal("8"),
        )

        self.assertEqual(replenish_station(self.station), 3)
        items = list(self.station.queue_items.order_by("position"))
        self.assertEqual([item.item_type for item in items], ["track", "jingle", "track"])
        self.assertEqual(items[1].playout_payload["title"], "Station sweeper")
        self.assertEqual(items[1].playout_payload["uri"], "assets/sweeper.mp3")

    def test_jingle_is_queued_as_untouched_overlay_with_preview_plan(self):
        self.station.settings.jingle_interval_songs = 1
        self.station.settings.save(update_fields=["jingle_interval_songs"])
        AudioAsset.objects.create(
            station=self.station, name="Long station sweeper", asset_type="jingle",
            file="assets/long-sweeper.mp3", duration=Decimal("20.000"),
        )
        replenish_station(self.station)
        jingle = self.station.queue_items.get(item_type="jingle")
        # Never padded or trimmed: the original file and duration are kept.
        self.assertEqual(jingle.playout_payload["uri"], "assets/long-sweeper.mp3")
        self.assertEqual(jingle.playout_payload["source_duration"], "20.000")
        timeline = jingle.playout_payload["transition"]["timeline"]
        # Fixture tracks: 5 s outro, default vocal cue 0 -> 15 s jingle-only gap.
        self.assertEqual(timeline["jingle_start"], "0.000")
        self.assertEqual(timeline["gap_between_songs"], "15.000")
        self.assertEqual(jingle.estimated_duration, Decimal("15.000"))
