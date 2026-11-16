from rest_framework import serializers
from .models import Track, TrackCuePoints, TrackAudioAnalysis, MusicFact

class CueSerializer(serializers.ModelSerializer):
    class Meta:
        model = TrackCuePoints
        exclude = ("track",)
        read_only_fields = ("id", "created_at", "updated_at", "manually_verified")
    def validate(self, data):
        values = {**{k: getattr(self.instance, k, 0) for k in ("cue_in", "vocal_start", "outro_start", "cue_out")}, **data}
        if not (values["cue_in"] <= values["vocal_start"] <= values["cue_out"] and values["cue_in"] <= values["outro_start"] <= values["cue_out"]):
            raise serializers.ValidationError("Cue in, vocal/outro points and cue out must fall in the playable range.")
        if self.instance and values["cue_out"] > self.instance.track.duration: raise serializers.ValidationError("Cue out exceeds track duration.")
        if values["cue_out"] <= values["cue_in"]: raise serializers.ValidationError("Cue out must be after cue in.")
        return data
    def update(self, instance, validated_data):
        validated_data["manually_verified"] = True
        instance = super().update(instance, validated_data)
        # AzuraCast is the library of record: keep its cue fields equal.
        from .azuracast import AzuraCastError, configured, push_cues
        if configured() and instance.track.azuracast_media_id:
            try:
                push_cues(instance.track)
            except AzuraCastError as exc:
                from core.models import SystemEvent
                SystemEvent.objects.create(station=instance.track.station, category="azuracast", level="warning",
                                           message=f"Cue points for {instance.track} were saved here but not in AzuraCast: {exc}")
        return instance

class AnalysisSerializer(serializers.ModelSerializer):
    class Meta: model = TrackAudioAnalysis; exclude = ("track",)

class TrackSerializer(serializers.ModelSerializer):
    cue_points = CueSerializer(read_only=True)
    analysis = AnalysisSerializer(read_only=True)
    file_url = serializers.SerializerMethodField()
    class Meta:
        model = Track
        fields = ("id", "artist", "title", "album", "genre", "duration", "sample_rate", "bitrate", "channels", "enabled", "original_filename", "last_played", "play_count", "file_url", "cue_points", "analysis", "created_at", "azuracast_media_id", "azuracast_path", "azuracast_playlists")
        read_only_fields = ("duration", "sample_rate", "bitrate", "channels", "original_filename", "last_played", "play_count")
    def get_file_url(self, obj):
        request = self.context.get("request")
        url = f"/api/music/tracks/{obj.id}/audio/"
        return request.build_absolute_uri(url) if request else url

class MusicFactSerializer(serializers.ModelSerializer):
    class Meta: model = MusicFact; fields = "__all__"
