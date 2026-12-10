from django.conf import settings
from django.db import migrations, models
from django.db.models import deletion


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("social_protection", "0029_userbenefitplanaccess"),
    ]

    operations = [
        migrations.CreateModel(
            name="BusinessMonitoringRecord",
            fields=[
                ("id", models.UUIDField(editable=False, primary_key=True, serialize=False)),
                ("period_start", models.DateField()),
                ("period_end", models.DateField()),
                ("answers", models.JSONField()),
                ("form", models.JSONField()),
                ("date_submitted", models.DateTimeField(auto_now_add=True)),
                ("beneficiary", models.ForeignKey(
                    null=True, on_delete=deletion.PROTECT, related_name="monitoring_records",
                    to="social_protection.beneficiary",
                )),
                ("group_beneficiary", models.ForeignKey(
                    null=True, on_delete=deletion.PROTECT, related_name="monitoring_records",
                    to="social_protection.groupbeneficiary",
                )),
                ("submitted_by", models.ForeignKey(on_delete=deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ("-date_submitted", "-id")},
        ),
        migrations.AddConstraint(
            model_name="businessmonitoringrecord",
            constraint=models.CheckConstraint(
                check=(
                    models.Q(beneficiary__isnull=False, group_beneficiary__isnull=True)
                    | models.Q(beneficiary__isnull=True, group_beneficiary__isnull=False)
                ),
                name="monitoring_record_exactly_one_enrolment",
            ),
        ),
        migrations.AddConstraint(
            model_name="businessmonitoringrecord",
            constraint=models.CheckConstraint(
                check=models.Q(period_end__gte=models.F("period_start")),
                name="monitoring_record_valid_period",
            ),
        ),
    ]
