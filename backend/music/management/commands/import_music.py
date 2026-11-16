from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.files import File
from django.core.management.base import BaseCommand, CommandError

from music.services import create_track
from stations.models import Station


class Command(BaseCommand):
    help = "Recursively validate and import MP3 files into a station library."

    def add_arguments(self, parser):
        parser.add_argument("directory")
        parser.add_argument("--station", default="", help="Station slug (default: the installation's station)")

    def handle(self, *args, **options):
        root = Path(options["directory"]).resolve()
        if not root.is_dir():
            raise CommandError(f"Music directory does not exist: {root}")
        if options["station"]:
            station = Station.objects.filter(slug=options["station"]).first()
        else:
            station = Station.objects.order_by("created_at").first()
        if station is None:
            raise CommandError(f"Unknown station: {options['station'] or '(none created yet)'}")

        paths = sorted(path for path in root.rglob("*") if path.is_file() and path.suffix.lower() == ".mp3")
        if not paths:
            raise CommandError(f"No MP3 files found below {root}")

        imported = skipped = failed = 0
        for index, path in enumerate(paths, start=1):
            try:
                with path.open("rb") as source:
                    track = create_track(station, File(source, name=path.name))
                imported += 1
                self.stdout.write(f"[{index}/{len(paths)}] imported: {track}")
            except ValidationError as exc:
                message = "; ".join(exc.messages)
                if "already in the station library" in message:
                    skipped += 1
                    self.stdout.write(f"[{index}/{len(paths)}] duplicate: {path.name}")
                else:
                    failed += 1
                    self.stderr.write(f"[{index}/{len(paths)}] rejected: {path.name}: {message}")
            except Exception as exc:
                failed += 1
                self.stderr.write(f"[{index}/{len(paths)}] failed: {path.name}: {exc}")

        self.stdout.write(self.style.SUCCESS(
            f"Import complete: {imported} imported, {skipped} duplicates, {failed} failed."
        ))
        if failed:
            raise CommandError(f"{failed} file(s) could not be imported.")
