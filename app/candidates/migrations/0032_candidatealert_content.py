from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("candidates", "0031_candidate_redshift_photometric"),
    ]

    operations = [
        migrations.AddField(
            model_name="candidatealert",
            name="content",
            field=models.JSONField(blank=True, null=True),
        ),
    ]
