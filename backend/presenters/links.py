"""AI DJ links: ChatGPT writes what the main DJ says between two songs,
ElevenLabs voices it, and it is mixed into that transition like a jingle
(over the outgoing outro, ending on the next song's vocal cue)."""

import json
import re
from datetime import timedelta

from django.utils import timezone

from core.models import SystemEvent
from music.models import MusicFact
from scheduling.models import ScheduledQueueItem
from .models import GeneratedScript, LinkSettings, PresenterLink

WORDS_PER_SECOND = 2.5
MIN_LENGTH_SECONDS, MAX_LENGTH_SECONDS = 5, 60
SPEECH = ("traffic", "presenter")


class LinkError(Exception):
    pass


def settings_for(station):
    settings, _ = LinkSettings.objects.get_or_create(station=station)
    return settings


def _fill(text, station, previous, upcoming):
    values = {
        "station": station.name,
        "previous_artist": previous.artist if previous else "", "previous_title": previous.title if previous else "",
        "next_artist": upcoming.artist if upcoming else "", "next_title": upcoming.title if upcoming else "",
    }
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


def _facts(station, track):
    """Approved facts only (Music facts); never invented."""
    if track is None:
        return []
    facts = MusicFact.objects.filter(station=station, verified=True).filter(track=track) | \
        MusicFact.objects.filter(station=station, verified=True, track__isnull=True, artist__iexact=track.artist)
    return [f.fact for f in facts[:3]]


def word_budget(settings):
    return max(8, round(settings.target_length_seconds * WORDS_PER_SECOND))


def build_instructions(station, presenter, settings):
    words = word_budget(settings)
    rules = [
        f"You are {presenter.name}, the presenter on {station.name}. Personality: {presenter.personality}",
        "Write what you say live on air between two songs: the previous one has just finished and the next one is starting.",
        f"Write at most {words} words (about {settings.target_length_seconds} seconds). Shorter is fine.",
        "Mention only the songs and artists supplied, using their names exactly. Do not invent facts, chart positions, "
        "dates, trivia or events; only use facts given in the 'facts' fields.",
        "End by introducing the next song: your last words lead straight into it.",
        "Return spoken words only: no headings, lists, emoji, quotation marks around the whole text or stage directions.",
    ]
    if settings.context.strip():
        rules.append("Station context and style from the operator (follow it unless it conflicts with the rules above):\n"
                     + _fill(settings.context.strip(), station, None, None))
    return "\n".join(rules)


def trim_to_budget(text, words):
    """Cut an over-long script at a sentence boundary (never mid-sentence)."""
    if len(text.split()) <= words * 1.2:
        return text
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    kept = []
    for sentence in sentences:
        if kept and len(" ".join(kept + [sentence]).split()) > words * 1.2:
            break
        kept.append(sentence)
    return " ".join(kept)


def write_script(station, previous, upcoming, settings=None):
    """ChatGPT writes the link text; it is moderated before use."""
    from ai_providers.services import openai_generate, openai_moderate
    from presenters.services import sanitise_emotion_tags
    from traffic.services import main_dj
    settings = settings or settings_for(station)
    presenter = main_dj(station)
    instructions = build_instructions(station, presenter, settings)
    data = {
        "station": station.name,
        "previous_song": {"artist": previous.artist, "title": previous.title, "facts": _facts(station, previous)} if previous else None,
        "next_song": {"artist": upcoming.artist, "title": upcoming.title, "facts": _facts(station, upcoming)},
    }
    # The operator's example uses placeholders; fill them for this pair.
    if settings.context.strip():
        instructions = instructions.replace(_fill(settings.context.strip(), station, None, None),
                                            _fill(settings.context.strip(), station, previous, upcoming))
    try:
        text, provider = openai_generate(instructions, json.dumps(data, ensure_ascii=False), station, purpose="dj_link")
    except Exception as exc:
        raise LinkError(f"ChatGPT could not write the link: {str(exc)[:300]}") from exc
    text = trim_to_budget(sanitise_emotion_tags(text), word_budget(settings))
    try:
        check = openai_moderate(text, station)
    except Exception as exc:
        raise LinkError(f"The link could not be moderated: {str(exc)[:200]}") from exc
    if check["flagged"]:
        raise LinkError("The generated link was flagged by moderation: " + ", ".join(check["categories"]))
    return text, provider, presenter, {"instructions": instructions, "input": data}


def _pairs(station):
    """Upcoming song transitions (previous track, next queue item) in order,
    with whether a speech item already sits in front of the next song."""
    items = list(ScheduledQueueItem.objects.filter(station=station, status__in=("playing", "committed", "prepared", "planned"))
                 .select_related("track").order_by("position", "created_at"))
    previous, between = None, []
    for item in items:
        if item.item_type == "track" and item.track_id:
            if previous is not None:
                yield previous, item, between
            previous, between = item.track, []
        else:
            between.append(item)


def _songs_since_last_speech(station):
    """How many songs have played since the last link/traffic/shoutout."""
    count = 0
    for item in (ScheduledQueueItem.objects.filter(station=station, status__in=("played", "playing"))
                 .order_by("-position", "-created_at")[:40]):
        if item.item_type in SPEECH:
            break
        if item.item_type == "track" and item.status == "played":
            count += 1  # the song on air is counted at its own transition
    return count


def links_in_last_hour(station):
    return PresenterLink.objects.filter(station=station, automatic=True, created_at__gte=timezone.now() - timedelta(hours=1)) \
        .exclude(status="failed").count()


def make_link(station, previous, next_item, automatic=True):
    """Write, voice and queue one link in front of ``next_item``."""
    from presenters.services import synthesise
    from scheduling.services import insert_overlay_before
    link = PresenterLink(station=station, previous_track=previous, next_track=next_item.track, automatic=automatic)
    try:
        text, provider, presenter, context = write_script(station, previous, next_item.track)
        script = GeneratedScript.objects.create(station=station, presenter=presenter, previous_track=previous,
                                                next_track=next_item.track, provider=provider,
                                                prompt_context={"kind": "dj_link", **context}, text=text)
        link.script = script
        link.voice = synthesise(script)
        link.queue_item = insert_overlay_before(next_item, "presenter", link.voice, {
            "title": f"{presenter.name} on {station.name}", "artist": presenter.name, "kind": "dj_link",
            "link_between": [str(previous.id) if previous else None, str(next_item.track_id)],
        })
        link.status = "queued"
    except Exception as exc:
        link.status, link.error = "failed", str(exc)[:1000]
        SystemEvent.objects.create(station=station, category="ai_dj", level="warning", message=f"AI DJ link not made: {link.error[:200]}")
    link.save()
    return link


def plan_next_link(station):
    """Called every minute: make the next due link, if any. Returns it or None."""
    from ai_providers.services import elevenlabs_configured
    settings = settings_for(station)
    if not settings.enabled:
        return None
    if not elevenlabs_configured(station):
        return None  # never put the placeholder robot voice on air automatically
    if links_in_last_hour(station) >= settings.max_per_hour:
        return None
    since = _songs_since_last_speech(station)
    first_open = True
    for previous, next_item, between in _pairs(station):
        from scheduling.services import change_is_taken
        if any(i.item_type in SPEECH for i in between) or change_is_taken(between):
            since = 0  # a link, traffic, shoutout or ad break already plays here
            continue
        since += 1
        if next_item.status not in ("prepared", "planned"):
            continue  # the engine already has it
        if first_open:
            first_open = False  # leave the very next song alone: there may not be time
            continue
        if since >= settings.every_n_songs:
            from ai_providers.budget import BudgetExceeded, check_item, note_held_back
            try:
                check_item(station, "dj_link", automatic=True)
            except BudgetExceeded as exc:
                note_held_back(station, "ai_dj", f"AI DJ link skipped: {exc}")
                return None
            return make_link(station, previous, next_item)
    return None
