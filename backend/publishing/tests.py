"""Tests for the code that actually talks to LinkedIn and X.

Until now this was the least-tested part of the project and the riskiest: the
dry-run publisher meant the scheduler could be proven end to end without a
single line of XPublisher or LinkedInPublisher ever executing. Everything here
runs against mocked HTTP so the real request shape, the response parsing and
the retry verdicts are all exercised.
"""

import requests
import responses
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from accounts.models import SocialAccount
from core.enums import Platform
from publishing.base import PublishError, classify_http_error
from publishing.linkedin import POSTS_ENDPOINT, LinkedInPublisher, escape_commentary
from publishing.registry import get_publisher
from publishing.x import TWEETS_ENDPOINT, XPublisher

User = get_user_model()


class ErrorClassificationTests(TestCase):
    """Getting the retry verdict wrong is expensive in both directions.

    Retrying a rejected post burns the daily write quota; giving up on a 503
    loses the post entirely.
    """

    def test_500_is_retryable(self):
        error = classify_http_error(503, "upstream unavailable")
        self.assertTrue(error.retryable)
        self.assertFalse(error.needs_reauth)

    def test_429_is_retryable(self):
        self.assertTrue(classify_http_error(429, "rate limited").retryable)

    def test_401_needs_reauth_and_is_not_retryable(self):
        error = classify_http_error(401, "Unauthorized")
        self.assertFalse(error.retryable)
        self.assertTrue(error.needs_reauth)

    def test_403_is_not_retryable_but_does_not_demand_reauth(self):
        """A 403 is usually a permissions or policy refusal, not a dead token."""
        error = classify_http_error(403, "Forbidden")
        self.assertFalse(error.retryable)
        self.assertFalse(error.needs_reauth)

    def test_duplicate_content_is_not_treated_as_an_auth_problem(self):
        """X answers duplicate text with 403; the token is fine, the post is not."""
        error = classify_http_error(403, "You are not allowed to create a Tweet with duplicate content.")
        self.assertFalse(error.retryable)
        self.assertFalse(error.needs_reauth)

    def test_400_is_not_retryable(self):
        """The same payload will be rejected again, so retrying wastes quota."""
        self.assertFalse(classify_http_error(400, "text too long").retryable)

    def test_message_includes_a_body_snippet(self):
        error = classify_http_error(422, "commentary contains unescaped characters")
        self.assertIn("unescaped", str(error))
        self.assertEqual(error.status_code, 422)


class PublisherTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ahmad", password="test-pass-123")
        self.x_account = SocialAccount.objects.create(
            user=self.user,
            platform=Platform.X,
            remote_user_id="1234",
            handle="@ahmad",
            access_token="x-token",
        )
        self.linkedin_account = SocialAccount.objects.create(
            user=self.user,
            platform=Platform.LINKEDIN,
            remote_user_id="abc",
            handle="Ahmad Ali",
            author_urn="urn:li:person:abc",
            access_token="li-token",
        )


class XPublisherTests(PublisherTestCase):
    def publisher(self):
        return XPublisher(self.x_account, access_token="x-token")

    @responses.activate
    def test_successful_post_parses_id_and_builds_permalink(self):
        responses.add(
            responses.POST,
            TWEETS_ENDPOINT,
            json={"data": {"id": "1799999999", "text": "hello"}},
            status=201,
        )

        result = self.publisher().publish("hello")

        self.assertEqual(result.remote_id, "1799999999")
        self.assertEqual(result.permalink, "https://x.com/ahmad/status/1799999999")

    @responses.activate
    def test_request_sends_bearer_token_and_text(self):
        responses.add(
            responses.POST, TWEETS_ENDPOINT, json={"data": {"id": "1"}}, status=201
        )

        self.publisher().publish("the exact text")

        request = responses.calls[0].request
        self.assertEqual(request.headers["Authorization"], "Bearer x-token")
        self.assertEqual(request.headers["Content-Type"], "application/json")
        self.assertIn('"text": "the exact text"', request.body.decode())

    @responses.activate
    def test_handle_without_at_sign_still_builds_a_valid_permalink(self):
        self.x_account.handle = "ahmad"
        responses.add(
            responses.POST, TWEETS_ENDPOINT, json={"data": {"id": "7"}}, status=201
        )

        result = self.publisher().publish("hi")

        self.assertEqual(result.permalink, "https://x.com/ahmad/status/7")

    @responses.activate
    def test_401_raises_a_reauth_error(self):
        responses.add(responses.POST, TWEETS_ENDPOINT, json={}, status=401)

        with self.assertRaises(PublishError) as caught:
            self.publisher().publish("hi")

        self.assertTrue(caught.exception.needs_reauth)
        self.assertFalse(caught.exception.retryable)

    @responses.activate
    def test_rate_limit_is_retryable(self):
        responses.add(responses.POST, TWEETS_ENDPOINT, json={}, status=429)

        with self.assertRaises(PublishError) as caught:
            self.publisher().publish("hi")

        self.assertTrue(caught.exception.retryable)

    @responses.activate
    def test_duplicate_content_is_not_retried(self):
        responses.add(
            responses.POST,
            TWEETS_ENDPOINT,
            json={"detail": "duplicate content"},
            status=403,
        )

        with self.assertRaises(PublishError) as caught:
            self.publisher().publish("the same thing twice")

        self.assertFalse(caught.exception.retryable)

    @responses.activate
    def test_timeout_is_retryable(self):
        responses.add(responses.POST, TWEETS_ENDPOINT, body=requests.Timeout())

        with self.assertRaises(PublishError) as caught:
            self.publisher().publish("hi")

        self.assertTrue(caught.exception.retryable)
        self.assertIn("Timed out", str(caught.exception))

    @responses.activate
    def test_connection_error_is_retryable(self):
        responses.add(responses.POST, TWEETS_ENDPOINT, body=requests.ConnectionError("dns"))

        with self.assertRaises(PublishError) as caught:
            self.publisher().publish("hi")

        self.assertTrue(caught.exception.retryable)


class LinkedInCommentaryEscapingTests(TestCase):
    """LinkedIn's "Little Text" format rejects these characters unescaped (422).

    This is the most common reason a LinkedIn post fails that looked fine on X,
    and it is pure string handling, so it is worth pinning down precisely.
    """

    def test_reserved_characters_are_escaped(self):
        self.assertEqual(escape_commentary("50% (really)"), r"50% \(really\)")
        self.assertEqual(escape_commentary("a|b"), r"a\|b")
        self.assertEqual(escape_commentary("#buildinpublic"), r"\#buildinpublic")
        self.assertEqual(escape_commentary("under_score"), r"under\_score")
        self.assertEqual(escape_commentary("*bold*"), r"\*bold\*")
        self.assertEqual(escape_commentary("a~b"), r"a\~b")
        self.assertEqual(escape_commentary("<tag>"), r"\<tag\>")
        self.assertEqual(escape_commentary("{x}"), r"\{x\}")
        self.assertEqual(escape_commentary("[y]"), r"\[y\]")
        self.assertEqual(escape_commentary("@mention"), r"\@mention")

    def test_ordinary_prose_is_untouched(self):
        text = "Ship something small every day.\n\nMomentum compounds!"
        self.assertEqual(escape_commentary(text), text)

    def test_newlines_and_punctuation_survive(self):
        self.assertEqual(escape_commentary("One.\nTwo?\nThree!"), "One.\nTwo?\nThree!")

    def test_escaping_is_not_applied_twice_in_one_pass(self):
        """A single pass must not escape the backslashes it just inserted."""
        self.assertEqual(escape_commentary("(a)"), r"\(a\)")


class LinkedInPublisherTests(PublisherTestCase):
    def publisher(self):
        return LinkedInPublisher(self.linkedin_account, access_token="li-token")

    @responses.activate
    @override_settings(LINKEDIN_API_VERSION="202506")
    def test_successful_post_reads_the_urn_from_the_header(self):
        """The new post's id comes back in x-restli-id, not in the body."""
        responses.add(
            responses.POST,
            POSTS_ENDPOINT,
            status=201,
            headers={"x-restli-id": "urn:li:share:7100000000"},
        )

        result = self.publisher().publish("A thought worth sharing")

        self.assertEqual(result.remote_id, "urn:li:share:7100000000")
        self.assertEqual(
            result.permalink,
            "https://www.linkedin.com/feed/update/urn:li:share:7100000000/",
        )

    @responses.activate
    @override_settings(LINKEDIN_API_VERSION="202506")
    def test_request_carries_the_version_and_protocol_headers(self):
        responses.add(
            responses.POST, POSTS_ENDPOINT, status=201, headers={"x-restli-id": "urn:li:share:1"}
        )

        self.publisher().publish("hello")

        request = responses.calls[0].request
        self.assertEqual(request.headers["LinkedIn-Version"], "202506")
        self.assertEqual(request.headers["X-Restli-Protocol-Version"], "2.0.0")
        self.assertEqual(request.headers["Authorization"], "Bearer li-token")

    @responses.activate
    def test_payload_shape_matches_the_posts_api(self):
        responses.add(
            responses.POST, POSTS_ENDPOINT, status=201, headers={"x-restli-id": "urn:li:share:1"}
        )

        self.publisher().publish("Hello (world)")

        import json

        body = json.loads(responses.calls[0].request.body)
        self.assertEqual(body["author"], "urn:li:person:abc")
        self.assertEqual(body["commentary"], r"Hello \(world\)")
        self.assertEqual(body["visibility"], "PUBLIC")
        self.assertEqual(body["lifecycleState"], "PUBLISHED")
        self.assertEqual(body["distribution"]["feedDistribution"], "MAIN_FEED")

    @responses.activate
    def test_missing_author_urn_fails_fast_without_calling_the_api(self):
        self.linkedin_account.author_urn = ""

        with self.assertRaises(PublishError) as caught:
            self.publisher().publish("hi")

        self.assertTrue(caught.exception.needs_reauth)
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(len(responses.calls), 0)

    @responses.activate
    def test_422_is_not_retried(self):
        responses.add(
            responses.POST,
            POSTS_ENDPOINT,
            status=422,
            json={"message": "commentary contains an unescaped character"},
        )

        with self.assertRaises(PublishError) as caught:
            self.publisher().publish("bad text")

        self.assertFalse(caught.exception.retryable)

    @responses.activate
    def test_missing_urn_header_does_not_crash_the_publish(self):
        """A 201 with no id is odd but must not raise — the post did go out."""
        responses.add(responses.POST, POSTS_ENDPOINT, status=201)

        result = self.publisher().publish("hello")

        self.assertEqual(result.remote_id, "")
        self.assertEqual(result.permalink, "")


class RegistryTests(PublisherTestCase):
    @override_settings(DRY_RUN_PUBLISHING=True)
    def test_dry_run_short_circuits_before_touching_tokens(self):
        """Dry run must work on an account that was never really connected."""
        publisher = get_publisher(self.x_account)
        self.assertEqual(publisher.platform, "dry-run")

    @override_settings(DRY_RUN_PUBLISHING=False)
    def test_live_mode_selects_the_platform_publisher(self):
        from unittest.mock import patch

        with patch(
            "publishing.registry.ensure_fresh_token", return_value="fresh-token"
        ) as ensure:
            publisher = get_publisher(self.x_account)

        self.assertIsInstance(publisher, XPublisher)
        self.assertEqual(publisher.access_token, "fresh-token")
        ensure.assert_called_once_with(self.x_account.id)

    @override_settings(DRY_RUN_PUBLISHING=False)
    def test_unknown_platform_raises(self):
        self.x_account.platform = "mastodon"

        with self.assertRaises(PublishError):
            get_publisher(self.x_account)
