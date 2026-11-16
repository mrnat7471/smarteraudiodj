from django.contrib import admin
from .models import SchedulingRule, ScheduledQueueItem
admin.site.register([SchedulingRule, ScheduledQueueItem])

