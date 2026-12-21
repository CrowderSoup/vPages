from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("pages", "0004_project_title_and_alias"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="preview_content_type",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="project",
            name="preview_due_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        migrations.AddField(
            model_name="project",
            name="preview_key",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="project",
            name="preview_updated_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
