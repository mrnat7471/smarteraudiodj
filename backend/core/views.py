import json, os, time
from django.conf import settings
from django.db import connection, transaction
from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAdminUser, IsAuthenticated, IsAuthenticatedOrReadOnly
from rest_framework.response import Response
from rest_framework.views import APIView
from stations.models import Station
from music.models import Track, MusicFact, TrackCuePoints
from music.serializers import TrackSerializer, CueSerializer, MusicFactSerializer
from music.services import create_track
from scheduling.models import ScheduledQueueItem
from scheduling.serializers import QueueItemSerializer
from scheduling.services import reorder, replenish_station
from presenters.models import PresenterProfile, GeneratedScript
from presenters.serializers import PresenterSerializer, ScriptSerializer
from presenters.services import generate_link, synthesise
from traffic.models import TrafficSnapshot, TrafficReport, TrafficSource
from traffic.serializers import MainDJSerializer, TrafficSnapshotSerializer, TrafficReportSerializer, TrafficSettingsSerializer, TrafficSourceSerializer
from ai_providers.services import SpeechError
from traffic.services import SourceError, fetch_snapshot, fetch_source, generate_report, queue_report, settings_for as traffic_settings_for, summarise_rows, test_script as test_traffic_script
from news.models import NewsFeed, NewsArticle
from news.serializers import NewsFeedSerializer, NewsArticleSerializer
from playout.models import PlaybackEvent
from playout.serializers import PlaybackEventSerializer
from playout.services import claim_next, overlay_uri, record_event, track_cues, track_uri
from music.azuracast import media_file as azuracast_media_file
from playout.serializers import TransitionScheduleRequestSerializer
from playout.transitions import MixingSettings, ms_to_seconds, plan_transition, schedule_overlay_transition, to_ms, transition_window_ms
from production.models import AudioAsset
from core.models import SystemEvent
from core.serializers import SystemEventSerializer
from ai_providers.models import AIProviderConfiguration
from ai_providers.serializers import ProviderSerializer
from ai_providers.services import decrypt_secret
from stations.serializers import StationSettingsSerializer

def default_station(): return Station.objects.filter(active=True).first()

def playout_token_ok(request):
    """Engine/plugin requests carry the shared playout token; never accept an empty one."""
    import hmac
    expected = settings.LIQUIDSOAP_CALLBACK_TOKEN or ""
    given = request.headers.get("X-Playout-Token") or ""
    return bool(expected) and hmac.compare_digest(given.encode(), expected.encode())

def library_audio(request, obj):
    """Range-capable preview of a library file (AzuraCast media or local)."""
    from django.conf import settings as dj_settings
    from django.http import Http404
    from config.media import safe_path, serve_file
    from music.azuracast import media_root
    if obj.azuracast_path: return serve_file(request, safe_path(media_root(), obj.azuracast_path))
    if obj.file: return serve_file(request, safe_path(dj_settings.MEDIA_ROOT, obj.file.name))
    raise Http404("This item has no audio file.")

class JingleViewSet(viewsets.ModelViewSet):
    """Station jingles (AzuraCast's jingle playlist): list, enable/disable, preview."""
    http_method_names = ("get", "patch", "head", "options")
    def get_queryset(self):
        from production.models import AudioAsset
        return AudioAsset.objects.filter(station=default_station(), asset_type="jingle").order_by("name")
    def get_serializer_class(self):
        from rest_framework import serializers as s
        from production.models import AudioAsset
        class JingleSerializer(s.ModelSerializer):
            audio_url = s.SerializerMethodField()
            def get_audio_url(self, obj): return f"/api/library/jingles/{obj.id}/audio/"
            class Meta:
                model = AudioAsset
                fields = ("id", "name", "duration", "enabled", "azuracast_media_id", "azuracast_path", "audio_url")
                read_only_fields = ("id", "name", "duration", "azuracast_media_id", "azuracast_path", "audio_url")
        return JingleSerializer
    @action(detail=True, methods=["get"], permission_classes=[IsAuthenticated])
    def audio(self, request, pk=None): return library_audio(request, self.get_object())

class TrackViewSet(viewsets.ModelViewSet):
    serializer_class = TrackSerializer
    search_fields = ("artist", "title", "album", "genre")
    filterset_fields = ("enabled", "genre")
    ordering_fields = ("artist", "title", "created_at", "last_played")
    def get_queryset(self):
        station = default_station()
        if not station: return Track.objects.none()
        from music.azuracast import music_tracks
        return music_tracks(station).select_related("cue_points", "analysis")
    def perform_destroy(self, instance):
        if ScheduledQueueItem.objects.filter(track=instance, status__in=("committed", "playing")).exists():
            from rest_framework.exceptions import ValidationError
            raise ValidationError("A committed or playing track cannot be deleted.")
        instance.file.delete(save=False); instance.delete()
    @action(detail=True, methods=["get"], permission_classes=[IsAuthenticated])
    def audio(self, request, pk=None):
        """Preview audio (AzuraCast library files are read from its media folder)."""
        return library_audio(request, self.get_object())

    @action(detail=False, methods=["get"])
    def summary(self, request):
        """Library overview for the Music page header."""
        station = default_station()
        tracks = Track.objects.filter(station=station)
        cues = TrackCuePoints.objects.filter(track__station=station)
        from production.models import AudioAsset
        jingles = AudioAsset.objects.filter(station=station, asset_type="jingle")
        from music.azuracast import configured
        return Response({
            "songs": tracks.count(), "enabled": tracks.filter(enabled=True).count(),
            "verified": cues.filter(manually_verified=True).count(),
            "needs_cues": cues.filter(manually_verified=False).count(),
            "instrumental": cues.filter(has_vocals=False).count(),
            "jingles": jingles.count(), "jingles_enabled": jingles.filter(enabled=True).count(),
            "azuracast": configured(),
        })

    @action(detail=False, methods=["post"], permission_classes=[IsAuthenticated])
    def bulk(self, request):
        """{"ids": [...], "action": "enable"|"disable"|"instrumental"|"vocals"}"""
        station = default_station(); act = request.data.get("action")
        tracks = list(Track.objects.filter(station=station, id__in=request.data.get("ids") or []).select_related("cue_points"))
        if act in ("enable", "disable"):
            Track.objects.filter(pk__in=[t.pk for t in tracks]).update(enabled=act == "enable")
        elif act in ("instrumental", "vocals"):
            from music.azuracast import AzuraCastError, configured, push_cues
            for t in tracks:
                t.cue_points.has_vocals = act == "vocals"; t.cue_points.save(update_fields=["has_vocals", "updated_at"])
                if configured() and t.azuracast_media_id:
                    try: push_cues(t)
                    except AzuraCastError: pass
        else:
            return Response({"detail": "Unknown bulk action."}, status=400)
        return Response({"updated": len(tracks)})

    @action(detail=False, methods=["post"], permission_classes=[IsAuthenticated], url_path="azuracast-sync")
    def azuracast_sync(self, request):
        from music.azuracast import AzuraCastError, sync_library
        try: return Response(sync_library(default_station()).as_dict())
        except AzuraCastError as exc: return Response({"detail": str(exc)}, status=502)

    @action(detail=False, methods=["post"], permission_classes=[IsAdminUser], url_path="azuracast-migrate")
    def azuracast_migrate(self, request):
        """One-time: upload local songs/jingles (with cue points) to AzuraCast."""
        from music.azuracast import AzuraCastError, migrate_library
        try: return Response(migrate_library(default_station(), dry_run=bool(request.data.get("dry_run"))).as_dict())
        except AzuraCastError as exc: return Response({"detail": str(exc)}, status=502)

    @action(detail=False, methods=["post"], permission_classes=[IsAuthenticated])
    def upload(self, request):
        station = default_station(); files = request.FILES.getlist("files")
        if not files: return Response({"detail": "Supply one or more files using the files field."}, status=400)
        from music.azuracast import AzuraCastError, Client, configured, sync_library
        if configured():
            # AzuraCast is the library: new music goes there, then is mirrored here.
            from music.services import validate_audio
            uploaded, errors = [], []
            client = Client()
            for upload in files:
                try:
                    validate_audio(upload)
                    from music.azuracast import folders_for
                    media = client.upload(f"{folders_for(default_station())['music'] or 'Music'}/{os.path.basename(upload.name)}", upload.read())
                    uploaded.append(media.get("id"))
                except Exception as exc: errors.append({"file": upload.name, "error": str(exc)})
            try: sync_library(station)
            except AzuraCastError as exc: errors.append({"file": "*", "error": f"Uploaded, but the library sync failed: {exc}"})
            tracks = Track.objects.filter(station=station, azuracast_media_id__in=[i for i in uploaded if i])
            return Response({"tracks": TrackSerializer(tracks, many=True, context={"request": request}).data, "errors": errors}, status=201 if uploaded else 400)
        created, errors = [], []
        for upload in files:
            try: created.append(create_track(station, upload))
            except Exception as exc: errors.append({"file": upload.name, "error": str(exc)})
        return Response({"tracks": TrackSerializer(created, many=True, context={"request": request}).data, "errors": errors}, status=201 if created else 400)
    @action(detail=True, methods=["patch"], permission_classes=[IsAuthenticated], url_path="cue-points")
    def cue_points(self, request, pk=None):
        track = self.get_object(); serializer = CueSerializer(track.cue_points, data=request.data, partial=True); serializer.is_valid(raise_exception=True); serializer.save(); return Response(serializer.data)

class PresenterViewSet(viewsets.ModelViewSet):
    serializer_class = PresenterSerializer
    def get_queryset(self): return PresenterProfile.objects.filter(station=default_station())

class MusicFactViewSet(viewsets.ModelViewSet):
    serializer_class = MusicFactSerializer
    def get_queryset(self): return MusicFact.objects.filter(station=default_station())

class QueueView(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request):
        from scheduling.services import overlay_timings, queue_start_times
        station = default_station()
        data = QueueItemSerializer(ScheduledQueueItem.objects.filter(station=station).exclude(status__in=("played", "cancelled", "skipped", "failed")).select_related("track", "track__cue_points", "track__analysis")[:100], many=True, context={"request": request}).data
        try:
            timings = overlay_timings(station)
        except Exception:  # an estimate must never break the queue page
            timings = {}
        try:
            starts = queue_start_times(station, timings=timings)
        except Exception:
            starts = {}
        for row in data:
            row["overlay_timing"] = timings.get(str(row["id"]))
            row["estimated_start"] = starts.get(str(row["id"]))
        return Response(data)
    def post(self, request):
        station=default_station(); track=get_object_or_404(Track, station=station, id=request.data.get("track")); position=(ScheduledQueueItem.objects.filter(station=station).order_by("-position").values_list("position", flat=True).first() or 0)+1
        playable_duration = max(track.cue_points.cue_out - track.cue_points.cue_in, 0)
        item=ScheduledQueueItem.objects.create(station=station, track=track, item_type="track", estimated_duration=playable_duration, position=position, status="prepared", manual=True, playout_payload={"uri":track.file.name,"artist":track.artist,"title":track.title})
        return Response(QueueItemSerializer(item, context={"request":request}).data, status=201)

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def queue_reorder(request):
    try: items=reorder(default_station(), request.data.get("ids", [])); return Response(QueueItemSerializer(items, many=True).data)
    except ValueError as exc: return Response({"detail":str(exc)}, status=409)

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def queue_skip(request):
    item=ScheduledQueueItem.objects.filter(station=default_station(), status="playing").first()
    if not item: return Response({"detail":"Nothing is currently playing."}, status=409)
    import socket
    try:
        with socket.create_connection(("liquidsoap",1234),timeout=3) as control:
            control.sendall(b"smarteraudiodj_output.skip\nquit\n"); reply=control.recv(4096).decode("utf-8","replace")
        if "ERROR" in reply.upper():
            return Response({"detail":f"Liquidsoap rejected the skip: {reply.strip()}"},status=503)
        return Response({"accepted":True,"engine_reply":reply,"detail":"Liquidsoap accepted the skip; final status follows its playback event."}, status=202)
    except OSError as exc: return Response({"detail":f"Liquidsoap did not confirm the skip: {exc}"},status=503)

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def engine_restart(request):
    """Clear the queue, rebuild it and restart Liquidsoap."""
    from playout.services import restart_engine
    result = restart_engine(default_station())
    ok = result["engine"] == "restarting"
    return Response({**result, "detail": (f"Queue cleared ({result['cleared']} items) and rebuilt; the engine is restarting. "
                                          "AzuraCast covers the gap for a few seconds.") if ok else
                     f"Queue cleared and rebuilt, but the engine is {result['engine']}."}, status=202 if ok else 503)

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def queue_replenish(request): return Response({"created":replenish_station(default_station())})

@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def station_settings(request):
    station = default_station()
    if request.method == "GET":
        return Response(StationSettingsSerializer(station.settings).data)
    before = {k: getattr(station.settings, k) for k in StationSettingsSerializer.FOLDERS}
    serializer = StationSettingsSerializer(station.settings, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    serializer.save()
    if any(getattr(station.settings, k) != v for k, v in before.items()):
        # Folders changed: re-import the library so songs, jingles, beds and
        # adverts follow the new folders straight away.
        from music.azuracast import AzuraCastError, configured, sync_library
        if configured():
            try:
                sync_library(station)
            except AzuraCastError as exc:
                return Response({**serializer.data, "sync_error": str(exc)})
    replenish_station(station, reset_jingles=True)
    return Response(serializer.data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def library_folders(request):
    """AzuraCast's media folders, for choosing the library folders."""
    from music.azuracast import AzuraCastError, configured, media_folders
    if not configured():
        return Response({"folders": [], "detail": "AzuraCast is not configured."})
    try:
        return Response({"folders": media_folders()})
    except AzuraCastError as exc:
        return Response({"folders": [], "detail": str(exc)}, status=502)

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def station_status(request):
    station=default_station(); current=ScheduledQueueItem.objects.filter(station=station,status="playing").select_related("track").first(); nxt=ScheduledQueueItem.objects.filter(station=station,status__in=("prepared","committed")).select_related("track").order_by("position").first()
    return Response({"station":{"id":station.id,"name":station.name,"tagline":station.tagline},"stream":{"url":"http://localhost:8000/radio.mp3","status":"configured"},"current":QueueItemSerializer(current).data if current else None,"next":QueueItemSerializer(nxt).data if nxt else None,"queue_count":ScheduledQueueItem.objects.filter(station=station,status__in=("planned","prepared","committed")).count(),"updated_at":timezone.now()})

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def now_playing(request):
    item=ScheduledQueueItem.objects.filter(station=default_station(),status="playing").select_related("track").first(); return Response(QueueItemSerializer(item, context={"request":request}).data if item else {})
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def next_playing(request):
    item=ScheduledQueueItem.objects.filter(station=default_station(),status__in=("prepared","committed")).select_related("track").order_by("position").first(); return Response(QueueItemSerializer(item, context={"request":request}).data if item else {})
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def history(request): return Response(PlaybackEventSerializer(PlaybackEvent.objects.filter(station=default_station()).select_related("track")[:50],many=True).data)

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def presenter_generate(request):
    station=default_station(); presenter=get_object_or_404(PresenterProfile,station=station,id=request.data.get("presenter")); previous=Track.objects.filter(id=request.data.get("previous_track"),station=station).first(); upcoming=Track.objects.filter(id=request.data.get("next_track"),station=station).first(); script=generate_link(station,presenter,previous,upcoming)
    try: asset=synthesise(script) if request.data.get("synthesise",True) else None
    except SpeechError as exc: return Response({"script":ScriptSerializer(script).data,"detail":str(exc)},status=502)
    return Response({"script":ScriptSerializer(script).data,"voice_asset":asset.file.url if asset else None},status=201)

@api_view(["GET","POST"])
@permission_classes([IsAuthenticated])
def traffic_endpoint(request):
    station=default_station()
    if request.method=="GET":
        latest=TrafficSnapshot.objects.filter(station=station).order_by("-retrieved_at").first()
        return Response({"latest":TrafficSnapshotSerializer(latest).data if latest else None,
                         "reports":TrafficReportSerializer(TrafficReport.objects.filter(station=station)[:20],many=True).data})
    action=request.data.get("action","refresh")
    if action=="refresh": return Response(TrafficSnapshotSerializer(fetch_snapshot(station)).data,status=201)
    if action=="test_script":
        # Text only: nothing is voiced, saved as a report or queued.
        overrides=TrafficSettingsSerializer(traffic_settings_for(station),data=request.data.get("settings") or {},partial=True)
        overrides.is_valid(raise_exception=True)
        try: return Response(test_traffic_script(station,overrides.validated_data))
        except ValueError as exc: return Response({"detail":str(exc)},status=409)
    if action!="generate": return Response({"detail":"Unknown action."},status=400)
    try:
        report=generate_report(station,script_parts=request.data.get("script") or None)
        queued=queue_report(report) if request.data.get("queue") else []
    except ValueError as exc:
        return Response({"detail":str(exc)},status=409)
    except SpeechError as exc:
        return Response({"detail":str(exc)},status=502)
    return Response({"report":TrafficReportSerializer(report).data,"queued":QueueItemSerializer(queued,many=True).data},status=201)

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def traffic_queue(request, pk):
    report=get_object_or_404(TrafficReport,station=default_station(),id=pk)
    try: queued=queue_report(report)
    except ValueError as exc: return Response({"detail":str(exc)},status=409)
    return Response({"report":TrafficReportSerializer(report).data,"queued":QueueItemSerializer(queued,many=True).data},status=201)

@api_view(["GET","PATCH"])
@permission_classes([IsAuthenticated])
def traffic_settings(request):
    settings_obj=traffic_settings_for(default_station())
    if request.method=="GET": return Response(TrafficSettingsSerializer(settings_obj).data)
    serializer=TrafficSettingsSerializer(settings_obj,data=request.data,partial=True); serializer.is_valid(raise_exception=True); serializer.save()
    return Response(serializer.data)

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def openai_usage(request):
    from ai_providers.services import openai_usage_summary
    return Response(openai_usage_summary(default_station()))

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def elevenlabs_usage(request):
    from ai_providers.services import elevenlabs_usage_summary
    return Response(elevenlabs_usage_summary(default_station(), refresh=request.query_params.get("refresh") == "1"))

@api_view(["GET","PATCH"])
@permission_classes([IsAuthenticated])
def ai_budget(request):
    """Monthly budgets, month-to-date spend, forecast and suggestions."""
    from decimal import Decimal, InvalidOperation
    from ai_providers.budget import budget_for, summary
    station = default_station()
    if request.method == "PATCH":
        budget, data, errors = budget_for(station), request.data, {}
        if "openai_monthly_usd" in data:
            value = data["openai_monthly_usd"]
            try:
                budget.openai_monthly_usd = None if value in (None, "") else Decimal(str(value)).quantize(Decimal("0.01"))
                if budget.openai_monthly_usd is not None and budget.openai_monthly_usd < 0: raise InvalidOperation
            except (InvalidOperation, ValueError):
                errors["openai_monthly_usd"] = "Enter an amount in dollars, or leave blank for no limit."
        if "elevenlabs_monthly_credits" in data:
            value = data["elevenlabs_monthly_credits"]
            try:
                budget.elevenlabs_monthly_credits = None if value in (None, "") else int(value)
                if budget.elevenlabs_monthly_credits is not None and budget.elevenlabs_monthly_credits < 0: raise ValueError
            except (TypeError, ValueError):
                errors["elevenlabs_monthly_credits"] = "Enter a whole number of credits, or leave blank for no limit."
        for flag in ("openai_payg", "elevenlabs_payg"):
            if flag in data: setattr(budget, flag, bool(data[flag]))
        if errors: return Response(errors, status=400)
        budget.save()
    return Response(summary(station))

@api_view(["GET","PATCH"])
@permission_classes([IsAuthenticated])
def main_dj_settings(request):
    station=default_station()
    if request.method=="PATCH":
        serializer=MainDJSerializer(data=request.data,context={"station":station}); serializer.is_valid(raise_exception=True); serializer.save()
    return Response(MainDJSerializer.describe(station))

class TrafficSourceViewSet(viewsets.ModelViewSet):
    serializer_class=TrafficSourceSerializer
    permission_classes=(IsAuthenticated,)
    def get_queryset(self): return TrafficSource.objects.filter(station=default_station())
    def perform_create(self,serializer): serializer.save(station=default_station())
    @action(detail=True,methods=["post"])
    def test(self,request,pk=None):
        """Fetch the source now and show what the script writer would see."""
        source=self.get_object()
        try: data=fetch_source(source)
        except SourceError as exc:
            source.last_error=str(exc)[:1000]; source.save(update_fields=["last_error","updated_at"])
            return Response({"ok":False,"detail":str(exc)},status=400)
        source.last_error=""; source.last_fetched_at=timezone.now(); source.save(update_fields=["last_error","last_fetched_at","updated_at"])
        preview=json.dumps(data,ensure_ascii=False)[:2000]
        return Response({"ok":True,"rows":summarise_rows(data),"preview":preview})

class FeedViewSet(viewsets.ModelViewSet):
    serializer_class=NewsFeedSerializer
    def get_queryset(self): return NewsFeed.objects.filter(station=default_station())
class ArticleViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class=NewsArticleSerializer
    def get_queryset(self): return NewsArticle.objects.filter(feed__station=default_station()).select_related("feed")
class EventViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class=SystemEventSerializer
    def get_queryset(self): return SystemEvent.objects.filter(station=default_station())

class ProviderViewSet(viewsets.ModelViewSet):
    serializer_class=ProviderSerializer
    permission_classes=(IsAuthenticated,)
    http_method_names=("get","patch","post","head","options")
    def get_queryset(self): return AIProviderConfiguration.objects.filter(station=default_station())
    def perform_create(self,serializer): serializer.save(station=default_station())
    @action(detail=True,methods=["post"],permission_classes=[IsAuthenticated])
    def test(self,request,pk=None):
        provider=self.get_object()
        if not provider.configured: return Response({"ok":False,"detail":"No API key is configured."},status=400)
        try:
            import requests
            key=decrypt_secret(provider.encrypted_api_key)
            if provider.kind=="openai": response=requests.get("https://api.openai.com/v1/models",headers={"Authorization":f"Bearer {key}"},timeout=10)
            elif provider.kind=="elevenlabs": response=requests.get("https://api.elevenlabs.io/v1/voices",headers={"xi-api-key":key},timeout=10)
            else: return Response({"ok":False,"detail":"No credential test exists for this provider."},status=400)
            if response.status_code>=400:
                # Show the provider's own explanation (OpenAI includes a masked
                # form of the key it received, e.g. "sk-proj-****abcd").
                from ai_providers.services import provider_error_detail
                raise RuntimeError(f"{response.status_code} from {provider.kind}: {provider_error_detail(response)}")
            provider.last_error=""; provider.save(update_fields=["last_error"]); return Response({"ok":True})
        except Exception as exc:
            provider.last_error=str(exc)[:1000]; provider.save(update_fields=["last_error"]); return Response({"ok":False,"detail":provider.last_error},status=400)

@api_view(["GET"])
@permission_classes([AllowAny])
def health(request):
    try: connection.ensure_connection(); database="ok"
    except Exception as exc: database=f"error: {exc.__class__.__name__}"
    return Response({"service":"SMARTERaudiodj","status":"ok" if database=="ok" else "degraded","database":database,"demo_mode":settings.DEMO_MODE,"time":timezone.now()},status=200 if database=="ok" else 503)

@api_view(["GET"])
@permission_classes([AllowAny])
def liquidsoap_next(request):
    if not playout_token_ok(request): return Response({"detail":"Invalid playout token."},status=403)
    station=default_station(); claim=claim_next(station)
    if not claim: return Response({"uri":"/app/media/demo/emergency.mp3","queue_item":None,"artist":station.name,"title":"Emergency fallback"})
    item = claim.item
    payload = item.playout_payload or {}
    if item.track: uri=track_uri(item.track)
    elif item.generated_voice: uri=f"/app/media/{item.generated_voice.file.name}"
    elif payload.get("azuracast_path"): uri=azuracast_media_file(payload["azuracast_path"])
    elif payload.get("uri"): uri=f"/app/media/{payload['uri'].lstrip('/')}"
    else: uri="/app/media/demo/emergency.mp3"
    return Response({
        "uri": uri,
        "queue_item": str(item.id),
        "artist": item.track.artist if item.track else payload.get("artist", station.name),
        "title": item.track.title if item.track else payload.get("title", item.item_type),
        "playout_metadata": claim.metadata,
        # Resolved by Liquidsoap ahead of the transition (prefetch).
        "overlay": {"queue_item": str(claim.overlay.id), "uri": overlay_uri(claim.overlay)} if claim.overlay else None,
    })

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def transition_schedule(request):
    """Calculate a cue-aware jingle transition without touching the queue.

    Accepts either raw cue values in seconds
        {"song_a_outro": 5, "song_b_intro": 6, "jingle_duration": 15}
    or library references
        {"song_a": <track id>, "song_b": <track id>, "jingle": <asset id> | "jingle_duration": 15}
    Optional "mixing" overrides the station's mixing settings for this preview.
    """
    serializer = TransitionScheduleRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    station = default_station()
    mixing = {**station.settings.mixing(), **data.get("mixing", {})}
    try:
        mixing = MixingSettings.from_mapping(mixing)
        if "jingle" in data:
            asset = get_object_or_404(AudioAsset, station=station, id=data["jingle"], asset_type="jingle")
            jingle_ms = to_ms(asset.duration)
        else:
            jingle_ms = to_ms(data["jingle_duration"])
        if "song_a" in data or "song_b" in data:
            song_a = get_object_or_404(Track, station=station, id=data["song_a"]) if data.get("song_a") else None
            song_b = get_object_or_404(Track, station=station, id=data["song_b"]) if data.get("song_b") else None
            a, b = track_cues(song_a), track_cues(song_b)
            window = transition_window_ms(a, b, mixing)
            plan = plan_transition(a, b, jingle_ms, mixing, window_limit_ms=window)
        else:
            window = None
            plan = schedule_overlay_transition(to_ms(data["song_a_outro"]), to_ms(data["song_b_intro"]), jingle_ms, mixing)
    except (ValueError, TypeError) as exc:
        return Response({"detail": str(exc)}, status=400)
    result = plan.to_dict()
    result["engine_window"] = ms_to_seconds(window) if window is not None else None
    return Response(result)

@api_view(["GET"])
@permission_classes([AllowAny])
def playout_upcoming(request):
    """For the AzuraCast plugin: the song on air, then the next songs."""
    if not playout_token_ok(request): return Response({"detail":"Invalid playout token."},status=403)
    from playout.services import upcoming_songs
    return Response({"songs": upcoming_songs(default_station())})

@api_view(["POST"])
@permission_classes([AllowAny])
def liquidsoap_event(request):
    if not playout_token_ok(request): return Response({"detail":"Invalid playout token."},status=403)
    record_event(default_station(),request.data.get("queue_item"),request.data.get("event","metadata"),request.data.get("metadata",{})); return Response({"ok":True})

def event_stream(request):
    def generate():
        last=""
        for _ in range(360):
            item=ScheduledQueueItem.objects.filter(station=default_station(),status="playing").values("id","track__artist","track__title","updated_at").first(); payload=json.dumps(item,default=str)
            if payload!=last: yield f"event: status\ndata: {payload}\n\n"; last=payload
            else: yield ": keepalive\n\n"
            time.sleep(5)
    response=StreamingHttpResponse(generate(),content_type="text/event-stream"); response["Cache-Control"]="no-cache"; response["X-Accel-Buffering"]="no"; return response
