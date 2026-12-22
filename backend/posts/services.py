"""Turning an idea into scheduled publications."""

import logging
from collections.abc import Iterator
from datetime import datetime, time, timedelta
from datetime import timezone as dt_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import transaction
from django.utils import timezone

from accounts.models import SchedulePreference, SocialAccount
from core.enums import Platform, text_limit_for

from .models import Post, Publication, PublishLog

logger = logging.getLogger(__name__)

SLOT_SEARCH_DAYS = 60


class SchedulingConflict(Exception):
    """A publication cannot be scheduled given its current state."""


# --- Per-platform rendering -------------------------------------------------


def render_for_platform(body: str, platform: str) -> str:
    """Adapt one idea to one platform's limits.

    Deliberately conservative: it only trims. Rewriting for voice is the
    author's job (or the AI drafting step), not something to do silently at
    publish time.
    """
    limit = text_limit_for(platform)
    text = body.strip()
    if len(text) <= limit:
        return text

    # Cut at the last word boundary that leaves room for the ellipsis.
    truncated = text[: limit - 1].rstrip()
    if " " in truncated:
        truncated = truncated[: truncated.rfind(" ")].rstrip()
    logger.info(
        "Trimmed %s copy from %d to %d characters", platform, len(text), len(truncated) + 1
    )
    return f"{truncated}…"


# --- Slot maths -------------------------------------------------------------


def get_preference(user) -> SchedulePreference:
    preference, created = SchedulePreference.objects.get_or_create(user=user)
    if created and not preference.daily_slots:
        preference.daily_slots = ["09:15"]
        preference.save(update_fields=["daily_slots", "updated_at"])
    return preference


def _zone(preference: SchedulePreference) -> ZoneInfo:
    try:
        return ZoneInfo(preference.timezone_name)
    except ZoneInfoNotFoundError:
        logger.warning(
            "Unknown timezone %r on %s — falling back to UTC",
            preference.timezone_name,
            preference.user,
        )
        return ZoneInfo("UTC")


def iter_slots(
    preference: SchedulePreference, after: datetime | None = None
) -> Iterator[datetime]:
    """Yield upcoming posting slots as UTC datetimes.

    Slots are defined in the user's local time and converted per-day, so a DST
    change moves the UTC instant rather than the "09:15" the user asked for.
    """
    if not preference.daily_slots:
        return

    zone = _zone(preference)
    start_local = (after or timezone.now()).astimezone(zone)
    slot_times = sorted(
        time(int(s.split(":")[0]), int(s.split(":")[1]))
        for s in preference.daily_slots
    )

    for offset in range(SLOT_SEARCH_DAYS):
        day = (start_local + timedelta(days=offset)).date()
        if preference.weekdays_only and day.weekday() >= 5:
            continue
        for slot_time in slot_times:
            candidate = datetime.combine(day, slot_time, tzinfo=zone)
            if candidate <= start_local:
                continue
            yield candidate.astimezone(dt_timezone.utc)


def next_available_slot(
    user, account: SocialAccount, after: datetime | None = None
) -> datetime:
    """First upcoming slot with nothing already queued on that account."""
    preference = get_preference(user)
    taken = set(
        Publication.objects.filter(
            account=account,
            status__in=[
                Publication.Status.QUEUED,
                Publication.Status.CLAIMED,
                Publication.Status.PUBLISHING,
            ],
        ).values_list("scheduled_at", flat=True)
    )

    for slot in iter_slots(preference, after=after):
        if slot not in taken:
            return slot

    # No configured slots (or all taken for two months) — fall back to tomorrow.
    logger.warning("No free slot found for %s; defaulting to +24h", account)
    return (after or timezone.now()) + timedelta(days=1)


# --- Scheduling -------------------------------------------------------------


@transaction.atomic
def schedule_post(
    post: Post,
    accounts: list[SocialAccount],
    scheduled_at: datetime | None = None,
    texts: dict[str, str] | None = None,
    queue_immediately: bool = True,
) -> list[Publication]:
    """Create (or update) one publication per target account.

    ``texts`` maps platform -> copy, letting the caller override the default
    rendering per platform. Anything unspecified falls back to the post body
    trimmed to that platform's limit.
    """
    texts = texts or {}
    status = (
        Publication.Status.QUEUED if queue_immediately else Publication.Status.DRAFT
    )
    publications: list[Publication] = []

    # Refuse before touching anything. update_or_create would happily reset a
    # PUBLISHED row back to QUEUED; the duplicate guard in the publish task
    # would then catch it, but only after the UI had shown the post as queued
    # again. A row mid-flight is just as unsafe — the worker holds it.
    locked = list(
        Publication.objects.filter(
            post=post,
            account__in=accounts,
            status__in=Publication.LOCKED_STATUSES,
        ).select_related("account")
    )
    if locked:
        details = ", ".join(
            f"{p.account} ({p.get_status_display().lower()})" for p in locked
        )
        raise SchedulingConflict(
            f"This post cannot be rescheduled for {details}. "
            f"Copy it into a new post instead."
        )

    for account in accounts:
        when = scheduled_at or next_available_slot(post.user, account)
        # Explicit override wins, then any stored per-platform copy (AI drafting
        # writes both variants up front), then the trimmed body as a fallback.
        rendered = (
            texts.get(account.platform)
            or (post.platform_variants or {}).get(account.platform)
            or render_for_platform(post.body, account.platform)
        )

        publication, created = Publication.objects.update_or_create(
            post=post,
            account=account,
            defaults={
                "rendered_text": rendered,
                "scheduled_at": when,
                "status": status,
                "last_error": "",
                # An explicit (re)schedule is a fresh start, so a row that
                # previously exhausted its retries gets its budget back.
                "attempts": 0,
            },
        )
        PublishLog.record(
            publication,
            PublishLog.Event.QUEUED,
            f"{'Scheduled' if created else 'Rescheduled'} for {when:%Y-%m-%d %H:%M} UTC",
            platform=account.platform,
            created=created,
        )
        publications.append(publication)

    return publications


def cancel_publication(publication: Publication, reason: str = "") -> Publication:
    """Pull a publication out of the queue, if it has not already gone out."""
    if publication.status not in Publication.CANCELLABLE_STATUSES:
        raise ValueError(
            f"Cannot cancel a publication that is {publication.get_status_display()}."
        )
    publication.status = Publication.Status.CANCELLED
    publication.last_error = reason
    publication.save(update_fields=["status", "last_error", "updated_at"])
    PublishLog.record(publication, PublishLog.Event.CANCELLED, reason)
    return publication


def platform_summary(post: Post) -> dict[str, int]:
    """Character counts per platform for the composer's live feedback."""
    return {
        platform: len(render_for_platform(post.body, platform))
        for platform in Platform.values
    }
