from django.db import models
from core.models import UUIDModel


class ShoutoutSettings(UUIDModel):
    station = models.OneToOneField("stations.Station", on_delete=models.CASCADE, related_name="shoutout_settings")
    target_length_seconds = models.PositiveSmallIntegerField(default=20)
    prompt = models.TextField(blank=True, help_text="Extra instructions for the script writer.")
    # Automatic mode: approved shoutouts wait until `batch_size` are ready,
    # then one link covering them all is written, voiced and queued ASAP.
    auto_enabled = models.BooleanField(default=False)
    batch_size = models.PositiveSmallIntegerField(default=1)
    # Send whatever is waiting once the oldest has waited this long (0 = wait for a full batch).
    max_wait_minutes = models.PositiveSmallIntegerField(default=10)


class Shoutout(UUIDModel):
    """A listener shoutout: moderated, scripted, voiced, then queued.

    status: rejected (failed moderation) -> scripted -> voiced -> queued,
    or failed (moderation or AI unavailable; can be retried).
    Automatic mode: waiting (approved, waiting for the batch) -> queued; the
    shoutouts of one batch share script, voice, queue item and batch id.
    """
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE, related_name="shoutouts")
    name = models.CharField(max_length=60)
    message = models.TextField(max_length=500)
    status = models.CharField(max_length=20, default="pending", db_index=True)
    moderation = models.JSONField(default=dict, blank=True)
    script = models.ForeignKey("presenters.GeneratedScript", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    voice = models.ForeignKey("presenters.GeneratedVoiceAsset", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    queue_item = models.ForeignKey("scheduling.ScheduledQueueItem", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    provider = models.CharField(max_length=40, blank=True)
    error = models.TextField(blank=True)
    batch = models.UUIDField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
