from django.db import models
from core.models import UUIDModel

DEFAULT_DJ_VOICE_ID = "pYDLV125o4CgqP8i49Lg"

class PresenterProfile(UUIDModel):
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE, related_name="presenters")
    name = models.CharField(max_length=100)
    role = models.CharField(max_length=30, default="dj")
    personality = models.TextField(default="Energetic, conversational, friendly and confident.")
    voice_id = models.CharField(max_length=120, default="pYDLV125o4CgqP8i49Lg")
    enabled = models.BooleanField(default=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=("station", "name"), name="unique_station_presenter")]

class GeneratedScript(UUIDModel):
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE)
    presenter = models.ForeignKey(PresenterProfile, on_delete=models.CASCADE)
    previous_track = models.ForeignKey("music.Track", null=True, blank=True, related_name="scripts_after", on_delete=models.SET_NULL)
    next_track = models.ForeignKey("music.Track", null=True, blank=True, related_name="scripts_before", on_delete=models.SET_NULL)
    provider = models.CharField(max_length=40, default="mock")
    prompt_context = models.JSONField(default=dict)
    text = models.TextField()
    edited_text = models.TextField(blank=True)
    status = models.CharField(max_length=20, default="ready")
    error = models.TextField(blank=True)

class GeneratedVoiceAsset(UUIDModel):
    script = models.ForeignKey(GeneratedScript, on_delete=models.CASCADE, related_name="voice_assets")
    provider = models.CharField(max_length=40, default="mock")
    file = models.FileField(upload_to="generated/voice/%Y/%m/")
    checksum = models.CharField(max_length=64, db_index=True)
    duration = models.DecimalField(max_digits=9, decimal_places=3)
    # ElevenLabs usage: characters sent and credits charged. credits_source
    # is "header" (reported by ElevenLabs) or "estimate" (characters x model rate).
    characters = models.PositiveIntegerField(default=0)
    credits_used = models.PositiveIntegerField(null=True, blank=True)
    credits_source = models.CharField(max_length=20, blank=True)
    model = models.CharField(max_length=60, blank=True)
    status = models.CharField(max_length=20, default="ready")
    error = models.TextField(blank=True)



DEFAULT_LINK_CONTEXT = (
    "Example of the style I want: \"You are listening to {station} and that was {previous_artist} with "
    "{previous_title}. We've got more amazing songs on the way - let's get a little bit of {next_artist} "
    "with {next_title}.\" Keep it warm, upbeat and natural."
)


class LinkSettings(UUIDModel):
    """AI DJ links: the main DJ talking between two songs."""
    station = models.OneToOneField("stations.Station", on_delete=models.CASCADE, related_name="link_settings")
    enabled = models.BooleanField(default=False)
    every_n_songs = models.PositiveSmallIntegerField(default=3)
    max_per_hour = models.PositiveSmallIntegerField(default=6)
    # Script length: ChatGPT gets a word budget; longer replies are cut at a
    # sentence boundary before voicing.
    target_length_seconds = models.PositiveSmallIntegerField(default=15)
    context = models.TextField(blank=True, default=DEFAULT_LINK_CONTEXT)


class PresenterLink(UUIDModel):
    """One AI DJ link between two songs and what happened to it."""
    STATUSES = [(x, x) for x in ("ready", "queued", "played", "skipped", "failed")]
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE, related_name="presenter_links")
    previous_track = models.ForeignKey("music.Track", null=True, on_delete=models.SET_NULL, related_name="+")
    next_track = models.ForeignKey("music.Track", null=True, on_delete=models.SET_NULL, related_name="+")
    script = models.ForeignKey(GeneratedScript, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    voice = models.ForeignKey(GeneratedVoiceAsset, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    queue_item = models.ForeignKey("scheduling.ScheduledQueueItem", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=20, choices=STATUSES, default="ready", db_index=True)
    automatic = models.BooleanField(default=True)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
