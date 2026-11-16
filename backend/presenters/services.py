import hashlib, re, subprocess, tempfile
from pathlib import Path
from django.core.files import File
from django.db import transaction
import os
from ai_providers.services import _station_provider, elevenlabs_configured, elevenlabs_speech, openai_script
from .models import GeneratedScript, GeneratedVoiceAsset

TAG = re.compile(r"\[(excited|playful|softly|chuckling|pause)\]", re.I)
TRAILING_TAGS = re.compile(r"(?:\s*\[(?:excited|playful|softly|chuckling|pause)\])+\s*$", re.I)
def sanitise_emotion_tags(text):
    return TRAILING_TAGS.sub("", text.strip()).strip()

def mock_script(station, presenter, previous, upcoming):
    prev = f"That was {previous.artist} with {previous.title}. " if previous else ""
    nxt = f"Coming up now, {upcoming.artist} with {upcoming.title}." if upcoming else "More music is on the way."
    return f"{prev}{nxt}"

@transaction.atomic
def generate_link(station, presenter, previous=None, upcoming=None):
    context = {"station": station.name, "personality": presenter.personality,
        "previous": str(previous) if previous else None, "next": str(upcoming) if upcoming else None}
    try: text, provider = openai_script(context, station)
    except Exception: text, provider = mock_script(station, presenter, previous, upcoming), "mock"
    script = GeneratedScript.objects.create(station=station, presenter=presenter, previous_track=previous, next_track=upcoming, provider=provider, prompt_context=context, text=sanitise_emotion_tags(text))
    return script

def synthesise(script):
    text = sanitise_emotion_tags(script.edited_text or script.text)
    # The engine is part of the cache key: adding an ElevenLabs key must not
    # keep serving audio made by the offline placeholder voice.
    engine = "mock"
    if elevenlabs_configured(script.station):
        provider = _station_provider(script.station, "elevenlabs")
        engine = f"elevenlabs:{(provider.model if provider and provider.model else os.getenv('ELEVENLABS_MODEL_ID', 'eleven_multilingual_v2'))}"
    key = hashlib.sha256(f"{engine}:{script.presenter.voice_id}:{text}".encode()).hexdigest()
    cached = GeneratedVoiceAsset.objects.filter(checksum=key, status="ready").first()
    if cached: return cached  # re-used audio costs nothing
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "voice.mp3"
        usage = {}
        if engine != "mock":
            from ai_providers.budget import check
            from ai_providers.services import estimate_credits
            check(script.station, "elevenlabs", estimate_credits(text, engine.split(":", 1)[1]), automatic=False)
        provider = elevenlabs_speech(text, script.presenter.voice_id, output, script.station, usage=usage)
        duration = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", output], text=True).strip())
        with output.open("rb") as source:
            asset = GeneratedVoiceAsset(script=script, provider=provider, checksum=key, duration=duration,
                                        characters=usage.get("characters", len(text)), credits_used=usage.get("credits_used"),
                                        credits_source=usage.get("credits_source", ""), model=usage.get("model", ""))
            asset.file.save(f"{key}.mp3", File(source), save=False); asset.save()
        return asset
