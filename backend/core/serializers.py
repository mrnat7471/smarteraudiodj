from rest_framework import serializers
from .models import SystemEvent
class SystemEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = SystemEvent
        fields = "__all__"
        read_only_fields = ("id", "created_at", "updated_at")

