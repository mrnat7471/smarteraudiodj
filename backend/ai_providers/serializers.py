from rest_framework import serializers
from .models import AIProviderConfiguration

class ProviderSerializer(serializers.ModelSerializer):
    configured=serializers.BooleanField(read_only=True)
    api_key=serializers.CharField(write_only=True,required=False,allow_blank=False)
    class Meta:
        model=AIProviderConfiguration
        fields=("id","kind","enabled","model","settings","configured","api_key","last_error","updated_at")
        read_only_fields=("id","configured","last_error","updated_at")
    def update(self,instance,validated_data):
        from .services import encrypt_secret
        key=validated_data.pop("api_key",None)
        # API keys never contain whitespace; drop any pasted line breaks.
        if key: key="".join(key.split())
        if key: instance.encrypted_api_key=encrypt_secret(key); instance.last_error=""
        if "settings" in validated_data:
            new_settings={**(instance.settings or {}),**(validated_data["settings"] or {})}
            # Credit left counts down from the moment the balance was entered.
            if str(new_settings.get("balance_usd","")) != str((instance.settings or {}).get("balance_usd","")):
                from django.utils import timezone
                new_settings["balance_set_at"]=timezone.now().isoformat() if new_settings.get("balance_usd") not in (None,"") else None
            validated_data["settings"]=new_settings
        return super().update(instance,validated_data)

