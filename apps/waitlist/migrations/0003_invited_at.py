from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("waitlist", "0002_confirmed_username_held"),
    ]

    operations = [
        migrations.AddField(
            model_name="waitlistentry",
            name="invited_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
