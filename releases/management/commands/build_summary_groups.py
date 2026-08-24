import json

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from releases.comparison import build_comparison_summary
from releases.grouping import GROUPING_VERSION, build_group_specs, grouping_counts, source_digest
from releases.models import (
    ChangeItem,
    JobRun,
    Release,
    SourceSnapshot,
    SummaryGroup,
    SummaryGroupItem,
    SummaryGroupingRun,
)


class Command(BaseCommand):
    help = "Build deterministic topic groups for an upgrade range without modifying official source data."

    def add_arguments(self, parser):
        parser.add_argument("--from-version", required=True)
        parser.add_argument("--to-version", required=True)

    def handle(self, *args, **options):
        from_version = options["from_version"]
        to_version = options["to_version"]
        run = SummaryGroupingRun.objects.create(
            from_version=from_version,
            to_version=to_version,
            grouping_version=GROUPING_VERSION,
        )
        try:
            summary = build_comparison_summary(from_version, to_version)
            release_ids = Release.objects.filter(version__in=summary["included_releases"]).values_list("id", flat=True)
            snapshot_ids = SourceSnapshot.objects.filter(is_current=True, release_id__in=release_ids).values_list("id", flat=True)
            items = list(
                ChangeItem.objects.filter(snapshot_id__in=snapshot_ids)
                .select_related("snapshot__release", "section")
                .order_by("snapshot__release__release_date", "snapshot__release__id", "position")
            )
            if not items:
                raise CommandError("No structured change items found for the selected range")
            specs = build_group_specs(items)
            category_counts, area_counts = grouping_counts(specs)

            with transaction.atomic():
                membership_position = 0
                for spec in specs:
                    group = SummaryGroup.objects.create(
                        run=run,
                        category=spec["category"],
                        area=spec["area"],
                        topic_key=spec["topic_key"],
                        title=spec["title"],
                        importance=spec["importance"],
                        source_item_count=len(spec["items"]),
                        versions=spec["versions"],
                    )
                    memberships = []
                    for item in spec["items"]:
                        membership_position += 1
                        memberships.append(
                            SummaryGroupItem(
                                run=run,
                                group=group,
                                change_item=item,
                                source_snapshot=item.snapshot,
                                item_position=item.position,
                                item_sha256=item.item_sha256,
                                source_text=item.text,
                                version=item.snapshot.release.version,
                                source_url=item.snapshot.source_url,
                                position=membership_position,
                            )
                        )
                    SummaryGroupItem.objects.bulk_create(memberships, batch_size=1000)

                run.status = JobRun.Status.SUCCESS
                run.source_item_count = len(items)
                run.group_count = len(specs)
                run.source_digest = source_digest(items)
                run.category_counts = category_counts
                run.area_counts = area_counts
                run.finished_at = timezone.now()
                run.save()

            result = {
                "status": run.status,
                "run_id": run.pk,
                "from_version": from_version,
                "to_version": to_version,
                "grouping_version": GROUPING_VERSION,
                "source_item_count": run.source_item_count,
                "group_count": run.group_count,
                "category_counts": category_counts,
                "area_counts": area_counts,
                "source_digest": run.source_digest,
            }
            self.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True))
        except Exception as exc:
            run.status = JobRun.Status.FAILED
            run.error = str(exc)
            run.finished_at = timezone.now()
            run.save(update_fields=["status", "error", "finished_at"])
            if isinstance(exc, CommandError):
                raise
            raise CommandError(f"Summary grouping failed: {exc}") from exc
