import logging
import base64, os, subprocess
from pathlib import Path
from cryptography.fernet import Fernet

log = logging.getLogger(__name__)

def _fernet():
    configured = os.getenv("CREDENTIAL_ENCRYPTION_KEY", "").encode()
    if configured:
        try: return Fernet(configured)
        except ValueError: pass
    derived = base64.urlsafe_b64encode(__import__("hashlib").sha256(os.getenv("DJANGO_SECRET_KEY", "local").encode()).digest())
    return Fernet(derived)
def encrypt_secret(value): return _fernet().encrypt(value.encode())
def decrypt_secret(value): return _fernet().decrypt(bytes(value)).decode()

def _station_provider(station, kind):
    if station is None:
        return None
    from .models import AIProviderConfiguration
    return AIProviderConfiguration.objects.filter(station=station, kind=kind, enabled=True).first()

def _provider_key(provider, environment_name):
    if provider and provider.encrypted_api_key:
        return decrypt_secret(provider.encrypted_api_key)
    return os.getenv(environment_name)

def _openai_client(station=None):
    provider = _station_provider(station, "openai")
    key = _provider_key(provider, "OPENAI_API_KEY")
    if not key: raise RuntimeError("OpenAI is not configured")
    from openai import OpenAI
    model = provider.model if provider and provider.model else os.getenv("OPENAI_MODEL", "gpt-4.1-mini")
    return OpenAI(api_key=key), model


# Default list prices in USD per 1M tokens (input, output). They change:
# override per station in Settings (OpenAI card), which wins over these.
OPENAI_PRICES = {
    "gpt-4.1-mini": (0.40, 1.60),
}


def openai_prices(station=None, model=None):
    """(input, output) USD per 1M tokens for the model, or None if unknown."""
    provider = _station_provider(station, "openai")
    settings = (provider.settings if provider else {}) or {}
    try:
        if settings.get("input_per_million") not in (None, "") and settings.get("output_per_million") not in (None, ""):
            return float(settings["input_per_million"]), float(settings["output_per_million"])
    except (TypeError, ValueError):
        pass
    for name, price in OPENAI_PRICES.items():
        if model and (model == name or model.startswith(name + "-20")):
            return price
    return None


def record_openai_usage(station, purpose, model, usage):
    """Store exact token counts from a Responses API call and their cost."""
    if station is None or usage is None:
        return None
    from decimal import Decimal
    from .models import AIUsage
    tokens_in = int(getattr(usage, "input_tokens", 0) or 0)
    tokens_out = int(getattr(usage, "output_tokens", 0) or 0)
    price = openai_prices(station, model)
    cost = None
    if price:
        cost = (Decimal(tokens_in) * Decimal(str(price[0])) + Decimal(tokens_out) * Decimal(str(price[1]))) / Decimal(1_000_000)
    return AIUsage.objects.create(station=station, provider="openai", purpose=purpose, model=model,
                                  input_tokens=tokens_in, output_tokens=tokens_out, cost_usd=cost)


def openai_generate(instructions, text_input, station=None, purpose="script"):
    """Run one Responses API call with the station's (or environment) key."""
    if station is not None:
        from .budget import check
        check(station, "openai", 0, automatic=False)  # stop once the month's budget is used (unless PAYG)
    client, model = _openai_client(station)
    response = client.responses.create(model=model, instructions=instructions, input=text_input)
    try:
        record_openai_usage(station, purpose, model, getattr(response, "usage", None))
    except Exception:  # usage tracking must never break generation
        log.exception("Could not record OpenAI usage")
    return response.output_text, "openai"


def openai_usage_summary(station):
    """Spend by SMARTERaudiodj and credit left from the balance the operator entered."""
    from datetime import datetime, timezone as dt_timezone
    from decimal import Decimal
    from django.db.models import Count, Sum
    from .models import AIUsage
    provider = _station_provider(station, "openai")
    settings = (provider.settings if provider else {}) or {}
    model = provider.model if provider and provider.model else os.getenv("OPENAI_MODEL", "gpt-4.1-mini")
    now = datetime.now(dt_timezone.utc)
    usage = AIUsage.objects.filter(station=station, provider="openai")
    month = usage.filter(created_at__gte=now.replace(day=1, hour=0, minute=0, second=0, microsecond=0))
    agg = lambda qs: qs.aggregate(cost=Sum("cost_usd"), tokens_in=Sum("input_tokens"), tokens_out=Sum("output_tokens"), calls=Count("id"))
    m = agg(month)
    balance = settings.get("balance_usd")
    balance_set_at = settings.get("balance_set_at")
    remaining = since = None
    if balance not in (None, "") and balance_set_at:
        since = agg(usage.filter(created_at__gte=datetime.fromisoformat(balance_set_at)))["cost"] or Decimal("0")
        remaining = Decimal(str(balance)) - since
    priced = usage.filter(cost_usd__isnull=False)
    avg = priced.aggregate(v=Sum("cost_usd"))["v"]
    avg = (avg / priced.count()) if priced.count() else None
    price = openai_prices(station, model)
    return {
        "configured": bool(_provider_key(provider, "OPENAI_API_KEY")),
        "model": model,
        "price_per_million": {"input": price[0], "output": price[1]} if price else None,
        "month": {"cost_usd": float(m["cost"] or 0), "calls": m["calls"], "input_tokens": m["tokens_in"] or 0, "output_tokens": m["tokens_out"] or 0},
        "balance_usd": float(balance) if balance not in (None, "") else None,
        "balance_set_at": balance_set_at,
        "spent_since_balance_usd": float(since) if since is not None else None,
        "remaining_usd": float(remaining) if remaining is not None else None,
        "average_call_usd": float(avg) if avg is not None else None,
        "scripts_left": int(remaining / avg) if remaining is not None and avg else None,
    }


MODERATION_MODEL = "omni-moderation-latest"


def openai_moderate(text, station=None):
    """Classify text with OpenAI's free moderation endpoint.

    Returns {"flagged", "categories": [names flagged], "scores": {name: score}}.
    Raises RuntimeError if OpenAI is not configured or the call fails.
    """
    client, _ = _openai_client(station)
    result = client.moderations.create(model=MODERATION_MODEL, input=text).results[0]
    def as_dict(value):
        if hasattr(value, "model_dump"):
            return value.model_dump(by_alias=True)
        return dict(value)
    categories = as_dict(result.categories)
    scores = as_dict(result.category_scores)
    return {
        "flagged": bool(result.flagged),
        "categories": sorted(name for name, hit in categories.items() if hit),
        "scores": {name: round(float(score), 4) for name, score in scores.items() if score is not None},
    }

def openai_script(context, station=None):
    return openai_generate(
        "Write one natural 10-30 second radio link. Use only supplied facts. Never invent trivia or news. Return spoken words only.",
        str(context), station)

class SpeechError(RuntimeError):
    """ElevenLabs is configured but could not produce audio."""


def provider_error_detail(response):
    """Readable error text from an OpenAI or ElevenLabs error response."""
    try:
        body = response.json()
    except ValueError:
        return response.reason or f"HTTP {response.status_code}"
    detail = body.get("detail", body.get("error")) if isinstance(body, dict) else body
    if isinstance(detail, dict):
        detail = detail.get("message") or detail.get("status") or str(detail)
    elif isinstance(detail, list):  # 422 validation errors
        detail = "; ".join(str(item.get("msg", item)) if isinstance(item, dict) else str(item) for item in detail)
    return str(detail or response.reason)


ELEVENLABS_OUTPUT_FORMAT = "mp3_44100_128"  # matches the 44.1 kHz programme


def elevenlabs_configured(station=None):
    provider = _station_provider(station, "elevenlabs")
    return bool(_provider_key(provider, "ELEVENLABS_API_KEY"))


# Credits per character by model family (ElevenLabs pricing: Flash and
# Turbo models cost half a credit per character, the others one).
HALF_CREDIT_MODELS = ("eleven_flash", "eleven_turbo")


def estimate_credits(text, model):
    rate = 0.5 if model and model.startswith(HALF_CREDIT_MODELS) else 1.0
    return max(1, round(len(text) * rate))


def elevenlabs_model(station=None):
    provider = _station_provider(station, "elevenlabs")
    return provider.model if provider and provider.model else os.getenv("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2")


def elevenlabs_subscription(station=None):
    """Current billing-period usage: GET /v1/user/subscription."""
    import requests
    provider = _station_provider(station, "elevenlabs")
    key = _provider_key(provider, "ELEVENLABS_API_KEY")
    if not key:
        raise SpeechError("ElevenLabs is not configured.")
    try:
        response = requests.get("https://api.elevenlabs.io/v1/user/subscription", headers={"xi-api-key": key}, timeout=15)
    except requests.RequestException as exc:
        raise SpeechError(f"ElevenLabs could not be reached: {exc}") from exc
    if response.status_code >= 400:
        raise SpeechError(f"ElevenLabs {response.status_code}: {provider_error_detail(response)}")
    data = response.json()
    return {k: data.get(k) for k in ("tier", "status", "character_count", "character_limit", "next_character_count_reset_unix")}


def elevenlabs_speech(text, voice_id, output: Path, station=None, usage=None):
    """Write MP3 speech to ``output``; return the provider name.

    With an ElevenLabs key: POST /v1/text-to-speech/{voice_id}. Failures
    raise SpeechError rather than quietly switching voice. Without a key:
    a local espeak placeholder ("mock") so the system works offline.
    """
    provider = _station_provider(station, "elevenlabs")
    key = _provider_key(provider, "ELEVENLABS_API_KEY")
    if key:
        import requests
        model = provider.model if provider and provider.model else os.getenv("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2")
        if not voice_id:
            raise SpeechError("No ElevenLabs voice ID is set for this presenter.")
        try:
            response = requests.post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
                params={"output_format": ELEVENLABS_OUTPUT_FORMAT},
                headers={"xi-api-key": key, "accept": "audio/mpeg", "content-type": "application/json"},
                json={"text": text, "model_id": model}, timeout=120)
        except requests.RequestException as exc:
            raise SpeechError(f"ElevenLabs could not be reached: {exc}") from exc
        if response.status_code >= 400:
            raise SpeechError(f"ElevenLabs {response.status_code}: {provider_error_detail(response)}")
        if not response.content:
            raise SpeechError("ElevenLabs returned no audio.")
        output.write_bytes(response.content)
        if usage is not None:
            usage["model"] = model
            usage["characters"] = len(text)
            reported = response.headers.get("character-cost") or response.headers.get("x-character-count")
            try:
                usage["credits_used"], usage["credits_source"] = int(reported), "header"
            except (TypeError, ValueError):
                usage["credits_used"], usage["credits_source"] = estimate_credits(text, model), "estimate"
        return "elevenlabs"
    wav = output.with_suffix(".wav")
    subprocess.run(["espeak-ng", "-s", "165", "-w", str(wav), text], check=True, timeout=60)
    subprocess.run(["ffmpeg", "-y", "-i", str(wav), "-codec:a", "libmp3lame", "-q:a", "4", str(output)], check=True, capture_output=True, timeout=60)
    return "mock"


TYPICAL_CHARACTERS_PER_SECOND = 15  # broadcast speech, used until there is history


def elevenlabs_usage_summary(station, refresh=False, max_age_seconds=60):
    """Credits used/left this billing period and estimated minutes of speech left."""
    from datetime import datetime, timezone as dt_timezone
    from django.db.models import Sum
    from presenters.models import GeneratedVoiceAsset
    provider = _station_provider(station, "elevenlabs")
    if not elevenlabs_configured(station):
        return {"configured": False}
    cache = dict((provider.settings or {}).get("subscription") or {}) if provider else {}
    fetched_at = cache.get("fetched_at")
    age = (datetime.now(dt_timezone.utc) - datetime.fromisoformat(fetched_at)).total_seconds() if fetched_at else None
    error = None
    if refresh or age is None or age > max_age_seconds:
        try:
            cache = {**elevenlabs_subscription(station), "fetched_at": datetime.now(dt_timezone.utc).isoformat()}
            if provider:
                provider.settings = {**(provider.settings or {}), "subscription": cache}
                provider.save(update_fields=["settings", "updated_at"])
        except SpeechError as exc:
            error = str(exc)
    # Average credits per minute of finished audio from this station's own
    # ElevenLabs generations; a typical speech rate until there is history.
    history = GeneratedVoiceAsset.objects.filter(script__station=station, provider="elevenlabs", credits_used__isnull=False)
    totals = history.aggregate(credits=Sum("credits_used"), seconds=Sum("duration"))
    model = provider.model if provider and provider.model else os.getenv("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2")
    if totals["credits"] and totals["seconds"]:
        per_minute = float(totals["credits"]) / float(totals["seconds"]) * 60
        basis = f"your average over {history.count()} generation{'s' if history.count() != 1 else ''}"
    else:
        per_minute = estimate_credits("x" * TYPICAL_CHARACTERS_PER_SECOND * 60, model)
        basis = "a typical speech rate (no generations yet)"
    used, limit = cache.get("character_count"), cache.get("character_limit")
    remaining = max(0, limit - used) if used is not None and limit is not None else None
    reset = cache.get("next_character_count_reset_unix")
    return {
        "configured": True,
        "tier": cache.get("tier"), "status": cache.get("status"),
        "credits_used": used, "credits_limit": limit, "credits_remaining": remaining,
        "resets_at": datetime.fromtimestamp(reset, dt_timezone.utc).isoformat() if reset else None,
        "credits_per_minute": round(per_minute),
        "minutes_left": round(remaining / per_minute, 1) if remaining is not None and per_minute else None,
        "estimate_basis": basis,
        "model": model,
        "fetched_at": cache.get("fetched_at"),
        "error": error,
    }
