"""Scheduled traffic reports.

Times are in the station's timezone. A report can only play at a song change
(it is mixed into the transition like a jingle), so for each scheduled time
the report goes in front of the song whose estimated start is nearest that
time. It is written and voiced LEAD_MINUTES ahead so the data is fresh and
the audio is ready before the engine reserves that song.
"""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone

from core.models import SystemEvent

LEAD_MINUTES = 10        # generate this long before the chosen song change
MISSED_AFTER_MINUTES = 15  # a scheduled time this old is skipped, not caught up


def parse_minutes(text):
    minutes = sorted({int(x) for x in str(text).replace(" ", "").split(",") if x.isdigit() and 0 <= int(x) < 60})
    return minutes


def _active(settings, local_dt):
    if str(local_dt.weekday()) not in settings.schedule_days:
        return False
    start, end, t = settings.schedule_start_time, settings.schedule_end_time, local_dt.time()
    if start == end:
        return True  # all day
    if start < end:
        return start <= t < end
    return t >= start or t < end  # overnight, e.g. 22:00-06:00


def slots_between(settings, tz, start, end):
    """Scheduled times in [start, end) as aware datetimes, ascending."""
    out = []
    local = start.astimezone(tz).replace(second=0, microsecond=0)
    if local < start.astimezone(tz):
        local += timedelta(minutes=1)
    if settings.schedule_mode == "interval":
        step = max(5, settings.schedule_interval_minutes)
        anchor = datetime.combine(local.date(), settings.schedule_start_time, tzinfo=tz) - timedelta(days=1)
        k = max(0, int((local - anchor).total_seconds() // (step * 60)))
        candidate = anchor + timedelta(minutes=step * k)
        while candidate < end:
            if candidate >= start and _active(settings, candidate):
                out.append(candidate)
            candidate += timedelta(minutes=step)
    else:
        minutes = parse_minutes(settings.schedule_minutes)
        hour = local.replace(minute=0)
        while hour < end and minutes:
            for m in minutes:
                candidate = hour.replace(minute=m)
                if start <= candidate < end and _active(settings, candidate):
                    out.append(candidate)
            hour += timedelta(hours=1)
    return out


def next_slot(settings, station, now=None):
    """The next scheduled time not yet handled (may be up to 15 min in the past)."""
    if not settings.schedule_enabled:
        return None
    now = now or timezone.now()
    tz = ZoneInfo(station.timezone or "UTC")
    start = now - timedelta(minutes=MISSED_AFTER_MINUTES)
    if settings.last_scheduled_slot and settings.last_scheduled_slot >= start:
        start = settings.last_scheduled_slot + timedelta(seconds=1)
    slots = slots_between(settings, tz, start, now + timedelta(days=8))  # covers weekly schedules
    return slots[0] if slots else None


def nearest_transition(station, slot, now=None):
    """(previous, next song item, estimated start) of the open song change
    closest to ``slot``; the engine must not have reserved that song yet."""
    from scheduling.services import change_is_taken, open_song_changes
    # Not where an ad break, shoutouts or a hand-placed jingle already are.
    open_changes = [(p, n, eta) for p, n, eta, between in open_song_changes(station, now) if not change_is_taken(between)]
    if not open_changes:
        return None
    return min(open_changes, key=lambda change: abs((change[2] - slot).total_seconds()))


def run_schedule(station, now=None):
    """Called every minute. Returns the queued report, or None."""
    from scheduling.services import insert_overlay_before
    from .services import generate_report, settings_for
    now = now or timezone.now()
    settings = settings_for(station)
    slot = next_slot(settings, station, now)
    if slot is None or slot - now > timedelta(minutes=LEAD_MINUTES + 5):
        # Not yet: with the slot far off, the queue may not reach it and the
        # "nearest" song change could be far too early.
        return None
    change = nearest_transition(station, slot, now)
    if change is None:
        if slot < now - timedelta(minutes=MISSED_AFTER_MINUTES - 1):
            _handled(settings, slot)  # nothing to attach it to; don't retry forever
        return None
    previous, next_item, eta = change
    if eta - now > timedelta(minutes=LEAD_MINUTES):
        return None  # not yet: keep the data fresh
    _handled(settings, slot)  # once per scheduled time, even if it fails
    from ai_providers.budget import BudgetExceeded, check_item, note_held_back
    from .models import TrafficReport
    reusable = TrafficReport.objects.filter(station=station, scheduled_for=slot, status="ready", reporter_voice__isnull=False).exists()
    try:
        if not reusable:
            check_item(station, "traffic_script", automatic=True)
    except BudgetExceeded as exc:
        note_held_back(station, "traffic", f"Scheduled traffic skipped: {exc}")
        return None
    try:
        # A report made for this time but cleared from the queue (engine
        # restart) is reused: no new script or credits.
        from .models import TrafficReport
        report = (TrafficReport.objects.filter(station=station, scheduled_for=slot, status="ready", reporter_voice__isnull=False)
                  .order_by("-created_at").first()) or generate_report(station)
        voice = report.reporter_voice
        insert_overlay_before(next_item, "traffic", voice, {"title": "Traffic update", "artist": report.reporter.name},
                              link={"traffic_report": report}, replace_dj_link=True)
    except Exception as exc:
        SystemEvent.objects.create(station=station, category="traffic", level="warning",
                                   message=f"Scheduled traffic for {slot.astimezone(ZoneInfo(station.timezone or 'UTC')):%H:%M} was not made: {str(exc)[:200]}")
        return None
    report.status, report.scheduled_for = "queued", slot
    report.save(update_fields=["status", "scheduled_for", "updated_at"])
    return report


def _handled(settings, slot):
    settings.last_scheduled_slot = slot
    settings.save(update_fields=["last_scheduled_slot", "updated_at"])


def describe_next(station, now=None):
    """For the Traffic page: when the next scheduled report should air."""
    from .services import settings_for
    now = now or timezone.now()
    settings = settings_for(station)
    slot = next_slot(settings, station, now)
    if slot is None:
        return None
    tz = ZoneInfo(station.timezone or "UTC")
    change = nearest_transition(station, slot, now)
    data = {"scheduled_for": slot.astimezone(tz).isoformat(), "timezone": str(tz)}
    if change:
        previous, next_item, eta = change
        data.update({"estimated_air_time": eta.astimezone(tz).isoformat(),
                     "before_song": f"{next_item.track.artist} - {next_item.track.title}"})
    return data
