"""The scheduled account-maintenance tasks.

The expiry warning is the project's most important alert: LinkedIn's
self-serve tier issues a 60-day token with no refresh path, so without this the
automation stops dead two months in with no error.
"""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import SocialAccount
from accounts.tasks import refresh_expiring_tokens, warn_about_expiring_tokens
from accounts.services import TokenRefreshError
from core.enums import Platform

User = get_user_model()


@override_settings(
    NOTIFY_CHANNELS=["console"],
    NOTIFY_THROTTLE_SECONDS=0,
    TOKEN_EXPIRY_WARNING_DAYS=7,
)
class ExpiryWarningTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("ahmad", password="test-pass-123")

    def make_account(self, *, platform, days, refresh_token=""):
        return SocialAccount.objects.create(
            user=self.user,
            platform=platform,
            remote_user_id=f"{platform}-{days}",
            handle=f"handle-{days}",
            access_token="token",
            refresh_token=refresh_token,
            # The extra hour keeps expires_in_days deterministic. It truncates
            # (timedelta.days floors), so an exact `days` delta reads back as
            # days - 1 once a few microseconds have passed. Flooring is the
            # right direction for a deadline — it understates time remaining —
            # so the buffer belongs in the test, not the property.
            expires_at=timezone.now() + timedelta(days=days, hours=1),
        )

    def test_warns_about_a_token_that_cannot_refresh_itself(self):
        account = self.make_account(platform=Platform.LINKEDIN, days=3)

        with patch("accounts.tasks.notify") as notify:
            result = warn_about_expiring_tokens()

        self.assertEqual(len(result["warned"]), 1)
        notify.assert_called_once()
        title = notify.call_args.args[0]
        self.assertIn("Reconnect", title)
        self.assertEqual(notify.call_args.kwargs["key"], f"token-expiry:{account.pk}:3")

    def test_does_not_warn_about_an_account_that_refreshes_itself(self):
        """X renews indefinitely via offline.access — nothing to tell anyone."""
        self.make_account(platform=Platform.X, days=1, refresh_token="refresh-me")

        with patch("accounts.tasks.notify") as notify:
            result = warn_about_expiring_tokens()

        self.assertEqual(result["warned"], [])
        notify.assert_not_called()

    def test_does_not_warn_outside_the_warning_window(self):
        self.make_account(platform=Platform.LINKEDIN, days=30)

        with patch("accounts.tasks.notify") as notify:
            result = warn_about_expiring_tokens()

        self.assertEqual(result["warned"], [])
        notify.assert_not_called()

    def test_escalates_to_critical_close_to_expiry(self):
        from notifications import Severity

        self.make_account(platform=Platform.LINKEDIN, days=1)

        with patch("accounts.tasks.notify") as notify:
            warn_about_expiring_tokens()

        self.assertEqual(notify.call_args.kwargs["severity"], Severity.CRITICAL)

    def test_notification_actually_reaches_a_channel(self):
        """Wiring check: the real notify(), not a mock, must deliver."""
        self.make_account(platform=Platform.LINKEDIN, days=2)

        with patch("notifications.channels.ConsoleChannel.send") as send:
            warn_about_expiring_tokens()

        send.assert_called_once()
        notification = send.call_args.args[0]
        self.assertIn("Reconnect", notification.title)


class TokenRefreshTaskTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ahmad", password="test-pass-123")

    def test_refreshes_only_accounts_with_a_refresh_token(self):
        refreshable = SocialAccount.objects.create(
            user=self.user,
            platform=Platform.X,
            remote_user_id="x-1",
            access_token="old",
            refresh_token="refresh-me",
            expires_at=timezone.now() + timedelta(hours=1),
        )
        SocialAccount.objects.create(
            user=self.user,
            platform=Platform.LINKEDIN,
            remote_user_id="li-1",
            access_token="old",
            refresh_token="",
            expires_at=timezone.now() + timedelta(hours=1),
        )

        with patch("accounts.tasks.ensure_fresh_token") as ensure:
            result = refresh_expiring_tokens()

        self.assertEqual(result, {"refreshed": 1, "failed": 0})
        ensure.assert_called_once_with(refreshable.id)

    def test_counts_failures_without_raising(self):
        SocialAccount.objects.create(
            user=self.user,
            platform=Platform.X,
            remote_user_id="x-1",
            access_token="old",
            refresh_token="refresh-me",
            expires_at=timezone.now() + timedelta(hours=1),
        )

        with patch(
            "accounts.tasks.ensure_fresh_token",
            side_effect=TokenRefreshError("revoked"),
        ):
            result = refresh_expiring_tokens()

        self.assertEqual(result, {"refreshed": 0, "failed": 1})

    def test_ignores_accounts_that_are_not_due(self):
        SocialAccount.objects.create(
            user=self.user,
            platform=Platform.X,
            remote_user_id="x-1",
            access_token="fresh",
            refresh_token="refresh-me",
            expires_at=timezone.now() + timedelta(days=20),
        )

        with patch("accounts.tasks.ensure_fresh_token") as ensure:
            result = refresh_expiring_tokens()

        self.assertEqual(result["refreshed"], 0)
        ensure.assert_not_called()
