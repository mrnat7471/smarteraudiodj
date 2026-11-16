from decimal import Decimal
import datetime

from django.db import models
from core.models import UUIDModel

class TrafficSnapshot(UUIDModel):
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE)
    source = models.URLField()
    source_timestamp = models.DateTimeField(null=True, blank=True)
    retrieved_at = models.DateTimeField(auto_now_add=True, db_index=True)
    raw_data = models.JSONField(default=dict)
    parsed_locations = models.JSONField(default=list)
    fresh = models.BooleanField(default=True)
    error = models.TextField(blank=True)

class TrafficReport(UUIDModel):
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE)
    snapshot = models.ForeignKey(TrafficSnapshot, on_delete=models.PROTECT)
    main_presenter = models.ForeignKey("presenters.PresenterProfile", related_name="traffic_handovers", on_delete=models.PROTECT)
    reporter = models.ForeignKey("presenters.PresenterProfile", related_name="traffic_reports", on_delete=models.PROTECT)
    next_track = models.ForeignKey("music.Track", null=True, blank=True, on_delete=models.SET_NULL)
    handover_text = models.TextField()
    report_text = models.TextField()
    return_text = models.TextField()
    handover_voice = models.ForeignKey("presenters.GeneratedVoiceAsset", null=True, blank=True, related_name="traffic_handovers", on_delete=models.SET_NULL)
    reporter_voice = models.ForeignKey("presenters.GeneratedVoiceAsset", null=True, blank=True, related_name="traffic_bulletins", on_delete=models.SET_NULL)
    return_voice = models.ForeignKey("presenters.GeneratedVoiceAsset", null=True, blank=True, related_name="traffic_returns", on_delete=models.SET_NULL)
    status = models.CharField(max_length=20, default="draft")
    error = models.TextField(blank=True)
    script = models.ForeignKey("presenters.GeneratedScript", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    provider = models.CharField(max_length=40, blank=True)
    target_length_seconds = models.PositiveSmallIntegerField(null=True, blank=True)
    duration = models.DecimalField(max_digits=9, decimal_places=3, null=True, blank=True)
    scheduled_for = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]



class TrafficSource(UUIDModel):
    """A JSON API the traffic report is written from."""
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE, related_name="traffic_sources")
    name = models.CharField(max_length=120)
    url = models.URLField(max_length=500)
    enabled = models.BooleanField(default=True)
    last_fetched_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)

    class Meta:
        ordering = ["created_at"]


class TrafficSettings(UUIDModel):
    """How traffic reports are written, voiced and scheduled."""
    station = models.OneToOneField("stations.Station", on_delete=models.CASCADE, related_name="traffic_settings")
    prompt = models.TextField(blank=True, help_text="Extra instructions for the script writer.")
    target_length_seconds = models.PositiveSmallIntegerField(default=30)
    intro_text = models.TextField(blank=True, default="Time for a look at the roads on {station}.")
    outro_text = models.TextField(blank=True, default="That's your {station} traffic update. Drive safe!")
    # Blank voice: the main DJ reads the traffic. A different voice is a
    # separate traffic reporter with its own name.
    reporter_voice_id = models.CharField(max_length=120, blank=True)
    reporter_name = models.CharField(max_length=100, blank=True)
    # The presenter profile resolved from the two fields above.
    presenter = models.ForeignKey("presenters.PresenterProfile", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    # Off by default: the report itself replaces the jingle between songs.
    jingle_after = models.BooleanField(default=False)

    # Scheduled reports (station timezone). "times": at these minutes past
    # each hour; "interval": every N minutes from the start time.
    schedule_enabled = models.BooleanField(default=False)
    schedule_mode = models.CharField(max_length=10, default="times", choices=[("times", "times"), ("interval", "interval")])
    schedule_minutes = models.CharField(max_length=100, default="15,45")
    schedule_interval_minutes = models.PositiveSmallIntegerField(default=30)
    schedule_start_time = models.TimeField(default=datetime.time(6, 0))
    schedule_end_time = models.TimeField(default=datetime.time(22, 0))
    schedule_days = models.CharField(max_length=7, default="0123456")  # Monday = 0
    # The last scheduled time handled (made or attempted), never repeated.
    last_scheduled_slot = models.DateTimeField(null=True, blank=True)
    # None: rotate through the station's enabled jingles.
    jingle_asset = models.ForeignKey("production.AudioAsset", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    # Music bed under the report (see playout.transitions.BedSettings).
    bed_enabled = models.BooleanField(default=False)
    bed_asset = models.ForeignKey("production.AudioAsset", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    bed_start_offset_seconds = models.DecimalField(max_digits=5, decimal_places=2, default=0)  # after Song A ends (negative: overlap)
    bed_lead_seconds = models.DecimalField(max_digits=5, decimal_places=2, default=2)           # bed alone before the voice
    bed_lead_volume = models.DecimalField(max_digits=4, decimal_places=2, default=1)
    bed_under_voice_volume = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("0.35"))
    bed_fade_out_seconds = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("1.5"))
    bed_intro_volume = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("0.6"))   # Song B intro under the voice
