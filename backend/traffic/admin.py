from django.contrib import admin
from .models import TrafficSnapshot, TrafficReport, TrafficSettings, TrafficSource
admin.site.register([TrafficSnapshot, TrafficReport, TrafficSettings, TrafficSource])
