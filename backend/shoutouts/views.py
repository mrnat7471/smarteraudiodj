from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ai_providers.services import SpeechError
from scheduling.serializers import QueueItemSerializer
from stations.models import Station
from . import services
from .models import Shoutout
from .serializers import ShoutoutSerializer, ShoutoutSettingsSerializer


def station():
    return Station.objects.filter(active=True).first()


class ShoutoutViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                      mixins.DestroyModelMixin, viewsets.GenericViewSet):
    """POST {name, message}: moderated first, then scripted by ChatGPT."""
    serializer_class = ShoutoutSerializer
    permission_classes = (IsAuthenticated,)
    lookup_value_regex = "[0-9a-f-]{36}"

    def get_queryset(self):
        return Shoutout.objects.filter(station=station()).select_related("script__presenter", "voice", "queue_item")[:50] \
            if self.action == "list" else Shoutout.objects.filter(station=station())

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        shoutout = services.submit(station(), serializer.validated_data["name"], serializer.validated_data["message"])
        if shoutout.status == "waiting":
            from .tasks import process_shoutouts
            process_shoutouts.delay()  # the batch may be complete now
        return Response(ShoutoutSerializer(shoutout).data, status=status.HTTP_201_CREATED)

    def destroy(self, request, *args, **kwargs):
        shoutout = self.get_object()
        if shoutout.queue_item_id and shoutout.queue_item.status not in ("prepared", "planned", "played", "skipped", "failed"):
            return Response({"detail": "This shoutout is already reserved by the playout engine."}, status=409)
        # Shoutouts voiced together in one link are removed together.
        group = Shoutout.objects.filter(batch=shoutout.batch) if shoutout.batch else Shoutout.objects.filter(pk=shoutout.pk)
        if shoutout.queue_item_id and shoutout.queue_item.status in ("prepared", "planned"):
            shoutout.queue_item.delete()
        group.delete()
        return Response(status=204)

    @action(detail=False, methods=["post"], url_path="send-now")
    def send_now(self, request):
        """Write, voice and queue the waiting shoutouts now, without waiting for a full batch."""
        if not services.waiting(station()):
            return Response({"detail": "No shoutouts are waiting."}, status=409)
        group = services.process_batch(station(), force=True)
        if not group:
            error = Shoutout.objects.filter(station=station(), status="waiting").values_list("error", flat=True).first()
            return Response({"detail": error or "The shoutouts could not be made."}, status=502)
        return Response({"queued": ShoutoutSerializer(group, many=True).data})

    @action(detail=True, methods=["post"])
    def retry(self, request, pk=None):
        shoutout = self.get_object()
        if shoutout.status not in ("failed", "waiting"):
            return Response({"detail": "Only a failed or waiting shoutout can be retried."}, status=409)
        if services.settings_for(shoutout.station).auto_enabled:
            if shoutout.status == "waiting":
                return Response({"detail": "This shoutout is waiting for its batch; use Send now to make it straight away."}, status=409)
            return Response(ShoutoutSerializer(services.moderate_for_batch(shoutout)).data)
        return Response(ShoutoutSerializer(services.check_and_write(shoutout)).data)  # manual mode: write it on its own

    @action(detail=True, methods=["post"])
    def voice(self, request, pk=None):
        try:
            shoutout = services.voice(self.get_object(), request.data.get("script_text"))
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=409)
        except SpeechError as exc:
            return Response({"detail": str(exc)}, status=502)
        return Response(ShoutoutSerializer(shoutout).data)

    @action(detail=True, methods=["post"])
    def queue(self, request, pk=None):
        try:
            shoutout, created = services.queue(self.get_object())
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=409)
        return Response({"shoutout": ShoutoutSerializer(shoutout).data, "queued": QueueItemSerializer(created, many=True).data})


@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def shoutout_settings(request):
    settings = services.settings_for(station())
    if request.method == "PATCH":
        serializer = ShoutoutSettingsSerializer(settings, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
    return Response(ShoutoutSettingsSerializer(settings).data)
