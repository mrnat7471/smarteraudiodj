from django.contrib import admin
from .models import NewsFeed, NewsArticle
admin.site.register([NewsFeed, NewsArticle])

