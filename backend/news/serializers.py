from rest_framework import serializers
from .models import NewsFeed, NewsArticle
class NewsFeedSerializer(serializers.ModelSerializer):
    class Meta: model = NewsFeed; fields = "__all__"
class NewsArticleSerializer(serializers.ModelSerializer):
    class Meta: model = NewsArticle; fields = "__all__"

