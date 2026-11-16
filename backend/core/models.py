import uuid
from django.db import models

class UUIDModel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        abstract = True

class SystemEvent(UUIDModel):
    LEVELS = [(x, x) for x in ("info", "warning", "error")]
    station = models.ForeignKey("stations.Station", null=True, blank=True, on_delete=models.CASCADE)
    category = models.CharField(max_length=40, db_index=True)
    level = models.CharField(max_length=12, choices=LEVELS, default="info", db_index=True)
    message = models.TextField()
    details = models.JSONField(default=dict, blank=True)
    resolved = models.BooleanField(default=False)
    class Meta:
        ordering = ["-created_at"]

