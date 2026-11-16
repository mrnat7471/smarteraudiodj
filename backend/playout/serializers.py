from decimal import Decimal
from rest_framework import serializers
from .models import PlaybackEvent
class PlaybackEventSerializer(serializers.ModelSerializer):
    artist = serializers.CharField(source="track.artist", read_only=True)
    title = serializers.CharField(source="track.title", read_only=True)
    class Meta: model = PlaybackEvent; fields = "__all__"



class MixingOverrideSerializer(serializers.Serializer):
    jingle_volume = serializers.DecimalField(max_digits=4, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("2"), required=False)
    song_a_normal_volume = serializers.DecimalField(max_digits=4, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("2"), required=False)
    song_a_under_jingle_volume = serializers.DecimalField(max_digits=4, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("2"), required=False)
    song_b_under_jingle_volume = serializers.DecimalField(max_digits=4, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("2"), required=False)
    song_b_normal_volume = serializers.DecimalField(max_digits=4, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("2"), required=False)
    song_a_duck_fade_seconds = serializers.DecimalField(max_digits=5, decimal_places=3, min_value=Decimal("0"), max_value=Decimal("5"), required=False)
    song_b_rise_seconds = serializers.DecimalField(max_digits=5, decimal_places=3, min_value=Decimal("0"), max_value=Decimal("5"), required=False)
    jingle_fade_in_seconds = serializers.DecimalField(max_digits=5, decimal_places=3, min_value=Decimal("0"), max_value=Decimal("2"), required=False)
    jingle_fade_out_seconds = serializers.DecimalField(max_digits=5, decimal_places=3, min_value=Decimal("0"), max_value=Decimal("2"), required=False)


class TransitionScheduleRequestSerializer(serializers.Serializer):
    song_a_outro = serializers.DecimalField(max_digits=10, decimal_places=3, min_value=Decimal("0"), required=False)
    song_b_intro = serializers.DecimalField(max_digits=10, decimal_places=3, min_value=Decimal("0"), required=False)
    jingle_duration = serializers.DecimalField(max_digits=10, decimal_places=3, required=False)
    song_a = serializers.UUIDField(required=False, allow_null=True)
    song_b = serializers.UUIDField(required=False, allow_null=True)
    jingle = serializers.UUIDField(required=False)
    mixing = MixingOverrideSerializer(required=False)

    def validate(self, data):
        if "jingle" not in data and "jingle_duration" not in data:
            raise serializers.ValidationError("Provide jingle (asset id) or jingle_duration.")
        if "jingle_duration" in data and data["jingle_duration"] <= 0:
            raise serializers.ValidationError("jingle_duration must be greater than zero.")
        by_track = "song_a" in data or "song_b" in data
        by_value = "song_a_outro" in data and "song_b_intro" in data
        if not by_track and not by_value:
            raise serializers.ValidationError("Provide song_a_outro and song_b_intro, or song_a/song_b track ids.")
        return data
