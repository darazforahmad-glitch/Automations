"""Rate-limit handling.

Two mechanisms: a pre-flight quota check that avoids the 429 entirely, and
honouring the platform's reset header when one happens anyway. The fixed
2/10/30 minute ladder was actively wrong for X, whose free-tier write limit
resets on a 24-hour window — all three attempts would be spent inside it.
"""

import time
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import SocialAccount
from core.enums import Platform
from posts.models import Post, Publication, PublishLog
from posts.services import schedule_post
from posts.tasks import publish_publication, quota_wait_seconds
from publishing.base import MAX_RETRY_AFTER_SECONDS, classify_http_error, parse_retry_after

User = get_user_model()


class RetryAfterParsingTests(TestCase):
    def test_retry_after_seconds_header(self):
        self.assertEqual(parse_retry_after({"retry-after": "120"}), 120)

    def test_retry_after_accepts_a_float(self):
        self.assertEqual(parse_retry_after({"retry-after": "30.5"}), 30)

    def test_x_rate_limit_reset_is_converted_to_a_delta(self):
        """X sends an absolute Unix timestamp, not a delta."""
        reset_at = int(time.time()) + 900
        seconds = parse_retry_after({"x-rate-limit-reset": str(reset_at)})

        self.assertIsNotNone(seconds)
        self.assertGreater(seconds, 880)
        self.assertLessEqual(seconds, 900)

    def test_a_reset_in_the_past_means_no_wait(self):
        past = int(time.time()) - 60
        self.assertEqual(parse_retry_after({"x-rate-limit-reset": str(past)}), 0)

    def test_absurd_waits_are_capped(self):
        """A hostile or broken header should delay a post, not park it for a week."""
        self.assertEqual(
            parse_retry_after({"retry-after": "999999999"}), MAX_RETRY_AFTER_SECONDS
        )

    def test_header_casing_is_tolerated(self):
        self.assertEqual(parse_retry_after({"Retry-After": "45"}), 45)
        self.assertIsNotNone(
            parse_retry_after({"X-Rate-Limit-Reset": str(int(time.time()) + 60)})
        )

    def test_garbage_and_absent_headers_yield_nothing(self):
        self.assertIsNone(parse_retry_after(None))
        self.assertIsNone(parse_retry_after({}))
        self.assertIsNone(parse_retry_after({"retry-after": "soon"}))

    def test_429_carries_the_reset_into_the_error(self):
        error = classify_http_error(429, "Too Many Requests", {"retry-after": "600"})

        self.assertTrue(error.retryable)
        self.assertEqual(error.retry_after_seconds, 600)
        self.assertIn("600s", str(error))

    def test_non_rate_limit_errors_have_no_retry_after(self):
        self.assertIsNone(classify_http_error(400, "bad", {"retry-after": "60"}).retry_after_seconds)


class QuotaTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ahmad", password="test-pass-123")
        self.account = SocialAccount.objects.create(
            user=self.user,
            platform=Platform.X,
            remote_user_id="1234",
            handle="@ahmad",
            access_token="token",
        )

    def publish_n(self, count, *, hours_ago=1):
        """Record `count` already-published posts inside the 24h window."""
        when = timezone.now() - timedelta(hours=hours_ago)
        for index in range(count):
            post = Post.objects.create(user=self.user, body=f"Published {index}")
            Publication.objects.create(
                post=post,
                account=self.account,
                rendered_text=post.body,
                scheduled_at=when,
                status=Publication.Status.PUBLISHED,
                published_at=when,
                remote_id=f"remote-{index}",
            )


@override_settings(PLATFORM_DAILY_POST_LIMITS={"x": 3})
class QuotaCalculationTests(QuotaTestCase):
    def test_under_the_limit_means_no_wait(self):
        self.publish_n(2)
        self.assertEqual(quota_wait_seconds(self.account), 0)

    def test_at_the_limit_means_waiting(self):
        self.publish_n(3)
        self.assertGreater(quota_wait_seconds(self.account), 0)

    def test_wait_is_until_the_oldest_post_ages_out_of_the_window(self):
        """The window rolls, so the earliest free slot is 24h after the oldest."""
        self.publish_n(3, hours_ago=20)

        wait = quota_wait_seconds(self.account)

        # ~4 hours remain, plus the padding.
        self.assertGreater(wait, 3.5 * 3600)
        self.assertLess(wait, 4.5 * 3600)

    def test_posts_older_than_the_window_do_not_count(self):
        self.publish_n(5, hours_ago=30)
        self.assertEqual(quota_wait_seconds(self.account), 0)

    def test_only_published_rows_count_against_the_quota(self):
        """Queued and failed posts never reached the platform."""
        for status in (
            Publication.Status.QUEUED,
            Publication.Status.FAILED,
            Publication.Status.CANCELLED,
        ):
            post = Post.objects.create(user=self.user, body=f"{status}")
            Publication.objects.create(
                post=post,
                account=self.account,
                rendered_text="x",
                scheduled_at=timezone.now(),
                status=status,
            )

        self.assertEqual(quota_wait_seconds(self.account), 0)

    def test_another_accounts_posts_do_not_count(self):
        other = SocialAccount.objects.create(
            user=self.user,
            platform=Platform.LINKEDIN,
            remote_user_id="li",
            access_token="t",
        )
        self.publish_n(3)

        self.assertEqual(quota_wait_seconds(other), 0)

    @override_settings(PLATFORM_DAILY_POST_LIMITS={"x": 0})
    def test_a_zero_limit_disables_the_check(self):
        self.publish_n(50)
        self.assertEqual(quota_wait_seconds(self.account), 0)

    @override_settings(PLATFORM_DAILY_POST_LIMITS={})
    def test_an_unconfigured_platform_is_unlimited(self):
        self.publish_n(50)
        self.assertEqual(quota_wait_seconds(self.account), 0)


@override_settings(DRY_RUN_PUBLISHING=True, PLATFORM_DAILY_POST_LIMITS={"x": 2})
class QuotaDeferralTests(QuotaTestCase):
    def queue_one(self):
        post = Post.objects.create(user=self.user, body="The next one")
        return schedule_post(post, [self.account], scheduled_at=timezone.now())[0]

    def test_a_post_over_quota_is_deferred_not_published(self):
        self.publish_n(2)
        publication = self.queue_one()

        result = publish_publication(publication.id)

        self.assertEqual(result["result"], "deferred_quota")
        publication.refresh_from_db()
        self.assertEqual(publication.status, Publication.Status.QUEUED)
        self.assertEqual(publication.remote_id, "")
        self.assertGreater(publication.scheduled_at, timezone.now())

    def test_deferral_does_not_consume_a_retry_attempt(self):
        """A busy day must not exhaust a post's budget without sending anything."""
        self.publish_n(2)
        publication = self.queue_one()

        publish_publication(publication.id)

        publication.refresh_from_db()
        self.assertEqual(publication.attempts, 0)

    def test_deferral_is_recorded_in_the_audit_trail(self):
        self.publish_n(2)
        publication = self.queue_one()

        publish_publication(publication.id)

        log = publication.logs.filter(event=PublishLog.Event.RETRY).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.detail["reason"], "daily_quota")
        self.assertIn("daily post limit", log.message)

    def test_a_post_under_quota_publishes_normally(self):
        self.publish_n(1)
        publication = self.queue_one()

        result = publish_publication(publication.id)

        self.assertEqual(result["result"], "published")

    def test_a_deferred_post_publishes_once_the_window_rolls(self):
        self.publish_n(2, hours_ago=25)  # already outside the window
        publication = self.queue_one()

        self.assertEqual(publish_publication(publication.id)["result"], "published")


@override_settings(DRY_RUN_PUBLISHING=True, PLATFORM_DAILY_POST_LIMITS={})
class RetryAfterSchedulingTests(QuotaTestCase):
    def queue_one(self):
        post = Post.objects.create(user=self.user, body="Rate limited post")
        return schedule_post(post, [self.account], scheduled_at=timezone.now())[0]

    def test_a_429_with_a_reset_schedules_past_the_window(self):
        from unittest.mock import patch

        from publishing.base import PublishError

        publication = self.queue_one()
        error = PublishError(
            "Rate limited", retryable=True, status_code=429, retry_after_seconds=3600
        )

        with patch("publishing.console.DryRunPublisher.publish", side_effect=error):
            result = publish_publication(publication.id)

        self.assertEqual(result["result"], "requeued")
        # An hour, not the two minutes the fixed ladder would have used.
        self.assertGreaterEqual(result["retry_in_seconds"], 3600)

        publication.refresh_from_db()
        self.assertGreater(
            publication.scheduled_at, timezone.now() + timedelta(minutes=50)
        )

    def test_without_a_reset_header_the_backoff_ladder_is_used(self):
        from unittest.mock import patch

        from publishing.base import PublishError

        publication = self.queue_one()
        error = PublishError("Server error", retryable=True, status_code=503)

        with patch("publishing.console.DryRunPublisher.publish", side_effect=error):
            result = publish_publication(publication.id)

        self.assertEqual(result["retry_in_seconds"], 120)

    def test_the_delay_source_is_recorded(self):
        from unittest.mock import patch

        from publishing.base import PublishError

        publication = self.queue_one()
        error = PublishError(
            "Rate limited", retryable=True, status_code=429, retry_after_seconds=600
        )

        with patch("publishing.console.DryRunPublisher.publish", side_effect=error):
            publish_publication(publication.id)

        log = publication.logs.filter(event=PublishLog.Event.RETRY).first()
        self.assertEqual(log.detail["delay_source"], "platform reset")
