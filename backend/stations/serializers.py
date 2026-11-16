from decimal import Decimal

from rest_framework import serializers

from production.models import AudioAsset
from .models import StationSettings

GAIN = dict(max_digits=4, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("2"))
FADE = dict(max_digits=5, decimal_places=3, min_value=Decimal("0"), max_value=Decimal("5"))


class MixingSettingsSerializer(serializers.Serializer):
    """Cue-aware jingle transition mixing. Gains are linear amplitude factors."""

    jingle_volume = serializers.DecimalField(**GAIN)
    song_a_normal_volume = serializers.DecimalField(**GAIN)
    song_a_under_jingle_volume = serializers.DecimalField(**GAIN)
    song_b_under_jingle_volume = serializers.DecimalField(**GAIN)
    song_b_normal_volume = serializers.DecimalField(**GAIN)
    song_a_duck_fade_seconds = serializers.DecimalField(**FADE)
    song_b_rise_seconds = serializers.DecimalField(**FADE)
    jingle_fade_in_seconds = serializers.DecimalField(**{**FADE, "max_value": Decimal("2")})
    jingle_fade_out_seconds = serializers.DecimalField(**{**FADE, "max_value": Decimal("2")})
    instrumental_intro_seconds = serializers.DecimalField(max_digits=6, decimal_places=3, min_value=Decimal("0"), max_value=Decimal("60"))
    transition_max_window_seconds = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal("2"), max_value=Decimal("60"))

    def validate(self, data):
        current = self.parent.instance if self.parent is not None else None
        def value(name):
            return data.get(name, getattr(current, name, None))
        for under, normal in (("song_a_under_jingle_volume", "song_a_normal_volume"),
                              ("song_b_under_jingle_volume", "song_b_normal_volume")):
            if value(under) is not None and value(normal) is not None and value(under) > value(normal):
                raise serializers.ValidationError({under: "The level under the jingle cannot be louder than the normal level."})
        return data


class StationSettingsSerializer(serializers.ModelSerializer):
    enabled_jingle_count = serializers.SerializerMethodField()
    mixing = MixingSettingsSerializer(source="*", required=False)

    class Meta:
        model = StationSettings
        fields = (
            "id",
            "auto_schedule_enabled",
            "target_queue_minutes",
            "prepared_queue_minutes",
            "song_repeat_hours",
            "artist_repeat_minutes",
            "jingle_interval_songs",
            "enabled_jingle_count",
            "mixing",
            "announce_jingles",
            "announce_traffic",
            "announce_shoutouts",
            "music_folder",
            "jingles_folder",
            "beds_folder",
            "adverts_folder",
            "nonrotation_jingles_folder",
        )
        read_only_fields = ("id", "enabled_jingle_count")

    FOLDERS = ("music_folder", "jingles_folder", "beds_folder", "adverts_folder", "nonrotation_jingles_folder")

    def validate(self, data):
        data = super().validate(data)
        names = {"music_folder": "Music", "jingles_folder": "Jingles", "beds_folder": "Beds", "adverts_folder": "Adverts",
                 "nonrotation_jingles_folder": "Non-rotation jingles"}
        for key in self.FOLDERS:
            if key in data:
                data[key] = (data[key] or "").strip().strip("/")
                if not data[key] and key != "music_folder":
                    raise serializers.ValidationError({key: f"Choose the {names[key]} folder."})
        chosen = {key: data.get(key, getattr(self.instance, key, "")) for key in self.FOLDERS}
        chosen = {k: (v or "").strip().strip("/").lower() for k, v in chosen.items()}
        keys = [k for k in self.FOLDERS if chosen[k]]
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                fa, fb = chosen[a], chosen[b]
                if fa == fb or fa.startswith(fb + "/") or fb.startswith(fa + "/"):
                    raise serializers.ValidationError({b: f"{names[b]} and {names[a]} must be different folders, not one inside the other."})
        return data

    def validate_jingle_interval_songs(self, value):
        if value > 20:
            raise serializers.ValidationError("Choose a jingle interval between 0 and 20 songs.")
        return value

    def get_enabled_jingle_count(self, obj):
        return AudioAsset.objects.filter(station=obj.station, asset_type="jingle", enabled=True).count()
