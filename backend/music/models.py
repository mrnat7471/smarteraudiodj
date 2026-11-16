from django.core.validators import MinValueValidator
from django.db import models
from core.models import UUIDModel

def track_path(instance, filename):
    safe = "".join(c for c in filename.rsplit("/", 1)[-1] if c.isalnum() or c in "._- ")
    return f"uploads/{instance.station_id}/{instance.id}/{safe}"

class Track(UUIDModel):
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE, related_name="tracks")
    # Local copy (legacy uploads); AzuraCast tracks use azuracast_path.
    file = models.FileField(upload_to=track_path, max_length=500, blank=True)
    original_filename = models.CharField(max_length=255)
    checksum = models.CharField(max_length=64)
    artist = models.CharField(max_length=200, db_index=True)
    title = models.CharField(max_length=200, db_index=True)
    album = models.CharField(max_length=200, blank=True)
    genre = models.CharField(max_length=100, blank=True, db_index=True)
    duration = models.DecimalField(max_digits=10, decimal_places=3, validators=[MinValueValidator(0)])
    sample_rate = models.PositiveIntegerField(default=0)
    bitrate = models.PositiveIntegerField(default=0)
    channels = models.PositiveSmallIntegerField(default=0)
    enabled = models.BooleanField(default=True, db_index=True)
    # AzuraCast is the media library: the engine plays the file from
    # AzuraCast's station media folder and reports these ids back.
    azuracast_media_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    azuracast_unique_id = models.CharField(max_length=64, blank=True)
    azuracast_song_id = models.CharField(max_length=64, blank=True)
    azuracast_path = models.CharField(max_length=500, blank=True)
    azuracast_playlists = models.JSONField(default=list, blank=True)
    last_played = models.DateTimeField(null=True, blank=True, db_index=True)
    play_count = models.PositiveIntegerField(default=0)
    class Meta:
        constraints = [models.UniqueConstraint(fields=("station", "checksum"), name="unique_station_track_checksum")]
        ordering = ["artist", "title"]
    def __str__(self): return f"{self.artist} — {self.title}"

class TrackCuePoints(UUIDModel):
    track = models.OneToOneField(Track, on_delete=models.CASCADE, related_name="cue_points")
    cue_in = models.DecimalField(max_digits=10, decimal_places=3, default=0)
    vocal_start = models.DecimalField(max_digits=10, decimal_places=3, default=0)
    outro_start = models.DecimalField(max_digits=10, decimal_places=3, default=0)
    cue_out = models.DecimalField(max_digits=10, decimal_places=3, default=0)
    # False for instrumentals: the transition scheduler then uses the
    # station's instrumental_intro_seconds instead of vocal_start.
    has_vocals = models.BooleanField(default=True)
    manually_verified = models.BooleanField(default=False)

class TrackAudioAnalysis(UUIDModel):
    track = models.OneToOneField(Track, on_delete=models.CASCADE, related_name="analysis")
    integrated_loudness = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    true_peak = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    raw_probe = models.JSONField(default=dict, blank=True)
    analysed_at = models.DateTimeField(null=True, blank=True)

class Playlist(UUIDModel):
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE)
    name = models.CharField(max_length=120)
    tracks = models.ManyToManyField(Track, blank=True)

class MusicFact(UUIDModel):
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE)
    track = models.ForeignKey(Track, null=True, blank=True, on_delete=models.CASCADE)
    artist = models.CharField(max_length=200, blank=True)
    fact = models.TextField()
    source_url = models.URLField()
    verified = models.BooleanField(default=False, db_index=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    last_broadcast_at = models.DateTimeField(null=True, blank=True)
