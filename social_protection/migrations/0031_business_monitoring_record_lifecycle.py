from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("social_protection", "0030_business_monitoring")]

    operations = [
        migrations.AddField(
            model_name="businessmonitoringrecord", name="date_updated", field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name="businessmonitoringrecord", name="date_deleted", field=models.DateTimeField(null=True),
        ),
    ]
