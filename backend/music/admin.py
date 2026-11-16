from django.contrib import admin
from .models import Track, TrackCuePoints, TrackAudioAnalysis, Playlist, MusicFact
admin.site.register([Track, TrackCuePoints, TrackAudioAnalysis, Playlist, MusicFact])

