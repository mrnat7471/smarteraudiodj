from celery import shared_task
from stations.models import Station
from .models import TrafficSource
from .services import fetch_snapshot


@shared_task
def fetch_all_traffic():
    """Keep a recent snapshot for the dashboard; reports always fetch fresh."""
    stations = Station.objects.filter(active=True, traffic_sources__enabled=True).distinct()
    return {str(s.id): str(fetch_snapshot(s).id) for s in stations}


@shared_task
def run_traffic_schedules():
    """Queue scheduled traffic reports near their times."""
    from .models import TrafficSettings
    from .schedule import run_schedule
    made = {}
    for settings in TrafficSettings.objects.filter(schedule_enabled=True, station__active=True).select_related("station"):
        report = run_schedule(settings.station)
        made[str(settings.station_id)] = str(report.id) if report else None
    return made
