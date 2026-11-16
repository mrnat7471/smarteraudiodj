import datetime

from django.db import models
from core.models import UUIDModel


class AdvertSettings(UUIDModel):
    """Scheduled ad breaks. Field names match TrafficSettings' schedule so the
    same slot logic (traffic.schedule.slots_between) serves both."""
    station = models.OneToOneField("stations.Station", on_delete=models.CASCADE, related_name="advert_settings")
    schedule_enabled = models.BooleanField(default=False)
    schedule_mode = models.CharField(max_length=10, default="times", choices=[("times", "times"), ("interval", "interval")])
    schedule_minutes = models.CharField(max_length=200, default="0,20,40")
    schedule_interval_minutes = models.PositiveSmallIntegerField(default=20)
    schedule_start_time = models.TimeField(default=datetime.time(0, 0))
    schedule_end_time = models.TimeField(default=datetime.time(0, 0))   # same as start = all day
    schedule_days = models.CharField(max_length=7, default="0123456")
    last_scheduled_slot = models.DateTimeField(null=True, blank=True)
    # Optional jingles around the break: mixed with the songs' outro / intro.
    opening_jingle = models.ForeignKey("production.AudioAsset", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    closing_jingle = models.ForeignKey("production.AudioAsset", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    announce = models.BooleanField(default=True)  # send advert titles to AzuraCast (logs proof of play)
    breaks_made = models.PositiveIntegerField(default=0)  # rotates the advert order


class AdBreak(UUIDModel):
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE, related_name="ad_breaks")
    scheduled_for = models.DateTimeField(null=True, blank=True)
    automatic = models.BooleanField(default=True)
    status = models.CharField(max_length=20, default="queued")  # queued | skipped | failed
    adverts = models.JSONField(default=list)        # [{"name", "duration"}] in play order
    queue_items = models.JSONField(default=list)    # queue item ids, in order
    before_song = models.CharField(max_length=300, blank=True)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
