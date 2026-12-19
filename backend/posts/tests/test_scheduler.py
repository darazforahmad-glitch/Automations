"""End-to-end tests for the scheduling loop, against the dry-run publisher.

These cover the parts that are expensive to get wrong in production: double
posting, lost posts, and posts that fire hours late.
"""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import SchedulePreference, SocialAccount
from core.enums import Platform
from posts.models import Post, Publication, PublishLog
from posts.services import render_for_platform, schedule_post
from posts.tasks import (
    dispatch_due_publications,
    publish_publication,
    requeue_stuck_publications,
)
from publishing.base import PublishError

User = get_user_model()


class SchedulerTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ahmad", password="test-pass-123")
        self.x_account = SocialAccount.objects.create(
            user=self.user,
            platform=Platform.X,
            remote_user_id="1234567890",
            handle="@ahmad",
            access_token="fake-access-token",
            refresh_token="fake-refresh-token",
            expires_at=timezone.now() + timedelta(days=30),
        )
        self.linkedin_account = SocialAccount.objects.create(
            user=self.user,
            platform=Platform.LINKEDIN,
            remote_user_id="abc123",
            handle="Ahmad Ali",
            author_urn="urn:li:person:abc123",
            access_token="fake-li-token",
            expires_at=timezone.now() + timedelta(days=60),
        )
        self.post = Post.objects.create(
            user=self.user,
            title="Daily productivity",
            body="Ship something small every day. Momentum compounds.",
            status=Post.Status.APPROVED,
        )


@override_settings(DRY_RUN_PUBLISHING=True)
class DispatcherTests(SchedulerTestCase):
    def test_due_publication_is_claimed_and_published(self):
        publication = schedule_post(
            self.post, [self.x_account], scheduled_at=timezone.now() - timedelta(minutes=1)
        )[0]

        with patch("posts.tasks.publish_publication.delay") as delay:
            result = dispatch_due_publications()

        self.assertEqual(result["claimed"], 1)
        delay.assert_called_once_with(publication.id)

        publication.refresh_from_db()
        self.assertEqual(publication.status, Publication.Status.CLAIMED)

        publish_publication(publication.id)
        publication.refresh_from_db()
        self.assertEqual(publication.status, Publication.Status.PUBLISHED)
        self.assertTrue(publication.remote_id)
        self.assertIsNotNone(publication.published_at)
        self.assertEqual(publication.attempts, 1)

    def test_future_publication_is_not_claimed(self):
        schedule_post(
            self.post, [self.x_account], scheduled_at=timezone.now() + timedelta(hours=2)
        )
        self.assertEqual(dispatch_due_publications()["claimed"], 0)

    def test_stale_publication_is_skipped_not_published(self):
        """A post that missed its window by hours should not fire at the wrong time."""
        publication = schedule_post(
            self.post, [self.x_account], scheduled_at=timezone.now() - timedelta(days=2)
        )[0]

        result = dispatch_due_publications()

        self.assertEqual(result["claimed"], 0)
        self.assertEqual(result["skipped"], 1)
        publication.refresh_from_db()
        self.assertEqual(publication.status, Publication.Status.SKIPPED)

    def test_dispatcher_respects_batch_size(self):
        for index in range(5):
            post = Post.objects.create(user=self.user, body=f"Post {index}")
            schedule_post(
                post, [self.x_account], scheduled_at=timezone.now() - timedelta(minutes=1)
            )

        with override_settings(DISPATCH_BATCH_SIZE=2):
            with patch("posts.tasks.publish_publication.delay"):
                self.assertEqual(dispatch_due_publications()["claimed"], 2)

    def test_draft_publications_are_never_dispatched(self):
        schedule_post(
            self.post,
            [self.x_account],
            scheduled_at=timezone.now() - timedelta(minutes=1),
            queue_immediately=False,
        )
        self.assertEqual(dispatch_due_publications()["claimed"], 0)


@override_settings(DRY_RUN_PUBLISHING=True)
class DuplicateProtectionTests(SchedulerTestCase):
    def test_publishing_twice_does_not_resend(self):
        """The guard against the worst failure mode: the same post going out twice."""
        publication = schedule_post(
            self.post, [self.x_account], scheduled_at=timezone.now()
        )[0]
        publish_publication(publication.id)

        publication.refresh_from_db()
        first_remote_id = publication.remote_id
        self.assertEqual(publication.attempts, 1)

        result = publish_publication(publication.id)

        self.assertEqual(result["result"], "skipped")
        publication.refresh_from_db()
        self.assertEqual(publication.remote_id, first_remote_id)
        self.assertEqual(publication.attempts, 1)

    def test_crashed_attempt_with_remote_id_is_reconciled_not_resent(self):
        """Published to the platform but crashed before saving: adopt, don't resend."""
        publication = schedule_post(
            self.post, [self.x_account], scheduled_at=timezone.now()
        )[0]
        Publication.objects.filter(pk=publication.pk).update(
            status=Publication.Status.CLAIMED, remote_id="already-out-there"
        )

        with patch("publishing.console.DryRunPublisher.publish") as publish:
            result = publish_publication(publication.id)

        publish.assert_not_called()
        self.assertEqual(result["result"], "skipped")
        publication.refresh_from_db()
        self.assertEqual(publication.status, Publication.Status.PUBLISHED)


@override_settings(DRY_RUN_PUBLISHING=True)
class RetryTests(SchedulerTestCase):
    def _queued(self):
        return schedule_post(self.post, [self.x_account], scheduled_at=timezone.now())[0]

    def test_retryable_error_requeues_with_backoff(self):
        publication = self._queued()
        error = PublishError("Rate limited", retryable=True, status_code=429)

        with patch("publishing.console.DryRunPublisher.publish", side_effect=error):
            result = publish_publication(publication.id)

        self.assertEqual(result["result"], "requeued")
        publication.refresh_from_db()
        self.assertEqual(publication.status, Publication.Status.QUEUED)
        self.assertEqual(publication.attempts, 1)
        self.assertGreater(publication.scheduled_at, timezone.now())

    def test_non_retryable_error_fails_immediately(self):
        publication = self._queued()
        error = PublishError("Text too long", retryable=False, status_code=400)

        with patch("publishing.console.DryRunPublisher.publish", side_effect=error):
            result = publish_publication(publication.id)

        self.assertEqual(result["result"], "failed")
        publication.refresh_from_db()
        self.assertEqual(publication.status, Publication.Status.FAILED)
        self.assertIn("Text too long", publication.last_error)

    def test_retries_stop_at_max_attempts(self):
        publication = self._queued()
        error = PublishError("Server error", retryable=True, status_code=503)

        with patch("publishing.console.DryRunPublisher.publish", side_effect=error):
            for _ in range(publication.max_attempts):
                Publication.objects.filter(pk=publication.pk).update(
                    status=Publication.Status.CLAIMED
                )
                publish_publication(publication.id)

        publication.refresh_from_db()
        self.assertEqual(publication.status, Publication.Status.FAILED)
        self.assertEqual(publication.attempts, publication.max_attempts)

    def test_auth_error_flags_the_account_for_reconnection(self):
        publication = self._queued()
        error = PublishError(
            "Unauthorized", retryable=False, status_code=401, needs_reauth=True
        )

        with patch("publishing.console.DryRunPublisher.publish", side_effect=error):
            publish_publication(publication.id)

        self.x_account.refresh_from_db()
        self.assertEqual(self.x_account.status, SocialAccount.Status.NEEDS_REAUTH)


@override_settings(DRY_RUN_PUBLISHING=True)
class StuckRecoveryTests(SchedulerTestCase):
    def test_abandoned_claim_is_requeued(self):
        publication = schedule_post(
            self.post, [self.x_account], scheduled_at=timezone.now()
        )[0]
        stale_time = timezone.now() - timedelta(minutes=30)
        Publication.objects.filter(pk=publication.pk).update(
            status=Publication.Status.CLAIMED, updated_at=stale_time
        )

        self.assertEqual(requeue_stuck_publications()["requeued"], 1)
        publication.refresh_from_db()
        self.assertEqual(publication.status, Publication.Status.QUEUED)

    def test_row_stuck_mid_publish_is_reported_not_resent(self):
        """PUBLISHING may already have reached the platform — never auto-retry it."""
        publication = schedule_post(
            self.post, [self.x_account], scheduled_at=timezone.now()
        )[0]
        Publication.objects.filter(pk=publication.pk).update(
            status=Publication.Status.PUBLISHING,
            updated_at=timezone.now() - timedelta(minutes=30),
        )

        result = requeue_stuck_publications()

        self.assertEqual(result["requeued"], 0)
        self.assertEqual(result["stranded"], [publication.id])
        publication.refresh_from_db()
        self.assertEqual(publication.status, Publication.Status.PUBLISHING)


class MultiPlatformTests(SchedulerTestCase):
    def test_one_post_fans_out_to_both_platforms(self):
        publications = schedule_post(
            self.post,
            [self.x_account, self.linkedin_account],
            scheduled_at=timezone.now(),
        )
        self.assertEqual(len(publications), 2)
        self.assertEqual(
            {p.account.platform for p in publications},
            {Platform.X, Platform.LINKEDIN},
        )

    @override_settings(DRY_RUN_PUBLISHING=True)
    def test_one_platform_failing_does_not_block_the_other(self):
        x_pub, li_pub = schedule_post(
            self.post,
            [self.x_account, self.linkedin_account],
            scheduled_at=timezone.now(),
        )

        def fail_for_x(text):
            raise PublishError("X is down", retryable=False)

        with patch("publishing.console.DryRunPublisher.publish", side_effect=fail_for_x):
            publish_publication(x_pub.id)
        publish_publication(li_pub.id)

        x_pub.refresh_from_db()
        li_pub.refresh_from_db()
        self.assertEqual(x_pub.status, Publication.Status.FAILED)
        self.assertEqual(li_pub.status, Publication.Status.PUBLISHED)

    def test_long_body_is_trimmed_per_platform(self):
        long_body = "word " * 200  # 1000 characters
        rendered_x = render_for_platform(long_body, Platform.X)
        rendered_li = render_for_platform(long_body, Platform.LINKEDIN)

        self.assertLessEqual(len(rendered_x), 280)
        self.assertTrue(rendered_x.endswith("…"))
        # Comfortably under LinkedIn's 3000, so it should pass through untouched.
        self.assertEqual(rendered_li, long_body.strip())

    def test_scheduling_twice_updates_rather_than_duplicates(self):
        first = schedule_post(self.post, [self.x_account], scheduled_at=timezone.now())[0]
        later = timezone.now() + timedelta(days=1)
        second = schedule_post(self.post, [self.x_account], scheduled_at=later)[0]

        self.assertEqual(first.id, second.id)
        self.assertEqual(
            Publication.objects.filter(post=self.post, account=self.x_account).count(), 1
        )


class SlotTests(SchedulerTestCase):
    def test_next_slot_respects_user_timezone_and_weekday_rule(self):
        from posts.services import iter_slots

        preference = SchedulePreference.objects.create(
            user=self.user,
            timezone_name="Asia/Karachi",  # UTC+5, no DST
            daily_slots=["09:15"],
            weekdays_only=True,
        )

        slots = [slot for _, slot in zip(range(5), iter_slots(preference))]

        self.assertEqual(len(slots), 5)
        for slot in slots:
            # 09:15 in UTC+5 is 04:15 UTC.
            self.assertEqual((slot.hour, slot.minute), (4, 15))
            self.assertLess(slot.weekday(), 5)

    def test_slots_are_skipped_when_already_occupied(self):
        from posts.services import next_available_slot

        SchedulePreference.objects.create(
            user=self.user,
            timezone_name="UTC",
            daily_slots=["09:15"],
            weekdays_only=False,
        )
        first = next_available_slot(self.user, self.x_account)
        schedule_post(self.post, [self.x_account], scheduled_at=first)

        other_post = Post.objects.create(user=self.user, body="Another idea")
        second = next_available_slot(other_post.user, self.x_account)

        self.assertNotEqual(first, second)
        self.assertGreater(second, first)


@override_settings(DRY_RUN_PUBLISHING=True)
class AuditTrailTests(SchedulerTestCase):
    def test_every_stage_is_logged(self):
        publication = schedule_post(
            self.post, [self.x_account], scheduled_at=timezone.now()
        )[0]
        publish_publication(publication.id)

        events = list(publication.logs.values_list("event", flat=True))
        self.assertIn(PublishLog.Event.QUEUED, events)
        self.assertIn(PublishLog.Event.ATTEMPT, events)
        self.assertIn(PublishLog.Event.SUCCESS, events)
