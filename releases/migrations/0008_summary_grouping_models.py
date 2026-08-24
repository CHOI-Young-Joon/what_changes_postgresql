from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("releases", "0007_protect_source_snapshots")]

    operations = [
        migrations.CreateModel(
            name="SummaryGroupingRun",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("from_version", models.CharField(max_length=32)),
                ("to_version", models.CharField(max_length=32)),
                ("grouping_version", models.CharField(max_length=32)),
                ("status", models.CharField(choices=[("running", "Running"), ("success", "Success"), ("partial", "Partial"), ("failed", "Failed")], default="running", max_length=16)),
                ("source_item_count", models.PositiveIntegerField(default=0)),
                ("group_count", models.PositiveIntegerField(default=0)),
                ("source_digest", models.CharField(blank=True, max_length=64)),
                ("category_counts", models.JSONField(blank=True, default=dict)),
                ("area_counts", models.JSONField(blank=True, default=dict)),
                ("error", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.CreateModel(
            name="SummaryGroup",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("category", models.CharField(choices=[("added", "Added"), ("changed", "Changed"), ("deprecated", "Deprecated"), ("removed", "Removed"), ("fixed", "Fixed"), ("security", "Security"), ("other", "Other")], max_length=16)),
                ("area", models.CharField(max_length=64)),
                ("topic_key", models.CharField(max_length=120)),
                ("title", models.CharField(max_length=240)),
                ("importance", models.PositiveSmallIntegerField(default=1)),
                ("source_item_count", models.PositiveIntegerField(default=0)),
                ("versions", models.JSONField(blank=True, default=list)),
                ("run", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="groups", to="releases.summarygroupingrun")),
            ],
            options={"ordering": ["-importance", "category", "area", "topic_key"]},
        ),
        migrations.CreateModel(
            name="SummaryGroupItem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("item_position", models.PositiveIntegerField()),
                ("item_sha256", models.CharField(max_length=64)),
                ("source_text", models.TextField()),
                ("version", models.CharField(max_length=32)),
                ("source_url", models.URLField(max_length=500)),
                ("position", models.PositiveIntegerField()),
                ("change_item", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="summary_memberships", to="releases.changeitem")),
                ("group", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="items", to="releases.summarygroup")),
                ("run", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="group_items", to="releases.summarygroupingrun")),
                ("source_snapshot", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="summary_memberships", to="releases.sourcesnapshot")),
            ],
            options={"ordering": ["group_id", "position"]},
        ),
        migrations.AddConstraint(
            model_name="summarygroup",
            constraint=models.UniqueConstraint(fields=("run", "category", "topic_key"), name="unique_run_category_topic"),
        ),
        migrations.AddConstraint(
            model_name="summarygroupitem",
            constraint=models.UniqueConstraint(fields=("run", "source_snapshot", "item_position"), name="unique_grouping_run_source_item"),
        ),
    ]
