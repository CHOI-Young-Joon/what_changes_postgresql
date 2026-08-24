from io import BytesIO, StringIO
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import URLError

from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection, transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from core.models import AuditLog

from .collector import (
    classify_release,
    extract_release_content,
    latest_release_per_major,
    major_number,
    parse_release_links,
    require_official_url,
)
from .parser import extract_item_text, parse_release_document
from .collector import FetchedDocument, RELEASE_INDEX_URL
from .comparison import PostgreSQLVersion, versions_in_upgrade_range
from .classifier import classify_change
from .grouping import GROUPING_VERSION, classify_topic
from .support import parse_version_support
from .models import (
    ChangeItem,
    JobRun,
    Release,
    ReleaseSection,
    Review,
    ReviewEvent,
    ReportProfile,
    SourceSnapshot,
    SummaryGroup,
    SummaryGroupItem,
    SummaryGroupingRun,
    VersionSupport,
    VersionSupportSnapshot,
)


class CollectorParsingTests(SimpleTestCase):
    def test_release_links_are_unique_and_ordered(self):
        html = '<a href="/docs/release/18.4/">18.4</a><a href="/docs/release/18.4/">duplicate</a><a href="/docs/release/17.0/">17</a>'
        self.assertEqual(
            parse_release_links(html),
            [
                ("18.4", "https://www.postgresql.org/docs/release/18.4/"),
                ("17.0", "https://www.postgresql.org/docs/release/17.0/"),
            ],
        )

    def test_release_date_and_text_are_extracted(self):
        text, release_date = extract_release_content("<main><p><strong>Release date:&nbsp;</strong>2026-05-14</p><p>Fix one.</p></main>")
        self.assertEqual(str(release_date), "2026-05-14")
        self.assertIn("Fix one.", text)

    def test_release_kind_rules(self):
        self.assertEqual(classify_release("18.0"), "major")
        self.assertEqual(classify_release("18.4"), "minor")
        self.assertEqual(classify_release("9.2.0"), "major")
        self.assertEqual(classify_release("9.2.10"), "minor")
        self.assertEqual(classify_release("19beta2"), "beta")
        self.assertEqual(classify_release("19rc1"), "rc")

    def test_non_official_url_is_rejected(self):
        with self.assertRaises(ValueError):
            require_official_url("https://example.com/docs/release/")

    def test_latest_release_from_each_newest_major_is_selected(self):
        links = [("18.4", "a"), ("18.3", "b"), ("17.10", "c"), ("17.9", "d"), ("16.14", "e")]
        self.assertEqual(latest_release_per_major(links, 2), [("18.4", "a"), ("17.10", "c")])
        self.assertEqual(major_number("9.2.10"), 9)


class ReleaseDocumentParsingTests(SimpleTestCase):
    def test_heading_levels_body_and_top_level_items_are_parsed(self):
        html = """
            <div id="docContent">
              <div id="RELEASE-18"><h2>E.1. Release 18 <a href="#RELEASE-18">#</a></h2></div>
              <p>Release date: 2025-09-25</p>
              <div id="RELEASE-18-CHANGES"><h3>E.1.1. Changes <a href="#RELEASE-18-CHANGES">#</a></h3></div>
              <p>Section introduction.</p>
              <ul><li><p>First change.</p><ul><li>Nested detail.</li></ul></li><li>Second change.</li></ul>
            </div>
        """
        sections, items = parse_release_document(html)

        self.assertEqual([(section.title, section.level, section.parent_position) for section in sections], [("Release 18", 1, None), ("Changes", 2, 1)])
        self.assertIn("Section introduction.", sections[1].body_text)
        self.assertEqual(len(items), 2)
        self.assertIn("Nested detail.", items[0].text)

    def test_commit_link_markers_are_removed_from_text_but_not_raw_html(self):
        raw_html = '<li><p>Fix issue <a class="ulink" href="https://postgr.es/c/one">§</a> <a class="ulink" href="https://postgr.es/c/two">§</a></p><p>Details.</p></li>'
        self.assertEqual(extract_item_text(raw_html), "Fix issue Details.")


class PostgreSQLVersionComparisonTests(SimpleTestCase):
    def test_pre_10_and_post_10_versions_sort_correctly(self):
        values = ["18.4", "9.2.10", "10.0", "9.2.11", "17.10"]
        ordered = [version.value for version in sorted(PostgreSQLVersion.parse(value) for value in values)]
        self.assertEqual(ordered, ["9.2.10", "9.2.11", "10.0", "17.10", "18.4"])

    def test_prereleases_sort_before_initial_stable_release(self):
        values = ["19.0", "19rc1", "19beta2", "19beta1"]
        ordered = [version.value for version in sorted(PostgreSQLVersion.parse(value) for value in values)]
        self.assertEqual(ordered, ["19beta1", "19beta2", "19rc1", "19.0"])

    def test_range_excludes_from_and_includes_to(self):
        available = ["9.2.10", "9.2.11", "9.3.0", "10.0", "10.1"]
        self.assertEqual(
            versions_in_upgrade_range(available, "9.2.10", "10.0"),
            ["9.2.11", "9.3.0", "10.0"],
        )

    def test_reverse_or_unknown_range_is_rejected(self):
        with self.assertRaises(ValueError):
            versions_in_upgrade_range(["17.0", "18.0"], "18.0", "17.0")
        with self.assertRaises(ValueError):
            versions_in_upgrade_range(["17.0", "18.0"], "16.0", "18.0")

    def test_prereleases_are_excluded_by_default_and_can_be_included(self):
        available = ["18.0", "19beta1", "19rc1", "19.0"]
        self.assertEqual(versions_in_upgrade_range(available, "18.0", "19.0"), ["19.0"])
        self.assertEqual(
            versions_in_upgrade_range(available, "18.0", "19.0", include_prereleases=True),
            ["19beta1", "19rc1", "19.0"],
        )
        with self.assertRaises(ValueError):
            versions_in_upgrade_range(available, "18.0", "19rc1")


class VersionSupportParsingTests(SimpleTestCase):
    def test_official_support_table_is_parsed(self):
        html = """
          <table><thead><tr><th>Version</th><th>Current minor</th><th>Supported</th><th>First Release</th><th>Final Release</th></tr></thead>
          <tbody><tr><td>18</td><td>18.4</td><td>Yes</td><td>September 25, 2025</td><td>November 14, 2030</td></tr>
          <tr><td>13</td><td>13.23</td><td>No</td><td>September 24, 2020</td><td>November 13, 2025</td></tr></tbody></table>
        """
        rows = parse_version_support(html)
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0].supported)
        self.assertEqual(str(rows[0].final_release_date), "2030-11-14")
        self.assertFalse(rows[1].supported)


class ChangeClassificationTests(SimpleTestCase):
    def test_explicit_change_language_is_classified(self):
        cases = {
            "Add support for a new data type": "added",
            "Remove obsolete server parameter": "removed",
            "Deprecate the old function": "deprecated",
            "Fix incorrect query results": "fixed",
            "Improve planner behavior": "changed",
            "Repair security vulnerability CVE-2026-1234": "security",
            "Documentation wording only": "other",
            "Fix failure to remove non-first table segments": "fixed",
            "Fix visibility of obsolete row versions": "fixed",
            "Disallow restoring slots on standby servers. This prevents an invalid slot after promotion.": "fixed",
            "Remove an unfinished state file after failing to write it. Previously it blocked later writes.": "fixed",
            "Disallow use of a legacy syntax": "changed",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(classify_change(text).change_type, expected)


class ReleaseSyncCommandTests(TestCase):
    def setUp(self):
        self.temporary_directory = TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.base_dir = Path(self.temporary_directory.name)
        self.index_document = self.document(
            RELEASE_INDEX_URL,
            '<div id="docContent"><a href="/docs/release/18.4/">18.4</a><a href="/docs/release/17.10/">17.10</a></div>',
        )

    @staticmethod
    def document(url, html):
        return FetchedDocument(
            url=url,
            status=200,
            content_type="text/html; charset=utf-8",
            etag="",
            last_modified="",
            raw_bytes=html.encode("utf-8"),
        )

    def release_document(self, version, change_text):
        return self.document(
            f"https://www.postgresql.org/docs/release/{version}/",
            f'<div id="docContent"><h1>Release {version}</h1><p><strong>Release date:</strong>2026-05-14</p><h2>Changes</h2><ul><li>{change_text}</li></ul></div>',
        )

    def test_changed_source_creates_new_current_snapshot_and_preserves_previous(self):
        current_document = self.release_document("18.4", "First content")
        changed_document = self.release_document("18.4", "Changed content")

        with self.settings(BASE_DIR=self.base_dir):
            with patch("releases.management.commands.sync_releases.fetch_document", side_effect=[self.index_document, current_document]):
                call_command("sync_releases", "--release", "18.4", "--delay", "0")
            with patch("releases.management.commands.sync_releases.fetch_document", side_effect=[self.index_document, changed_document]):
                call_command("sync_releases", "--release", "18.4", "--delay", "0")

        release = Release.objects.get(version="18.4")
        self.assertEqual(release.snapshots.count(), 2)
        self.assertEqual(release.snapshots.filter(is_current=True).count(), 1)
        self.assertIn("Changed content", release.snapshots.get(is_current=True).raw_html)
        self.assertEqual(len(list((self.base_dir / "data" / "source_snapshots").rglob("*.html"))), 2)

    def test_one_release_failure_is_isolated_as_partial_job(self):
        good_document = self.release_document("18.4", "Good content")

        def fetch_side_effect(url):
            if url == RELEASE_INDEX_URL:
                return self.index_document
            if url.endswith("/18.4/"):
                return good_document
            raise URLError("isolated test failure")

        with self.settings(BASE_DIR=self.base_dir):
            with patch("releases.management.commands.sync_releases.fetch_document", side_effect=fetch_side_effect):
                call_command("sync_releases", "--release", "18.4", "--release", "17.10", "--delay", "0")

        job = JobRun.objects.get(job_type="sync_releases")
        self.assertEqual(job.status, JobRun.Status.PARTIAL)
        self.assertEqual(job.created_count, 1)
        self.assertEqual(job.failed_count, 1)
        self.assertTrue(SourceSnapshot.objects.filter(release__version="18.4").exists())
        self.assertFalse(SourceSnapshot.objects.filter(release__version="17.10").exists())


class SnapshotImmutabilityTests(TestCase):
    def setUp(self):
        self.raw_html = '<div id="docContent"><h1>Release 18.4</h1><h2>Changes</h2><ul><li>Fix official behavior.</li></ul></div>'
        self.release = Release.objects.create(
            version="18.4",
            kind=Release.Kind.MINOR,
            source_url="https://www.postgresql.org/docs/release/18.4/",
        )
        self.snapshot = SourceSnapshot.objects.create(
            release=self.release,
            source_url=self.release.source_url,
            content_sha256=hashlib.sha256(self.raw_html.encode("utf-8")).hexdigest(),
            raw_html=self.raw_html,
            extracted_text="Release 18.4 Changes Fix official behavior.",
            storage_path="postgresql/releases/18.4/source.html",
        )

    def test_model_rejects_original_field_changes(self):
        self.snapshot.raw_html = "changed source"
        with self.assertRaises(ValidationError):
            self.snapshot.save()
        self.snapshot.refresh_from_db()
        self.assertEqual(self.snapshot.raw_html, self.raw_html)

    def test_model_rejects_snapshot_deletion(self):
        with self.assertRaises(ValidationError):
            self.snapshot.delete()
        self.assertTrue(SourceSnapshot.objects.filter(pk=self.snapshot.pk).exists())

    def test_processing_status_fields_remain_mutable(self):
        self.snapshot.parser_version = "test-parser"
        self.snapshot.parse_error = "test state"
        self.snapshot.save(update_fields=["parser_version", "parse_error"])
        self.snapshot.refresh_from_db()
        self.assertEqual(self.snapshot.parser_version, "test-parser")
        self.assertEqual(self.snapshot.parse_error, "test state")

    def test_database_rejects_queryset_original_field_update(self):
        if connection.vendor != "postgresql":
            self.skipTest("Database trigger is PostgreSQL-specific")
        with self.assertRaises(DatabaseError), transaction.atomic():
            SourceSnapshot.objects.filter(pk=self.snapshot.pk).update(raw_html="changed through queryset")
        self.snapshot.refresh_from_db()
        self.assertEqual(self.snapshot.raw_html, self.raw_html)

    def test_database_rejects_queryset_snapshot_deletion(self):
        if connection.vendor != "postgresql":
            self.skipTest("Database trigger is PostgreSQL-specific")
        with self.assertRaises(DatabaseError), transaction.atomic():
            SourceSnapshot.objects.filter(pk=self.snapshot.pk).delete()
        self.assertTrue(SourceSnapshot.objects.filter(pk=self.snapshot.pk).exists())

    def test_parse_and_classify_leave_original_snapshot_fields_unchanged(self):
        original = {field: getattr(self.snapshot, field) for field in self.snapshot.immutable_fields}
        call_command("parse_releases", "--release", "18.4", "--force")
        call_command("classify_changes", "--force")
        self.snapshot.refresh_from_db()
        self.assertEqual(
            {field: getattr(self.snapshot, field) for field in self.snapshot.immutable_fields},
            original,
        )

    def test_snapshot_verification_detects_database_raw_html_mismatch(self):
        temporary_directory = TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        base_dir = Path(temporary_directory.name)
        file_path = base_dir / "data" / "source_snapshots" / self.snapshot.storage_path
        file_path.parent.mkdir(parents=True)
        file_path.write_text(self.raw_html, encoding="utf-8")
        with self.settings(BASE_DIR=base_dir):
            call_command("verify_snapshots", stdout=StringIO())
        mismatched_snapshot = SourceSnapshot.objects.create(
            release=Release.objects.create(
                version="18.3",
                kind=Release.Kind.MINOR,
                source_url="https://www.postgresql.org/docs/release/18.3/",
            ),
            source_url="https://www.postgresql.org/docs/release/18.3/",
            content_sha256=hashlib.sha256(b"expected official source").hexdigest(),
            raw_html="different database source",
            extracted_text="different database source",
            storage_path="postgresql/releases/18.3/source.html",
        )
        mismatched_file = base_dir / "data" / "source_snapshots" / mismatched_snapshot.storage_path
        mismatched_file.parent.mkdir(parents=True, exist_ok=True)
        mismatched_file.write_bytes(b"expected official source")
        with self.settings(BASE_DIR=base_dir), self.assertRaises(CommandError):
            call_command("verify_snapshots", stdout=StringIO())


class SummaryGroupingCommandTests(TestCase):
    def setUp(self):
        self.from_release = self.create_release("17.0", Release.Kind.MAJOR, "2024-09-26")
        self.to_release = self.create_release("18.0", Release.Kind.MAJOR, "2025-09-25")
        self.create_item(self.to_release, 1, "Fix logical replication subscription synchronization failure", "fixed")
        self.create_item(self.to_release, 2, "Fix logical replication slot cleanup after failure", "fixed")
        self.create_item(self.to_release, 3, "Add support for improved B-tree index scans", "added")

    @staticmethod
    def create_release(version, kind, release_date):
        release = Release.objects.create(
            version=version,
            kind=kind,
            release_date=release_date,
            source_url=f"https://www.postgresql.org/docs/release/{version}/",
        )
        raw_html = f'<div id="docContent"><h1>Release {version}</h1><h2>Changes</h2></div>'
        snapshot = SourceSnapshot.objects.create(
            release=release,
            source_url=release.source_url,
            content_sha256=hashlib.sha256(raw_html.encode("utf-8")).hexdigest(),
            raw_html=raw_html,
            extracted_text=f"Release {version} Changes",
            storage_path=f"postgresql/releases/{version}/source.html",
            parser_version="2",
        )
        ReleaseSection.objects.create(snapshot=snapshot, title="Changes", level=1, position=1)
        return release

    @staticmethod
    def create_item(release, position, text, change_type):
        snapshot = release.snapshots.get(is_current=True)
        raw_html = f"<li>{text}</li>"
        return ChangeItem.objects.create(
            snapshot=snapshot,
            section=snapshot.sections.get(position=1),
            position=position,
            item_sha256=hashlib.sha256(raw_html.encode("utf-8")).hexdigest(),
            text=text,
            raw_html=raw_html,
            change_type=change_type,
            classification_version="rules-2",
        )

    def test_groups_all_items_once_and_preserves_source_evidence(self):
        snapshot = self.to_release.snapshots.get(is_current=True)
        original = {field: getattr(snapshot, field) for field in snapshot.immutable_fields}
        output = StringIO()
        call_command("build_summary_groups", "--from-version", "17.0", "--to-version", "18.0", stdout=output)

        run = SummaryGroupingRun.objects.get()
        self.assertEqual(run.status, JobRun.Status.SUCCESS)
        self.assertEqual(run.source_item_count, 3)
        self.assertEqual(run.group_count, 2)
        self.assertEqual(SummaryGroup.objects.filter(run=run, topic_key="logical_replication").get().source_item_count, 2)
        self.assertEqual(SummaryGroupItem.objects.filter(run=run).count(), 3)
        self.assertEqual(SummaryGroupItem.objects.filter(run=run).values("source_snapshot", "item_position").distinct().count(), 3)
        self.assertTrue(all(item.source_url.startswith("https://www.postgresql.org/docs/release/") for item in run.group_items.all()))
        self.assertIn('"status": "success"', output.getvalue())

        snapshot.refresh_from_db()
        self.assertEqual({field: getattr(snapshot, field) for field in snapshot.immutable_fields}, original)

    def test_repeated_grouping_preserves_previous_run(self):
        for _ in range(2):
            call_command(
                "build_summary_groups",
                "--from-version",
                "17.0",
                "--to-version",
                "18.0",
                stdout=StringIO(),
            )
        self.assertEqual(SummaryGroupingRun.objects.count(), 2)
        self.assertEqual(SummaryGroupItem.objects.count(), 6)


class SummaryTopicRuleTests(SimpleTestCase):
    @staticmethod
    def item(text):
        return SimpleNamespace(section=SimpleNamespace(title="Changes"), text=text)

    def test_mixed_change_items_are_split_into_customer_topics(self):
        cases = {
            "Fix validation of COPY FORCE_NULL options": "copy",
            "Fix race condition in committing a serializable transaction": "transactions_concurrency",
            "Fix MERGE problems with concurrent updates": "merge_cte",
            "Fix session-lifespan memory leaks in XMLSERIALIZE": "xml",
            "Fix incorrect LLVM-generated code on ARM64 platforms": "build_platform",
            "Avoid crash after an out-of-memory failure": "process_memory_stability",
        }
        self.assertEqual(GROUPING_VERSION, "rules-2")
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(classify_topic(self.item(text)).key, expected)


class ComparisonViewTests(TestCase):
    def setUp(self):
        self.media_directory = TemporaryDirectory()
        self.addCleanup(self.media_directory.cleanup)
        self.media_settings = override_settings(MEDIA_ROOT=self.media_directory.name)
        self.media_settings.enable()
        self.addCleanup(self.media_settings.disable)
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="reviewer", password="test-password")
        self.staff_user = user_model.objects.create_user(
            username="staff-reviewer",
            password="test-password",
            is_staff=True,
        )
        support_snapshot = VersionSupportSnapshot.objects.create(
            source_url="https://www.postgresql.org/support/versioning/",
            content_sha256="a" * 64,
            raw_html="<table></table>",
            storage_path="support.html",
        )
        for version, kind, supported in (("17.10", "minor", True), ("18.0", "major", True), ("18.4", "minor", True)):
            release = Release.objects.create(
                version=version,
                kind=kind,
                release_date="2026-05-14",
                source_url=f"https://www.postgresql.org/docs/release/{version}/",
            )
            snapshot = SourceSnapshot.objects.create(
                release=release,
                source_url=release.source_url,
                content_sha256=(version.replace(".", "") * 64)[:64],
                raw_html="<div id='docContent'></div>",
                extracted_text="release text",
                storage_path=f"{version}.html",
                parser_version="2",
            )
            section = ReleaseSection.objects.create(
                snapshot=snapshot,
                source_id=f"RELEASE-{version.replace('.', '-')}-CHANGES",
                title="Server",
                level=2,
                position=1,
            )
            item_raw_html = f"<li>Fix item for {version}</li>"
            item = ChangeItem.objects.create(
                snapshot=snapshot,
                section=section,
                position=1,
                item_sha256=hashlib.sha256(item_raw_html.encode("utf-8")).hexdigest(),
                text=f"Fix item for {version}",
                raw_html=item_raw_html,
                change_type="fixed",
                classification_version="rules-2",
            )
            if version == "18.4":
                self.target_item = item
        for series in ("17", "18"):
            VersionSupport.objects.create(
                series=series,
                current_minor=f"{series}.10" if series == "17" else "18.4",
                supported=supported,
                first_release_date="2024-01-01",
                final_release_date="2030-01-01",
                snapshot=support_snapshot,
            )

    def test_login_is_required(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith("/admin/login/"))

    def test_pilot_range_validation_command(self):
        output = StringIO()
        call_command("validate_pilot_ranges", "--range", "17.10:18.4", stdout=output)
        self.assertIn('"status": "success"', output.getvalue())

    def test_comparison_renders_summary_filter_and_official_source(self):
        self.client.force_login(self.user)
        response = self.client.get(
            "/",
            {"from_version": "17.10", "to_version": "18.4", "change_type": "fixed", "area": "Server"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "포함 릴리스")
        self.assertContains(response, "18.0")
        self.assertContains(response, "18.4")
        self.assertNotContains(response, "Fix item for 17.10")
        self.assertContains(response, "PostgreSQL 공식 원문")

    def test_invalid_reverse_range_shows_error(self):
        self.client.force_login(self.user)
        response = self.client.get("/", {"from_version": "18.4", "to_version": "17.10"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "TO-BE version must be newer than AS-IS version")

    def test_regular_user_cannot_submit_review(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("releases:review-item", args=[self.target_item.pk]),
            {"action": "approved"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Review.objects.filter(change_item=self.target_item).exists())

    def test_staff_review_creates_history_and_audit_log(self):
        self.client.force_login(self.staff_user)
        response = self.client.post(
            reverse("releases:review-item", args=[self.target_item.pk]),
            {
                "action": "approved",
                "edited_text": "고객 승인 문구",
                "note": "공식 원문 확인 완료",
                "next": "/?from_version=17.10&to_version=18.4",
            },
        )
        self.assertRedirects(response, "/?from_version=17.10&to_version=18.4", fetch_redirect_response=False)
        review = Review.objects.get(change_item=self.target_item)
        self.assertEqual(review.status, Review.Status.APPROVED)
        self.assertEqual(review.edited_text, "고객 승인 문구")
        self.assertEqual(ReviewEvent.objects.filter(review=review).count(), 1)
        self.assertTrue(AuditLog.objects.filter(action="review.approved", target_id=str(self.target_item.pk)).exists())

    def test_customer_mode_contains_only_approved_items_and_edited_text(self):
        Review.objects.create(
            change_item=self.target_item,
            status=Review.Status.APPROVED,
            edited_text="고객에게 표시할 승인 문구",
            reviewer=self.staff_user,
        )
        self.client.force_login(self.user)
        response = self.client.get(
            "/",
            {"from_version": "17.10", "to_version": "18.4", "view_mode": "customer"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].paginator.count, 1)
        self.assertContains(response, "고객에게 표시할 승인 문구")
        self.assertNotContains(response, "Fix item for 18.0")

    def test_report_exports_include_only_approved_edited_text(self):
        Review.objects.create(
            change_item=self.target_item,
            status=Review.Status.APPROVED,
            edited_text="메일에 넣을 승인 문구",
            reviewer=self.staff_user,
        )
        self.client.force_login(self.user)
        for output_format, content_type in (("text", "text/plain"), ("markdown", "text/markdown"), ("html", "text/html")):
            with self.subTest(output_format=output_format):
                response = self.client.get(
                    reverse("releases:export-report"),
                    {"from_version": "17.10", "to_version": "18.4", "level": "customer", "format": output_format},
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["Content-Type"].split(";")[0], content_type)
                self.assertContains(response, "메일에 넣을 승인 문구")
                self.assertNotContains(response, "Fix item for 18.0")
                self.assertContains(response, "https://www.postgresql.org/docs/release/18.4/")
                self.assertContains(response, "업그레이드 리허설")

    def test_empty_approved_report_is_rejected(self):
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("releases:export-report"),
            {"from_version": "17.10", "to_version": "18.4", "level": "customer", "format": "text"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "No approved change items", status_code=400)

    def test_report_download_has_safe_filename(self):
        Review.objects.create(change_item=self.target_item, status=Review.Status.APPROVED, reviewer=self.staff_user)
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("releases:export-report"),
            {"from_version": "17.10", "to_version": "18.4", "level": "dba", "format": "markdown", "download": "1"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers["Content-Disposition"],
            'attachment; filename="postgresql-upgrade-17.10-to-18.4-dba.md"',
        )

    def test_docx_and_pdf_downloads_have_valid_signatures(self):
        Review.objects.create(
            change_item=self.target_item,
            status=Review.Status.APPROVED,
            edited_text="문서 파일 승인 문구",
            reviewer=self.staff_user,
        )
        self.client.force_login(self.user)
        for output_format, signature in (("docx", b"PK"), ("pdf", b"%PDF-")):
            with self.subTest(output_format=output_format):
                response = self.client.get(
                    reverse("releases:export-report"),
                    {"from_version": "17.10", "to_version": "18.4", "level": "customer", "format": output_format},
                )
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.content.startswith(signature))
                self.assertIn(f".{output_format}", response.headers["Content-Disposition"])

    @staticmethod
    def logo_upload():
        output = BytesIO()
        Image.new("RGB", (120, 40), color=(23, 107, 77)).save(output, format="PNG")
        return SimpleUploadedFile("customer-logo.png", output.getvalue(), content_type="image/png")

    def test_report_profile_is_applied_to_all_export_formats(self):
        profile = ReportProfile.objects.create(
            customer_name="고객사 예시",
            project_name="PostgreSQL 전환 프로젝트",
            logo=self.logo_upload(),
        )
        Review.objects.create(
            change_item=self.target_item,
            status=Review.Status.APPROVED,
            edited_text="프로필 적용 승인 문구",
            reviewer=self.staff_user,
        )
        self.client.force_login(self.user)

        comparison = self.client.get(
            "/",
            {
                "from_version": "17.10",
                "to_version": "18.4",
                "view_mode": "customer",
                "report_profile": profile.pk,
            },
        )
        self.assertContains(comparison, "고객사 예시 / PostgreSQL 전환 프로젝트")
        self.assertContains(comparison, f"profile={profile.pk}")

        for output_format, signature in (("text", None), ("markdown", None), ("html", None), ("docx", b"PK"), ("pdf", b"%PDF-")):
            with self.subTest(output_format=output_format):
                response = self.client.get(
                    reverse("releases:export-report"),
                    {
                        "from_version": "17.10",
                        "to_version": "18.4",
                        "level": "customer",
                        "profile": profile.pk,
                        "format": output_format,
                    },
                )
                self.assertEqual(response.status_code, 200)
                if signature:
                    self.assertTrue(response.content.startswith(signature))
                else:
                    self.assertContains(response, "고객사 예시")
                    self.assertContains(response, "PostgreSQL 전환 프로젝트")
                if output_format == "html":
                    self.assertContains(response, "data:image/png;base64,")

    def test_inactive_or_unknown_report_profile_is_rejected(self):
        Review.objects.create(change_item=self.target_item, status=Review.Status.APPROVED, reviewer=self.staff_user)
        inactive = ReportProfile.objects.create(customer_name="비활성 고객", project_name="종료 프로젝트", is_active=False)
        self.client.force_login(self.user)
        for profile_id in (inactive.pk, 999999):
            with self.subTest(profile_id=profile_id):
                response = self.client.get(
                    reverse("releases:export-report"),
                    {
                        "from_version": "17.10",
                        "to_version": "18.4",
                        "level": "customer",
                        "profile": profile_id,
                        "format": "text",
                    },
                )
                self.assertEqual(response.status_code, 400)
                self.assertContains(response, "does not exist or is inactive", status_code=400)

    def test_report_logo_larger_than_two_megabytes_is_rejected(self):
        profile = ReportProfile(
            customer_name="대용량 로고 고객",
            project_name="프로젝트",
            logo=SimpleUploadedFile("too-large.png", b"x" * (2 * 1024 * 1024 + 1), content_type="image/png"),
        )
        with self.assertRaises(ValidationError):
            profile.full_clean()
