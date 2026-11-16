from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("stations", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="stationsettings",
            name="jingle_interval_songs",
            field=models.PositiveSmallIntegerField(default=0),
        ),
    ]
