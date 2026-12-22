"""AI draft generation.

The Anthropic client is mocked throughout — tests must never make a billed API
call, and CI has no key. What's verified here is the contract around the model:
what gets sent, what gets persisted, and that nothing generated can reach a
platform without review.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import SchedulePreference, SocialAccount
from core.enums import Platform
from posts.ai import (
    AIConfigurationError,
    AIGenerationError,
    DraftBatch,
    PostDraft,
    generate_drafts,
)
from posts.models import Post, Topic
from posts.services import schedule_post

User = get_user_model()


def fake_response(drafts, *, stop_reason="end_turn", stop_details=None):
    """Mimic the shape of client.messages.parse()'s return value."""
    return SimpleNamespace(
        stop_reason=stop_reason,
        stop_details=stop_details,
        parsed_output=DraftBatch(drafts=drafts) if drafts is not None else None,
        usage=SimpleNamespace(input_tokens=1200, output_tokens=800),
    )


SAMPLE_DRAFT = PostDraft(
    title="Timezones are the bug",
    linkedin_text=(
        "Spent six hours on a bug that turned out to be a timezone assumption.\n\n"
        "Store UTC, convert at the edges."
    ),
    x_text="Six hours on a bug. It was a timezone assumption. Store UTC, convert at the edges.",
    tags=["#debugging", "timezones"],
)


@override_settings(ANTHROPIC_API_KEY="test-key", AI_MODEL="claude-opus-5", AI_MAX_DRAFTS=5)
class GenerationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ahmad", password="test-pass-123")

    def run_generation(self, response, **kwargs):
        client = MagicMock()
        client.messages.parse.return_value = response
        with patch("posts.ai._client", return_value=client):
            result = generate_drafts(self.user, **kwargs)
        return result, client

    def test_drafts_are_saved_with_per_platform_copy(self):
        drafts, _ = self.run_generation(fake_response([SAMPLE_DRAFT]))

        self.assertEqual(len(drafts), 1)
        post = drafts[0]
        self.assertEqual(post.title, "Timezones are the bug")
        self.assertEqual(post.platform_variants[Platform.X], SAMPLE_DRAFT.x_text)
        self.assertEqual(
            post.platform_variants[Platform.LINKEDIN], SAMPLE_DRAFT.linkedin_text
        )
        # The long form is the canonical body.
        self.assertEqual(post.body, SAMPLE_DRAFT.linkedin_text)

    def test_generated_posts_are_drafts_pending_approval(self):
        """The gate that stops unreviewed AI text reaching a real profile."""
        drafts, _ = self.run_generation(fake_response([SAMPLE_DRAFT]))

        self.assertEqual(drafts[0].status, Post.Status.DRAFT)
        self.assertEqual(drafts[0].source, Post.Source.AI)

    def test_hash_prefixes_are_stripped_from_tags(self):
        drafts, _ = self.run_generation(fake_response([SAMPLE_DRAFT]))
        self.assertEqual(drafts[0].tags, ["debugging", "timezones"])

    def test_overlong_x_copy_is_trimmed_rather_than_failing_later(self):
        """A length overrun must not become a publish-time rejection."""
        drafts, _ = self.run_generation(
            fake_response([
                PostDraft(
                    title="Too long",
                    linkedin_text="fine",
                    x_text="x" * 400,
                    tags=[],
                )
            ])
        )

        x_copy = drafts[0].platform_variants[Platform.X]
        self.assertLessEqual(len(x_copy), 280)
        self.assertTrue(x_copy.endswith("…"))

    def test_count_is_capped_at_the_configured_maximum(self):
        _, client = self.run_generation(fake_response([SAMPLE_DRAFT]), count=50)

        prompt = client.messages.parse.call_args.kwargs["messages"][0]["content"]
        self.assertIn("Write 5 post drafts", prompt)

    def test_topic_and_guidance_reach_the_prompt(self):
        topic = Topic.objects.create(
            user=self.user, name="Productivity", description="Habits and systems"
        )

        _, client = self.run_generation(
            fake_response([SAMPLE_DRAFT]), topic=topic, guidance="focus on the scheduler"
        )

        prompt = client.messages.parse.call_args.kwargs["messages"][0]["content"]
        self.assertIn("Productivity", prompt)
        self.assertIn("Habits and systems", prompt)
        self.assertIn("focus on the scheduler", prompt)

    def test_recent_titles_are_sent_so_ideas_do_not_repeat(self):
        Post.objects.create(user=self.user, title="Already written", body="x")

        _, client = self.run_generation(fake_response([SAMPLE_DRAFT]))

        prompt = client.messages.parse.call_args.kwargs["messages"][0]["content"]
        self.assertIn("Already written", prompt)

    def test_writing_voice_is_included_in_the_system_prompt(self):
        SchedulePreference.objects.create(
            user=self.user, writing_voice="Dry, understated, no exclamation marks."
        )

        _, client = self.run_generation(fake_response([SAMPLE_DRAFT]))

        system = client.messages.parse.call_args.kwargs["system"]
        self.assertIn("Dry, understated", system)

    def test_platform_limits_are_stated_in_the_system_prompt(self):
        _, client = self.run_generation(fake_response([SAMPLE_DRAFT]))

        system = client.messages.parse.call_args.kwargs["system"]
        self.assertIn("280", system)
        self.assertIn("3000", system)

    def test_configured_model_is_used(self):
        _, client = self.run_generation(fake_response([SAMPLE_DRAFT]))
        self.assertEqual(
            client.messages.parse.call_args.kwargs["model"], "claude-opus-5"
        )


@override_settings(ANTHROPIC_API_KEY="test-key")
class GenerationFailureTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ahmad", password="test-pass-123")

    def generate_with(self, response):
        client = MagicMock()
        client.messages.parse.return_value = response
        with patch("posts.ai._client", return_value=client):
            return generate_drafts(self.user)

    def test_a_refusal_is_raised_rather_than_read_as_content(self):
        """stop_reason must be checked before parsed_output is touched."""
        with self.assertRaises(AIGenerationError) as caught:
            self.generate_with(
                fake_response(
                    None,
                    stop_reason="refusal",
                    stop_details=SimpleNamespace(explanation="Policy decline."),
                )
            )

        self.assertIn("declined", str(caught.exception))
        self.assertEqual(Post.objects.count(), 0)

    def test_truncated_output_is_reported_clearly(self):
        with self.assertRaises(AIGenerationError) as caught:
            self.generate_with(fake_response(None, stop_reason="max_tokens"))

        self.assertIn("output tokens", str(caught.exception))

    def test_empty_result_raises(self):
        with self.assertRaises(AIGenerationError):
            self.generate_with(fake_response([]))

        self.assertEqual(Post.objects.count(), 0)

    @override_settings(ANTHROPIC_API_KEY="")
    def test_missing_api_key_explains_itself(self):
        with self.assertRaises(AIConfigurationError) as caught:
            generate_drafts(self.user)

        self.assertIn("ANTHROPIC_API_KEY", str(caught.exception))


class PlatformVariantSchedulingTests(TestCase):
    """Stored per-platform copy must survive into the publication."""

    def setUp(self):
        self.user = User.objects.create_user("ahmad", password="test-pass-123")
        self.account = SocialAccount.objects.create(
            user=self.user,
            platform=Platform.X,
            remote_user_id="1234",
            handle="@ahmad",
            access_token="token",
        )

    def test_stored_variant_is_used_instead_of_trimming_the_body(self):
        from django.utils import timezone

        post = Post.objects.create(
            user=self.user,
            body="The long LinkedIn version, which would simply be trimmed for X.",
            platform_variants={Platform.X: "The tight X version."},
        )

        publication = schedule_post(post, [self.account], scheduled_at=timezone.now())[0]

        self.assertEqual(publication.rendered_text, "The tight X version.")

    def test_an_explicit_override_still_beats_the_stored_variant(self):
        from django.utils import timezone

        post = Post.objects.create(
            user=self.user,
            body="Body",
            platform_variants={Platform.X: "Stored variant"},
        )

        publication = schedule_post(
            post,
            [self.account],
            scheduled_at=timezone.now(),
            texts={Platform.X: "Hand-edited at schedule time"},
        )[0]

        self.assertEqual(publication.rendered_text, "Hand-edited at schedule time")

    def test_body_is_used_when_there_is_no_variant(self):
        from django.utils import timezone

        post = Post.objects.create(user=self.user, body="Just a body.")

        publication = schedule_post(post, [self.account], scheduled_at=timezone.now())[0]

        self.assertEqual(publication.rendered_text, "Just a body.")


class GenerateEndpointTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user("ahmad", password="test-pass-123")
        self.other = User.objects.create_user("other", password="other-pass-123")
        self.client.force_authenticate(self.user)

    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_endpoint_returns_the_created_drafts(self):
        with patch("posts.views.generate_drafts") as generate:
            generate.return_value = [
                Post.objects.create(user=self.user, title="Draft", body="Body")
            ]
            response = self.client.post(
                reverse("post-generate"), {"count": 2}, format="json"
            )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(generate.call_args.kwargs["count"], 2)

    def test_missing_api_key_returns_503(self):
        with patch(
            "posts.views.generate_drafts",
            side_effect=AIConfigurationError("ANTHROPIC_API_KEY is not set"),
        ):
            response = self.client.post(reverse("post-generate"), {}, format="json")

        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)

    def test_a_model_failure_returns_502(self):
        with patch(
            "posts.views.generate_drafts",
            side_effect=AIGenerationError("The model declined this request."),
        ):
            response = self.client.post(reverse("post-generate"), {}, format="json")

        self.assertEqual(response.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertIn("declined", response.data["detail"])

    def test_cannot_generate_into_another_users_topic(self):
        theirs = Topic.objects.create(user=self.other, name="Theirs")

        response = self.client.post(
            reverse("post-generate"), {"topic": theirs.id}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("topic", response.data)

    def test_count_is_bounded_by_the_serializer(self):
        response = self.client.post(
            reverse("post-generate"), {"count": 99}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_requires_authentication(self):
        self.client.force_authenticate(None)
        response = self.client.post(reverse("post-generate"), {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
