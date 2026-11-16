from uuid import UUID

from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from production.models import AudioAsset
from scheduling.models import ScheduledQueueItem

from . import services
from .models import AdBreak, AdvertSettings


def _station():
    from core.views import default_station
    return default_station()


class AdvertSettingsSerializer(serializers.ModelSerializer):
    schedule_interval_minutes = serializers.IntegerField(min_value=5, max_value=240, required=False)
    schedule_days = serializers.RegexField(r"^[0-6]{0,7}$", required=False, allow_blank=True)
    # From the Jingles or Beds folder: break stingers kept in Beds stay out of the jingle rotation.
    opening_jingle = serializers.PrimaryKeyRelatedField(queryset=AudioAsset.objects.filter(asset_type__in=services.BREAK_JINGLE_TYPES), allow_null=True, required=False)
    closing_jingle = serializers.PrimaryKeyRelatedField(queryset=AudioAsset.objects.filter(asset_type__in=services.BREAK_JINGLE_TYPES), allow_null=True, required=False)

    class Meta:
        model = AdvertSettings
        fields = ("schedule_enabled", "schedule_mode", "schedule_minutes", "schedule_interval_minutes", "schedule_start_time",
                  "schedule_end_time", "schedule_days", "opening_jingle", "closing_jingle", "announce")

    def to_internal_value(self, data):
        # Only the active mode's field is meaningful.
        if hasattr(data, "get") and data.get("schedule_mode") == "times":
            data = {k: v for k, v in data.items() if k != "schedule_interval_minutes"}
        if hasattr(data, "get") and data.get("schedule_mode") == "interval":
            data = {k: v for k, v in data.items() if k != "schedule_minutes"}
        return super().to_internal_value(data)

    def validate_schedule_minutes(self, value):
        from traffic.schedule import parse_minutes
        minutes = parse_minutes(value)
        if not minutes:
            raise serializers.ValidationError("Enter minutes past the hour between 0 and 59, e.g. 0, 20, 40.")
        return ",".join(str(m) for m in minutes)

    def validate(self, data):
        station = self.instance.station
        for key in ("opening_jingle", "closing_jingle"):
            asset = data.get(key)
            if asset is not None and asset.station_id != station.id:
                raise serializers.ValidationError({key: "Choose a jingle from this station."})
        return data


def _summary(station):
    settings = services.settings_for(station)
    ads = services.adverts(station)
    jingles = AudioAsset.objects.filter(station=station, asset_type__in=services.BREAK_JINGLE_TYPES, enabled=True).order_by("asset_type", "name")
    breaks = AdBreak.objects.filter(station=station)[:15]
    statuses = dict(ScheduledQueueItem.objects.filter(id__in=[i for b in breaks for i in b.queue_items]).values_list("id", "status"))
    def break_status(b):
        if b.status != "queued":
            return b.status
        states = [statuses.get(UUID(i)) for i in b.queue_items]
        if all(s == "played" for s in states):
            return "played"
        if any(s in ("playing", "played") for s in states):
            return "on air"
        if any(s is None for s in states):
            return "removed"
        return "queued"
    return {
        **AdvertSettingsSerializer(settings).data,
        "adverts": [{"id": str(a.id), "name": a.name, "duration": float(a.duration), "path": a.azuracast_path} for a in ads],
        "break_seconds": float(sum(a.duration for a in ads)),
        "next_order": [a.name for a in services.play_order(station, settings)],
        "jingle_choices": [{"id": str(j.id), "name": j.name, "duration": float(j.duration),
                            "folder": {"traffic_bed": "Beds", "jingle_nonrotation": "Non-rotation jingles"}.get(j.asset_type, "Jingles")}
                           for j in jingles],
        "next_break": services.describe_next(station),
        "breaks": [{"id": str(b.id), "created_at": b.created_at, "scheduled_for": b.scheduled_for, "automatic": b.automatic,
                    "status": break_status(b), "adverts": b.adverts, "before_song": b.before_song, "error": b.error} for b in breaks],
    }


@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def advert_settings(request):
    station = _station()
    if request.method == "PATCH":
        serializer = AdvertSettingsSerializer(services.settings_for(station), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
    return Response(_summary(station))


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def break_now(request):
    station = _station()
    try:
        ad_break = services.make_now(station)
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=409)
    return Response({"id": str(ad_break.id), "before_song": ad_break.before_song, "adverts": ad_break.adverts}, status=201)


@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def break_delete(request, pk):
    ad_break = get_object_or_404(AdBreak, station=_station(), pk=pk)
    try:
        services.remove_break(ad_break)
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=409)
    return Response(status=204)
