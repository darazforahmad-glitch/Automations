"""Rescheduling rules for an existing publication.

The dangerous case is a post that already went out: `update_or_create` on
(post, account) would reset it to QUEUED, and only the duplicate guard inside
the publish task stopped it from being sent twice.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import SocialAccount
from core.enums import Platform
from posts.models import Post, Publication
from posts.services import SchedulingConflict, schedule_post

User = get_user_model()


class ReschedulingTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ahmad", password="test-pass-123")
        self.account = SocialAccount.objects.create(
            user=self.user,
            platform=Platform.X,
            remote_user_id="1234",
            handle="@ahmad",
            access_token="token",
        )
        self.post = Post.objects.create(
            user=self.user, body="Ship something small every day."
        )
        self.publication = schedule_post(
            self.post, [self.account], scheduled_at=timezone.now()
        )[0]

    def set_status(self, value, **extra):
        Publication.objects.filter(pk=self.publication.pk).update(status=value, **extra)
        self.publication.refresh_from_db()


class LockedStatusTests(ReschedulingTestCase):
    def test_published_publication_cannot_be_rescheduled(self):
        self.publication.mark_published("tweet-123", "https://x.com/ahmad/status/123")

        with self.assertRaises(SchedulingConflict):
            schedule_post(
                self.post,
                [self.account],
                scheduled_at=timezone.now() + timedelta(days=1),
            )

        self.publication.refresh_from_db()
        self.assertEqual(self.publication.status, Publication.Status.PUBLISHED)
        self.assertEqual(self.publication.remote_id, "tweet-123")

    def test_in_flight_publication_cannot_be_rescheduled(self):
        """A worker is holding this row; moving it would race the publish."""
        for locked in (Publication.Status.CLAIMED, Publication.Status.PUBLISHING):
            with self.subTest(status=locked):
                self.set_status(locked)
                with self.assertRaises(SchedulingConflict):
                    schedule_post(self.post, [self.account], scheduled_at=timezone.now())
                self.publication.refresh_from_db()
                self.assertEqual(self.publication.status, locked)

    def test_conflict_message_names_the_account(self):
        self.publication.mark_published("tweet-123")

        with self.assertRaises(SchedulingConflict) as caught:
            schedule_post(self.post, [self.account], scheduled_at=timezone.now())

        self.assertIn("@ahmad", str(caught.exception))

    def test_nothing_is_written_when_one_target_is_locked(self):
        """The guard runs before any write, so a partial reschedule is impossible."""
        other = SocialAccount.objects.create(
            user=self.user,
            platform=Platform.LINKEDIN,
            remote_user_id="li-1",
            handle="Ahmad Ali",
            access_token="token",
        )
        self.publication.mark_published("tweet-123")
        original_time = self.publication.scheduled_at

        with self.assertRaises(SchedulingConflict):
            schedule_post(
                self.post,
                [self.account, other],
                scheduled_at=timezone.now() + timedelta(days=3),
            )

        self.publication.refresh_from_db()
        self.assertEqual(self.publication.scheduled_at, original_time)
        self.assertFalse(Publication.objects.filter(account=other).exists())


class ReschedulableStatusTests(ReschedulingTestCase):
    def test_cancelled_publication_can_be_rescheduled(self):
        self.set_status(Publication.Status.CANCELLED)
        later = timezone.now() + timedelta(days=1)

        result = schedule_post(self.post, [self.account], scheduled_at=later)[0]

        self.assertEqual(result.id, self.publication.id)
        self.assertEqual(result.status, Publication.Status.QUEUED)
        self.assertEqual(result.scheduled_at, later)

    def test_skipped_publication_can_be_rescheduled(self):
        self.set_status(Publication.Status.SKIPPED)
        result = schedule_post(
            self.post, [self.account], scheduled_at=timezone.now() + timedelta(hours=2)
        )[0]
        self.assertEqual(result.status, Publication.Status.QUEUED)

    def test_rescheduling_a_failed_publication_restores_its_retry_budget(self):
        self.set_status(Publication.Status.FAILED, attempts=3, last_error="boom")

        result = schedule_post(
            self.post, [self.account], scheduled_at=timezone.now() + timedelta(hours=1)
        )[0]

        self.assertEqual(result.status, Publication.Status.QUEUED)
        self.assertEqual(result.attempts, 0)
        self.assertEqual(result.last_error, "")


@override_settings(DRY_RUN_PUBLISHING=True)
class ReschedulingApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user("ahmad", password="test-pass-123")
        self.account = SocialAccount.objects.create(
            user=self.user,
            platform=Platform.X,
            remote_user_id="1234",
            handle="@ahmad",
            access_token="token",
        )
        self.post = Post.objects.create(user=self.user, body="A post")
        self.client.force_authenticate(self.user)

    def test_schedule_returns_409_for_a_published_post(self):
        publication = schedule_post(
            self.post, [self.account], scheduled_at=timezone.now()
        )[0]
        publication.mark_published("tweet-123")

        response = self.client.post(
            reverse("post-schedule", args=[self.post.id]),
            {"account_ids": [self.account.id]},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertIn("@ahmad", response.data["detail"])

    def test_publish_now_returns_409_for_a_published_post(self):
        publication = schedule_post(
            self.post, [self.account], scheduled_at=timezone.now()
        )[0]
        publication.mark_published("tweet-123")

        response = self.client.post(
            reverse("post-publish-now", args=[self.post.id]),
            {"account_ids": [self.account.id]},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)

    def test_scheduling_a_fresh_post_still_works(self):
        response = self.client.post(
            reverse("post-schedule", args=[self.post.id]),
            {"account_ids": [self.account.id]},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
