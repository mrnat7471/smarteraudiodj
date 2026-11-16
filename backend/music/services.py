import hashlib, json, subprocess
from decimal import Decimal
from pathlib import Path
from django.core.exceptions import ValidationError
from django.db import transaction
from mutagen import File as MutagenFile
from .models import Track, TrackAudioAnalysis, TrackCuePoints

MAX_UPLOAD = 250 * 1024 * 1024

def _sha256(upload):
    h = hashlib.sha256()
    for chunk in upload.chunks(): h.update(chunk)
    upload.seek(0)
    return h.hexdigest()

def validate_audio(upload):
    if upload.size > MAX_UPLOAD: raise ValidationError("Audio files may not exceed 250 MB.")
    head = upload.read(12); upload.seek(0)
    if not (head.startswith(b"ID3") or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0)):
        raise ValidationError("Only a valid MP3 audio stream is accepted.")

@transaction.atomic
def create_track(station, upload):
    validate_audio(upload)
    checksum = _sha256(upload)
    if Track.objects.filter(station=station, checksum=checksum).exists():
        raise ValidationError("This audio file is already in the station library.")
    audio = MutagenFile(upload, easy=True)
    if not audio or not getattr(audio, "info", None): raise ValidationError("MP3 metadata could not be read.")
    def tag(name, fallback=""):
        value = audio.get(name, [fallback]); return str(value[0])[:200] if value else fallback
    track = Track.objects.create(station=station, file=upload, original_filename=Path(upload.name).name,
        checksum=checksum, artist=tag("artist", "Unknown Artist"), title=tag("title", Path(upload.name).stem),
        album=tag("album"), genre=tag("genre", "")[:100], duration=Decimal(str(round(audio.info.length, 3))),
        sample_rate=getattr(audio.info, "sample_rate", 0), bitrate=getattr(audio.info, "bitrate", 0), channels=getattr(audio.info, "channels", 0))
    TrackCuePoints.objects.create(track=track, cue_in=0, vocal_start=0, outro_start=track.duration, cue_out=track.duration)
    TrackAudioAnalysis.objects.create(track=track)
    return track

def analyse_track(track):
    command = ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", track.file.path]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=True)
    data = json.loads(result.stdout)
    TrackAudioAnalysis.objects.update_or_create(track=track, defaults={"raw_probe": data})
    return data
