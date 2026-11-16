"""Traffic reports written by AI from operator-configured JSON APIs."""

import ipaddress
import json
import socket
from decimal import Decimal
from urllib.parse import urlparse

import requests
from django.db import transaction
from django.utils import timezone

from core.models import SystemEvent
from presenters.models import GeneratedScript, PresenterProfile
from .models import TrafficReport, TrafficSettings, TrafficSnapshot, TrafficSource

MAX_RESPONSE_BYTES = 1_000_000
MAX_PROMPT_DATA_CHARS = 12_000   # per report, across all sources
WORDS_PER_SECOND = 2.5           # typical broadcast speech rate
MIN_LENGTH_SECONDS, MAX_LENGTH_SECONDS = 10, 180


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def settings_for(station):
    settings, _ = TrafficSettings.objects.get_or_create(station=station)
    return settings


def main_dj(station):
    """The station's main DJ, creating one with the default voice if needed."""
    from presenters.models import DEFAULT_DJ_VOICE_ID
    station_settings = station.settings
    dj = station_settings.main_presenter
    if dj is None or not dj.enabled:
        dj = PresenterProfile.objects.filter(station=station, role="dj", enabled=True).order_by("created_at").first()
        if dj is None:
            dj, _ = PresenterProfile.objects.get_or_create(station=station, name="Main DJ",
                                                           defaults={"role": "dj", "voice_id": DEFAULT_DJ_VOICE_ID})
        station_settings.main_presenter = dj
        station_settings.save(update_fields=["main_presenter"])
    return dj


def uses_own_reporter(station, settings):
    voice = (settings.reporter_voice_id or "").strip()
    return bool(voice) and voice != main_dj(station).voice_id


def apply_reporter(station, settings):
    """Resolve the traffic voice to a presenter profile (saved settings)."""
    if uses_own_reporter(station, settings):
        reporter, _ = PresenterProfile.objects.get_or_create(
            station=station, name=settings.reporter_name.strip(),
            defaults={"role": "traffic", "personality": "Clear, calm and concise traffic reporter."})
        reporter.voice_id = settings.reporter_voice_id.strip()
        reporter.enabled = True
        reporter.save(update_fields=["voice_id", "enabled", "updated_at"])
        settings.presenter = reporter
    else:
        settings.presenter = None
    settings.save(update_fields=["presenter", "updated_at"])
    return settings.presenter


def presenter_for(station, settings):
    """Who reads the traffic: the named reporter, or the main DJ."""
    if not uses_own_reporter(station, settings):
        return main_dj(station)
    name = settings.reporter_name.strip()
    voice = settings.reporter_voice_id.strip()
    if settings.presenter_id and settings.presenter.name == name and settings.presenter.voice_id == voice:
        return settings.presenter
    existing = PresenterProfile.objects.filter(station=station, name=name).first()
    if existing and existing.voice_id == voice:
        return existing
    # Unsaved settings (script test): an in-memory reporter is enough.
    return PresenterProfile(station=station, name=name, role="traffic", voice_id=voice,
                            personality="Clear, calm and concise traffic reporter.")


def render_template(text, station, presenter):
    """Intro/outro placeholders: {station} and {presenter}."""
    values = {"station": station.name, "presenter": presenter.name if presenter else ""}
    out = text or ""
    for key, value in values.items():
        out = out.replace("{" + key + "}", value)
    return out.strip()


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

class SourceError(Exception):
    pass


def validate_source_url(url):
    """Only public http(s) hosts: the server fetches these URLs itself."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise SourceError("Use an http:// or https:// URL.")
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(parsed.hostname, parsed.port or 443)}
    except socket.gaierror as exc:
        raise SourceError(f"Host {parsed.hostname} could not be resolved.") from exc
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise SourceError(f"{parsed.hostname} resolves to a private address ({ip}); only public APIs are allowed.")


def fetch_source(source):
    """Return the decoded JSON of one source; raise SourceError on failure."""
    validate_source_url(source.url)
    try:
        with requests.get(source.url, timeout=10, stream=True, allow_redirects=False,
                          headers={"Accept": "application/json", "User-Agent": "SMARTERaudiodj"}) as response:
            if 300 <= response.status_code < 400:
                raise SourceError("The API redirected; enter the final URL.")
            response.raise_for_status()
            body = response.raw.read(MAX_RESPONSE_BYTES + 1, decode_content=True)
    except requests.RequestException as exc:
        raise SourceError(str(exc)) from exc
    if len(body) > MAX_RESPONSE_BYTES:
        raise SourceError("The response is larger than 1 MB.")
    try:
        return json.loads(body)
    except ValueError as exc:
        raise SourceError("The response is not valid JSON.") from exc


def summarise_rows(data, limit=10):
    """Best-effort list of named rows (for display and the offline fallback).

    Finds the first list of objects that have a name-like field anywhere in
    the document. Works for any JSON shape; returns [] when nothing fits.
    """
    name_keys = ("name", "location", "title", "label", "road", "city")
    queue = [data]
    while queue:
        node = queue.pop(0)
        if isinstance(node, list) and node and all(isinstance(x, dict) for x in node[:5]):
            key = next((k for k in name_keys if k in node[0]), None)
            if key:
                rows = []
                for row in node[:limit]:
                    extras = {k: v for k, v in row.items() if k != key and isinstance(v, (str, int, float)) and k not in ("id",)}
                    rows.append({"name": str(row.get(key)), **extras})
                return rows
        if isinstance(node, dict):
            queue.extend(node.values())
        elif isinstance(node, list):
            queue.extend(x for x in node if isinstance(x, (dict, list)))
    return []


def fetch_snapshot(station):
    """Fetch every enabled source now. fresh=False when none succeeded."""
    sources = list(TrafficSource.objects.filter(station=station, enabled=True))
    results, rows = [], []
    now = timezone.now()
    for source in sources:
        try:
            data = fetch_source(source)
            source.last_error = ""
            results.append({"source": str(source.id), "name": source.name, "url": source.url, "ok": True, "data": data})
            rows.extend({"source": source.name, **row} for row in summarise_rows(data))
        except SourceError as exc:
            source.last_error = str(exc)[:1000]
            results.append({"source": str(source.id), "name": source.name, "url": source.url, "ok": False, "error": str(exc)})
        source.last_fetched_at = now
        source.save(update_fields=["last_fetched_at", "last_error", "updated_at"])
    ok = any(r["ok"] for r in results)
    errors = "; ".join(f"{r['name']}: {r['error']}" for r in results if not r["ok"])
    if not sources:
        errors = "No traffic data sources are configured."
    return TrafficSnapshot.objects.create(
        station=station, source=sources[0].url if len(sources) == 1 else "multiple",
        raw_data={"sources": results}, parsed_locations=rows, fresh=ok, error=errors,
    )


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def _word_count(text):
    return len(text.split())


def body_word_budget(settings, intro, outro):
    total = round(settings.target_length_seconds * WORDS_PER_SECOND)
    return max(12, total - _word_count(intro) - _word_count(outro))


def _prompt_data(snapshot):
    """JSON from the successful sources, trimmed to a fixed budget."""
    blocks = []
    budget = MAX_PROMPT_DATA_CHARS
    usable = [r for r in snapshot.raw_data.get("sources", []) if r.get("ok")]
    for result in usable:
        text = json.dumps(result["data"], ensure_ascii=False, separators=(",", ":"))
        share = budget // max(1, len(usable))
        if len(text) > share:
            text = text[:share] + " …(truncated)"
        blocks.append(f"### Source: {result['name']} ({result['url']})\n{text}")
    return "\n\n".join(blocks)


def build_instructions(station, presenter, settings, words):
    personality = presenter.personality if presenter else ""
    rules = [
        f"You write the middle of a spoken radio traffic report for {station.name}.",
        f"The presenter is {presenter.name if presenter else 'the station presenter'}. Personality: {personality}",
        f"Write about {words} words (it must fit about {settings.target_length_seconds} seconds including the intro and outro, which are added separately; do not write a greeting or sign-off).",
        "Use only facts present in the supplied JSON data. Never invent incidents, places, numbers or causes.",
        "If the data does not support a statement, leave it out.",
        "Return spoken words only: no headings, lists, markdown, emoji or stage directions.",
        "Write numbers the way a presenter would say them.",
    ]
    if settings.prompt.strip():
        rules.append("Operator instructions (follow these unless they conflict with the rules above):\n" + settings.prompt.strip())
    return "\n".join(rules)


def offline_body(snapshot, words):
    """Deterministic fallback when no AI provider is configured: read out the
    busiest named rows. Uses only values present in the data."""
    rows = snapshot.parsed_locations[:6]
    if not rows:
        raise ValueError("The traffic data has no readable entries and no AI provider is configured to interpret it.")
    def describe(row):
        bits = [row["name"]]
        if "severity" in row:
            bits.append(f"{str(row['severity']).lower()} traffic")
        if "players" in row:
            bits.append(f"{row['players']} drivers")
        return ", ".join(bits)
    sentences = [f"The busiest spot right now is {describe(rows[0])}."]
    for row in rows[1:]:
        candidate = f"Also busy: {describe(row)}."
        if _word_count(" ".join(sentences + [candidate])) > words:
            break
        sentences.append(candidate)
    return " ".join(sentences)


def write_script(station, settings, snapshot, presenter):
    """Return (intro, body, outro, provider, context). context["ai_error"]
    explains why the offline writer was used, if it was."""
    from ai_providers.services import openai_generate
    from presenters.services import sanitise_emotion_tags
    intro = render_template(settings.intro_text, station, presenter)
    outro = render_template(settings.outro_text, station, presenter)
    words = body_word_budget(settings, intro, outro)
    instructions = build_instructions(station, presenter, settings, words)
    data = _prompt_data(snapshot)
    text_input = f"Traffic data retrieved {snapshot.retrieved_at.isoformat()}:\n\n{data}"
    ai_error = None
    try:
        body, provider = openai_generate(instructions, text_input, station, purpose="traffic_script")
    except Exception as exc:
        ai_error = str(exc)[:500]
        body, provider = offline_body(snapshot, words), "offline"
        SystemEvent.objects.create(station=station, category="traffic", level="warning",
                                   message=f"Traffic script written without AI: {ai_error[:200]}")
    body = sanitise_emotion_tags(body)
    return intro, body, outro, provider, {"instructions": instructions, "input": text_input, "data_chars": len(data),
                                          "word_budget": words, "ai_error": ai_error}


def test_script(station, overrides=None):
    """Write a script exactly as a real report would, without voicing,
    saving a report or touching the queue. ``overrides`` lets the operator
    try unsaved settings (prompt, length, intro/outro, presenter)."""
    settings = settings_for(station)
    for name, value in (overrides or {}).items():
        setattr(settings, name, value)  # in memory only; never saved here
    presenter = presenter_for(station, settings)
    if presenter is None:
        raise ValueError("Add an enabled presenter before generating traffic.")
    snapshot = fetch_snapshot(station)
    if not snapshot.fresh:
        raise ValueError(f"Fresh traffic data is required; a report will not be invented. {snapshot.error}".strip())
    intro, body, outro, provider, context = write_script(station, settings, snapshot, presenter)
    from ai_providers.services import elevenlabs_model, estimate_credits
    text = " ".join(part for part in (intro, body, outro) if part)
    words = _word_count(text)
    model = elevenlabs_model(station)
    return {
        "credits_estimate": {"credits": estimate_credits(text, model), "characters": len(text), "model": model},
        "provider": provider,
        "ai_error": context["ai_error"],
        "presenter": presenter.name,
        "intro": intro, "body": body, "outro": outro, "text": text,
        "word_count": words,
        "estimated_seconds": round(words / WORDS_PER_SECOND, 1),
        "target_length_seconds": settings.target_length_seconds,
        "word_budget": context["word_budget"],
        "instructions": context["instructions"],
        "input": context["input"],
        "data_errors": snapshot.error,
        "snapshot": str(snapshot.id),
    }


def generate_report(station, snapshot=None, script_parts=None):
    """Write (or take an approved script) and voice a complete report.

    ``script_parts``: {"intro", "body", "outro", "snapshot"} from a script
    test, voiced exactly as reviewed instead of being rewritten.
    """
    from presenters.services import synthesise
    settings = settings_for(station)
    presenter = presenter_for(station, settings)
    if presenter is None:
        raise ValueError("Add an enabled presenter before generating traffic.")
    if presenter.pk is None:
        presenter = apply_reporter(station, settings)
    if script_parts:
        snapshot = TrafficSnapshot.objects.filter(station=station, id=script_parts.get("snapshot")).first()
        if snapshot is None:
            raise ValueError("The data this script was written from is no longer available; test the script again.")
        intro, body, outro = (str(script_parts.get(k, "")).strip() for k in ("intro", "body", "outro"))
        if not body:
            raise ValueError("The script is empty.")
        provider, context = script_parts.get("provider") or "reviewed", {"reviewed": True}
    else:
        snapshot = snapshot or fetch_snapshot(station)
        if not snapshot.fresh:
            raise ValueError(f"Fresh traffic data is required; a report will not be invented. {snapshot.error}".strip())
        intro, body, outro, provider, context = write_script(station, settings, snapshot, presenter)
    text = " ".join(part for part in (intro, body, outro) if part)
    script = GeneratedScript.objects.create(station=station, presenter=presenter, provider=provider,
                                            prompt_context={"kind": "traffic", **context}, text=text)
    voice = synthesise(script)
    return TrafficReport.objects.create(
        station=station, snapshot=snapshot, main_presenter=main_dj(station), reporter=presenter,
        handover_text=intro, report_text=body, return_text=outro,
        reporter_voice=voice, script=script, provider=provider, status="ready",
        target_length_seconds=settings.target_length_seconds, duration=voice.duration,
    )


# ---------------------------------------------------------------------------
# Queue
# ---------------------------------------------------------------------------

@transaction.atomic
def queue_report(report):
    """Insert the report at the next slot the engine has not committed. It is
    mixed across the following transition like a jingle (and replaces one)."""
    from scheduling.services import insert_segment
    original, report = report, TrafficReport.objects.select_for_update().get(pk=report.pk)
    if report.status == "queued":
        raise ValueError("This report is already in the queue.")
    if not report.reporter_voice_id:
        raise ValueError("This report has no voice audio.")
    created = insert_segment(
        report.station, "traffic", report.reporter_voice,
        {"title": "Traffic update", "artist": report.reporter.name},
        # The report is mixed like a jingle and takes the jingle's place.
        jingle_after=False,
        link={"traffic_report": report},
    )
    report.status = original.status = "queued"
    report.save(update_fields=["status", "updated_at"])
    return created
