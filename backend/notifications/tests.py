"""Tests for notification dispatch.

The contract that matters: notify() never raises. A broken webhook must not
take down the publish task that called it.
"""

from unittest.mock import patch

import requests
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings

from notifications import Severity, notify
from notifications.base import Notification
from notifications.channels import NtfyChannel, TelegramChannel


class DispatchTests(TestCase):
    def setUp(self):
        cache.clear()

    @override_settings(NOTIFY_CHANNELS=["console"], NOTIFY_THROTTLE_SECONDS=0)
    def test_console_channel_delivers(self):
        delivered = notify("Something happened", "Details here")
        self.assertEqual(delivered, ["console"])

    @override_settings(NOTIFY_CHANNELS=[], NOTIFY_THROTTLE_SECONDS=0)
    def test_falls_back_to_console_when_nothing_is_configured(self):
        """Silence is the bug this module exists to fix, so never send nowhere."""
        delivered = notify("Still needs to be seen")
        self.assertEqual(delivered, ["console"])

    @override_settings(NOTIFY_CHANNELS=["nonsense"], NOTIFY_THROTTLE_SECONDS=0)
    def test_unknown_channel_is_skipped_not_fatal(self):
        delivered = notify("Unknown channel configured")
        self.assertEqual(delivered, ["console"])

    @override_settings(NOTIFY_CHANNELS=["ntfy"], NTFY_TOPIC="", NOTIFY_THROTTLE_SECONDS=0)
    def test_enabled_but_unconfigured_channel_is_skipped(self):
        delivered = notify("ntfy enabled without a topic")
        self.assertEqual(delivered, ["console"])

    @override_settings(
        NOTIFY_CHANNELS=["ntfy"], NTFY_TOPIC="my-topic", NOTIFY_THROTTLE_SECONDS=0
    )
    def test_channel_failure_does_not_propagate(self):
        with patch(
            "notifications.channels.requests.post",
            side_effect=requests.ConnectionError("network down"),
        ):
            delivered = notify("Should not raise")

        self.assertEqual(delivered, [])

    @override_settings(
        NOTIFY_CHANNELS=["ntfy", "console"],
        NTFY_TOPIC="my-topic",
        NOTIFY_THROTTLE_SECONDS=0,
    )
    def test_one_broken_channel_does_not_block_another(self):
        with patch(
            "notifications.channels.requests.post",
            side_effect=requests.ConnectionError("network down"),
        ):
            delivered = notify("Partial delivery")

        self.assertEqual(delivered, ["console"])


class ThrottleTests(TestCase):
    def setUp(self):
        cache.clear()

    @override_settings(NOTIFY_CHANNELS=["console"], NOTIFY_THROTTLE_SECONDS=3600)
    def test_repeat_of_the_same_key_is_suppressed(self):
        first = notify("Reconnect LinkedIn", key="token-expiry:1:7")
        second = notify("Reconnect LinkedIn", key="token-expiry:1:7")

        self.assertEqual(first, ["console"])
        self.assertEqual(second, [])

    @override_settings(NOTIFY_CHANNELS=["console"], NOTIFY_THROTTLE_SECONDS=3600)
    def test_different_keys_are_not_suppressed(self):
        """Escalating urgency must still get through the throttle."""
        self.assertEqual(notify("Reconnect", key="token-expiry:1:7"), ["console"])
        self.assertEqual(notify("Reconnect", key="token-expiry:1:2"), ["console"])

    @override_settings(NOTIFY_CHANNELS=["console"], NOTIFY_THROTTLE_SECONDS=3600)
    def test_force_bypasses_the_throttle(self):
        notify("Repeated", key="same")
        self.assertEqual(notify("Repeated", key="same", force=True), ["console"])


class ChannelPayloadTests(TestCase):
    def setUp(self):
        cache.clear()

    @override_settings(
        NTFY_SERVER="https://ntfy.example.com", NTFY_TOPIC="scheduler-alerts"
    )
    def test_ntfy_sends_title_priority_and_click_url(self):
        notification = Notification(
            title="Reconnect LinkedIn",
            body="It expires in 2 days.",
            severity=Severity.CRITICAL,
            url="https://app.example.com/accounts",
        )

        with patch("notifications.channels.requests.post") as post:
            post.return_value.raise_for_status.return_value = None
            NtfyChannel().send(notification)

        url, = post.call_args.args
        headers = post.call_args.kwargs["headers"]
        self.assertEqual(url, "https://ntfy.example.com/scheduler-alerts")
        self.assertEqual(headers["Title"], "Reconnect LinkedIn")
        self.assertEqual(headers["Priority"], "urgent")
        self.assertEqual(headers["Click"], "https://app.example.com/accounts")
        self.assertEqual(post.call_args.kwargs["data"], b"It expires in 2 days.")

    @override_settings(NTFY_SERVER="https://ntfy.sh", NTFY_TOPIC="t")
    def test_ntfy_falls_back_to_the_title_when_there_is_no_body(self):
        """An empty POST body would show as a blank push notification."""
        with patch("notifications.channels.requests.post") as post:
            post.return_value.raise_for_status.return_value = None
            NtfyChannel().send(Notification(title="Title only"))

        self.assertEqual(post.call_args.kwargs["data"], b"Title only")

    @override_settings(TELEGRAM_BOT_TOKEN="bot-token", TELEGRAM_CHAT_ID="12345")
    def test_telegram_posts_to_the_configured_chat(self):
        with patch("notifications.channels.requests.post") as post:
            post.return_value.raise_for_status.return_value = None
            TelegramChannel().send(
                Notification(title="Post failed", body="X rejected it")
            )

        self.assertIn("bot-token", post.call_args.args[0])
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["chat_id"], "12345")
        self.assertIn("Post failed", payload["text"])

    @override_settings(
        NOTIFY_CHANNELS=["email"],
        NOTIFY_EMAIL_TO="me@example.com",
        DEFAULT_FROM_EMAIL="scheduler@example.com",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        NOTIFY_THROTTLE_SECONDS=0,
    )
    def test_email_channel_sends(self):
        delivered = notify("Token expiring", "Reconnect soon", severity=Severity.WARNING)

        self.assertEqual(delivered, ["email"])
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Token expiring", mail.outbox[0].subject)
        self.assertEqual(mail.outbox[0].to, ["me@example.com"])


class NotificationFormattingTests(TestCase):
    def test_text_includes_emoji_body_and_url(self):
        text = Notification(
            title="Stuck publication",
            body="Check it by hand.",
            severity=Severity.CRITICAL,
            url="https://app.example.com/queue",
        ).as_text()

        self.assertIn("🚨", text)
        self.assertIn("Stuck publication", text)
        self.assertIn("Check it by hand.", text)
        self.assertIn("https://app.example.com/queue", text)
