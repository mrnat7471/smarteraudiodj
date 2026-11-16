"""Scheduled ad breaks.

A break plays *every* advert in AzuraCast's Adverts folder, back to back and
never crossfaded (adverts are sequential segments, like speech). It can be
wrapped in an opening and a closing jingle; those are overlays, mixed like any
jingle: the opening one over Song A's outro, ending as the first advert starts;
the closing one starting as the last advert ends and finishing on Song B's
vocal cue.

Breaks go in front of the song whose estimated start is nearest each scheduled
time (the schedule uses the same slot logic as traffic), LEAD_MINUTES ahead,
before the engine reserves that song.
"""

from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from core.models import SystemEvent
from production.models import AudioAsset
from scheduling.models import ScheduledQueueItem

from .models import AdBreak, AdvertSettings

LEAD_MINUTES = 15
MISSED_AFTER_MINUTES = 15
MUTABLE = ("planned", "preparing", "prepared")
# Opening/closing: from the Jingles, Non-rotation jingles or Beds folder (only
# "jingle" assets are ever rotated between songs).
BREAK_JINGLE_TYPES = ("jingle", "jingle_nonrotation", "traffic_bed")


def settings_for(station):
    settings, _ = AdvertSettings.objects.get_or_create(station=station)
    return settings


def adverts(station):
    return list(AudioAsset.objects.filter(station=station, asset_type="advert", enabled=True).order_by("name"))


def play_order(station, settings):
    """Every advert, rotated each break so no advert is always first."""
    ads = adverts(station)
    if not ads:
        return []
    start = settings.breaks_made % len(ads)
    return ads[start:] + ads[:start]


def _payload(station, asset, **extra):
    return {"uri": asset.file.name if asset.file else "", "azuracast_path": asset.azuracast_path, "asset_id": str(asset.id),
            "title": asset.name, "artist": station.name, "source_duration": str(asset.duration), **extra}


def _usable_jingle(asset):
    return asset is not None and asset.enabled and asset.asset_type in BREAK_JINGLE_TYPES and asset.duration


def choose_change(station, target, now=None):
    """The open song change nearest ``target`` that nothing else has taken:
    (previous song item, next song item, eta, items between) or None."""
    from scheduling.services import change_is_taken, open_song_changes
    changes = [c for c in open_song_changes(station, now) if not change_is_taken(c[3])]
    if not changes:
        return None
    return min(changes, key=lambda c: abs((c[2] - target).total_seconds()))


@transaction.atomic
def insert_break(station, change, scheduled_for=None, automatic=True):
    """Queue [opening jingle] + every advert + [closing jingle] in front of the
    change's next song. Returns the AdBreak."""
    from presenters.models import PresenterLink
    from playout.services import item_cues
    from playout.transitions import resolve_intro, resolve_outro
    settings = AdvertSettings.objects.select_for_update().get(pk=settings_for(station).pk)
    previous, next_item, eta, between = change
    next_item = ScheduledQueueItem.objects.select_for_update().get(pk=next_item.pk)
    if next_item.status not in MUTABLE:
        raise ValueError("That song was reserved by the engine meanwhile.")
    ads = play_order(station, settings)
    if not ads:
        raise ValueError("There are no adverts in AzuraCast's Adverts folder.")
    # The break replaces an automatic jingle or AI DJ link at this change.
    for item in between:
        if item.status not in MUTABLE or item.manual:
            continue
        if item.item_type == "jingle":
            item.delete()
        elif item.item_type == "presenter" and (item.playout_payload or {}).get("kind") == "dj_link":
            PresenterLink.objects.filter(queue_item=item).update(status="skipped", error="Replaced by an ad break.")
            item.delete()
    opening = settings.opening_jingle if _usable_jingle(settings.opening_jingle) else None
    closing = settings.closing_jingle if _usable_jingle(settings.closing_jingle) else None
    count = len(ads) + bool(opening) + bool(closing)
    ScheduledQueueItem.objects.filter(station=station, status__in=MUTABLE, position__gte=next_item.position) \
        .update(position=F("position") + count)
    position = next_item.position
    ad_break = AdBreak(station=station, scheduled_for=scheduled_for, automatic=automatic,
                       before_song=f"{next_item.track.artist} - {next_item.track.title}" if next_item.track_id else "")
    created = []

    def add(item_type, asset, gap, **extra):
        nonlocal position
        created.append(ScheduledQueueItem.objects.create(
            station=station, item_type=item_type, position=position, status="prepared", manual=True,
            estimated_duration=gap, playout_payload=_payload(station, asset, ad_break=str(ad_break.id), **extra)))
        position += 1

    if opening:
        outro = Decimal(resolve_outro(item_cues(previous)).value_ms) / 1000 if previous else Decimal("0")
        add("jingle", opening, max(opening.duration - outro, Decimal("0")), role="ad_break_open")
    for ad in ads:
        add("advert", ad, ad.duration)
    if closing:
        from playout.services import track_cues
        intro = Decimal(resolve_intro(track_cues(next_item.track), _mixing(station)).value_ms) / 1000
        add("jingle", closing, max(closing.duration - intro, Decimal("0")), role="ad_break_close")
    ad_break.adverts = [{"name": a.name, "duration": float(a.duration)} for a in ads]
    ad_break.queue_items = [str(i.id) for i in created]
    ad_break.save()
    settings.breaks_made += 1
    settings.save(update_fields=["breaks_made", "updated_at"])
    return ad_break


def _mixing(station):
    from playout.services import mixing_for_station
    return mixing_for_station(station)


def run_schedule(station, now=None):
    """Called every minute. Returns the queued AdBreak, or None."""
    from traffic.schedule import next_slot
    now = now or timezone.now()
    settings = settings_for(station)
    slot = next_slot(settings, station, now)
    if slot is None or slot - now > timedelta(minutes=LEAD_MINUTES):
        return None  # not yet: the queue may not reach that far, and may still change
    change = choose_change(station, slot, now)
    if change is None:
        if slot < now - timedelta(minutes=MISSED_AFTER_MINUTES - 1):
            _handled(settings, slot)
            SystemEvent.objects.create(station=station, category="adverts", level="warning",
                                       message=f"Ad break for {_local(station, slot):%H:%M} was missed: no open song change.")
        return None
    if change[2] - now > timedelta(minutes=LEAD_MINUTES):
        return None  # not yet: the queue may still change
    _handled(settings, slot)
    try:
        return insert_break(station, change, scheduled_for=slot)
    except ValueError as exc:
        SystemEvent.objects.create(station=station, category="adverts", level="warning",
                                   message=f"Ad break for {_local(station, slot):%H:%M} was not queued: {exc}")
        AdBreak.objects.create(station=station, scheduled_for=slot, status="failed", error=str(exc)[:500])
        return None


def make_now(station):
    """An ad break at the first open song change (manual)."""
    from scheduling.services import change_is_taken, open_song_changes
    changes = [c for c in open_song_changes(station) if not change_is_taken(c[3])]
    if not changes:
        raise ValueError("There is no open song change in the queue yet.")
    return insert_break(station, changes[0], automatic=False)


def remove_break(ad_break):
    """Take a queued break out of the queue (items the engine has not reserved)."""
    items = ScheduledQueueItem.objects.filter(id__in=ad_break.queue_items)
    if items.exclude(status__in=MUTABLE + ("cancelled",)).exists():
        raise ValueError("The engine has already reserved part of this break.")
    items.delete()
    ad_break.status = "removed"
    ad_break.save(update_fields=["status", "updated_at"])


def _handled(settings, slot):
    settings.last_scheduled_slot = slot
    settings.save(update_fields=["last_scheduled_slot", "updated_at"])


def _local(station, value):
    return value.astimezone(ZoneInfo(station.timezone or "UTC"))


def describe_next(station, now=None):
    from traffic.schedule import next_slot
    now = now or timezone.now()
    settings = settings_for(station)
    slot = next_slot(settings, station, now)
    if slot is None:
        return None
    data = {"scheduled_for": _local(station, slot).isoformat(), "timezone": station.timezone or "UTC"}
    change = choose_change(station, slot, now)
    if change:
        data.update({"estimated_air_time": _local(station, change[2]).isoformat(),
                     "before_song": f"{change[1].track.artist} - {change[1].track.title}"})
    return data
