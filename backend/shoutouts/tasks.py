from celery import shared_task

from stations.models import Station
from .services import process_batch


@shared_task
def process_shoutouts():
    """Automatic shoutouts: make and queue a link once a batch is complete."""
    done = {}
    for station in Station.objects.filter(active=True, shoutout_settings__auto_enabled=True):
        done[str(station.id)] = [str(s.id) for s in process_batch(station)]
    return done
