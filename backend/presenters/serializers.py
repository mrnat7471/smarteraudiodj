from rest_framework import serializers
from .models import PresenterProfile, GeneratedScript, GeneratedVoiceAsset
class PresenterSerializer(serializers.ModelSerializer):
    class Meta: model = PresenterProfile; fields = "__all__"
class ScriptSerializer(serializers.ModelSerializer):
    class Meta: model = GeneratedScript; fields = "__all__"
class VoiceSerializer(serializers.ModelSerializer):
    class Meta: model = GeneratedVoiceAsset; fields = "__all__"

