from django.db import models
from core.models import UUIDModel

class NewsFeed(UUIDModel):
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE)
    name = models.CharField(max_length=150)
    url = models.URLField()
    related_game = models.CharField(max_length=100, blank=True)
    enabled = models.BooleanField(default=True)
    last_fetched_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)

class NewsArticle(UUIDModel):
    feed = models.ForeignKey(NewsFeed, on_delete=models.CASCADE, related_name="articles")
    external_id = models.CharField(max_length=500)
    title = models.CharField(max_length=500)
    source_url = models.URLField(max_length=1000)
    published_at = models.DateTimeField(null=True, blank=True)
    retrieved_at = models.DateTimeField(auto_now_add=True)
    summary = models.TextField(blank=True)
    last_broadcast_at = models.DateTimeField(null=True, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=("feed", "external_id"), name="unique_feed_article")]

