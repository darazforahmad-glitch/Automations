import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from accounts.models import SocialAccount
from core.enums import text_limit_for
from core.models import TimeStampedModel


class Topic(TimeStampedModel):
    """A theme in the content bank, used to keep daily posts varied."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="topics"
    )
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "name"], name="uniq_topic_per_user")
        ]
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Post(TimeStampedModel):
    """One idea, independent of where it will be published.

    Kept separate from Publication because the same idea usually needs
    different copy per platform — 280 characters and a link-light style on X,
    long-form with line breaks on LinkedIn.
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        APPROVED = "approved", "Approved"
        ARCHIVED = "archived", "Archived"

    class Source(models.TextChoices):
        MANUAL = "manual", "Written manually"
        AI = "ai", "AI generated"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="posts"
    )
    title = models.CharField(max_length=200, blank=True)
    body = models.TextField()
    topic = models.ForeignKey(
        Topic, on_delete=models.SET_NULL, null=True, blank=True, related_name="posts"
    )
    tags = models.JSONField(default=list, blank=True)
    # Per-platform copy, keyed by platform: {"x": "...", "linkedin": "..."}.
    # Takes precedence over trimming `body` when the post is scheduled.
    platform_variants = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT
    )
    source = models.CharField(
        max_length=20, choices=Source.choices, default=Source.MANUAL
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "status"])]

    def __str__(self) -> str:
        return self.title or self.body[:60]


class Publication(TimeStampedModel):
    """A single post going to a single account at a single time.

    This is the unit the scheduler operates on, and the unit that succeeds or
    fails. A LinkedIn failure must never block the X copy from going out.
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        QUEUED = "queued", "Queued"
        CLAIMED = "claimed", "Claimed by dispatcher"
        PUBLISHING = "publishing", "Publishing"
        PUBLISHED = "published", "Published"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"
        SKIPPED = "skipped", "Skipped (too late)"

    #: Statuses that will never change again without user action.
    TERMINAL_STATUSES = frozenset(
        {Status.PUBLISHED, Status.CANCELLED, Status.SKIPPED}
    )
    #: Statuses a user is allowed to cancel from.
    CANCELLABLE_STATUSES = frozenset({Status.DRAFT, Status.QUEUED, Status.FAILED})
    #: Statuses that must never be rescheduled — the post is either already out
    #: on the platform, or in the hands of a worker right now. Cancelled and
    #: skipped rows are deliberately absent: rescheduling those is the point.
    LOCKED_STATUSES = frozenset(
        {Status.PUBLISHED, Status.CLAIMED, Status.PUBLISHING}
    )

    post = models.ForeignKey(
        Post, on_delete=models.CASCADE, related_name="publications"
    )
    account = models.ForeignKey(
        SocialAccount, on_delete=models.CASCADE, related_name="publications"
    )

    rendered_text = models.TextField(
        help_text="The exact text sent to the platform, after per-platform edits."
    )
    scheduled_at = models.DateTimeField(db_index=True)

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    attempts = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveIntegerField(default=3)

    remote_id = models.CharField(max_length=128, blank=True)
    permalink = models.URLField(blank=True, max_length=500)
    published_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)

    # Stable per-publication value used to correlate retries in the logs.
    idempotency_key = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)

    class Meta:
        ordering = ["scheduled_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["post", "account"], name="uniq_publication_per_post_account"
            )
        ]
        indexes = [
            # The dispatcher's hot query: due rows in a given status.
            models.Index(fields=["status", "scheduled_at"], name="pub_status_due_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.post} -> {self.account} @ {self.scheduled_at:%Y-%m-%d %H:%M}"

    @property
    def platform(self) -> str:
        return self.account.platform

    @property
    def text_limit(self) -> int:
        return text_limit_for(self.account.platform)

    @property
    def is_terminal(self) -> bool:
        return self.status in self.TERMINAL_STATUSES

    @property
    def can_retry(self) -> bool:
        return self.status == self.Status.FAILED and self.attempts < self.max_attempts

    def clean(self):
        super().clean()
        if self.rendered_text and len(self.rendered_text) > self.text_limit:
            raise ValidationError(
                {
                    "rendered_text": (
                        f"{self.account.get_platform_display()} allows "
                        f"{self.text_limit} characters; this is "
                        f"{len(self.rendered_text)}."
                    )
                }
            )

    # -- state transitions --------------------------------------------------

    def mark_published(self, remote_id: str, permalink: str = "") -> None:
        self.remote_id = remote_id
        self.permalink = permalink
        self.published_at = timezone.now()
        self.status = self.Status.PUBLISHED
        self.last_error = ""
        self.save(
            update_fields=[
                "remote_id",
                "permalink",
                "published_at",
                "status",
                "last_error",
                "updated_at",
            ]
        )

    def mark_failed(self, error: str) -> None:
        self.status = self.Status.FAILED
        self.last_error = error[:2000]
        self.save(update_fields=["status", "last_error", "updated_at"])


class PublishLog(TimeStampedModel):
    """Append-only trail of everything that happened to a publication.

    Worth the extra table: when a post does not show up, the only useful
    question is what the platform actually returned, and when.
    """

    class Event(models.TextChoices):
        QUEUED = "queued", "Queued"
        CLAIMED = "claimed", "Claimed"
        ATTEMPT = "attempt", "Publish attempt"
        SUCCESS = "success", "Published"
        ERROR = "error", "Error"
        RETRY = "retry", "Retry scheduled"
        CANCELLED = "cancelled", "Cancelled"
        SKIPPED = "skipped", "Skipped"

    publication = models.ForeignKey(
        Publication, on_delete=models.CASCADE, related_name="logs"
    )
    event = models.CharField(max_length=20, choices=Event.choices)
    message = models.TextField(blank=True)
    detail = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.event} @ {self.created_at:%Y-%m-%d %H:%M:%S}"

    @classmethod
    def record(
        cls,
        publication: Publication,
        event: str,
        message: str = "",
        **detail,
    ) -> "PublishLog":
        return cls.objects.create(
            publication=publication,
            event=event,
            message=message[:2000],
            detail=detail,
        )
