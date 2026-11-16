from decimal import Decimal
from django.db import models
from core.models import UUIDModel

class Station(UUIDModel):
    name = models.CharField(max_length=150)
    slug = models.SlugField(unique=True)
    tagline = models.CharField(max_length=200, blank=True)
    timezone = models.CharField(max_length=60, default="Europe/London")
    active = models.BooleanField(default=True)
    def __str__(self): return self.name

class StationSettings(UUIDModel):
    station = models.OneToOneField(Station, on_delete=models.CASCADE, related_name="settings")
    auto_schedule_enabled = models.BooleanField(default=True)
    # The station's main DJ: the default voice for links and traffic.
    main_presenter = models.ForeignKey("presenters.PresenterProfile", null=True, blank=True,
                                       on_delete=models.SET_NULL, related_name="+")
    target_queue_minutes = models.PositiveSmallIntegerField(default=60)
    prepared_queue_minutes = models.PositiveSmallIntegerField(default=15)
    song_repeat_hours = models.PositiveSmallIntegerField(default=6)
    artist_repeat_minutes = models.PositiveSmallIntegerField(default=90)
    presenter_min_songs = models.PositiveSmallIntegerField(default=2)
    presenter_max_songs = models.PositiveSmallIntegerField(default=4)
    jingle_interval_songs = models.PositiveSmallIntegerField(default=0)
    output_bitrate = models.PositiveIntegerField(default=192)
    crossfade_seconds = models.DecimalField(max_digits=4, decimal_places=2, default=3)
    voice_gain = models.DecimalField(max_digits=4, decimal_places=2, default=1.2)
    duck_gain = models.DecimalField(max_digits=4, decimal_places=2, default=.18)
    intro_duck_gain = models.DecimalField(max_digits=4, decimal_places=2, default=.16)
    duck_fade_seconds = models.DecimalField(max_digits=4, decimal_places=2, default=1.5)
    traffic_solo_seconds = models.DecimalField(max_digits=4, decimal_places=2, default=3)
    traffic_bed_gain = models.DecimalField(max_digits=4, decimal_places=2, default=.30)
    traffic_bed_fade_seconds = models.DecimalField(max_digits=4, decimal_places=2, default=1.5)

    # Cue-aware jingle transitions (relative amplitude gains, not loudness
    # targets; times in seconds with millisecond precision).
    jingle_volume = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("1.00"))
    song_a_normal_volume = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("1.00"))
    song_a_under_jingle_volume = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("0.20"))
    song_b_under_jingle_volume = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("0.20"))
    song_b_normal_volume = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("1.00"))
    song_a_duck_fade_seconds = models.DecimalField(max_digits=5, decimal_places=3, default=Decimal("0.350"))
    song_b_rise_seconds = models.DecimalField(max_digits=5, decimal_places=3, default=Decimal("0.500"))
    jingle_fade_in_seconds = models.DecimalField(max_digits=5, decimal_places=3, default=Decimal("0.100"))
    jingle_fade_out_seconds = models.DecimalField(max_digits=5, decimal_places=3, default=Decimal("0.100"))
    # Used as Song B's "vocal cue" when a track is flagged as instrumental.
    instrumental_intro_seconds = models.DecimalField(max_digits=6, decimal_places=3, default=Decimal("5.000"))
    # Longest outro/intro the audio engine buffers for one transition.
    transition_max_window_seconds = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("30.00"))
    # AzuraCast media folders (paths relative to the station's media root).
    # Only the music folder becomes the music library; the others are imported
    # as jingles, beds and adverts. Blank music folder = everything else.
    music_folder = models.CharField(max_length=255, default="Music", blank=True)
    jingles_folder = models.CharField(max_length=255, default="Jingles")
    beds_folder = models.CharField(max_length=255, default="Beds")
    adverts_folder = models.CharField(max_length=255, default="Adverts")
    # Jingles that are never rotated between songs (e.g. ad break in/out).
    nonrotation_jingles_folder = models.CharField(max_length=255, default="Non Rotation Jingles")

    # Send now-playing metadata to AzuraCast for overlays mixed into a
    # transition (off: AzuraCast goes straight from one song to the next).
    announce_jingles = models.BooleanField(default=False)
    announce_traffic = models.BooleanField(default=False)
    announce_shoutouts = models.BooleanField(default=False)

    MIXING_FIELDS = (
        "jingle_volume", "song_a_normal_volume", "song_a_under_jingle_volume",
        "song_b_under_jingle_volume", "song_b_normal_volume", "song_a_duck_fade_seconds",
        "song_b_rise_seconds", "jingle_fade_in_seconds", "jingle_fade_out_seconds",
        "instrumental_intro_seconds", "transition_max_window_seconds",
    )

    def mixing(self):
        return {name: getattr(self, name) for name in self.MIXING_FIELDS}
