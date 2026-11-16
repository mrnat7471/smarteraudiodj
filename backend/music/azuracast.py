"""AzuraCast media library integration.

AzuraCast is the broadcaster and the source of truth for audio. This module:

* migrates the local library (songs, jingles, cue points) into AzuraCast once;
* keeps local Track / AudioAsset rows in sync with AzuraCast's library, so the
  engine can play files straight from AzuraCast's station media folder
  (shared Docker volume) and report AzuraCast's media ids back to it;
* writes cue edits made here to AzuraCast.

Cue point mapping (AzuraCast StationMedia "extra_metadata"):
    cue_in      <-> cue_in
    cue_out     <-> cue_out
    outro_start <-> cross_start_next   ("start the next song from here")
    vocal_start <-> custom field "vocal_start" (no native AzuraCast field)
    has_vocals  <-> custom field "has_vocals" ("0" for instrumentals)
"""

import base64
import logging
import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import PurePosixPath

import requests
from django.db import transaction

log = logging.getLogger(__name__)

MUSIC_FOLDER = "Music"
JINGLE_FOLDER = "Jingles"
MUSIC_PLAYLIST = "SMARTERaudiodj Music"
CUSTOM_FIELDS = {"vocal_start": "Vocal start (s)", "has_vocals": "Has vocals"}


class AzuraCastError(RuntimeError):
    pass


def configured():
    return bool(os.getenv("AZURACAST_API_KEY") and os.getenv("AZURACAST_URL"))


def media_root():
    """Where AzuraCast's station media is mounted in this container."""
    station = os.getenv("AZURACAST_STATION", "")
    return f"{os.getenv('AZURACAST_STATIONS_DIR', '/azuracast/stations').rstrip('/')}/{station}/media"


def media_file(path):
    return f"{media_root()}/{str(path).lstrip('/')}" if path else ""


def jingle_playlist_name():
    return os.getenv("AZURACAST_JINGLE_PLAYLIST", "Jingles")


DEFAULT_FOLDERS = {"music": "Music", "jingles": "Jingles", "beds": "Beds", "adverts": "Adverts",
                   "nonrotation_jingles": "Non Rotation Jingles"}


def folders_for(station=None):
    """The station's AzuraCast folders: {"music", "jingles", "beds", "adverts"}."""
    settings = getattr(station, "settings", None) if station is not None else None
    out = dict(DEFAULT_FOLDERS)
    if settings is not None:
        out.update(music=settings.music_folder, jingles=settings.jingles_folder,
                   beds=settings.beds_folder, adverts=settings.adverts_folder,
                   nonrotation_jingles=settings.nonrotation_jingles_folder)
    return {k: (v or "").strip().strip("/") for k, v in out.items()}


def in_folder(path, folder):
    folder = (folder or "").strip("/").lower()
    return bool(folder) and path.lower().startswith(folder + "/")


def _in(media, name):
    name = name.strip("/").lower()
    playlists = {(p.get("name") or "").lower() for p in media.get("playlists") or []}
    return in_folder(media["path"], name) or name in playlists


def classify(media, folders):
    """"advert" | "traffic_bed" | "jingle_nonrotation" | "jingle" | "track" | None (ignored).

    Folder (or a playlist of the same name) decides. Jingles may also be in
    the AZURACAST_JINGLE_PLAYLIST playlist. Only the music folder (or, when
    it is blank, anything not in another folder) is music."""
    if folders["adverts"] and _in(media, folders["adverts"]):
        return "advert"
    if folders["beds"] and _in(media, folders["beds"]):
        return "traffic_bed"
    if folders.get("nonrotation_jingles") and _in(media, folders["nonrotation_jingles"]):
        return "jingle_nonrotation"
    playlists = {p.get("name") for p in media.get("playlists") or []}
    if (folders["jingles"] and _in(media, folders["jingles"])) or jingle_playlist_name() in playlists:
        return "jingle"
    if not folders["music"] or in_folder(media["path"], folders["music"]):
        return "track"
    return None


def is_bed(media, station=None):
    return classify(media, folders_for(station)) == "traffic_bed"


def is_advert(media, station=None):
    return classify(media, folders_for(station)) == "advert"


def music_tracks(station):
    """The music library: songs in the music folder (and local, unlinked songs)."""
    from django.db.models import Q
    from music.models import Track
    tracks = Track.objects.filter(station=station)
    folder = folders_for(station)["music"]
    if not folder:
        return tracks
    return tracks.filter(Q(azuracast_path="") | Q(azuracast_path__istartswith=folder + "/"))


def media_folders(client=None):
    """Every folder in AzuraCast's media library: [{"path", "files"}]."""
    from collections import Counter
    counts = Counter()
    for media in (client or Client()).files():
        parts = media["path"].split("/")[:-1]
        for i in range(1, len(parts) + 1):
            counts["/".join(parts[:i])] += 1
    return [{"path": path, "files": n} for path, n in sorted(counts.items(), key=lambda x: x[0].lower())]


class Client:
    def __init__(self, base=None, key=None, station=None):
        self.base = (base or os.getenv("AZURACAST_URL", "")).rstrip("/") + "/api"
        self.key = key or os.getenv("AZURACAST_API_KEY", "")
        self.station_ref = station or os.getenv("AZURACAST_STATION", "")
        if not (self.base and self.key and self.station_ref):
            raise AzuraCastError("AzuraCast is not configured (AZURACAST_URL, AZURACAST_API_KEY, AZURACAST_STATION).")
        self.session = requests.Session()
        self.session.headers.update({"X-API-Key": self.key, "Accept": "application/json"})
        self._station_id = None

    def call(self, method, path, **kwargs):
        try:
            response = self.session.request(method, self.base + path, timeout=kwargs.pop("timeout", 60), **kwargs)
        except requests.RequestException as exc:
            raise AzuraCastError(f"AzuraCast could not be reached: {exc}") from exc
        if response.status_code >= 400:
            try:
                detail = response.json().get("message") or response.text[:300]
            except ValueError:
                detail = response.text[:300]
            raise AzuraCastError(f"AzuraCast {method} {path} failed ({response.status_code}): {detail}")
        return response.json() if response.content else None

    @property
    def station_id(self):
        if self._station_id is None:
            for station in self.call("GET", "/stations"):
                if self.station_ref in (station["shortcode"], str(station["id"])):
                    self._station_id = station["id"]
                    break
            else:
                raise AzuraCastError(f"AzuraCast station {self.station_ref!r} was not found.")
        return self._station_id

    def station(self, path):
        return f"/station/{self.station_id}{path}"

    # -- media ---------------------------------------------------------------
    def files(self):
        return self.call("GET", self.station("/files"))

    def file(self, media_id):
        return self.call("GET", self.station(f"/file/{media_id}"))

    def upload(self, path, data: bytes):
        return self.call("POST", self.station("/files"), timeout=300,
                         json={"path": path, "file": base64.b64encode(data).decode()})

    def update_file(self, media_id, data):
        return self.call("PUT", self.station(f"/file/{media_id}"), json=data)

    # -- upcoming queue ------------------------------------------------------
    def queue(self):
        return self.call("GET", self.station("/queue"))

    def delete_queue_item(self, queue_id):
        return self.call("DELETE", self.station(f"/queue/{queue_id}"))

    # -- playlists -----------------------------------------------------------
    def playlists(self):
        return self.call("GET", self.station("/playlists"))

    def ensure_playlist(self, name, **settings):
        for playlist in self.playlists():
            if playlist["name"] == name:
                return playlist
        return self.call("POST", self.station("/playlists"), json={"name": name, "is_enabled": True, **settings})

    # -- custom fields (admin) -----------------------------------------------
    def ensure_custom_fields(self):
        existing = {f["short_name"] for f in self.call("GET", "/admin/custom_fields")}
        for short_name, name in CUSTOM_FIELDS.items():
            if short_name not in existing:
                self.call("POST", "/admin/custom_fields", json={"name": name, "short_name": short_name})


def _decimal(value):
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value)).quantize(Decimal("0.001"))
    except Exception:
        return None


def cue_payload(track):
    """AzuraCast fields for a track's cue points."""
    cues = track.cue_points
    extra = {"cue_in": float(cues.cue_in), "cue_out": float(cues.cue_out)}
    if cues.outro_start < cues.cue_out:
        extra["cross_start_next"] = float(cues.outro_start)
    return {
        "extra_metadata": extra,
        "custom_fields": {"vocal_start": f"{cues.vocal_start:.3f}", "has_vocals": "1" if cues.has_vocals else "0"},
    }


def push_cues(track, client=None):
    """Write a track's cue points to its AzuraCast media record."""
    if not track.azuracast_media_id:
        return False
    (client or Client()).update_file(track.azuracast_media_id, cue_payload(track))
    return True


@dataclass
class Report:
    uploaded: list = field(default_factory=list)
    linked: list = field(default_factory=list)
    created: list = field(default_factory=list)
    updated: list = field(default_factory=list)
    disabled: list = field(default_factory=list)
    errors: list = field(default_factory=list)

    def as_dict(self):
        return {k: v for k, v in self.__dict__.items()}


def _safe_name(name):
    keep = "".join(c for c in name if c.isalnum() or c in " ._-()'&")
    return keep.strip() or "audio"


def _link_track(track, media):
    track.azuracast_media_id = media["id"]
    track.azuracast_unique_id = media.get("unique_id") or ""
    track.azuracast_song_id = media.get("song_id") or ""
    track.azuracast_path = media.get("path") or ""
    track.save(update_fields=["azuracast_media_id", "azuracast_unique_id", "azuracast_song_id", "azuracast_path", "updated_at"])


def migrate_library(station, client=None, dry_run=False):
    """One-time move of local songs and jingles into AzuraCast."""
    from music.models import Track
    from production.models import AudioAsset
    client = client or Client()
    report = Report()
    if not dry_run:
        client.ensure_custom_fields()
        music = client.ensure_playlist(MUSIC_PLAYLIST, type="default", source="songs", weight=3)
        jingles = client.ensure_playlist(jingle_playlist_name(), type="once_per_x_songs", play_per_songs=3,
                                         source="songs", is_jingle=True)
    existing = {m["path"]: m for m in client.files()}
    for track in Track.objects.filter(station=station, azuracast_media_id__isnull=True).select_related("cue_points"):
        if not track.file or not os.path.exists(track.file.path):
            report.errors.append(f"{track}: no local file to upload")
            continue
        path = str(PurePosixPath(MUSIC_FOLDER) / f"{_safe_name(track.artist)} - {_safe_name(track.title)}{os.path.splitext(track.file.name)[1] or '.mp3'}")
        if dry_run:
            report.uploaded.append(path)
            continue
        try:
            media = existing.get(path) or client.upload(path, open(track.file.path, "rb").read())
            media = client.file(media["id"]) if "id" in media else media
            client.update_file(media["id"], {**cue_payload(track), "playlists": [{"id": music["id"]}]})
            _link_track(track, media)
            report.uploaded.append(path)
        except AzuraCastError as exc:
            report.errors.append(f"{track}: {exc}")
    for asset in AudioAsset.objects.filter(station=station, asset_type="jingle", azuracast_media_id__isnull=True):
        if not asset.file or not os.path.exists(asset.file.path):
            report.errors.append(f"{asset.name}: no local file to upload")
            continue
        path = str(PurePosixPath(JINGLE_FOLDER) / f"{_safe_name(asset.name)}{os.path.splitext(asset.file.name)[1] or '.mp3'}")
        if dry_run:
            report.uploaded.append(path)
            continue
        try:
            media = existing.get(path) or client.upload(path, open(asset.file.path, "rb").read())
            client.update_file(media["id"], {"playlists": [{"id": jingles["id"]}]})
            asset.azuracast_media_id, asset.azuracast_path = media["id"], media.get("path", path)
            asset.save(update_fields=["azuracast_media_id", "azuracast_path"])
            report.uploaded.append(path)
        except AzuraCastError as exc:
            report.errors.append(f"{asset.name}: {exc}")
    return report


@transaction.atomic
def sync_library(station, client=None):
    """Mirror AzuraCast's library: songs -> Track, jingle playlist and the beds
    folder -> AudioAsset (a bed that was imported as a song gets disabled).

    AzuraCast's cue values win over local ones when they differ (someone may
    have edited them in AzuraCast); local cue edits are pushed immediately, so
    the two stay equal. Media removed from AzuraCast is disabled, not deleted.
    """
    from music.models import Track, TrackAudioAnalysis, TrackCuePoints
    from production.models import AudioAsset
    client = client or Client()
    report = Report()
    folders = folders_for(station)
    seen_tracks, seen_jingles = set(), set()
    for media in client.files():
        playlists = {p.get("name") for p in media.get("playlists") or []}
        duration = _decimal(media.get("length")) or Decimal("0")
        kind = classify(media, folders)
        if kind is None:
            continue  # outside the music library and the special folders
        if kind != "track":
            asset = AudioAsset.objects.filter(station=station, azuracast_media_id=media["id"]).first()
            if asset is None:
                asset = AudioAsset(station=station, asset_type=kind, azuracast_media_id=media["id"])
                report.created.append(f"{kind} {media['path']}")
            asset.asset_type = kind
            asset.name = (media.get("title") or PurePosixPath(media["path"]).stem)[:150]
            asset.azuracast_path, asset.duration, asset.enabled = media["path"], duration, True
            asset.save()
            seen_jingles.add(asset.pk)
            continue
        track = Track.objects.filter(station=station, azuracast_media_id=media["id"]).first()
        if track is None:
            track = Track(station=station, azuracast_media_id=media["id"], checksum=(media.get("unique_id") or str(media["id"]))[:64],
                          original_filename=PurePosixPath(media["path"]).name[:255])
            report.created.append(media["path"])
        track.artist = (media.get("artist") or "Unknown Artist")[:200]
        track.title = (media.get("title") or PurePosixPath(media["path"]).stem)[:200]
        track.album = (media.get("album") or "")[:200]
        track.genre = (media.get("genre") or "")[:100]
        track.duration = duration
        track.azuracast_unique_id = media.get("unique_id") or ""
        track.azuracast_song_id = media.get("song_id") or ""
        track.azuracast_path = media["path"]
        track.azuracast_playlists = sorted(p for p in playlists if p)
        track.enabled = True
        track.save()
        seen_tracks.add(track.pk)
        cues, made = TrackCuePoints.objects.get_or_create(
            track=track, defaults={"cue_in": 0, "vocal_start": 0, "outro_start": duration, "cue_out": duration})
        TrackAudioAnalysis.objects.get_or_create(track=track)
        extra = media.get("extra_metadata") or {}
        custom = media.get("custom_fields") or {}
        remote = {
            "cue_in": _decimal(extra.get("cue_in")),
            "cue_out": _decimal(extra.get("cue_out")),
            "outro_start": _decimal(extra.get("cross_start_next")),
            "vocal_start": _decimal(custom.get("vocal_start")),
        }
        changed = [k for k, v in remote.items() if v is not None and v != getattr(cues, k)]
        has_vocals = None if custom.get("has_vocals") in (None, "") else custom.get("has_vocals") not in ("0", "false", "no")
        if has_vocals is not None and has_vocals != cues.has_vocals:
            cues.has_vocals = has_vocals
            changed.append("has_vocals")
        if changed:
            for key in changed:
                if key != "has_vocals":
                    setattr(cues, key, remote[key])
            cues.save()
            report.updated.append(f"{track}: {', '.join(changed)} from AzuraCast")
    for track in Track.objects.filter(station=station, azuracast_media_id__isnull=False, enabled=True).exclude(pk__in=seen_tracks):
        track.enabled = False
        track.save(update_fields=["enabled", "updated_at"])
        report.disabled.append(str(track))
    for asset in AudioAsset.objects.filter(station=station, azuracast_media_id__isnull=False, enabled=True).exclude(pk__in=seen_jingles):
        asset.enabled = False
        asset.save(update_fields=["enabled"])
        report.disabled.append(f"jingle {asset.name}")
    return report


def sync_upcoming_queue(station, client=None):
    """Keep AzuraCast's "Playing Next" equal to our real next songs.

    The plugin answers AzuraCast's queue builder from our queue. When our
    order changes (reorder, manual add, skip, engine restart) AzuraCast's
    queue drifts; clearing it makes AzuraCast rebuild it from ours.
    Returns True when it was cleared.
    """
    from playout.services import upcoming_songs
    client = client or Client()
    ours = [row["song_id"] for row in upcoming_songs(station)[1:] if row["song_id"]]
    upcoming = [q for q in client.queue() if not q.get("is_played")]
    ids = [((q.get("song") or {}).get("id") or "") for q in upcoming]
    if ids == ours[:len(ids)]:
        return False
    for q in upcoming:
        queue_id = queue_item_id(q)
        if queue_id is None:
            continue
        try:
            client.delete_queue_item(queue_id)
        except AzuraCastError:
            pass
    return True


def queue_item_id(row):
    """AzuraCast queue rows carry their id only in links.self (".../queue/9")."""
    if row.get("id") is not None:
        return row["id"]
    link = ((row.get("links") or {}).get("self") or "").rstrip("/")
    tail = link.rsplit("/", 1)[-1]
    return int(tail) if tail.isdigit() else None
