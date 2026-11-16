from django.db import models
from core.models import UUIDModel

class AudioAsset(UUIDModel):
    TYPES = [(x, x) for x in ("jingle", "traffic_stinger", "traffic_bed", "production_bed", "emergency", "advert", "jingle_nonrotation")]
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE)
    name = models.CharField(max_length=150)
    asset_type = models.CharField(max_length=30, choices=TYPES)
    file = models.FileField(upload_to="assets/%Y/%m/", blank=True)
    duration = models.DecimalField(max_digits=9, decimal_places=3, default=0)
    enabled = models.BooleanField(default=True)
    azuracast_media_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    azuracast_path = models.CharField(max_length=500, blank=True)

class ProductionJob(UUIDModel):
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE)
    job_type = models.CharField(max_length=40)
    status = models.CharField(max_length=20, default="pending")
    input = models.JSONField(default=dict)
    output = models.JSONField(default=dict)
    error = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

