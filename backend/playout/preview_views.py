"""POST /api/preview/ {"kind": "link"|"shoutout"|"traffic", "id": ...}
-> a rendered mix preview (see playout/preview.py)."""

from django.shortcuts import get_object_or_404
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from scheduling.models import ScheduledQueueItem

from .preview import PreviewError, render

ACTIVE = ("playing", "committed", "prepared", "planned")


def songs_around(station, item):
    """(Song A, Song B) on each side of a queued overlay."""
    before = (ScheduledQueueItem.objects.filter(station=station, item_type="track", track__isnull=False, position__lt=item.position)
              .exclude(status__in=("cancelled", "failed", "skipped")).select_related("track").order_by("-position").first())
    after = (ScheduledQueueItem.objects.filter(station=station, item_type="track", track__isnull=False, position__gt=item.position,
                                               status__in=ACTIVE).select_related("track").order_by("position").first())
    return (before.track if before else None), (after.track if after else None)


def next_songs(station):
    """The song on air and the next song (or the first two queued)."""
    songs = list(ScheduledQueueItem.objects.filter(station=station, item_type="track", track__isnull=False, status__in=ACTIVE)
                 .select_related("track").order_by("position")[:2])
    return (songs[0].track if songs else None), (songs[1].track if len(songs) > 1 else None)


def _pair(station, queue_item):
    if queue_item is not None and queue_item.status in ACTIVE:
        a, b = songs_around(station, queue_item)
        if a and b:
            return a, b, "around its place in the queue"
    a, b = next_songs(station)
    return a, b, "between the song on air and the next song"


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mix_preview(request):
    from core.views import default_station
    station = default_station()
    kind, pk = request.data.get("kind"), request.data.get("id")
    if kind == "link":
        from presenters.models import PresenterLink
        link = get_object_or_404(PresenterLink, station=station, pk=pk)
        voice, item_type = link.voice, "presenter"
        if link.previous_track and link.next_track:
            a, b, where = link.previous_track, link.next_track, "between the two songs it was written for"
        else:
            a, b, where = _pair(station, link.queue_item)
    elif kind == "shoutout":
        from shoutouts.models import Shoutout
        shoutout = get_object_or_404(Shoutout, station=station, pk=pk)
        voice, item_type = shoutout.voice, "presenter"
        a, b, where = _pair(station, shoutout.queue_item)
    elif kind == "traffic":
        from traffic.models import TrafficReport
        report = get_object_or_404(TrafficReport, station=station, pk=pk)
        voice, item_type = report.reporter_voice, "traffic"
        queued = ScheduledQueueItem.objects.filter(traffic_report=report).order_by("-created_at").first()
        a, b, where = _pair(station, queued)
    else:
        return Response({"detail": "kind must be link, shoutout or traffic."}, status=400)
    if voice is None or not voice.file:
        return Response({"detail": "Make the audio first: there is nothing to preview yet."}, status=400)
    try:
        result = render(station, a, b, voice.file.name, voice.duration, item_type)
    except PreviewError as exc:
        return Response({"detail": str(exc)}, status=502 if "render" in str(exc) else 400)
    return Response({**result, "where": where})
