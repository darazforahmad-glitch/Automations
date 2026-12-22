"""The scheduler.

Design note — why a polling dispatcher instead of ``apply_async(eta=...)``:

An ETA task lives in the broker. If Redis restarts, is flushed, or the queue is
purged, every future post disappears with no trace in the database. Here the
``Publication`` row *is* the schedule; Celery only ever carries "go publish row
N, now". Downtime therefore makes posts late, not lost, and a retry is a status
change rather than a message that must survive.
"""

import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from accounts.services import TokenRefreshError
from notifications import Severity, notify
from publishing import PublishError, get_publisher

from .models import Publication, PublishLog

logger = logging.getLogger("posts.tasks")

#: Minutes to wait before re-attempting, indexed by attempt number. Used only
#: when the platform gave no reset time of its own.
RETRY_BACKOFF_MINUTES = [2, 10, 30]
#: A publication stuck mid-flight longer than this had its worker die.
STUCK_AFTER_MINUTES = 15
#: Padding added to a computed quota wait, so the retry lands after the window
#: has definitely rolled over rather than one second short of it.
QUOTA_WAIT_PADDING_SECONDS = 60


@shared_task(name="posts.dispatch_due_publications")
def dispatch_due_publications() -> dict:
    """Claim publications whose time has come and hand each to a worker.

    ``skip_locked`` is what makes this safe to run concurrently: two dispatcher
    ticks claim disjoint sets of rows rather than blocking or double-sending.
    """
    now = timezone.now()
    grace_cutoff = now - timedelta(minutes=settings.DISPATCH_GRACE_PERIOD_MINUTES)

    skipped = _skip_stale_publications(grace_cutoff)

    with transaction.atomic():
        due_ids = list(
            Publication.objects.select_for_update(skip_locked=True)
            .filter(
                status=Publication.Status.QUEUED,
                scheduled_at__lte=now,
                scheduled_at__gte=grace_cutoff,
            )
            .order_by("scheduled_at")
            .values_list("id", flat=True)[: settings.DISPATCH_BATCH_SIZE]
        )
        if due_ids:
            Publication.objects.filter(id__in=due_ids).update(
                status=Publication.Status.CLAIMED, updated_at=now
            )

    for publication_id in due_ids:
        publish_publication.delay(publication_id)

    if due_ids or skipped:
        logger.info("Dispatcher claimed %d, skipped %d", len(due_ids), skipped)
    return {"claimed": len(due_ids), "skipped": skipped}


def _skip_stale_publications(grace_cutoff) -> int:
    """Retire posts that are so late they should no longer go out.

    A "good morning" post firing at 3am after a two-day outage is worse than no
    post at all, so anything past the grace period is marked skipped instead.
    """
    stale = Publication.objects.filter(
        status=Publication.Status.QUEUED, scheduled_at__lt=grace_cutoff
    )
    count = 0
    for publication in stale:
        publication.status = Publication.Status.SKIPPED
        publication.last_error = (
            f"Missed its slot by more than "
            f"{settings.DISPATCH_GRACE_PERIOD_MINUTES} minutes."
        )
        publication.save(update_fields=["status", "last_error", "updated_at"])
        PublishLog.record(
            publication,
            PublishLog.Event.SKIPPED,
            publication.last_error,
            scheduled_at=publication.scheduled_at.isoformat(),
        )
        count += 1
    return count


def quota_wait_seconds(account) -> int:
    """Seconds until this account may post again, or 0 if it may post now.

    A rolling 24-hour window, matching how the platforms actually count. The
    wait is until the oldest post *inside* the window ages out, which is the
    earliest moment a slot frees up.

    Checked before publishing rather than relying on the 429: a rejection still
    spends an API call, and on X's free tier those are scarce enough that
    discovering the limit the hard way is itself a cost.
    """
    limit = settings.PLATFORM_DAILY_POST_LIMITS.get(account.platform, 0)
    if limit <= 0:
        return 0

    now = timezone.now()
    window_start = now - timedelta(hours=24)
    in_window = (
        Publication.objects.filter(
            account=account,
            status=Publication.Status.PUBLISHED,
            published_at__gte=window_start,
        )
        .order_by("published_at")
        .values_list("published_at", flat=True)
    )

    timestamps = list(in_window)
    if len(timestamps) < limit:
        return 0

    frees_up_at = timestamps[0] + timedelta(hours=24)
    return max(0, int((frees_up_at - now).total_seconds())) + QUOTA_WAIT_PADDING_SECONDS


def _defer_for_quota(publication: Publication, wait_seconds: int) -> dict:
    """Push a publication past the rate-limit window without spending a retry.

    ``_begin_publishing`` has already counted an attempt, so give it back —
    nothing was sent. Otherwise a busy day could exhaust a post's retry budget
    without a single request ever reaching the platform.
    """
    publication.attempts = max(0, publication.attempts - 1)
    publication.status = Publication.Status.QUEUED
    publication.scheduled_at = timezone.now() + timedelta(seconds=wait_seconds)
    publication.save(
        update_fields=["status", "scheduled_at", "attempts", "updated_at"]
    )

    message = (
        f"{publication.account.get_platform_display()} daily post limit reached; "
        f"deferred {wait_seconds // 60} minute(s)."
    )
    PublishLog.record(
        publication,
        PublishLog.Event.RETRY,
        message,
        reason="daily_quota",
        wait_seconds=wait_seconds,
    )
    logger.info("Publication %s deferred for quota: %s", publication.id, message)
    return {
        "publication": publication.id,
        "result": "deferred_quota",
        "wait_seconds": wait_seconds,
    }


@shared_task(name="posts.publish_publication")
def publish_publication(publication_id: int) -> dict:
    """Send one publication to its platform."""
    claimed = _begin_publishing(publication_id)
    if claimed is None:
        return {"publication": publication_id, "result": "skipped"}

    publication = claimed

    # Respect the platform's write quota before spending a request on it.
    wait_seconds = quota_wait_seconds(publication.account)
    if wait_seconds:
        return _defer_for_quota(publication, wait_seconds)

    PublishLog.record(
        publication,
        PublishLog.Event.ATTEMPT,
        f"Attempt {publication.attempts} of {publication.max_attempts}",
        platform=publication.account.platform,
        characters=len(publication.rendered_text),
    )

    try:
        publisher = get_publisher(publication.account)
        result = publisher.publish(publication.rendered_text)
    except TokenRefreshError as exc:
        # The user has to reconnect; retrying cannot help.
        publication.mark_failed(str(exc))
        PublishLog.record(publication, PublishLog.Event.ERROR, str(exc), needs_reauth=True)
        logger.error("Publication %s needs re-auth: %s", publication_id, exc)
        _notify_failure(publication, str(exc), needs_reauth=True)
        return {"publication": publication_id, "result": "needs_reauth"}
    except PublishError as exc:
        return _handle_publish_error(publication, exc)
    except Exception as exc:  # noqa: BLE001 - an unexpected bug must not lose the row
        logger.exception("Unexpected error publishing %s", publication_id)
        publication.mark_failed(f"Unexpected error: {exc}")
        PublishLog.record(publication, PublishLog.Event.ERROR, str(exc))
        return {"publication": publication_id, "result": "error"}

    publication.mark_published(result.remote_id, result.permalink)
    PublishLog.record(
        publication,
        PublishLog.Event.SUCCESS,
        f"Published as {result.remote_id}",
        permalink=result.permalink,
        **result.raw,
    )
    account = publication.account
    account.last_published_at = timezone.now()
    account.save(update_fields=["last_published_at", "updated_at"])

    logger.info("Published %s -> %s", publication_id, result.permalink or result.remote_id)
    return {"publication": publication_id, "result": "published", "remote_id": result.remote_id}


def _begin_publishing(publication_id: int) -> Publication | None:
    """Move a claimed row into PUBLISHING, or refuse if it should not go out.

    The ``remote_id`` check is the duplicate-post guard: if a previous attempt
    reached the platform but crashed before saving its status, the id is already
    there and we must not send it twice.
    """
    with transaction.atomic():
        try:
            publication = (
                Publication.objects.select_for_update()
                .select_related("account", "post")
                .get(pk=publication_id)
            )
        except Publication.DoesNotExist:
            logger.warning("Publication %s no longer exists", publication_id)
            return None

        if publication.remote_id:
            logger.warning(
                "Publication %s already has remote_id %s — not resending",
                publication_id,
                publication.remote_id,
            )
            if publication.status != Publication.Status.PUBLISHED:
                publication.mark_published(publication.remote_id, publication.permalink)
            return None

        allowed = {Publication.Status.CLAIMED, Publication.Status.QUEUED}
        if publication.status not in allowed:
            logger.warning(
                "Publication %s is %s, not dispatchable", publication_id, publication.status
            )
            return None

        publication.status = Publication.Status.PUBLISHING
        publication.attempts += 1
        publication.save(update_fields=["status", "attempts", "updated_at"])
        return publication


def _handle_publish_error(publication: Publication, exc: PublishError) -> dict:
    """Either re-queue with backoff or give up, based on the error's verdict."""
    if exc.needs_reauth:
        publication.account.mark_needs_reauth(str(exc))

    retries_left = publication.attempts < publication.max_attempts
    if exc.retryable and retries_left:
        # Prefer the platform's own answer. A fixed 2/10/30 minute ladder is
        # useless against a 24-hour window: all three attempts would be spent
        # inside it and the post would fail for good while still rate limited.
        if exc.retry_after_seconds is not None:
            delay_seconds = exc.retry_after_seconds + QUOTA_WAIT_PADDING_SECONDS
            source = "platform reset"
        else:
            index = min(publication.attempts - 1, len(RETRY_BACKOFF_MINUTES) - 1)
            delay_seconds = RETRY_BACKOFF_MINUTES[index] * 60
            source = "backoff"

        publication.status = Publication.Status.QUEUED
        publication.scheduled_at = timezone.now() + timedelta(seconds=delay_seconds)
        publication.last_error = str(exc)[:2000]
        publication.save(
            update_fields=["status", "scheduled_at", "last_error", "updated_at"]
        )
        PublishLog.record(
            publication,
            PublishLog.Event.RETRY,
            f"Retrying in {delay_seconds // 60} minute(s) ({source}): {exc}",
            attempt=publication.attempts,
            status_code=exc.status_code,
            delay_seconds=delay_seconds,
            delay_source=source,
        )
        logger.warning(
            "Publication %s requeued in %ds (%s): %s",
            publication.id,
            delay_seconds,
            source,
            exc,
        )
        return {
            "publication": publication.id,
            "result": "requeued",
            "retry_in_seconds": delay_seconds,
        }

    publication.mark_failed(str(exc))
    PublishLog.record(
        publication,
        PublishLog.Event.ERROR,
        str(exc),
        status_code=exc.status_code,
        retryable=exc.retryable,
    )
    logger.error("Publication %s failed permanently: %s", publication.id, exc)
    _notify_failure(publication, str(exc))
    return {"publication": publication.id, "result": "failed"}


def _notify_failure(publication: Publication, error: str, needs_reauth: bool = False) -> None:
    """Tell the operator a post will not go out without their involvement."""
    notify(
        f"Post failed to publish to {publication.account.get_platform_display()}",
        (
            f"{publication.post}\n\n"
            f"Scheduled for {publication.scheduled_at:%Y-%m-%d %H:%M} UTC after "
            f"{publication.attempts} attempt(s).\n\n"
            f"{'Reconnect the account to fix this. ' if needs_reauth else ''}{error}"
        ),
        severity=Severity.CRITICAL if needs_reauth else Severity.WARNING,
        key=f"publish-failed:{publication.pk}:{publication.attempts}",
        url=f"{settings.FRONTEND_BASE_URL.rstrip('/')}/queue",
        publication_id=publication.pk,
        platform=publication.account.platform,
    )


@shared_task(name="posts.requeue_stuck_publications")
def requeue_stuck_publications() -> dict:
    """Recover rows abandoned by a worker that died mid-publish.

    Only CLAIMED rows are safe to reset — a row in PUBLISHING may have reached
    the platform already, so it is left for a human to inspect rather than
    risking a duplicate post.
    """
    cutoff = timezone.now() - timedelta(minutes=STUCK_AFTER_MINUTES)

    requeued = Publication.objects.filter(
        status=Publication.Status.CLAIMED, updated_at__lt=cutoff
    ).update(status=Publication.Status.QUEUED, updated_at=timezone.now())

    stranded = list(
        Publication.objects.filter(
            status=Publication.Status.PUBLISHING, updated_at__lt=cutoff
        ).values_list("id", flat=True)
    )
    if stranded:
        logger.error(
            "Publications stuck in PUBLISHING (may or may not have posted) — "
            "check these by hand: %s",
            stranded,
        )
        notify(
            f"{len(stranded)} publication(s) stuck mid-publish",
            (
                f"These may or may not have reached the platform, so they are "
                f"not retried automatically. Check them by hand:\n\n"
                f"Publication ids: {', '.join(str(i) for i in stranded)}"
            ),
            severity=Severity.CRITICAL,
            key=f"stranded:{','.join(str(i) for i in stranded)}",
            url=f"{settings.FRONTEND_BASE_URL.rstrip('/')}/queue",
            publication_ids=stranded,
        )

    if requeued:
        logger.info("Requeued %d stuck publication(s)", requeued)
    return {"requeued": requeued, "stranded": stranded}
