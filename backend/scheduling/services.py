import random
from datetime import timedelta
from decimal import Decimal
from django.db import transaction
from django.db.models import F, Max
from django.utils import timezone
from core.models import SystemEvent
from music.models import Track
from production.models import AudioAsset
from .models import ScheduledQueueItem

ACTIVE = ("planned", "preparing", "prepared", "committed")
MUTABLE = ("planned", "preparing", "prepared")


def _transition_parts(station, previous_track, next_track):
    """Validated (outro, intro) in seconds, using the playout fallback policy."""
    from playout.services import mixing_for_station, track_cues
    from playout.transitions import resolve_intro, resolve_outro
    mixing = mixing_for_station(station)
    outro = resolve_outro(track_cues(previous_track)).value_ms
    intro = resolve_intro(track_cues(next_track), mixing).value_ms
    return Decimal(outro) / 1000, Decimal(intro) / 1000


def _choose_jingle(jingles, last_asset_id, required_duration):
    """Prefer the shortest jingle that fills the outro + intro (no gap)."""
    choices = [asset for asset in jingles if str(asset.id) != str(last_asset_id)] or jingles
    sufficient = [asset for asset in choices if asset.duration >= required_duration]
    if sufficient:
        return min(sufficient, key=lambda asset: asset.duration)
    return max(choices, key=lambda asset: asset.duration)


def _preview_plan(station, previous_track, next_track, asset):
    """Expected transition timeline for display; recalculated at playout."""
    from playout.services import preview_transition
    from playout.transitions import to_ms
    try:
        plan, window = preview_transition(station, previous_track, next_track, to_ms(asset.duration))
    except ValueError as exc:
        return {"error": str(exc)}
    return plan.to_dict()


def _eligible_tracks(station, queued_ids, relax=False):
    settings = station.settings
    now = timezone.now()
    qs = Track.objects.filter(station=station, enabled=True).exclude(id__in=queued_ids)
    if not relax: qs = qs.exclude(last_played__gt=now-timedelta(hours=settings.song_repeat_hours))
    recent_artists = Track.objects.filter(station=station, last_played__gt=now-timedelta(minutes=settings.artist_repeat_minutes)).values_list("artist", flat=True)
    if not relax: qs = qs.exclude(artist__in=recent_artists)
    return list(qs)

def _insert_jingles(station, active, reset=False):
    interval = station.settings.jingle_interval_songs
    mutable_jingles = ScheduledQueueItem.objects.filter(
        station=station, item_type="jingle", manual=False, status__in=MUTABLE,
    )
    if reset or not interval:
        mutable_jingles.delete()
        active = list(
            ScheduledQueueItem.objects.filter(station=station, status__in=ACTIVE)
            .select_related("track").order_by("position", "created_at")
        )
    if not interval:
        return 0

    jingles = list(AudioAsset.objects.filter(station=station, asset_type="jingle", enabled=True))
    if not jingles:
        return 0

    tracks_since_jingle = 0
    last_asset_id = None
    playing = ScheduledQueueItem.objects.filter(station=station, status="playing").first()
    previous_track = None
    if playing:
        if playing.item_type == "jingle":
            last_asset_id = playing.playout_payload.get("asset_id")
        elif playing.item_type == "track":
            tracks_since_jingle = 1
            previous_track = playing.track

    desired = []
    inserted = 0
    after_segment = playing is not None and playing.item_type in ("traffic", "presenter", "advert")
    for item in active:
        if item.item_type == "jingle":
            tracks_since_jingle = 0
            last_asset_id = item.playout_payload.get("asset_id")
            desired.append(item)
            after_segment = False
            continue
        if item.item_type in ("traffic", "presenter", "advert"):
            # A speech segment is its own break; whether a jingle follows it
            # is the segment's decision (e.g. traffic "jingle after").
            tracks_since_jingle = 0
            previous_track = None
            after_segment = True
            desired.append(item)
            continue
        if (item.item_type == "track" and item.status not in ("committed",) and tracks_since_jingle >= interval
                and not after_segment):
            outro_duration, intro_duration = _transition_parts(station, previous_track, item.track)
            required_duration = outro_duration + intro_duration
            asset = _choose_jingle(jingles, last_asset_id, required_duration)
            # The jingle is an overlay on the previous -> next transition; it is
            # never padded or trimmed. Only a gap beyond outro + intro adds air
            # time, which is what estimated_duration records.
            jingle = ScheduledQueueItem.objects.create(
                station=station,
                item_type="jingle",
                position=1000000 + inserted,
                estimated_duration=max(asset.duration - required_duration, Decimal("0")),
                status="prepared",
                playout_payload={
                    "uri": asset.file.name if asset.file else "", "azuracast_path": asset.azuracast_path,
                    "artist": station.name,
                    "title": asset.name,
                    "asset_id": str(asset.id),
                    "source_duration": str(asset.duration),
                    "transition_window": str(required_duration),
                    "outro_duration": str(outro_duration),
                    "intro_duration": str(intro_duration),
                    "transition": _preview_plan(station, previous_track, item.track, asset),
                },
            )
            desired.append(jingle)
            inserted += 1
            tracks_since_jingle = 0
            last_asset_id = str(asset.id)
        desired.append(item)
        after_segment = False
        if item.item_type == "track":
            tracks_since_jingle += 1
            previous_track = item.track

    first_position = playing.position + 1 if playing else 1
    for position, item in enumerate(desired, start=first_position):
        if item.position != position:
            item.position = position
            item.save(update_fields=["position"])
    return inserted

@transaction.atomic
def replenish_station(station, reset_jingles=False):
    station = station.__class__.objects.select_for_update().get(pk=station.pk)
    if not station.settings.auto_schedule_enabled: return 0
    active = list(ScheduledQueueItem.objects.filter(station=station, status__in=ACTIVE).select_related("track").order_by("position", "created_at"))
    created = _insert_jingles(station, active, reset=reset_jingles)
    active = list(ScheduledQueueItem.objects.filter(station=station, status__in=ACTIVE).select_related("track").order_by("position", "created_at"))
    seconds = sum(float(i.estimated_duration) for i in active)
    target = station.settings.target_queue_minutes * 60
    position = (ScheduledQueueItem.objects.filter(station=station, status__in=ACTIVE).aggregate(v=Max("position"))["v"] or 0) + 1
    queued_ids = {i.track_id for i in active if i.track_id}
    while seconds < target:
        candidates = _eligible_tracks(station, queued_ids)
        if not candidates:
            candidates = _eligible_tracks(station, queued_ids, relax=True)
            SystemEvent.objects.create(station=station, category="scheduler", level="warning", message="Rotation constraints relaxed because the eligible library was exhausted.")
        if not candidates: break
        weights = [max(1, 10 - t.play_count) for t in candidates]
        track = random.choices(candidates, weights=weights, k=1)[0]
        playable_duration = max(track.cue_points.cue_out - track.cue_points.cue_in, 0)
        ScheduledQueueItem.objects.create(station=station, item_type="track", track=track, position=position, estimated_duration=playable_duration, status="prepared",
            playout_payload={"uri": track.file.name, "artist": track.artist, "title": track.title})
        queued_ids.add(track.id); seconds += float(playable_duration); position += 1; created += 1
    active = list(ScheduledQueueItem.objects.filter(station=station, status__in=ACTIVE).select_related("track").order_by("position", "created_at"))
    return created + _insert_jingles(station, active)

@transaction.atomic
def reorder(station, ordered_ids):
    items = list(ScheduledQueueItem.objects.select_for_update().filter(station=station, id__in=ordered_ids, status__in=("planned", "preparing", "prepared")))
    if len(items) != len(ordered_ids): raise ValueError("Only uncommitted queue items may be reordered.")
    by_id = {str(i.id): i for i in items}
    for position, item_id in enumerate(ordered_ids, start=1):
        item = by_id[str(item_id)]; item.position = 100000 + position; item.save(update_fields=["position"])
    for position, item_id in enumerate(ordered_ids, start=1):
        item = by_id[str(item_id)]; item.position = position; item.save(update_fields=["position"])
    return items


@transaction.atomic
def insert_segment(station, item_type, voice, payload, jingle_after=False, jingle_asset=None, link=None):
    """Insert a voiced speech segment at the next slot the engine has not
    committed, and return the created queue items.

    Committed and playing items are already reserved by Liquidsoap, so the
    segment goes straight after the last of them. A speech segment replaces
    the jingle at that point: an automatic jingle waiting there is removed.
    Only with ``jingle_after=True`` does a jingle follow it (a waiting one is
    reused, otherwise one is added). ``link``: extra fields for the row.
    """
    station = station.__class__.objects.select_for_update().get(pk=station.pk)
    reserved = ScheduledQueueItem.objects.filter(station=station, status__in=("committed", "playing"))
    insert_at = (reserved.aggregate(v=Max("position"))["v"] or 0) + 1
    following = list(ScheduledQueueItem.objects.filter(station=station, status__in=MUTABLE, position__gte=insert_at)
                     .select_related("track").order_by("position", "created_at"))
    waiting_jingle = following[0] if following and following[0].item_type == "jingle" else None
    next_track = next((x.track for x in following if x.item_type == "track" and x.track_id), None)

    new_jingle = None
    if jingle_after and waiting_jingle is None:
        if jingle_asset is not None and jingle_asset.enabled:
            new_jingle = jingle_asset
        else:
            jingles = list(AudioAsset.objects.filter(station=station, asset_type="jingle", enabled=True))
            new_jingle = _choose_jingle(jingles, None, Decimal("0")) if jingles else None
    if waiting_jingle and not jingle_after and not waiting_jingle.manual:
        waiting_jingle.delete()
        waiting_jingle = None
    shift = 1 + (1 if new_jingle else 0)
    ScheduledQueueItem.objects.filter(station=station, status__in=MUTABLE, position__gte=insert_at).update(position=F("position") + shift)

    segment = ScheduledQueueItem.objects.create(
        station=station, item_type=item_type, generated_voice=voice, position=insert_at,
        estimated_duration=voice.duration, status="prepared", manual=True,
        playout_payload={"uri": voice.file.name, **payload}, **(link or {}),
    )
    created = [segment]
    if new_jingle:
        created.append(ScheduledQueueItem.objects.create(
            station=station, item_type="jingle", position=insert_at + 1, status="prepared", manual=True,
            estimated_duration=new_jingle.duration,
            playout_payload={"uri": new_jingle.file.name if new_jingle.file else "", "azuracast_path": new_jingle.azuracast_path, "artist": station.name, "title": new_jingle.name,
                             "asset_id": str(new_jingle.id), "source_duration": str(new_jingle.duration),
                             "after_segment": str(segment.id),
                             "transition": _preview_plan(station, None, next_track, new_jingle)},
        ))
    elif waiting_jingle and jingle_after:
        # It now follows the segment: keep it through jingle re-planning and
        # show the new context.
        waiting_jingle.manual = True
        data = dict(waiting_jingle.playout_payload or {})
        data["after_segment"] = str(segment.id)
        asset = AudioAsset.objects.filter(id=data.get("asset_id")).first()
        if asset:
            data["transition"] = _preview_plan(station, None, next_track, asset)
        waiting_jingle.playout_payload = data
        waiting_jingle.save(update_fields=["manual", "playout_payload", "updated_at"])
    return created


@transaction.atomic
def insert_overlay_before(next_item, item_type, voice, payload, link=None, replace_dj_link=False):
    """Put a voiced overlay directly before ``next_item`` (a queued song), so
    it is mixed into the transition into that song. Replaces an automatic
    jingle waiting there (and, with ``replace_dj_link``, an automatic AI DJ
    link). Raises ValueError if the song was already reserved by the engine
    or another overlay already owns that transition."""
    station = next_item.station.__class__.objects.select_for_update().get(pk=next_item.station_id)
    next_item = ScheduledQueueItem.objects.select_for_update().get(pk=next_item.pk)
    if next_item.status not in MUTABLE:
        raise ValueError("The next song has already been reserved by the engine.")
    before = (ScheduledQueueItem.objects.filter(station=station, position__lt=next_item.position)
              .exclude(status__in=("played", "skipped", "failed", "cancelled")).order_by("-position", "-created_at").first())
    is_auto_link = (before is not None and before.item_type == "presenter" and before.status in MUTABLE
                    and (before.playout_payload or {}).get("kind") == "dj_link")
    if before is not None and before.item_type == "jingle" and before.status in MUTABLE and not before.manual:
        before.delete()  # takes the jingle's place
    elif replace_dj_link and is_auto_link:
        from presenters.models import PresenterLink
        PresenterLink.objects.filter(queue_item=before).update(status="skipped", error="Replaced by a traffic report or shoutouts.")
        before.delete()
    elif before is not None and before.item_type in ("jingle", "traffic", "presenter"):
        raise ValueError("Another overlay is already planned for this transition.")
    elif before is not None and before.item_type == "advert":
        raise ValueError("An ad break ends at this song change.")
    ScheduledQueueItem.objects.filter(station=station, status__in=MUTABLE, position__gte=next_item.position).update(position=F("position") + 1)
    return ScheduledQueueItem.objects.create(
        station=station, item_type=item_type, generated_voice=voice, position=next_item.position,
        estimated_duration=voice.duration, status="prepared", manual=False,
        playout_payload={"uri": voice.file.name, **payload}, **(link or {}),
    )


def song_start_estimates(station, now=None, advert_starts=None):
    """[(previous track item or None, next track item, estimated start)] for
    upcoming songs, from the song on air and each item's playable length.

    Estimates only: overlaps in transitions are ignored and an overlay adds
    just the gap it leaves between songs. Adverts add their full length;
    pass a dict as ``advert_starts`` to receive their estimated starts."""
    from playout.models import PlaybackEvent
    now = now or timezone.now()
    items = list(ScheduledQueueItem.objects.filter(station=station, status__in=("playing", "committed", "prepared", "planned"))
                 .select_related("track", "track__cue_points").order_by("position", "created_at"))
    clock, previous, out = now, None, []
    speech_gaps = _speech_gaps(station, items)
    for item in items:
        if item.item_type == "track" and item.track_id:
            try:
                cues = item.track.cue_points
                length = max(cues.cue_out - cues.cue_in, Decimal("0"))
            except Exception:
                length = item.track.duration or item.estimated_duration
            if item.status == "playing":
                started = (PlaybackEvent.objects.filter(queue_item=item, event="started").order_by("-occurred_at")
                           .values_list("occurred_at", flat=True).first()) or now
                clock = max(now, started + timedelta(seconds=float(length)))
            else:
                if previous is not None:
                    out.append((previous, item, clock))
                clock = clock + timedelta(seconds=float(length))
            previous = item
        elif item.item_type == "jingle":
            clock = clock + timedelta(seconds=float(item.estimated_duration or 0))  # jingle gap only
        elif item.item_type == "advert":
            length = timedelta(seconds=float(item.estimated_duration or 0))  # played whole
            if item.status == "playing":
                started = (PlaybackEvent.objects.filter(queue_item=item, event="started").order_by("-occurred_at")
                           .values_list("occurred_at", flat=True).first()) or now
                clock = max(now, started + length)
            else:
                if advert_starts is not None:
                    advert_starts[item.pk] = clock
                clock = clock + length
        elif item.pk in speech_gaps:
            clock = clock + timedelta(seconds=speech_gaps[item.pk])  # speech-only gap before the next song
    return out


def _speech_gaps(station, items):
    """{speech overlay id: seconds of speech-only gap it leaves before the next
    song} from its mix plan (0 when it ends on the next song's vocal cue)."""
    from playout.services import SPEECH_TYPES, bed_for, preview_transition
    from playout.transitions import to_ms
    gaps, previous = {}, None
    for index, item in enumerate(items):
        if item.item_type == "track" and item.track_id:
            previous = item
        elif item.item_type in SPEECH_TYPES and previous is not None:
            upcoming = next((i for i in items[index + 1:] if i.item_type == "track" and i.track_id), None)
            if upcoming is None:
                continue
            try:
                plan, _ = preview_transition(station, previous.track, upcoming.track, to_ms(item.estimated_duration or 0),
                                             bed=bed_for(item)[0])
                gaps[item.pk] = float(plan.to_dict()["timeline"]["gap_between_songs"])
            except Exception:
                continue
    return gaps


def overlay_timings(station, now=None):
    """{overlay item id: when it is expected to air} for queued jingles,
    AI DJ links, traffic and shoutouts: the mix plan for its transition placed
    on the clock using song_start_estimates. Estimates only; the exact timing
    is recalculated when the engine reserves the songs."""
    from playout.services import OVERLAY_TYPES, bed_for, preview_transition
    from playout.transitions import to_ms
    now = now or timezone.now()
    advert_starts = {}
    starts = {next_item.pk: eta for _, next_item, eta in song_start_estimates(station, now, advert_starts)}
    items = list(ScheduledQueueItem.objects.filter(station=station, status__in=("playing", "committed", "prepared", "planned"))
                 .select_related("track", "track__cue_points").order_by("position", "created_at"))
    out, previous = {}, None
    for index, item in enumerate(items):
        if item.item_type not in OVERLAY_TYPES:
            previous = item  # a song, or an advert / speech segment
            continue
        if previous is None:
            continue
        upcoming = next((i for i in items[index + 1:] if i.item_type not in OVERLAY_TYPES), None)
        if upcoming is None:
            continue
        if upcoming.item_type == "advert":
            # An ad break's opening jingle: it ends as the first advert starts.
            if upcoming.pk in advert_starts:
                length = float((item.playout_payload or {}).get("source_duration") or 0)
                ends = advert_starts[upcoming.pk]
                out[str(item.pk)] = {"starts_at": (ends - timedelta(seconds=length)).isoformat(), "ends_at": ends.isoformat(),
                                     "next_song_at": ends.isoformat(), "before_previous_end": 0.0, "gap": 0.0, "duration": length,
                                     "previous": _label(previous), "next": "the ad break", "previous_playing": previous.status == "playing",
                                     "bed_starts_at": None}
            continue
        if not (upcoming.item_type == "track" and upcoming.track_id) or upcoming.pk not in starts:
            continue
        payload = item.playout_payload or {}
        length = Decimal(str(payload.get("source_duration") or item.estimated_duration or 0))
        try:
            plan, _ = preview_transition(station, previous.track if previous.item_type == "track" else None,
                                         upcoming.track, to_ms(length), bed=bed_for(item)[0])
        except ValueError:
            continue
        details = plan.to_dict()
        t = {k: float(v) for k, v in details["timeline"].items()}
        # starts[upcoming] is the end of the previous song plus a jingle's gap.
        gap = float(item.estimated_duration or 0) if item.item_type == "jingle" else t["gap_between_songs"]
        song_a_end = starts[upcoming.pk] - timedelta(seconds=gap)
        origin = song_a_end - timedelta(seconds=t["song_a_end"])
        at = lambda key: (origin + timedelta(seconds=t[key])).isoformat()
        out[str(item.pk)] = {
            "starts_at": at("jingle_start"), "ends_at": at("jingle_end"), "next_song_at": at("song_b_start"),
            "before_previous_end": round(t["song_a_end"] - t["jingle_start"], 1),
            "gap": t["gap_between_songs"], "duration": float(length),
            "previous": _label(previous),
            "next": f"{upcoming.track.artist} - {upcoming.track.title}",
            "previous_playing": previous.status == "playing",
            "bed_starts_at": (origin + timedelta(seconds=float(details["bed"]["start"]))).isoformat() if details.get("bed") else None,
        }
    return out



def _label(item):
    if item.track_id:
        return f"{item.track.artist} - {item.track.title}"
    return (item.playout_payload or {}).get("title") or item.item_type.title()


def queue_start_times(station, now=None, timings=None):
    """{item id: estimated start (ISO)} for everything in the live queue:
    the song on air from when it started, later songs from song_start_estimates,
    overlays from their mix plan."""
    from playout.models import PlaybackEvent
    now = now or timezone.now()
    adverts = {}
    out = {str(next_item.pk): eta.isoformat() for _, next_item, eta in song_start_estimates(station, now, adverts)}
    out.update({str(pk): eta.isoformat() for pk, eta in adverts.items()})
    for item_id, timing in (overlay_timings(station, now) if timings is None else timings).items():
        out[item_id] = timing.get("bed_starts_at") or timing["starts_at"]  # a bed starts first
    for item in ScheduledQueueItem.objects.filter(station=station, status="playing"):
        started = (PlaybackEvent.objects.filter(queue_item=item, event="started").order_by("-occurred_at")
                   .values_list("occurred_at", flat=True).first())
        if started:
            out[str(item.pk)] = started.isoformat()
    return out


BREAKING_TYPES = ("advert", "traffic")


def open_song_changes(station, now=None):
    """[(previous song item, next song item, estimated start, items between)]
    for song changes the engine has not reserved yet (next song prepared)."""
    items = list(ScheduledQueueItem.objects.filter(station=station, status__in=("playing", "committed", "prepared", "planned"))
                 .order_by("position", "created_at"))
    between, current = {}, []
    for item in items:
        if item.item_type == "track" and item.track_id:
            between[item.pk], current = current, []
        else:
            current.append(item)
    return [(p, n, eta, between.get(n.pk, [])) for p, n, eta in song_start_estimates(station, now)
            if n.status in ("prepared", "planned")]


def change_is_taken(between):
    """A song change already used by an ad break, traffic, shoutouts or a
    hand-placed jingle. (Automatic jingles and AI DJ links can be replaced.)"""
    for item in between:
        if item.item_type in BREAKING_TYPES:
            return True
        if item.item_type == "presenter" and (item.playout_payload or {}).get("kind") != "dj_link":
            return True
        if item.item_type == "jingle" and item.manual:
            return True
    return False
