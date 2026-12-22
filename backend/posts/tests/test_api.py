"""API-level tests: ownership scoping and input validation.

These cover the boundary the scheduler tests do not touch — what a request is
allowed to reach when it names another user's objects by id.
"""

from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import SocialAccount
from core.enums import Platform
from posts.models import Post, Topic

User = get_user_model()


class OwnershipTestCase(APITestCase):
    """Two users, each with their own topic, account and post."""

    def setUp(self):
        self.owner = User.objects.create_user("owner", password="owner-pass-123")
        self.other = User.objects.create_user("other", password="other-pass-123")

        self.owner_topic = Topic.objects.create(user=self.owner, name="Mine")
        self.other_topic = Topic.objects.create(user=self.other, name="Theirs")

        self.owner_account = SocialAccount.objects.create(
            user=self.owner,
            platform=Platform.X,
            remote_user_id="owner-x",
            handle="@owner",
            access_token="token",
        )
        self.other_account = SocialAccount.objects.create(
            user=self.other,
            platform=Platform.X,
            remote_user_id="other-x",
            handle="@other",
            access_token="token",
        )
        self.client.force_authenticate(self.owner)


class TopicAssignmentTests(OwnershipTestCase):
    def test_cannot_attach_another_users_topic_on_create(self):
        response = self.client.post(
            reverse("post-list"),
            {"body": "Borrowing someone else's topic", "topic": self.other_topic.id},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("topic", response.data)
        self.assertFalse(Post.objects.filter(topic=self.other_topic).exists())

    def test_cannot_attach_another_users_topic_on_update(self):
        post = Post.objects.create(user=self.owner, body="Mine", topic=self.owner_topic)

        response = self.client.patch(
            reverse("post-detail", args=[post.id]),
            {"topic": self.other_topic.id},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        post.refresh_from_db()
        self.assertEqual(post.topic, self.owner_topic)

    def test_own_topic_is_accepted(self):
        response = self.client.post(
            reverse("post-list"),
            {"body": "Using my own topic", "topic": self.owner_topic.id},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["topic"], self.owner_topic.id)
        self.assertEqual(response.data["topic_name"], "Mine")

    def test_topic_may_be_omitted_or_cleared(self):
        response = self.client.post(
            reverse("post-list"), {"body": "No topic"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(response.data["topic"])

        cleared = self.client.patch(
            reverse("post-detail", args=[response.data["id"]]),
            {"topic": None},
            format="json",
        )
        self.assertEqual(cleared.status_code, status.HTTP_200_OK)
        self.assertIsNone(cleared.data["topic"])


class QuerysetScopingTests(OwnershipTestCase):
    def test_listings_only_show_your_own_rows(self):
        Post.objects.create(user=self.owner, body="Mine")
        Post.objects.create(user=self.other, body="Theirs")

        for route, expected in (
            ("post-list", 1),
            ("topic-list", 1),
            ("socialaccount-list", 1),
        ):
            with self.subTest(route=route):
                response = self.client.get(reverse(route))
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(response.data["count"], expected)

    def test_cannot_fetch_another_users_post(self):
        theirs = Post.objects.create(user=self.other, body="Theirs")
        response = self.client.get(reverse("post-detail", args=[theirs.id]))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_cannot_schedule_to_another_users_account(self):
        post = Post.objects.create(user=self.owner, body="Mine")

        response = self.client.post(
            reverse("post-schedule", args=[post.id]),
            {"account_ids": [self.other_account.id]},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("account_ids", response.data)

    def test_anonymous_requests_are_rejected(self):
        self.client.force_authenticate(None)
        response = self.client.get(reverse("post-list"))
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
