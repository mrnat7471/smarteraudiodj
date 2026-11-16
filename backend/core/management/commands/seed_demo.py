import hashlib, os, subprocess
from decimal import Decimal
from pathlib import Path
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from stations.models import Station, StationSettings
from music.models import Track, TrackCuePoints, TrackAudioAnalysis
from presenters.models import PresenterProfile
from ai_providers.models import AIProviderConfiguration
from news.models import NewsFeed
from production.models import AudioAsset

class Command(BaseCommand):
    help = "Create the station, a break-glass admin and starter data (idempotent)."
    @transaction.atomic
    def handle(self,*args,**kwargs):
        username=os.getenv("DEMO_ADMIN_USERNAME","admin"); password=os.getenv("DEMO_ADMIN_PASSWORD","")
        user,created=get_user_model().objects.get_or_create(username=username,defaults={"email":os.getenv("DEMO_ADMIN_EMAIL","admin@example.com"),"is_staff":True,"is_superuser":True})
        if created:
            if password and password != "change-me":
                user.set_password(password)
            else:
                # Never a guessable default: no password until one is chosen.
                user.set_unusable_password()
                self.stdout.write(f"Admin '{username}' has no password: set DEMO_ADMIN_PASSWORD before first start, "
                                  f"or run: docker compose exec backend python manage.py changepassword {username}")
            user.save()
        # One station per installation: reuse it, or create it from STATION_NAME.
        station=Station.objects.order_by("created_at").first()
        if station is None:
            from django.utils.text import slugify
            name=os.getenv("STATION_NAME","Demo Station")
            station=Station.objects.create(slug=slugify(name)[:50] or "station",name=name,tagline=os.getenv("STATION_TAGLINE",""))
        station_settings,_=StationSettings.objects.get_or_create(station=station)
        main_dj,_=PresenterProfile.objects.get_or_create(station=station,name="Main DJ",defaults={"role":"dj"})
        if station_settings.main_presenter_id is None:
            station_settings.main_presenter=main_dj; station_settings.save(update_fields=["main_presenter"])
        PresenterProfile.objects.get_or_create(station=station,name="Alex",defaults={"role":"traffic","personality":"Clear, calm and concise traffic reporter."})
        AIProviderConfiguration.objects.get_or_create(station=station,kind="openai",defaults={"model":os.getenv("OPENAI_MODEL","gpt-4.1-mini")})
        AIProviderConfiguration.objects.get_or_create(station=station,kind="elevenlabs",defaults={"model":os.getenv("ELEVENLABS_MODEL_ID","eleven_multilingual_v2")})
        NewsFeed.objects.get_or_create(station=station,url="https://steamcommunity.com/games/227300/rss/",defaults={"name":"Euro Truck Simulator 2","related_game":"ETS2"})
        NewsFeed.objects.get_or_create(station=station,url="https://steamcommunity.com/games/americantrucksimulator/rss/",defaults={"name":"American Truck Simulator","related_game":"ATS"})
        demo=settings.MEDIA_ROOT/"demo"; demo.mkdir(parents=True,exist_ok=True)
        if os.getenv("SEED_SAMPLE_TRACKS", "1") == "1":
            specifications=[("Night Drive",220,32),("Open Highway",277,34),("City Lights",330,31),("Dawn Run",392,35)]
            for index,(title,freq,duration) in enumerate(specifications,1):
                path=demo/f"demo-{index}.mp3"
                if not path.exists():
                    subprocess.run(["ffmpeg","-hide_banner","-loglevel","error","-y","-f","lavfi","-i",f"sine=frequency={freq}:duration={duration}","-f","lavfi","-i",f"sine=frequency={freq*1.5}:duration={duration}","-filter_complex","[0:a]volume=0.10[a0];[1:a]volume=0.04[a1];[a0][a1]amix=inputs=2,afade=t=in:st=0:d=1,afade=t=out:st=%s:d=2"%(duration-2),"-codec:a","libmp3lame","-b:a","192k",str(path)],check=True)
                checksum=hashlib.sha256(path.read_bytes()).hexdigest()
                track,created=Track.objects.get_or_create(station=station,checksum=checksum,defaults={"file":f"demo/{path.name}","original_filename":path.name,"artist":"SMARTERaudiodj Demo","title":title,"album":"Original Demo Audio","genre":"Demo","duration":Decimal(duration),"sample_rate":44100,"bitrate":192000,"channels":1})
                if created:
                    TrackCuePoints.objects.create(track=track,cue_in=0,vocal_start=0,outro_start=duration,cue_out=duration)
                    TrackAudioAnalysis.objects.create(track=track)
        emergency=demo/"emergency.mp3"
        if not emergency.exists(): subprocess.run(["ffmpeg","-hide_banner","-loglevel","error","-y","-f","lavfi","-i","sine=frequency=196:duration=30","-af","volume=0.06,afade=t=in:d=2,afade=t=out:st=28:d=2","-codec:a","libmp3lame","-b:a","128k",str(emergency)],check=True)
        stinger=demo/"traffic-stinger.mp3"; bed=demo/"traffic-bed.mp3"
        if not stinger.exists() or stinger.stat().st_size == 0: subprocess.run(["ffmpeg","-hide_banner","-loglevel","error","-y","-f","lavfi","-i","sine=frequency=660:duration=3","-af","volume=0.12,afade=t=out:st=2.5:d=0.5","-codec:a","libmp3lame",str(stinger)],check=True)
        if not bed.exists() or bed.stat().st_size == 0: subprocess.run(["ffmpeg","-hide_banner","-loglevel","error","-y","-f","lavfi","-i","sine=frequency=110:duration=20","-af","volume=0.05","-codec:a","libmp3lame",str(bed)],check=True)
        AudioAsset.objects.get_or_create(station=station,asset_type="traffic_stinger",file="demo/traffic-stinger.mp3",defaults={"name":"Demo Traffic Stinger","duration":3})
        # Keyed on the demo file: real beds synced from AzuraCast share the type.
        AudioAsset.objects.get_or_create(station=station,asset_type="traffic_bed",file="demo/traffic-bed.mp3",defaults={"name":"Demo Traffic Bed","duration":20})
        from scheduling.services import replenish_station
        replenish_station(station)
        self.stdout.write(self.style.SUCCESS(f"Demo station ready. Admin username: {username}"))
