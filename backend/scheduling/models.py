from django.db import models
from core.models import UUIDModel

class SchedulingRule(UUIDModel):
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE)
    name = models.CharField(max_length=120)
    enabled = models.BooleanField(default=True)
    priority = models.PositiveSmallIntegerField(default=100)
    configuration = models.JSONField(default=dict)

class ScheduledQueueItem(UUIDModel):
    TYPES = [(x, x) for x in ("track", "presenter", "traffic", "jingle", "emergency")]
    STATUSES = [(x, x) for x in ("planned", "preparing", "prepared", "committed", "playing", "played", "failed", "cancelled")]
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE, related_name="queue_items")
    item_type = models.CharField(max_length=20, choices=TYPES, db_index=True)
    track = models.ForeignKey("music.Track", null=True, blank=True, on_delete=models.SET_NULL)
    generated_voice = models.ForeignKey("presenters.GeneratedVoiceAsset", null=True, blank=True, on_delete=models.SET_NULL)
    traffic_report = models.ForeignKey("traffic.TrafficReport", null=True, blank=True, on_delete=models.SET_NULL)
    scheduled_start = models.DateTimeField(null=True, blank=True, db_index=True)
    estimated_duration = models.DecimalField(max_digits=10, decimal_places=3, default=0)
    position = models.PositiveIntegerField(db_index=True)
    status = models.CharField(max_length=20, choices=STATUSES, default="planned", db_index=True)
    manual = models.BooleanField(default=False)
    playout_payload = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    class Meta:
        ordering = ["position", "created_at"]
