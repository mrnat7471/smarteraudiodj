import feedparser
from celery import shared_task
from django.utils import timezone
from .models import NewsFeed, NewsArticle
@shared_task
def fetch_all_news():
    result = {}
    for feed in NewsFeed.objects.filter(enabled=True):
        try:
            parsed = feedparser.parse(feed.url)
            for entry in parsed.entries[:20]:
                NewsArticle.objects.update_or_create(feed=feed, external_id=entry.get("id", entry.get("link")), defaults={"title": entry.get("title", "Untitled"), "source_url": entry.get("link", feed.url), "summary": entry.get("summary", "")})
            feed.last_fetched_at=timezone.now(); feed.last_error=""; feed.save(update_fields=["last_fetched_at", "last_error"]); result[str(feed.id)] = len(parsed.entries)
        except Exception as exc:
            feed.last_error=str(exc); feed.save(update_fields=["last_error"]); result[str(feed.id)] = "error"
    return result

