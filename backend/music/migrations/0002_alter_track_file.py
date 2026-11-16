from django.db import migrations, models

import music.models


class Migration(migrations.Migration):
    dependencies = [("music", "0001_initial")]

    operations = [
        migrations.AlterField(
            model_name="track",
            name="file",
            field=models.FileField(max_length=500, upload_to=music.models.track_path),
        ),
    ]
