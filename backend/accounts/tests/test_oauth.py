"""Tests for the OAuth flows and the token lifecycle.

Like the publishers, none of this had ever executed. The parts worth pinning
down are the ones that silently break a connection rather than failing loudly:
PKCE, and X rotating its refresh token on every single use.
"""

import base64
import hashlib
import json
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import responses
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import SocialAccount
from accounts.oauth import OAuthError, get_provider
from accounts.oauth.linkedin import LinkedInOAuth
from accounts.oauth.x import XOAuth
from accounts.services import (
    TokenRefreshError,
    complete_connect,
    ensure_fresh_token,
    pop_state,
    start_connect,
)
from core.enums import Platform

User = get_user_model()

X_CREDENTIALS = {"X_CLIENT_ID": "x-client", "X_CLIENT_SECRET": "x-secret"}
LI_CREDENTIALS = {
    "LINKEDIN_CLIENT_ID": "li-client",
    "LINKEDIN_CLIENT_SECRET": "li-secret",
}


@override_settings(OAUTH_REDIRECT_BASE="http://localhost:8080", **X_CREDENTIALS)
class XOAuthTests(TestCase):
    def test_authorize_url_carries_pkce_and_scopes(self):
        request = XOAuth().build_authorize_request("state-123")
        query = parse_qs(urlparse(request.url).query)

        self.assertEqual(query["client_id"], ["x-client"])
        self.assertEqual(query["state"], ["state-123"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(
            query["redirect_uri"],
            ["http://localhost:8080/api/v1/accounts/x/callback/"],
        )
        # offline.access is what yields a refresh token; without it the
        # connection dies in two hours and never comes back.
        self.assertIn("offline.access", query["scope"][0])
        self.assertIn("tweet.write", query["scope"][0])

    def test_code_challenge_is_the_s256_hash_of_the_verifier(self):
        request = XOAuth().build_authorize_request("state-123")
        verifier = request.extras["code_verifier"]
        sent_challenge = parse_qs(urlparse(request.url).query)["code_challenge"][0]

        expected = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
            .decode("ascii")
            .rstrip("=")
        )
        self.assertEqual(sent_challenge, expected)
        self.assertNotEqual(verifier, sent_challenge)
        self.assertNotIn("=", sent_challenge)

    def test_each_authorize_request_uses_a_fresh_verifier(self):
        first = XOAuth().build_authorize_request("a").extras["code_verifier"]
        second = XOAuth().build_authorize_request("b").extras["code_verifier"]
        self.assertNotEqual(first, second)

    @responses.activate
    def test_code_exchange_sends_verifier_and_client_credentials(self):
        responses.add(
            responses.POST,
            XOAuth.token_endpoint,
            json={
                "access_token": "new-access",
                "refresh_token": "new-refresh",
                "expires_in": 7200,
                "scope": "tweet.read tweet.write offline.access",
            },
            status=200,
        )

        bundle = XOAuth().exchange_code("auth-code", {"code_verifier": "verifier-abc"})

        self.assertEqual(bundle.access_token, "new-access")
        self.assertEqual(bundle.refresh_token, "new-refresh")
        self.assertEqual(bundle.expires_in, 7200)
        self.assertIn("offline.access", bundle.scopes)

        sent = parse_qs(responses.calls[0].request.body)
        self.assertEqual(sent["grant_type"], ["authorization_code"])
        self.assertEqual(sent["code"], ["auth-code"])
        self.assertEqual(sent["code_verifier"], ["verifier-abc"])
        # X requires HTTP Basic auth for confidential clients.
        self.assertTrue(responses.calls[0].request.headers["Authorization"].startswith("Basic "))

    def test_code_exchange_without_a_verifier_is_refused(self):
        with self.assertRaises(OAuthError):
            XOAuth().exchange_code("auth-code", {})

    @responses.activate
    def test_refresh_returns_the_rotated_token(self):
        responses.add(
            responses.POST,
            XOAuth.token_endpoint,
            json={
                "access_token": "rotated-access",
                "refresh_token": "rotated-refresh",
                "expires_in": 7200,
            },
            status=200,
        )

        bundle = XOAuth().refresh("old-refresh")

        self.assertEqual(bundle.refresh_token, "rotated-refresh")
        sent = parse_qs(responses.calls[0].request.body)
        self.assertEqual(sent["grant_type"], ["refresh_token"])
        self.assertEqual(sent["refresh_token"], ["old-refresh"])

    @responses.activate
    def test_token_error_is_wrapped(self):
        responses.add(
            responses.POST, XOAuth.token_endpoint, json={"error": "invalid_grant"}, status=400
        )

        with self.assertRaises(OAuthError) as caught:
            XOAuth().refresh("stale")

        self.assertIn("invalid_grant", str(caught.exception))

    @responses.activate
    def test_profile_lookup_parses_handle(self):
        responses.add(
            responses.GET,
            XOAuth.me_endpoint,
            json={"data": {"id": "1234", "username": "ahmad", "name": "Ahmad Ali"}},
            status=200,
        )

        profile = XOAuth().fetch_profile("token")

        self.assertEqual(profile.remote_user_id, "1234")
        self.assertEqual(profile.handle, "@ahmad")
        self.assertEqual(profile.display_name, "Ahmad Ali")

    @override_settings(X_CLIENT_ID="", X_CLIENT_SECRET="")
    def test_unconfigured_provider_explains_itself(self):
        with self.assertRaises(OAuthError) as caught:
            XOAuth().build_authorize_request("state")

        self.assertIn("X_CLIENT_ID", str(caught.exception))


@override_settings(OAUTH_REDIRECT_BASE="http://localhost:8080", **LI_CREDENTIALS)
class LinkedInOAuthTests(TestCase):
    def test_authorize_url_requests_the_posting_scope(self):
        request = LinkedInOAuth().build_authorize_request("state-xyz")
        query = parse_qs(urlparse(request.url).query)

        self.assertEqual(query["client_id"], ["li-client"])
        self.assertIn("w_member_social", query["scope"][0])
        self.assertIn("openid", query["scope"][0])
        # LinkedIn does not use PKCE.
        self.assertNotIn("code_challenge", query)
        self.assertEqual(request.extras, {})

    @responses.activate
    def test_code_exchange_sends_the_client_secret_in_the_body(self):
        responses.add(
            responses.POST,
            LinkedInOAuth.token_endpoint,
            json={"access_token": "li-access", "expires_in": 5184000},
            status=200,
        )

        bundle = LinkedInOAuth().exchange_code("code", {})

        self.assertEqual(bundle.access_token, "li-access")
        # ~60 days, and no refresh token — the lifecycle trap this project
        # warns about.
        self.assertEqual(bundle.expires_in, 5184000)
        self.assertEqual(bundle.refresh_token, "")

        sent = parse_qs(responses.calls[0].request.body)
        self.assertEqual(sent["client_secret"], ["li-secret"])

    @responses.activate
    def test_profile_lookup_builds_the_author_urn(self):
        """Every LinkedIn post body must carry this as its author."""
        responses.add(
            responses.GET,
            LinkedInOAuth.userinfo_endpoint,
            json={"sub": "abc123", "name": "Ahmad Ali"},
            status=200,
        )

        profile = LinkedInOAuth().fetch_profile("token")

        self.assertEqual(profile.remote_user_id, "abc123")
        self.assertEqual(profile.author_urn, "urn:li:person:abc123")

    @responses.activate
    def test_profile_lookup_without_a_sub_yields_no_urn(self):
        responses.add(
            responses.GET, LinkedInOAuth.userinfo_endpoint, json={"name": "No Sub"}, status=200
        )

        profile = LinkedInOAuth().fetch_profile("token")

        self.assertEqual(profile.author_urn, "")

    @responses.activate
    def test_profile_failure_is_wrapped(self):
        responses.add(
            responses.GET, LinkedInOAuth.userinfo_endpoint, json={"message": "nope"}, status=403
        )

        with self.assertRaises(OAuthError):
            LinkedInOAuth().fetch_profile("token")


class ProviderRegistryTests(TestCase):
    def test_known_platforms_resolve(self):
        self.assertIsInstance(get_provider(Platform.X), XOAuth)
        self.assertIsInstance(get_provider(Platform.LINKEDIN), LinkedInOAuth)

    def test_unknown_platform_raises(self):
        with self.assertRaises(OAuthError):
            get_provider("mastodon")


@override_settings(OAUTH_REDIRECT_BASE="http://localhost:8080", **X_CREDENTIALS)
class ConnectFlowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("ahmad", password="test-pass-123")

    def test_state_is_stored_server_side_and_consumed_once(self):
        """The state is what authenticates the callback, so it must be single use."""
        url = start_connect(Platform.X, self.user.id)
        state = parse_qs(urlparse(url).query)["state"][0]

        payload = pop_state(state)
        self.assertEqual(payload["user_id"], self.user.id)
        self.assertEqual(payload["platform"], Platform.X)
        self.assertIn("code_verifier", payload["extras"])

        with self.assertRaises(OAuthError):
            pop_state(state)

    def test_unknown_state_is_rejected(self):
        with self.assertRaises(OAuthError):
            pop_state("never-issued")

    @responses.activate
    def test_complete_connect_creates_the_account(self):
        responses.add(
            responses.POST,
            XOAuth.token_endpoint,
            json={"access_token": "a", "refresh_token": "r", "expires_in": 7200},
            status=200,
        )
        responses.add(
            responses.GET,
            XOAuth.me_endpoint,
            json={"data": {"id": "1234", "username": "ahmad", "name": "Ahmad Ali"}},
            status=200,
        )

        account = complete_connect(
            Platform.X,
            "code",
            {"user_id": self.user.id, "extras": {"code_verifier": "v"}},
        )

        self.assertEqual(account.remote_user_id, "1234")
        self.assertEqual(account.handle, "@ahmad")
        self.assertEqual(account.access_token, "a")
        self.assertEqual(account.status, SocialAccount.Status.ACTIVE)
        self.assertIsNotNone(account.expires_at)

    @responses.activate
    def test_reconnecting_updates_the_existing_account(self):
        existing = SocialAccount.objects.create(
            user=self.user,
            platform=Platform.X,
            remote_user_id="1234",
            access_token="old",
            status=SocialAccount.Status.NEEDS_REAUTH,
            last_error="expired",
        )
        responses.add(
            responses.POST,
            XOAuth.token_endpoint,
            json={"access_token": "fresh", "refresh_token": "r2", "expires_in": 7200},
            status=200,
        )
        responses.add(
            responses.GET,
            XOAuth.me_endpoint,
            json={"data": {"id": "1234", "username": "ahmad", "name": "Ahmad Ali"}},
            status=200,
        )

        account = complete_connect(
            Platform.X, "code", {"user_id": self.user.id, "extras": {"code_verifier": "v"}}
        )

        self.assertEqual(account.pk, existing.pk)
        self.assertEqual(SocialAccount.objects.count(), 1)
        self.assertEqual(account.access_token, "fresh")
        self.assertEqual(account.status, SocialAccount.Status.ACTIVE)
        self.assertEqual(account.last_error, "")


@override_settings(**X_CREDENTIALS, **LI_CREDENTIALS)
class EnsureFreshTokenTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ahmad", password="test-pass-123")

    def make_account(self, *, platform=Platform.X, expires_in_hours=24, refresh_token="r"):
        return SocialAccount.objects.create(
            user=self.user,
            platform=platform,
            remote_user_id=f"{platform}-1",
            access_token="current-access",
            refresh_token=refresh_token,
            expires_at=timezone.now() + timedelta(hours=expires_in_hours),
        )

    @responses.activate
    def test_a_valid_token_is_returned_without_any_http_call(self):
        account = self.make_account(expires_in_hours=24)

        token = ensure_fresh_token(account.id)

        self.assertEqual(token, "current-access")
        self.assertEqual(len(responses.calls), 0)

    @responses.activate
    def test_an_expiring_token_is_refreshed(self):
        account = self.make_account(expires_in_hours=0)
        responses.add(
            responses.POST,
            XOAuth.token_endpoint,
            json={"access_token": "refreshed", "refresh_token": "rotated", "expires_in": 7200},
            status=200,
        )

        token = ensure_fresh_token(account.id)

        self.assertEqual(token, "refreshed")
        account.refresh_from_db()
        self.assertEqual(account.access_token, "refreshed")

    @responses.activate
    def test_the_rotated_refresh_token_is_persisted(self):
        """X invalidates the old refresh token, so losing the new one is fatal."""
        account = self.make_account(expires_in_hours=0, refresh_token="original")
        responses.add(
            responses.POST,
            XOAuth.token_endpoint,
            json={"access_token": "a2", "refresh_token": "rotated-once", "expires_in": 7200},
            status=200,
        )

        ensure_fresh_token(account.id)

        account.refresh_from_db()
        self.assertEqual(account.refresh_token, "rotated-once")

    @responses.activate
    def test_a_refresh_response_without_a_new_refresh_token_keeps_the_old_one(self):
        """LinkedIn omits the field; blanking it would break the connection."""
        account = self.make_account(
            platform=Platform.LINKEDIN, expires_in_hours=0, refresh_token="keep-me"
        )
        responses.add(
            responses.POST,
            LinkedInOAuth.token_endpoint,
            json={"access_token": "a2", "expires_in": 5184000},
            status=200,
        )

        ensure_fresh_token(account.id)

        account.refresh_from_db()
        self.assertEqual(account.refresh_token, "keep-me")

    def test_no_refresh_token_flags_the_account_for_reconnection(self):
        account = self.make_account(expires_in_hours=0, refresh_token="")

        with self.assertRaises(TokenRefreshError):
            ensure_fresh_token(account.id)

        account.refresh_from_db()
        self.assertEqual(account.status, SocialAccount.Status.NEEDS_REAUTH)
        self.assertIn("expired", account.last_error.lower())

    @responses.activate
    def test_a_rejected_refresh_flags_the_account(self):
        account = self.make_account(expires_in_hours=0)
        responses.add(
            responses.POST, XOAuth.token_endpoint, json={"error": "invalid_grant"}, status=400
        )

        with self.assertRaises(TokenRefreshError):
            ensure_fresh_token(account.id)

        account.refresh_from_db()
        self.assertEqual(account.status, SocialAccount.Status.NEEDS_REAUTH)

    def test_an_account_with_no_token_at_all_is_refused(self):
        account = self.make_account(expires_in_hours=24)
        SocialAccount.objects.filter(pk=account.pk).update(access_token="")

        with self.assertRaises(TokenRefreshError):
            ensure_fresh_token(account.id)

        account.refresh_from_db()
        self.assertEqual(account.status, SocialAccount.Status.NEEDS_REAUTH)

    def test_the_reauth_flag_survives_the_transaction_rollback(self):
        """Regression: the flag used to be written inside the atomic block that
        then raised, so the rollback discarded it and the account stayed active
        while every post silently failed."""
        account = self.make_account(expires_in_hours=0, refresh_token="")

        with self.assertRaises(TokenRefreshError):
            ensure_fresh_token(account.id)

        # Read straight from the database, not the in-memory instance.
        self.assertEqual(
            SocialAccount.objects.values_list("status", flat=True).get(pk=account.pk),
            SocialAccount.Status.NEEDS_REAUTH,
        )
        self.assertTrue(
            SocialAccount.objects.values_list("last_error", flat=True).get(pk=account.pk)
        )


class TokenEncryptionTests(TestCase):
    """Tokens must not be readable in the database.

    A leaked dump would otherwise hand over full posting rights to the
    connected accounts.
    """

    def setUp(self):
        self.user = User.objects.create_user("ahmad", password="test-pass-123")

    def test_tokens_are_ciphertext_at_rest_but_plaintext_in_python(self):
        from django.db import connection

        account = SocialAccount.objects.create(
            user=self.user,
            platform=Platform.X,
            remote_user_id="1234",
            access_token="super-secret-token",
            refresh_token="super-secret-refresh",
        )

        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT access_token, refresh_token FROM accounts_socialaccount WHERE id = %s",
                [account.pk],
            )
            stored_access, stored_refresh = cursor.fetchone()

        self.assertNotEqual(stored_access, "super-secret-token")
        self.assertNotIn("super-secret", stored_access)
        self.assertNotIn("super-secret", stored_refresh)

        account.refresh_from_db()
        self.assertEqual(account.access_token, "super-secret-token")
        self.assertEqual(account.refresh_token, "super-secret-refresh")

    def test_tokens_are_never_exposed_through_the_serializer(self):
        from accounts.serializers import SocialAccountSerializer

        account = SocialAccount.objects.create(
            user=self.user,
            platform=Platform.X,
            remote_user_id="1234",
            access_token="super-secret-token",
        )

        payload = json.dumps(SocialAccountSerializer(account).data)

        self.assertNotIn("access_token", payload)
        self.assertNotIn("super-secret-token", payload)
