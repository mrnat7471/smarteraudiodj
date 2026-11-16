from decimal import Decimal

from django.utils import timezone
from rest_framework import serializers

from presenters.models import PresenterProfile
from production.models import AudioAsset
from .models import TrafficReport, TrafficSettings, TrafficSnapshot, TrafficSource
from .services import MAX_LENGTH_SECONDS, MIN_LENGTH_SECONDS, SourceError, validate_source_url


class TrafficSnapshotSerializer(serializers.ModelSerializer):
    age_seconds = serializers.SerializerMethodField()
    sources = serializers.SerializerMethodField()

    class Meta:
        model = TrafficSnapshot
        exclude = ("raw_data",)

    def get_age_seconds(self, obj):
        return int((timezone.now() - obj.retrieved_at).total_seconds())

    def get_sources(self, obj):
        return [{k: r.get(k) for k in ("name", "url", "ok", "error")} for r in obj.raw_data.get("sources", [])]


class TrafficReportSerializer(serializers.ModelSerializer):
    presenter = serializers.CharField(source="reporter.name", read_only=True)
    audio_url = serializers.SerializerMethodField()
    queue_status = serializers.SerializerMethodField()
    voice_provider = serializers.CharField(source="reporter_voice.provider", read_only=True, default=None)
    voice_id = serializers.CharField(source="reporter.voice_id", read_only=True)
    voice_characters = serializers.IntegerField(source="reporter_voice.characters", read_only=True, default=None)
    voice_credits = serializers.IntegerField(source="reporter_voice.credits_used", read_only=True, default=None)
    voice_credits_source = serializers.CharField(source="reporter_voice.credits_source", read_only=True, default=None)

    class Meta:
        model = TrafficReport
        fields = ("id", "created_at", "status", "provider", "presenter", "voice_provider", "voice_id", "voice_characters", "voice_credits", "voice_credits_source", "credits_estimate", "handover_text", "report_text", "return_text",
                  "target_length_seconds", "duration", "audio_url", "queue_status", "error")

    credits_estimate = serializers.SerializerMethodField()

    def get_credits_estimate(self, obj):
        """Estimated ElevenLabs credits for this report's text: characters x
        the model's rate (the model it was voiced with, else the current one)."""
        from ai_providers.services import elevenlabs_model, estimate_credits
        from presenters.services import sanitise_emotion_tags
        voice = obj.reporter_voice
        text = sanitise_emotion_tags(obj.script.text) if obj.script_id else " ".join(
            p for p in (obj.handover_text, obj.report_text, obj.return_text) if p)
        model = (voice.model if voice and voice.model else None) or elevenlabs_model(obj.station)
        characters = voice.characters if voice and voice.characters else len(text)
        return {"credits": estimate_credits("x" * characters, model), "characters": characters, "model": model}

    def get_audio_url(self, obj):
        return obj.reporter_voice.file.url if obj.reporter_voice_id else None

    def get_queue_status(self, obj):
        item = obj.scheduledqueueitem_set.order_by("-created_at").first()
        return {"status": item.status, "position": item.position} if item else None


class TrafficSourceSerializer(serializers.ModelSerializer):
    class Meta:
        model = TrafficSource
        fields = ("id", "name", "url", "enabled", "last_fetched_at", "last_error")
        read_only_fields = ("id", "last_fetched_at", "last_error")

    def validate_url(self, value):
        try:
            validate_source_url(value)
        except SourceError as exc:
            raise serializers.ValidationError(str(exc))
        return value


VOICE_ID = r"^[A-Za-z0-9]{10,40}$"


class TrafficSettingsSerializer(serializers.ModelSerializer):
    jingle_asset = serializers.PrimaryKeyRelatedField(queryset=AudioAsset.objects.filter(asset_type="jingle"), allow_null=True, required=False)
    target_length_seconds = serializers.IntegerField(min_value=MIN_LENGTH_SECONDS, max_value=MAX_LENGTH_SECONDS)
    prompt = serializers.CharField(allow_blank=True, max_length=4000, required=False)
    intro_text = serializers.CharField(allow_blank=True, max_length=500, required=False)
    outro_text = serializers.CharField(allow_blank=True, max_length=500, required=False)
    reporter_voice_id = serializers.RegexField(VOICE_ID, allow_blank=True, required=False,
                                               error_messages={"invalid": "That does not look like an ElevenLabs voice ID."})
    reporter_name = serializers.CharField(allow_blank=True, max_length=100, required=False)
    schedule_interval_minutes = serializers.IntegerField(min_value=10, max_value=240, required=False)
    bed_asset = serializers.PrimaryKeyRelatedField(queryset=AudioAsset.objects.filter(asset_type="traffic_bed", enabled=True),
                                                   allow_null=True, required=False)
    bed_start_offset_seconds = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal("-10"), max_value=Decimal("10"), required=False)
    bed_lead_seconds = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("15"), required=False)
    bed_lead_volume = serializers.DecimalField(max_digits=4, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("1"), required=False)
    bed_under_voice_volume = serializers.DecimalField(max_digits=4, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("1"), required=False)
    bed_fade_out_seconds = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("10"), required=False)
    bed_intro_volume = serializers.DecimalField(max_digits=4, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("1"), required=False)
    bed_choices = serializers.SerializerMethodField()
    schedule_days = serializers.RegexField(r"^[0-6]{0,7}$", required=False, allow_blank=True,
                                           error_messages={"invalid": "Days are 0 (Monday) to 6 (Sunday)."})
    next_scheduled = serializers.SerializerMethodField()
    main_dj = serializers.SerializerMethodField()
    reporter = serializers.SerializerMethodField()
    jingle_choices = serializers.SerializerMethodField()

    class Meta:
        model = TrafficSettings
        fields = ("prompt", "target_length_seconds", "intro_text", "outro_text", "reporter_voice_id", "reporter_name",
                  "jingle_after", "jingle_asset", "main_dj", "reporter", "jingle_choices",
                  "schedule_enabled", "schedule_mode", "schedule_minutes", "schedule_interval_minutes",
                  "schedule_start_time", "schedule_end_time", "schedule_days", "next_scheduled",
                  "bed_enabled", "bed_asset", "bed_start_offset_seconds", "bed_lead_seconds", "bed_lead_volume",
                  "bed_under_voice_volume", "bed_fade_out_seconds", "bed_intro_volume", "bed_choices")


    def get_bed_choices(self, obj):
        return [{"id": str(a.id), "name": a.name, "duration": float(a.duration), "path": a.azuracast_path}
                for a in AudioAsset.objects.filter(station=obj.station, asset_type="traffic_bed", enabled=True).order_by("name")]

    def to_internal_value(self, data):
        # The interval only applies in interval mode; ignore whatever the
        # hidden field sent otherwise.
        if hasattr(data, "get") and data.get("schedule_mode") == "times" and "schedule_interval_minutes" in data:
            data = {k: v for k, v in data.items() if k != "schedule_interval_minutes"}
        return super().to_internal_value(data)

    def validate_schedule_minutes(self, value):
        from .schedule import parse_minutes
        minutes = parse_minutes(value)
        if not minutes:
            raise serializers.ValidationError("Enter minutes past the hour between 0 and 59, e.g. 15, 45.")
        return ",".join(str(m) for m in minutes)

    def get_next_scheduled(self, obj):
        from .schedule import describe_next
        return describe_next(obj.station)

    def get_main_dj(self, obj):
        from .services import main_dj
        dj = main_dj(obj.station)
        return {"id": str(dj.id), "name": dj.name, "voice_id": dj.voice_id}

    def get_reporter(self, obj):
        """Who will actually read the traffic with the saved settings."""
        from .services import presenter_for
        p = presenter_for(obj.station, obj)
        return {"name": p.name, "voice_id": p.voice_id, "is_main_dj": p.pk == obj.station.settings.main_presenter_id}

    def get_jingle_choices(self, obj):
        return [{"id": str(a.id), "name": a.name, "duration": str(a.duration)}
                for a in AudioAsset.objects.filter(station=obj.station, asset_type="jingle", enabled=True).order_by("name")]

    def validate(self, data):
        from .services import main_dj
        station = self.instance.station
        asset = data.get("jingle_asset")
        if asset is not None and asset.station_id != station.id:
            raise serializers.ValidationError({"jingle_asset": "Choose one from this station."})
        enabled = data.get("bed_enabled", self.instance.bed_enabled)
        bed = data["bed_asset"] if "bed_asset" in data else self.instance.bed_asset
        if enabled and bed is None:
            raise serializers.ValidationError({"bed_asset": "Choose the bed to play under traffic reports."})
        if bed is not None and bed.station_id != station.id:
            raise serializers.ValidationError({"bed_asset": "Choose one from this station."})
        voice = data.get("reporter_voice_id", self.instance.reporter_voice_id).strip()
        name = data.get("reporter_name", self.instance.reporter_name).strip()
        dj = main_dj(station)
        if voice and voice != dj.voice_id:
            if not name:
                raise serializers.ValidationError({"reporter_name": "This voice is not the main DJ's. What should the traffic reporter be called?"})
            if name.lower() == dj.name.lower():
                raise serializers.ValidationError({"reporter_name": f"{dj.name} is the main DJ; give the traffic reporter a different name."})
        return data

    def update(self, instance, validated_data):
        from .services import apply_reporter
        instance = super().update(instance, validated_data)
        apply_reporter(instance.station, instance)
        return instance


class MainDJSerializer(serializers.Serializer):
    """The station's main DJ: which presenter, its name and ElevenLabs voice."""
    presenter = serializers.PrimaryKeyRelatedField(queryset=PresenterProfile.objects.all(), required=False)
    name = serializers.CharField(max_length=100, required=False)
    voice_id = serializers.RegexField(VOICE_ID, required=False, error_messages={"invalid": "That does not look like an ElevenLabs voice ID."})

    def validate(self, data):
        station = self.context["station"]
        presenter = data.get("presenter")
        if presenter is not None and presenter.station_id != station.id:
            raise serializers.ValidationError({"presenter": "Choose a presenter from this station."})
        target = presenter or station.settings.main_presenter
        name = data.get("name")
        if name and PresenterProfile.objects.filter(station=station, name=name).exclude(pk=target.pk if target else None).exists():
            raise serializers.ValidationError({"name": "Another presenter already has that name."})
        return data

    @staticmethod
    def describe(station):
        from .services import main_dj
        dj = main_dj(station)
        return {
            "presenter": str(dj.id), "name": dj.name, "voice_id": dj.voice_id,
            "choices": [{"id": str(p.id), "name": p.name, "role": p.role, "voice_id": p.voice_id}
                        for p in PresenterProfile.objects.filter(station=station, enabled=True).order_by("name")],
        }

    def save(self):
        from .services import main_dj
        station = self.context["station"]
        data = self.validated_data
        dj = data.get("presenter") or main_dj(station)
        station.settings.main_presenter = dj
        station.settings.save(update_fields=["main_presenter"])
        fields = []
        for attr in ("name", "voice_id"):
            if data.get(attr):
                setattr(dj, attr, data[attr].strip()); fields.append(attr)
        if dj.role != "dj":
            dj.role = "dj"; fields.append("role")
        if fields:
            dj.save(update_fields=fields + ["updated_at"])
        return dj
