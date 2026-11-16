from celery import shared_task

from stations.models import Station
from .azuracast import AzuraCastError, configured, sync_library


@shared_task
def sync_azuracast_library():
    """Mirror AzuraCast's library (songs, jingles, cue edits made there)."""
    if not configured():
        return "AzuraCast not configured"
    results = {}
    for station in Station.objects.filter(active=True):
        try:
            results[str(station.id)] = sync_library(station).as_dict()
        except AzuraCastError as exc:
            results[str(station.id)] = {"error": str(exc)}
    return results


@shared_task
def sync_azuracast_queue():
    """AzuraCast's upcoming queue must mirror ours ("Playing Next")."""
    from .azuracast import sync_upcoming_queue
    if not configured():
        return "AzuraCast not configured"
    results = {}
    for station in Station.objects.filter(active=True):
        try:
            results[str(station.id)] = sync_upcoming_queue(station)
        except AzuraCastError as exc:
            results[str(station.id)] = str(exc)
    return results
