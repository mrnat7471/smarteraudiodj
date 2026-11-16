from rest_framework import serializers

from .models import Shoutout, ShoutoutSettings
from .services import MAX_BATCH, MAX_LENGTH_SECONDS, MIN_LENGTH_SECONDS


class ShoutoutSerializer(serializers.ModelSerializer):
    name = serializers.CharField(max_length=60)
    message = serializers.CharField(max_length=500)
    script_text = serializers.SerializerMethodField()
    presenter = serializers.SerializerMethodField()
    audio_url = serializers.SerializerMethodField()
    duration = serializers.DecimalField(source="voice.duration", max_digits=9, decimal_places=3, read_only=True, default=None)
    voice_provider = serializers.CharField(source="voice.provider", read_only=True, default=None)
    credits_estimate = serializers.SerializerMethodField()
    queue_position = serializers.IntegerField(source="queue_item.position", read_only=True, default=None)
    queue_status = serializers.CharField(source="queue_item.status", read_only=True, default=None)
    batch_names = serializers.SerializerMethodField()

    def get_batch_names(self, obj):
        """Everyone in the same combined link (oldest first)."""
        if not obj.batch:
            return None
        return list(Shoutout.objects.filter(batch=obj.batch).order_by("created_at").values_list("name", flat=True))

    class Meta:
        model = Shoutout
        fields = ("id", "created_at", "name", "message", "status", "moderation", "provider", "error", "script_text",
                  "presenter", "audio_url", "duration", "voice_provider", "credits_estimate", "queue_position", "queue_status",
                  "batch", "batch_names")
        read_only_fields = ("id", "created_at", "status", "moderation", "provider", "error")

    def validate_name(self, value):
        if not value.strip():
            raise serializers.ValidationError("Enter the listener's name.")
        return value.strip()

    def validate_message(self, value):
        if not value.strip():
            raise serializers.ValidationError("Enter the listener's message.")
        return value.strip()

    def get_script_text(self, obj):
        return (obj.script.edited_text or obj.script.text) if obj.script_id else None

    def get_presenter(self, obj):
        return obj.script.presenter.name if obj.script_id else None

    def get_audio_url(self, obj):
        return obj.voice.file.url if obj.voice_id else None

    def get_credits_estimate(self, obj):
        from ai_providers.services import elevenlabs_model, estimate_credits
        text = self.get_script_text(obj)
        if not text:
            return None
        model = (obj.voice.model if obj.voice_id and obj.voice.model else None) or elevenlabs_model(obj.station)
        return {"credits": estimate_credits(text, model), "characters": len(text), "model": model,
                "charged": obj.voice.credits_used if obj.voice_id and obj.voice.credits_source == "header" else None}


class ShoutoutSettingsSerializer(serializers.ModelSerializer):
    target_length_seconds = serializers.IntegerField(min_value=MIN_LENGTH_SECONDS, max_value=MAX_LENGTH_SECONDS)
    prompt = serializers.CharField(allow_blank=True, max_length=4000, required=False)

    batch_size = serializers.IntegerField(min_value=1, max_value=MAX_BATCH, required=False)
    max_wait_minutes = serializers.IntegerField(min_value=0, max_value=240, required=False)
    waiting = serializers.SerializerMethodField()
    send_by = serializers.SerializerMethodField()

    def get_waiting(self, obj):
        return Shoutout.objects.filter(station=obj.station, status="waiting").count()

    def get_send_by(self, obj):
        """When the waiting shoutouts go anyway (oldest + max wait), if they do."""
        from datetime import timedelta
        oldest = Shoutout.objects.filter(station=obj.station, status="waiting").order_by("created_at").first()
        if oldest is None or not obj.max_wait_minutes:
            return None
        return oldest.created_at + timedelta(minutes=obj.max_wait_minutes)

    class Meta:
        model = ShoutoutSettings
        fields = ("target_length_seconds", "prompt", "auto_enabled", "batch_size", "max_wait_minutes", "waiting", "send_by")
