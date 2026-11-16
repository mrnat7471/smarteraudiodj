from celery import shared_task

from stations.models import Station
from .services import run_schedule


@shared_task
def run_ad_breaks():
    """Queue the next scheduled ad break when it is due."""
    done = {}
    for station in Station.objects.filter(active=True, advert_settings__schedule_enabled=True):
        ad_break = run_schedule(station)
        done[str(station.id)] = str(ad_break.id) if ad_break else None
    return done
