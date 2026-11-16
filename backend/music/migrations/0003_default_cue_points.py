from decimal import Decimal

from django.db import migrations, models


def replace_old_automatic_cues(apps, schema_editor):
    CuePoints = apps.get_model("music", "TrackCuePoints")
    for cue in CuePoints.objects.select_related("track").filter(manually_verified=False).iterator():
        duration = cue.track.duration
        old_vocal_start = min(Decimal("7"), duration)
        old_outro_start = max(Decimal("0"), duration - Decimal("5"))
        if (
            cue.cue_in == Decimal("0")
            and cue.vocal_start == old_vocal_start
            and cue.outro_start == old_outro_start
            and cue.cue_out == duration
        ):
            cue.vocal_start = Decimal("0")
            cue.outro_start = duration
            cue.save(update_fields=("vocal_start", "outro_start"))


class Migration(migrations.Migration):
    dependencies = [("music", "0002_alter_track_file")]

    operations = [
        migrations.AlterField(
            model_name="trackcuepoints",
            name="vocal_start",
            field=models.DecimalField(decimal_places=3, default=0, max_digits=10),
        ),
        migrations.RunPython(replace_old_automatic_cues, migrations.RunPython.noop),
    ]
