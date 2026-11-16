from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from music.models import Track
from stations.models import Station
from .links import (MAX_LENGTH_SECONDS, MIN_LENGTH_SECONDS, LinkError, _pairs, links_in_last_hour, make_link,
                    settings_for, word_budget, write_script)
from .models import LinkSettings, PresenterLink


def station():
    return Station.objects.filter(active=True).first()


class LinkSettingsSerializer(serializers.ModelSerializer):
    every_n_songs = serializers.IntegerField(min_value=1, max_value=20)
    max_per_hour = serializers.IntegerField(min_value=1, max_value=30)
    target_length_seconds = serializers.IntegerField(min_value=MIN_LENGTH_SECONDS, max_value=MAX_LENGTH_SECONDS)
    context = serializers.CharField(allow_blank=True, max_length=4000, required=False)

    class Meta:
        model = LinkSettings
        fields = ("enabled", "every_n_songs", "max_per_hour", "target_length_seconds", "context")


class LinkSerializer(serializers.ModelSerializer):
    previous = serializers.SerializerMethodField()
    next = serializers.SerializerMethodField()
    text = serializers.SerializerMethodField()
    audio_url = serializers.SerializerMethodField()
    duration = serializers.DecimalField(source="voice.duration", max_digits=9, decimal_places=3, read_only=True, default=None)
    voice_provider = serializers.CharField(source="voice.provider", read_only=True, default=None)
    credits = serializers.SerializerMethodField()
    queue_position = serializers.IntegerField(source="queue_item.position", read_only=True, default=None)

    class Meta:
        model = PresenterLink
        fields = ("id", "created_at", "status", "automatic", "error", "previous", "next", "text", "audio_url", "duration",
                  "voice_provider", "credits", "queue_position")

    def get_previous(self, obj):
        t = obj.previous_track
        return f"{t.artist} - {t.title}" if t else None

    def get_next(self, obj):
        t = obj.next_track
        return f"{t.artist} - {t.title}" if t else None

    def get_text(self, obj):
        return obj.script.text if obj.script_id else None

    def get_audio_url(self, obj):
        return obj.voice.file.url if obj.voice_id else None

    def get_credits(self, obj):
        from ai_providers.services import elevenlabs_model, estimate_credits
        text = self.get_text(obj)
        return estimate_credits(text, elevenlabs_model(obj.station)) if text else None


def _next_pair(st, after_first=False):
    pairs = [(p, n) for p, n, between in _pairs(st)
             if n.status in ("prepared", "planned") and not any(i.item_type in ("traffic", "presenter") for i in between)]
    return pairs[1] if after_first and len(pairs) > 1 else (pairs[0] if pairs else (None, None))


@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def link_settings(request):
    st = station()
    settings = settings_for(st)
    if request.method == "PATCH":
        serializer = LinkSettingsSerializer(settings, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
    from ai_providers.services import elevenlabs_configured
    data = LinkSettingsSerializer(settings).data
    data.update({"word_budget": word_budget(settings), "links_last_hour": links_in_last_hour(st),
                 "elevenlabs_configured": elevenlabs_configured(st)})
    return Response(data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def link_list(request):
    links = PresenterLink.objects.filter(station=station()).select_related(
        "previous_track", "next_track", "script", "voice", "queue_item")[:30]
    return Response(LinkSerializer(links, many=True).data)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def link_test(request):
    """Text only: write a link for the next pair (or two chosen songs) with the
    settings in the form, saved or not. Nothing is voiced or queued."""
    st = station()
    settings = settings_for(st)
    overrides = LinkSettingsSerializer(settings, data=request.data.get("settings") or {}, partial=True)
    overrides.is_valid(raise_exception=True)
    for key, value in overrides.validated_data.items():
        setattr(settings, key, value)  # in memory only
    if request.data.get("next"):
        previous = Track.objects.filter(station=st, id=request.data.get("previous")).first()
        upcoming = Track.objects.filter(station=st, id=request.data["next"]).first()
    else:
        previous, nxt = _next_pair(st)
        upcoming = nxt.track if nxt else None
    if upcoming is None:
        return Response({"detail": "There is no upcoming song to introduce."}, status=409)
    try:
        text, provider, presenter, context = write_script(st, previous, upcoming, settings)
    except LinkError as exc:
        return Response({"detail": str(exc)}, status=409)
    from ai_providers.services import elevenlabs_model, estimate_credits
    words = len(text.split())
    return Response({"text": text, "presenter": presenter.name, "previous": str(previous) if previous else None, "next": str(upcoming),
                     "word_count": words, "estimated_seconds": round(words / 2.5, 1), "word_budget": word_budget(settings),
                     "credits_estimate": estimate_credits(text, elevenlabs_model(st)), "instructions": context["instructions"]})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def link_make_now(request):
    """Write, voice and queue a link for the next open transition now
    (ignores the every-N-songs rule and the hourly limit)."""
    st = station()
    previous, nxt = _next_pair(st, after_first=False)
    if nxt is None:
        return Response({"detail": "There is no open transition to put a link in."}, status=409)
    link = make_link(st, previous, nxt, automatic=False)
    status = 201 if link.status == "queued" else 502
    return Response(LinkSerializer(link).data, status=status)


@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def link_delete(request, pk):
    link = PresenterLink.objects.filter(station=station(), id=pk).select_related("queue_item").first()
    if link is None:
        return Response(status=404)
    if link.queue_item_id and link.queue_item.status in ("committed", "playing"):
        return Response({"detail": "This link is already reserved by the engine."}, status=409)
    if link.queue_item_id and link.queue_item.status in ("prepared", "planned"):
        link.queue_item.delete()
    link.delete()
    return Response(status=204)
