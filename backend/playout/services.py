from dataclasses import dataclass, field
from datetime import timedelta
from typing import Optional

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from scheduling.models import ScheduledQueueItem
from .models import PlaybackEvent
from .transitions import (
    ENGINE_MARGIN_MS, ITEM_ROLES, ROLE_MUSIC, ROLE_OVERLAY, BedSettings, MixingSettings, TrackCues, item_role,
    half_length_cap, liquidsoap_annotations, ms_to_seconds, plan_transition, resolve_outro, segment_windows,
    to_ms, transition_window_ms,
)

MEDIA_ROOT_IN_ENGINE = "/app/media/"
OVERLAY_TYPES = [item_type for item_type, role in ITEM_ROLES.items() if role == ROLE_OVERLAY]
SPEECH_TYPES = ("presenter", "traffic")
PENDING = ("planned", "preparing", "prepared", "committed")


# ---------------------------------------------------------------------------
# Model adapters
# ---------------------------------------------------------------------------

def mixing_for_station(station) -> MixingSettings:
    station_settings = getattr(station, "settings", None)
    return MixingSettings.from_mapping(station_settings.mixing() if station_settings else {})


def track_cues(track) -> Optional[TrackCues]:
    """Cue metadata for a track, or None when the track has no cue record.

    Values are passed through unchanged. Validation and the fallback policy
    live in ``playout.transitions`` so they are identical everywhere.
    """
    if track is None:
        return None
    try:
        cues = track.cue_points
    except track.__class__.cue_points.RelatedObjectDoesNotExist:
        return TrackCues(duration_ms=to_ms(track.duration) if track.duration else None)
    return TrackCues(
        duration_ms=to_ms(track.duration) if track.duration else None,
        cue_in_ms=to_ms(cues.cue_in),
        cue_out_ms=to_ms(cues.cue_out),
        outro_start_ms=to_ms(cues.outro_start),
        vocal_start_ms=to_ms(cues.vocal_start),
        has_vocals=cues.has_vocals,
    )


def jingle_duration_ms(item) -> int:
    payload = item.playout_payload or {}
    value = payload.get("source_duration") or item.estimated_duration
    return to_ms(value)


def overlay_uri(item) -> str:
    from music.azuracast import media_file
    payload = item.playout_payload or {}
    if payload.get("azuracast_path"):
        return media_file(payload["azuracast_path"])
    uri = payload.get("uri", "")
    return MEDIA_ROOT_IN_ENGINE + uri.lstrip("/") if uri else ""


def asset_uri(asset) -> str:
    from music.azuracast import media_file
    if asset.azuracast_path:
        return media_file(asset.azuracast_path)
    return MEDIA_ROOT_IN_ENGINE + asset.file.name if asset.file else ""


def bed_for(item):
    """(BedSettings, engine URI) when a music bed plays under this overlay
    (traffic with the bed switched on), else (None, "")."""
    if item is None or item.item_type != "traffic":
        return None, ""
    return station_bed(item.station)


def station_bed(station):
    """The station's traffic bed as (BedSettings, engine URI), or (None, "")."""
    from traffic.services import settings_for
    settings = settings_for(station)
    asset = settings.bed_asset
    if not settings.bed_enabled or asset is None or not asset.enabled or not asset.duration:
        return None, ""
    uri = asset_uri(asset)
    if not uri:
        return None, ""
    return BedSettings(
        bed_ms=to_ms(asset.duration), start_offset_ms=to_ms(settings.bed_start_offset_seconds),
        lead_ms=max(0, to_ms(settings.bed_lead_seconds)), lead_volume=float(settings.bed_lead_volume),
        under_voice_volume=float(settings.bed_under_voice_volume), fade_out_ms=max(0, to_ms(settings.bed_fade_out_seconds)),
        intro_volume=float(settings.bed_intro_volume),
    ), uri


def track_uri(track) -> str:
    """Where the engine reads a track: AzuraCast's media folder when linked."""
    from music.azuracast import media_file
    if track.azuracast_path:
        return media_file(track.azuracast_path)
    return MEDIA_ROOT_IN_ENGINE + track.file.name


def is_carrier(item):
    """An item an overlay can ride into: a song, or an advert (the opening
    jingle of an ad break is mixed over Song A and ends as the advert starts)."""
    return (item_role(item.item_type) == ROLE_MUSIC and item.track_id) or item.item_type == "advert"


def item_cues(item):
    """Cue metadata for a carrier: a song's cues, or an advert as a 'song'
    with no intro (nothing is mixed over an advert)."""
    if item is None:
        return None
    if item.item_type == "track":
        return track_cues(item.track)
    if item.item_type == "advert":
        payload = item.playout_payload or {}
        try:
            length = to_ms(payload.get("source_duration") or item.estimated_duration)
        except ValueError:
            return None
        return TrackCues(duration_ms=length, cue_in_ms=0, cue_out_ms=length, outro_start_ms=length, vocal_start_ms=0)
    return None


def following_music(station, item):
    """(overlay, next carrier: song or advert) after ``item`` in queue order."""
    overlay = None
    upcoming = (
        ScheduledQueueItem.objects.filter(station=station, position__gt=item.position, status__in=PENDING)
        .select_related("track", "track__cue_points")
        .order_by("position", "created_at")[:3]
    )
    for candidate in upcoming:
        role = item_role(candidate.item_type)
        if role == ROLE_OVERLAY and overlay is None:
            overlay = candidate
            continue
        if is_carrier(candidate):
            return overlay, candidate
        break
    return overlay, None


def previous_music(station, item):
    """The item the engine played (or is playing) before ``item``.

    Overlays are skipped (they ride on a transition). The result can be a
    segment such as a traffic report: segments have no cue metadata and are
    treated as having a zero-length outro, so nothing is mixed over speech.
    """
    return (
        ScheduledQueueItem.objects.filter(
            station=station, position__lt=item.position, status__in=("committed", "playing", "played"),
        )
        .exclude(item_type__in=OVERLAY_TYPES)
        .select_related("track", "track__cue_points")
        .order_by("-position", "-created_at")
        .first()
    )


def _cues_of(item):
    """Cue metadata for a queue item; segments (speech) have none."""
    if item is None or item.item_type != "track":
        return None
    return track_cues(item.track)


# ---------------------------------------------------------------------------
# Transition planning
# ---------------------------------------------------------------------------

def preview_transition(station, song_a, song_b, jingle_ms, window_limit_ms=None, bed=None):
    """Full transition schedule for Song A -> jingle -> Song B (tracks may be None)."""
    mixing = mixing_for_station(station)
    a, b = track_cues(song_a), track_cues(song_b)
    min_ms = bed.fade_out_ms if bed else 0
    window = transition_window_ms(a, b, mixing, min_ms=min_ms) if window_limit_ms is None else window_limit_ms
    plan = plan_transition(a, b, jingle_ms, mixing, window_limit_ms=window, bed=bed)
    return plan, window


def _playback_cues(track):
    """liq_cue_in/out for a track, omitted when the cue range is unusable so
    poor metadata never truncates audio."""
    cues = track_cues(track)
    if cues is None or cues.duration_ms is None or cues.cue_in_ms is None or cues.cue_out_ms is None:
        return {}
    if not (0 <= cues.cue_in_ms < cues.cue_out_ms <= cues.duration_ms):
        return {}
    return {"liq_cue_in": ms_to_seconds(cues.cue_in_ms), "liq_cue_out": ms_to_seconds(cues.cue_out_ms)}


def _music_metadata(item, mixing):
    """Metadata for a music item's own end-of-track transition."""
    station = item.station
    cues = track_cues(item.track)
    overlay, nxt = following_music(station, item)
    bed, _ = bed_for(overlay)
    window = transition_window_ms(cues, item_cues(nxt), mixing,
                                  overlay_follows=overlay is not None, min_ms=bed.fade_out_ms if bed else 0)
    payload = dict(item.playout_payload or {})
    payload["engine_window_ms"] = window
    item.playout_payload = payload
    metadata = {
        **_playback_cues(item.track),
        # AzuraCast's feedback looks the play up by StationMedia id.
        **({"media_id": str(item.track.azuracast_media_id),
            "song_id": item.track.azuracast_song_id} if item.track.azuracast_media_id else {}),
        "liq_cross_duration": ms_to_seconds(window),
        "sad_outro": ms_to_seconds(resolve_outro(cues).value_ms),
    }
    # `liq_cross_duration` would also set this item's *start* buffer. The
    # incoming transition must use the outgoing song's window instead, or a
    # short value here would truncate it.
    previous = previous_music(station, item)
    incoming = (previous.playout_payload or {}).get("engine_window_ms") if previous else None
    if incoming is not None:
        playable = _playable_ms_for(item.track)
        start = int(incoming) if playable is None else min(int(incoming), half_length_cap(playable))
        metadata["liq_cross_start_duration"] = ms_to_seconds(start)
    return metadata


def _playable_ms_for(track):
    cues = track_cues(track)
    if cues is None or not cues.duration_ms:
        return None
    cue_in = cues.cue_in_ms or 0
    cue_out = cues.cue_out_ms if cues.cue_out_ms is not None else cues.duration_ms
    if not (0 <= cue_in < cue_out <= cues.duration_ms):
        return cues.duration_ms
    return cue_out - cue_in


def _overlay_metadata(item, overlay, mixing):
    """Plan Song A -> overlay -> ``item`` and return Song B's annotations."""
    station = item.station
    previous = previous_music(station, item)
    a_cues = _cues_of(previous)
    b_cues = item_cues(item)
    bed, bed_uri = bed_for(overlay)
    # The engine window is min(Song A's end buffer, Song B's start buffer).
    window = transition_window_ms(a_cues, b_cues, mixing, min_ms=bed.fade_out_ms if bed else 0)
    a_window = (previous.playout_payload or {}).get("engine_window_ms") if previous else None
    if a_window is not None:
        window = min(window, int(a_window))
    elif previous is not None:
        # Song A was claimed without a recorded window (for example before an
        # upgrade): its buffer is its own outro.
        window = min(window, resolve_outro(a_cues).value_ms + ENGINE_MARGIN_MS)
    plan = plan_transition(a_cues, b_cues, jingle_duration_ms(overlay), mixing, window_limit_ms=window, bed=bed)
    if previous is not None and previous.item_type != "track":
        plan.fallbacks = [f for f in plan.fallbacks if not f.startswith("missing_cues:no_outro")] + ["after_segment:no_overlap_with_speech"]
        plan.warnings = [w for w in plan.warnings if not w.startswith("Song A has no cue metadata")]
    uri = overlay_uri(overlay)
    annotations = liquidsoap_annotations(plan, window, uri, str(overlay.id), str(previous.id) if previous else "",
                                         bed_uri=bed_uri if bed else "")
    annotations.update(overlay_announcement(overlay))
    overlay.playout_payload = {
        **(overlay.playout_payload or {}),
        "carrier": str(item.id),
        "transition_from": str(previous.id) if previous else None,
        "engine_window_ms": window,
        "transition": plan.to_dict(),
    }
    return annotations


@dataclass
class Claim:
    item: ScheduledQueueItem
    overlay: Optional[ScheduledQueueItem] = None
    metadata: dict = field(default_factory=dict)


def playout_metadata(item, overlay=None):
    """Engine metadata for ``item``. Mutates (but does not save) playout_payload."""
    mixing = mixing_for_station(item.station)
    metadata = {"item_type": item.item_type}
    if item.item_type == "track" and item.track_id:
        metadata.update(_music_metadata(item, mixing))
        if overlay is not None:
            metadata.update(_overlay_metadata(item, overlay, mixing))
    elif item.item_type == "advert":
        # Played whole, never crossfaded: sequential like speech; only an
        # ad break's opening jingle may ride into it.
        metadata.update(_segment_metadata(item, mixing))
        metadata.update(_advert_metadata(item))
        if overlay is not None:
            metadata.update(_overlay_metadata(item, overlay, mixing))
    elif item.item_type in SPEECH_TYPES or item_role(item.item_type) == "segment":
        # Speech played on its own (an overlay with no song after it).
        metadata.update(_segment_metadata(item, mixing))
    return metadata


def _advert_metadata(item):
    """AzuraCast logs each advert play by its media id (proof of play)."""
    payload = item.playout_payload or {}
    data = {}
    if payload.get("asset_id"):
        from production.models import AudioAsset
        asset = AudioAsset.objects.filter(id=payload["asset_id"]).first()
        if asset and asset.azuracast_media_id:
            data["media_id"] = str(asset.azuracast_media_id)
    return data


def announce_overlay(item) -> bool:
    """Whether this item's metadata goes to AzuraCast (station toggles)."""
    if item.item_type == "advert":
        from adverts.services import settings_for
        return settings_for(item.station).announce
    settings = getattr(item.station, "settings", None)
    if settings is None:
        return False
    return {"jingle": settings.announce_jingles, "traffic": settings.announce_traffic,
            "presenter": settings.announce_shoutouts}.get(item.item_type, False)


def overlay_announcement(item) -> dict:
    """Metadata the engine announces when an overlay starts (if enabled)."""
    payload = item.playout_payload or {}
    if not announce_overlay(item):
        return {"sad_overlay_announce": "0"}
    data = {"sad_overlay_announce": "1", "sad_overlay_title": payload.get("title") or item.item_type.title(),
            "sad_overlay_artist": payload.get("artist") or item.station.name}
    if item.item_type == "jingle" and payload.get("asset_id"):
        from production.models import AudioAsset
        asset = AudioAsset.objects.filter(id=payload["asset_id"]).first()
        if asset and asset.azuracast_media_id:
            data["sad_overlay_media_id"] = str(asset.azuracast_media_id)  # logs the jingle in AzuraCast's history
    return data


def _segment_metadata(item, mixing):
    """Speech segments (traffic, shoutouts) never overlap music."""
    overlay, nxt = following_music(item.station, item)
    overlay_window = transition_window_ms(None, item_cues(nxt), mixing) if overlay else None
    duration = to_ms(item.estimated_duration) if item.estimated_duration else None
    start, end = segment_windows(duration, overlay_window)
    payload = dict(item.playout_payload or {})
    payload["engine_window_ms"] = end
    item.playout_payload = payload
    metadata = {"liq_cross_duration": ms_to_seconds(end), "liq_cross_start_duration": ms_to_seconds(start), "sad_outro": "0.000",
                # Speech on its own still follows the announce toggles.
                "sad_announce": "1" if announce_overlay(item) else "0"}
    return metadata


def _missing_audio(item):
    """Why an item's audio cannot be played, or None."""
    import os
    if item.item_type == "track" and item.track_id:
        uri = track_uri(item.track)
        if uri.startswith(MEDIA_ROOT_IN_ENGINE):
            return None  # local media: checked by the engine as before
        if not os.path.isfile(uri):
            return f"Audio file for {item.track} was not found ({uri}). Check AzuraCast's library and the media mount."
    if item.item_type == "advert":
        uri = overlay_uri(item)
        if uri and not uri.startswith(MEDIA_ROOT_IN_ENGINE) and not os.path.isfile(uri):
            return f"Advert file {uri} was not found. Check AzuraCast's Adverts folder and the media mount."
    return None


def _link_mismatch(overlay, carrier):
    """An AI DJ link names two songs: refuse it if the queue changed since."""
    expected = (overlay.playout_payload or {}).get("link_between")
    if not expected:
        return None
    previous = previous_music(overlay.station, carrier)
    actual = [str(previous.track_id) if previous and previous.track_id else None, str(carrier.track_id)]
    if actual != expected:
        return "The songs around this AI DJ link changed after it was written, so it was not played."
    return None


def _overlay_problem(overlay):
    if not overlay_uri(overlay):
        return "The overlay has no audio file."
    try:
        if jingle_duration_ms(overlay) <= 0:
            return "The overlay duration is unknown, so it cannot be placed safely."
    except ValueError as exc:
        return str(exc)
    return None


@transaction.atomic
def claim_next(station) -> Optional[Claim]:
    """Reserve the next item for the engine.

    An overlay item (jingle) is never handed to the engine as a track of its
    own. It is claimed together with the music item that follows it, and
    travels as a transition plan on that item. An overlay with no following
    music item plays as a stand-alone item.
    """
    # A Liquidsoap restart can strand items that were reserved but never
    # announced as started. Lock only the stale rows this transaction can
    # acquire so concurrent Liquidsoap prefetch requests cannot deadlock while
    # trying to release the same reservation.
    lease_cutoff = timezone.now() - timedelta(seconds=settings.PLAYOUT_COMMIT_LEASE_SECONDS)
    stale_ids = list(
        ScheduledQueueItem.objects.select_for_update(skip_locked=True)
        .filter(station=station, status="committed", updated_at__lt=lease_cutoff)
        .values_list("pk", flat=True)
    )
    if stale_ids:
        stale = ScheduledQueueItem.objects.filter(pk__in=stale_ids)
        # An overlay whose carrier already started can no longer be placed
        # (for example the engine restarted onto the carrier): never replay
        # it later as a stray item.
        missed = [
            item.pk for item in stale.filter(item_type__in=OVERLAY_TYPES)
            if ScheduledQueueItem.objects.filter(
                station=station, id=(item.playout_payload or {}).get("carrier"),
                status__in=("playing", "played", "skipped", "failed"),
            ).exists()
        ]
        if missed:
            ScheduledQueueItem.objects.filter(pk__in=missed).update(status="skipped", error="Transition was not played by the engine.")
        stale.exclude(pk__in=missed).update(status="prepared")
    candidates = []
    for candidate in (ScheduledQueueItem.objects.select_for_update(skip_locked=True)
                      .filter(station=station, status__in=("prepared", "planned"))
                      .select_related("track", "track__cue_points", "station__settings")
                      .order_by("position", "created_at")[:12]):
        problem = _missing_audio(candidate)
        if problem:
            # Never hand the engine a file it cannot open: it would drop the
            # item and ask again, silently burning the queue.
            candidate.status, candidate.error = "failed", problem
            candidate.save(update_fields=["status", "error", "updated_at"])
            from core.models import SystemEvent
            SystemEvent.objects.create(station=station, category="playout", level="error", message=problem)
            continue
        candidates.append(candidate)
        if len(candidates) == 4:
            break
    if not candidates:
        return None
    item, overlay = candidates[0], None
    if item_role(item.item_type) == ROLE_OVERLAY and len(candidates) > 1:
        # One overlay per transition: further overlays queued before the same
        # song (e.g. a hand-added jingle behind a shoutout) are skipped.
        stacked = []
        for nxt in candidates[1:]:
            if item_role(nxt.item_type) != ROLE_OVERLAY:
                break
            stacked.append(nxt)
        carrier = candidates[1 + len(stacked)] if len(candidates) > 1 + len(stacked) else None
        if carrier is not None and stacked and is_carrier(carrier):
            for extra in stacked:
                extra.status, extra.error = "skipped", f"Only one overlay per transition; {item.item_type} {item.id} was used."
                extra.save(update_fields=["status", "error", "updated_at"])
        if carrier is not None and is_carrier(carrier):
            problem = _overlay_problem(item) or _link_mismatch(item, carrier)
            if problem:
                # Never guess a placement: drop the overlay, keep the music.
                item.status, item.error = "failed", problem
                item.save(update_fields=["status", "error", "updated_at"])
                _sync_link(item, "skipped", problem)
            else:
                overlay = item
            item = carrier
    metadata = playout_metadata(item, overlay)
    now = timezone.now()
    for claimed in filter(None, (overlay, item)):
        claimed.status = "committed"
        claimed.updated_at = now
        claimed.save(update_fields=["status", "updated_at", "playout_payload"])
    return Claim(item=item, overlay=overlay, metadata=metadata)


# ---------------------------------------------------------------------------
# Engine events
# ---------------------------------------------------------------------------

def _overlays_carried_by(station, item):
    return ScheduledQueueItem.objects.filter(
        station=station, item_type__in=OVERLAY_TYPES, playout_payload__carrier=str(item.id),
    ).values_list("pk", flat=True)


@transaction.atomic
def release_engine_reservations(station):
    """Liquidsoap (re)started: everything the previous instance reserved but
    did not finish is gone from its memory. Reserved items go back to the
    queue; the item that was on air when it stopped counts as played."""
    released = ScheduledQueueItem.objects.filter(station=station, status="committed").update(status="prepared")
    ScheduledQueueItem.objects.filter(station=station, status="playing").update(status="played")
    return released


@transaction.atomic
def record_event(station, queue_item_id, event, metadata=None):
    if event == "engine_started":
        released = release_engine_reservations(station)
        return PlaybackEvent.objects.create(station=station, event=event, occurred_at=timezone.now(),
                                            metadata={**(metadata or {}), "released": released})
    item = ScheduledQueueItem.objects.select_for_update().filter(station=station, id=queue_item_id).first()
    now = timezone.now()
    playback = PlaybackEvent.objects.create(station=station, queue_item=item, track=item.track if item else None, event=event, occurred_at=now, metadata=metadata or {})
    if item and event == "started":
        # Overlays riding on this item finish on their own event.
        carried = list(_overlays_carried_by(station, item))
        ScheduledQueueItem.objects.filter(station=station, status="playing").exclude(pk=item.pk).exclude(pk__in=carried).update(status="played")
        ScheduledQueueItem.objects.filter(station=station, status="committed", position__lt=item.position).exclude(pk=item.pk).exclude(pk__in=carried).update(status="skipped")
        item.status="playing"; item.updated_at=now; item.save(update_fields=["status", "updated_at"])
        if item.track:
            item.track.last_played=now; item.track.play_count=F("play_count")+1; item.track.save(update_fields=["last_played", "play_count"])
    elif item and event == "overlay_started":
        if item.status in ("committed", "prepared", "planned"):
            item.status = "playing"; item.updated_at = now; item.save(update_fields=["status", "updated_at"])
    elif item and event in ("finished", "overlay_finished", "skipped", "failed"):
        item.status = "played" if event in ("finished", "overlay_finished") else event
        item.updated_at=now; item.save(update_fields=["status", "updated_at"])
        _sync_link(item, item.status)
    return playback


def upcoming_songs(station, limit=6):
    """The song on air followed by the next songs, in play order, with their
    AzuraCast ids (read by the AzuraCast plugin for "Playing Next")."""
    current = ScheduledQueueItem.objects.filter(station=station, status="playing", item_type="track").select_related("track").first()
    upcoming = (ScheduledQueueItem.objects.filter(station=station, status__in=("committed", "prepared", "planned"), item_type="track")
                .exclude(pk=current.pk if current else None).select_related("track").order_by("position", "created_at")[:limit])
    rows = []
    for item in [current] + list(upcoming):
        track = item.track if item else None
        rows.append({"media_id": track.azuracast_media_id if track else None, "song_id": track.azuracast_song_id if track else "",
                     "artist": track.artist if track else "", "title": track.title if track else ""})
    return rows


def _sync_link(item, status, error=""):
    """Keep an AI DJ link's status in step with its queue item."""
    if item.item_type != "presenter" or (item.playout_payload or {}).get("kind") != "dj_link":
        return
    from presenters.models import PresenterLink
    fields = {"status": status if status in ("played", "skipped", "failed") else "queued"}
    if error:
        fields["error"] = error
    PresenterLink.objects.filter(queue_item=item).update(**fields)


# ---------------------------------------------------------------------------
# Engine restart
# ---------------------------------------------------------------------------

ENGINE_CONTROL = ("liquidsoap", 1234)


@transaction.atomic
def clear_queue(station, reason="Cleared by an engine restart."):
    """Take everything out of the live queue (the engine is about to restart),
    and put linked AI DJ links, shoutouts, traffic and ad breaks back in a
    state the dashboard can act on. Returns how many items were cleared."""
    from adverts.models import AdBreak
    from presenters.models import PresenterLink
    from shoutouts.models import Shoutout
    from traffic.models import TrafficReport
    items = ScheduledQueueItem.objects.select_for_update().filter(
        station=station, status__in=("playing", "committed", "prepared", "planned", "preparing"))
    ids = list(items.values_list("pk", flat=True))
    items.filter(status="playing").update(status="skipped", error=reason)
    ScheduledQueueItem.objects.filter(pk__in=ids).exclude(status="skipped").update(status="cancelled", error=reason)
    PresenterLink.objects.filter(queue_item_id__in=ids, status="queued").update(status="skipped", error=reason)
    # Voiced audio is kept: shoutouts and traffic can be added to the queue again.
    Shoutout.objects.filter(queue_item_id__in=ids, status="queued").update(status="voiced", queue_item=None)
    reports = list(TrafficReport.objects.filter(scheduledqueueitem__in=ids, status="queued").distinct())
    TrafficReport.objects.filter(pk__in=[r.pk for r in reports]).update(status="ready")
    cleared_breaks = []
    for ad_break in AdBreak.objects.filter(station=station, status="queued"):
        if any(i in {str(x) for x in ids} for i in ad_break.queue_items):
            ad_break.status, ad_break.error = "removed", reason
            ad_break.save(update_fields=["status", "error", "updated_at"])
            cleared_breaks.append(ad_break)
    # Scheduled breaks and reports whose time has not passed go back in line,
    # so the scheduler places them again in the fresh queue (a report reuses
    # its audio).
    _reschedule(station, [b.scheduled_for for b in cleared_breaks if b.scheduled_for],
                [r.scheduled_for for r in reports if r.scheduled_for])
    return len(ids)


def _reschedule(station, ad_slots, traffic_slots):
    from adverts.services import MISSED_AFTER_MINUTES, settings_for as advert_settings
    from traffic.services import settings_for as traffic_settings
    cutoff = timezone.now() - timedelta(minutes=MISSED_AFTER_MINUTES)
    for settings, slots in ((advert_settings(station), ad_slots), (traffic_settings(station), traffic_slots)):
        pending = [slot for slot in slots if slot >= cutoff]
        if pending and settings.last_scheduled_slot and settings.last_scheduled_slot >= min(pending):
            settings.last_scheduled_slot = min(pending) - timedelta(seconds=1)
            settings.save(update_fields=["last_scheduled_slot", "updated_at"])


def engine_command(command, timeout=3):
    """Send one command to Liquidsoap's control channel; returns its reply."""
    import socket
    with socket.create_connection(ENGINE_CONTROL, timeout=timeout) as control:
        control.sendall(command.encode() + b"\nquit\n")
        return control.recv(4096).decode("utf-8", "replace")


def restart_engine(station):
    """Clear the queue, build a fresh one, then restart Liquidsoap.

    Returns {"cleared", "queued", "engine"}. The queue is cleared first so the
    new engine instance starts on the fresh queue; if the engine cannot be
    reached the queue is still fresh and it is reported."""
    from core.models import SystemEvent
    from scheduling.services import replenish_station
    cleared = clear_queue(station)
    queued = replenish_station(station, reset_jingles=True)
    # Put due ad breaks / traffic back straight away rather than within a minute.
    try:
        from adverts.services import run_schedule as run_ads
        run_ads(station)
        from traffic.tasks import run_traffic_schedules
        run_traffic_schedules.delay()
    except Exception:  # the next scheduler run picks them up anyway
        pass
    try:
        from music.azuracast import configured, sync_upcoming_queue
        if configured():
            sync_upcoming_queue(station)  # AzuraCast's "Playing Next" follows the new queue
    except Exception:  # never block a restart on AzuraCast
        pass
    try:
        reply = engine_command("sad.restart")
        engine = "restarting" if "Restarting" in reply else f"unexpected reply: {reply.strip()[:200]}"
    except OSError as exc:
        engine = f"not reachable: {exc}"
    SystemEvent.objects.create(station=station, category="playout", level="warning",
                               message=f"Engine restart from the dashboard: {cleared} queue items cleared, {queued} queued, engine {engine}.")
    return {"cleared": cleared, "queued": queued, "engine": engine}
