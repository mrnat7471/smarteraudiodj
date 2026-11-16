from celery import shared_task

from stations.models import Station
from .links import plan_next_link


@shared_task
def plan_dj_links():
    """Prepare the next due AI DJ link a couple of songs ahead."""
    made = {}
    for station in Station.objects.filter(active=True, link_settings__enabled=True):
        link = plan_next_link(station)
        made[str(station.id)] = str(link.id) if link else None
    return made
