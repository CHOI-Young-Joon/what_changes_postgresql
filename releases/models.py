from django.db import models
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator


class ImmutableSnapshotMixin(models.Model):
    immutable_fields = ()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.pk:
            stored = type(self).objects.only(*self.immutable_fields).get(pk=self.pk)
            changed = [field for field in self.immutable_fields if getattr(stored, field) != getattr(self, field)]
            if changed:
                raise ValidationError(f"수집 원본 필드는 생성 후 변경할 수 없습니다: {', '.join(changed)}")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("수집 원본 스냅샷은 삭제할 수 없습니다.")


def validate_logo_size(value):
    if value.size > 2 * 1024 * 1024:
        raise ValidationError("로고 파일은 2MB 이하여야 합니다.")


class ReportProfile(models.Model):
    customer_name = models.CharField(max_length=200)
    project_name = models.CharField(max_length=200)
    logo = models.ImageField(
        upload_to="report_profiles/logos/",
        blank=True,
        validators=[FileExtensionValidator(allowed_extensions=("png", "jpg", "jpeg")), validate_logo_size],
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["customer_name", "project_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["customer_name", "project_name"],
                name="unique_customer_project_report_profile",
            )
        ]

    def __str__(self):
        return f"{self.customer_name} / {self.project_name}"


class Release(models.Model):
    class Kind(models.TextChoices):
        MAJOR = "major", "Major"
        MINOR = "minor", "Minor"
        BETA = "beta", "Beta"
        RC = "rc", "Release candidate"

    version = models.CharField(max_length=32, unique=True)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    release_date = models.DateField(null=True, blank=True)
    source_url = models.URLField(max_length=500)
    discovered_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-release_date", "-id"]

    def __str__(self):
        return f"PostgreSQL {self.version}"


class SourceSnapshot(ImmutableSnapshotMixin):
    immutable_fields = (
        "release_id",
        "source_url",
        "http_status",
        "content_type",
        "etag",
        "last_modified",
        "content_sha256",
        "raw_html",
        "extracted_text",
        "storage_path",
        "fetched_at",
    )

    release = models.ForeignKey(Release, on_delete=models.CASCADE, related_name="snapshots")
    source_url = models.URLField(max_length=500)
    http_status = models.PositiveSmallIntegerField(default=200)
    content_type = models.CharField(max_length=200, blank=True)
    etag = models.CharField(max_length=500, blank=True)
    last_modified = models.CharField(max_length=200, blank=True)
    content_sha256 = models.CharField(max_length=64)
    raw_html = models.TextField()
    extracted_text = models.TextField()
    storage_path = models.CharField(max_length=500)
    fetched_at = models.DateTimeField(auto_now_add=True)
    is_current = models.BooleanField(default=True)
    parser_version = models.CharField(max_length=32, blank=True)
    parsed_at = models.DateTimeField(null=True, blank=True)
    parse_error = models.TextField(blank=True)

    class Meta:
        ordering = ["-fetched_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["release", "content_sha256"],
                name="unique_release_snapshot_content",
            )
        ]

    def __str__(self):
        return f"{self.release.version} / {self.content_sha256[:12]}"


class ReleaseSection(models.Model):
    snapshot = models.ForeignKey(SourceSnapshot, on_delete=models.CASCADE, related_name="sections")
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE, related_name="children")
    source_id = models.CharField(max_length=200, blank=True)
    title = models.CharField(max_length=500)
    level = models.PositiveSmallIntegerField()
    position = models.PositiveIntegerField()
    body_text = models.TextField(blank=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["snapshot", "position"], name="unique_snapshot_section_position")
        ]

    def __str__(self):
        return f"{self.snapshot.release.version} / {self.title}"


class ChangeItem(models.Model):
    class ChangeType(models.TextChoices):
        ADDED = "added", "Added"
        CHANGED = "changed", "Changed"
        DEPRECATED = "deprecated", "Deprecated"
        REMOVED = "removed", "Removed"
        FIXED = "fixed", "Fixed"
        SECURITY = "security", "Security"
        OTHER = "other", "Other"

    snapshot = models.ForeignKey(SourceSnapshot, on_delete=models.CASCADE, related_name="change_items")
    section = models.ForeignKey(ReleaseSection, on_delete=models.CASCADE, related_name="change_items")
    position = models.PositiveIntegerField()
    item_sha256 = models.CharField(max_length=64)
    text = models.TextField()
    raw_html = models.TextField()
    change_type = models.CharField(max_length=16, choices=ChangeType.choices, default=ChangeType.OTHER)
    classification_rule = models.CharField(max_length=100, blank=True)
    classification_version = models.CharField(max_length=32, blank=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["snapshot", "position"], name="unique_snapshot_change_position")
        ]

    def __str__(self):
        return f"{self.snapshot.release.version} / item {self.position}"


class VersionSupportSnapshot(ImmutableSnapshotMixin):
    immutable_fields = (
        "source_url",
        "content_sha256",
        "raw_html",
        "storage_path",
        "fetched_at",
    )

    source_url = models.URLField(max_length=500)
    content_sha256 = models.CharField(max_length=64, unique=True)
    raw_html = models.TextField()
    storage_path = models.CharField(max_length=500)
    fetched_at = models.DateTimeField(auto_now_add=True)
    is_current = models.BooleanField(default=True)

    class Meta:
        ordering = ["-fetched_at"]

    def __str__(self):
        return f"Version support / {self.content_sha256[:12]}"


class VersionSupport(models.Model):
    series = models.CharField(max_length=16, unique=True)
    current_minor = models.CharField(max_length=32)
    supported = models.BooleanField()
    first_release_date = models.DateField()
    final_release_date = models.DateField()
    snapshot = models.ForeignKey(VersionSupportSnapshot, on_delete=models.PROTECT, related_name="support_rows")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-first_release_date"]

    def __str__(self):
        return f"PostgreSQL {self.series} ({'supported' if self.supported else 'unsupported'})"


class Review(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "검토 대기"
        APPROVED = "approved", "승인"
        REJECTED = "rejected", "반려"

    change_item = models.OneToOneField(ChangeItem, on_delete=models.CASCADE, related_name="review")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    edited_text = models.TextField(blank=True)
    note = models.TextField(blank=True)
    reviewer = models.ForeignKey(
        "auth.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="release_reviews",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.change_item} / {self.status}"


class ReviewEvent(models.Model):
    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name="events")
    actor = models.ForeignKey("auth.User", null=True, on_delete=models.SET_NULL, related_name="review_events")
    previous_status = models.CharField(max_length=16, choices=Review.Status.choices)
    new_status = models.CharField(max_length=16, choices=Review.Status.choices)
    edited_text = models.TextField(blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class JobRun(models.Model):
    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        SUCCESS = "success", "Success"
        PARTIAL = "partial", "Partial"
        FAILED = "failed", "Failed"

    job_type = models.CharField(max_length=100)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RUNNING)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    discovered_count = models.PositiveIntegerField(default=0)
    created_count = models.PositiveIntegerField(default=0)
    unchanged_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    errors = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.job_type} / {self.status} / {self.started_at:%Y-%m-%d %H:%M:%S}"


class SummaryGroupingRun(models.Model):
    from_version = models.CharField(max_length=32)
    to_version = models.CharField(max_length=32)
    grouping_version = models.CharField(max_length=32)
    status = models.CharField(max_length=16, choices=JobRun.Status.choices, default=JobRun.Status.RUNNING)
    source_item_count = models.PositiveIntegerField(default=0)
    group_count = models.PositiveIntegerField(default=0)
    source_digest = models.CharField(max_length=64, blank=True)
    category_counts = models.JSONField(default=dict, blank=True)
    area_counts = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.from_version} → {self.to_version} / {self.grouping_version} / {self.status}"


class SummaryGroup(models.Model):
    run = models.ForeignKey(SummaryGroupingRun, on_delete=models.CASCADE, related_name="groups")
    category = models.CharField(max_length=16, choices=ChangeItem.ChangeType.choices)
    area = models.CharField(max_length=64)
    topic_key = models.CharField(max_length=120)
    title = models.CharField(max_length=240)
    importance = models.PositiveSmallIntegerField(default=1)
    source_item_count = models.PositiveIntegerField(default=0)
    versions = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-importance", "category", "area", "topic_key"]
        constraints = [
            models.UniqueConstraint(fields=["run", "category", "topic_key"], name="unique_run_category_topic")
        ]

    def __str__(self):
        return f"{self.run.from_version} → {self.run.to_version} / {self.title}"


class SummaryGroupItem(models.Model):
    run = models.ForeignKey(SummaryGroupingRun, on_delete=models.CASCADE, related_name="group_items")
    group = models.ForeignKey(SummaryGroup, on_delete=models.CASCADE, related_name="items")
    change_item = models.ForeignKey(ChangeItem, null=True, on_delete=models.SET_NULL, related_name="summary_memberships")
    source_snapshot = models.ForeignKey(SourceSnapshot, on_delete=models.PROTECT, related_name="summary_memberships")
    item_position = models.PositiveIntegerField()
    item_sha256 = models.CharField(max_length=64)
    source_text = models.TextField()
    version = models.CharField(max_length=32)
    source_url = models.URLField(max_length=500)
    position = models.PositiveIntegerField()

    class Meta:
        ordering = ["group_id", "position"]
        constraints = [
            models.UniqueConstraint(
                fields=["run", "source_snapshot", "item_position"],
                name="unique_grouping_run_source_item",
            )
        ]

    def __str__(self):
        return f"{self.group.title} / PostgreSQL {self.version} / item {self.item_position}"
