from django.db import models
from core.models import UUIDModel

class PlaybackEvent(UUIDModel):
    EVENTS = [(x, x) for x in ("started", "finished", "skipped", "failed", "metadata", "overlay_started", "overlay_finished", "engine_started")]
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE, related_name="playback_events")
    queue_item = models.ForeignKey("scheduling.ScheduledQueueItem", null=True, blank=True, on_delete=models.SET_NULL)
    track = models.ForeignKey("music.Track", null=True, blank=True, on_delete=models.SET_NULL)
    event = models.CharField(max_length=20, choices=EVENTS, db_index=True)
    occurred_at = models.DateTimeField(db_index=True)
    metadata = models.JSONField(default=dict)
    engine = models.CharField(max_length=30, default="liquidsoap")
    class Meta: ordering = ["-occurred_at"]

