from django.db import migrations, models


def release_duplicate_holds(apps, schema_editor):
    """The earliest confirmation keeps the name. Later duplicates go back to unconfirmed."""
    Entry = apps.get_model("waitlist", "WaitlistEntry")
    seen = set()
    rows = Entry.objects.filter(confirmed_at__isnull=False).order_by("confirmed_at", "id")
    for row in rows:
        if row.preferred_username in seen:
            row.confirmed_at = None
            row.save(update_fields=["confirmed_at"])
        else:
            seen.add(row.preferred_username)


class Migration(migrations.Migration):
    dependencies = [
        ("waitlist", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(release_duplicate_holds, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="waitlistentry",
            constraint=models.UniqueConstraint(
                condition=models.Q(confirmed_at__isnull=False),
                fields=("preferred_username",),
                name="waitlist_confirmed_username_held",
            ),
        ),
    ]
