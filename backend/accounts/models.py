from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.crypto import EncryptedTextField
from core.enums import Platform
from core.models import TimeStampedModel


class SocialAccount(TimeStampedModel):
    """A connected LinkedIn or X account, with its OAuth credentials.

    Token lifecycle differs sharply between the two platforms:

    * X issues a refresh token (with the ``offline.access`` scope) and rotates
      it on every use, so the connection renews itself indefinitely.
    * LinkedIn's self-serve "Share on LinkedIn" product issues a 60-day access
      token with no refresh token. Re-authorization is manual, which is why
      ``expires_at`` is watched by a daily warning task.
    """

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        NEEDS_REAUTH = "needs_reauth", "Needs re-authorization"
        REVOKED = "revoked", "Revoked"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="social_accounts",
    )
    platform = models.CharField(max_length=20, choices=Platform.choices)

    remote_user_id = models.CharField(max_length=128)
    handle = models.CharField(max_length=255, blank=True)
    display_name = models.CharField(max_length=255, blank=True)
    # LinkedIn requires an author URN (urn:li:person:<sub>) on every post.
    author_urn = models.CharField(max_length=255, blank=True)

    access_token = EncryptedTextField(blank=True)
    refresh_token = EncryptedTextField(blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    scopes = models.JSONField(default=list, blank=True)

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.ACTIVE
    )
    last_error = models.TextField(blank=True)
    last_published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "platform", "remote_user_id"],
                name="uniq_account_per_user_platform",
            )
        ]
        ordering = ["platform", "handle"]

    def __str__(self) -> str:
        label = self.handle or self.display_name or self.remote_user_id
        return f"{self.get_platform_display()}: {label}"

    @property
    def can_refresh(self) -> bool:
        return bool(self.refresh_token)

    @property
    def is_expired(self) -> bool:
        return bool(self.expires_at and self.expires_at <= timezone.now())

    @property
    def expires_in_days(self) -> int | None:
        if not self.expires_at:
            return None
        return (self.expires_at - timezone.now()).days

    def needs_refresh(self, leeway_seconds: int = 300) -> bool:
        """True when the access token is at or near expiry."""
        if not self.expires_at:
            return False
        return self.expires_at <= timezone.now() + timedelta(seconds=leeway_seconds)

    @property
    def needs_attention(self) -> bool:
        """Surfaced in the UI: a connection that will break without the user."""
        if self.status != self.Status.ACTIVE:
            return True
        if self.can_refresh:
            return False
        days = self.expires_in_days
        return days is not None and days <= settings.TOKEN_EXPIRY_WARNING_DAYS

    def mark_needs_reauth(self, error: str = "") -> None:
        self.status = self.Status.NEEDS_REAUTH
        self.last_error = error
        self.save(update_fields=["status", "last_error", "updated_at"])


class SchedulePreference(TimeStampedModel):
    """The user's posting rhythm, expressed in their own timezone.

    Slot times are stored as local "HH:MM" strings and converted to UTC at the
    moment a publication is scheduled, so DST shifts never move a queued post.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="schedule_preference",
    )
    timezone_name = models.CharField(max_length=64, default="UTC")
    # e.g. ["09:15", "17:30"] — the daily windows a post can be slotted into.
    daily_slots = models.JSONField(default=list, blank=True)
    weekdays_only = models.BooleanField(default=True)
    # Free text the author writes about how they sound, passed to the drafting
    # model. Describing a voice works far better than any tone parameter.
    writing_voice = models.TextField(blank=True)

    def __str__(self) -> str:
        return f"Schedule for {self.user} ({self.timezone_name})"
