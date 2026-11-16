from celery import shared_task
from stations.models import Station
from .services import replenish_station
@shared_task
def replenish_all_queues():
    return {str(s.id): replenish_station(s) for s in Station.objects.filter(active=True)}

