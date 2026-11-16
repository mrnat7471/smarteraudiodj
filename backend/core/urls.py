from adverts import views as advert_views
from playout.preview_views import mix_preview
from django.urls import include, path
from rest_framework.routers import DefaultRouter
from . import views
from accounts import views as auth_views
from presenters import link_views
from shoutouts.views import ShoutoutViewSet, shoutout_settings
router=DefaultRouter()
router.register("music/tracks",views.TrackViewSet,basename="tracks")
router.register("music/facts",views.MusicFactViewSet,basename="facts")
router.register("library/jingles",views.JingleViewSet,basename="library-jingles")
router.register("presenters",views.PresenterViewSet,basename="presenters")
router.register("news/feeds",views.FeedViewSet,basename="feeds")
router.register("news/articles",views.ArticleViewSet,basename="articles")
router.register("system/events",views.EventViewSet,basename="events")
router.register("ai/providers",views.ProviderViewSet,basename="providers")
router.register("traffic/sources",views.TrafficSourceViewSet,basename="traffic-sources")
router.register("shoutouts",ShoutoutViewSet,basename="shoutouts")
urlpatterns=[path("",include(router.urls)),path("station/status/",views.station_status),path("station/settings/",views.station_settings),path("library/folders/",views.library_folders),path("station/main-dj/",views.main_dj_settings),path("ai/elevenlabs/usage/",views.elevenlabs_usage),path("ai/openai/usage/",views.openai_usage),path("ai/budget/",views.ai_budget),path("preview/",mix_preview),path("adverts/",advert_views.advert_settings),path("adverts/break-now/",advert_views.break_now),path("adverts/breaks/<uuid:pk>/",advert_views.break_delete),path("station/now-playing/",views.now_playing),path("station/next/",views.next_playing),path("station/history/",views.history),path("station/queue/",views.QueueView.as_view()),path("station/queue/reorder/",views.queue_reorder),path("station/queue/skip/",views.queue_skip),path("station/engine/restart/",views.engine_restart),path("station/queue/replenish/",views.queue_replenish),path("station/transitions/schedule/",views.transition_schedule),path("presenters/generate/",views.presenter_generate),path("traffic/",views.traffic_endpoint),path("traffic/generate/",views.traffic_endpoint),path("traffic/settings/",views.traffic_settings),path("shoutouts/settings/",shoutout_settings),path("traffic/reports/<uuid:pk>/queue/",views.traffic_queue),path("system/health/",views.health),path("auth/config/",auth_views.auth_config),path("links/",link_views.link_list),path("links/settings/",link_views.link_settings),path("links/test/",link_views.link_test),path("links/make-now/",link_views.link_make_now),path("links/<uuid:pk>/",link_views.link_delete),path("auth/azuracast/",auth_views.azuracast_sign_in),path("auth/me/",auth_views.me),path("playout/next/",views.liquidsoap_next),path("playout/upcoming/",views.playout_upcoming),path("playout/event/",views.liquidsoap_event)]
