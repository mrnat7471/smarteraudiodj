from django.contrib import admin
from .models import PresenterProfile, GeneratedScript, GeneratedVoiceAsset
admin.site.register([PresenterProfile, GeneratedScript, GeneratedVoiceAsset])

