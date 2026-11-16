from rest_framework import serializers
from music.serializers import TrackSerializer
from .models import ScheduledQueueItem
class QueueItemSerializer(serializers.ModelSerializer):
    track_detail = TrackSerializer(source="track", read_only=True)
    playback_started_at = serializers.SerializerMethodField()

    def get_playback_started_at(self, obj):
        if obj.status != "playing":
            return None
        event = obj.playbackevent_set.filter(event="started").order_by("-occurred_at").first()
        return event.occurred_at if event else None

    class Meta:
        model = ScheduledQueueItem
        fields = "__all__"
        read_only_fields = ("id", "status", "playout_payload", "error", "created_at", "updated_at")
