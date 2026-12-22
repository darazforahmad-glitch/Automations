"""Concrete delivery channels.

ntfy is the recommended one for a personal setup: a topic name is the whole
configuration, and the phone app pushes immediately with no bot to register and
no SMTP to debug.
"""

import logging

import requests
from django.conf import settings
from django.core.mail import send_mail

from .base import Notification, NotificationChannel, Severity

logger = logging.getLogger("notifications")

REQUEST_TIMEOUT = 15


class ConsoleChannel(NotificationChannel):
    """Writes to the log. The default, and the fallback when nothing else is set."""

    name = "console"

    def send(self, notification: Notification) -> None:
        level = {
            Severity.INFO: logging.INFO,
            Severity.WARNING: logging.WARNING,
            Severity.CRITICAL: logging.ERROR,
        }[notification.severity]
        logger.log(level, "%s", notification.as_text())


class NtfyChannel(NotificationChannel):
    """Push via ntfy.sh (or a self-hosted instance)."""

    name = "ntfy"

    def is_configured(self) -> bool:
        return bool(settings.NTFY_TOPIC)

    def send(self, notification: Notification) -> None:
        server = settings.NTFY_SERVER.rstrip("/")
        headers = {
            "Title": notification.title,
            # ntfy maps these to notification importance on the device.
            "Priority": {
                Severity.INFO: "default",
                Severity.WARNING: "high",
                Severity.CRITICAL: "urgent",
            }[notification.severity],
            "Tags": notification.severity.value,
        }
        if notification.url:
            headers["Click"] = notification.url

        response = requests.post(
            f"{server}/{settings.NTFY_TOPIC}",
            data=notification.body.encode("utf-8") or notification.title.encode("utf-8"),
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()


class TelegramChannel(NotificationChannel):
    name = "telegram"

    def is_configured(self) -> bool:
        return bool(settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID)

    def send(self, notification: Notification) -> None:
        response = requests.post(
            f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage",
            json={
                "chat_id": settings.TELEGRAM_CHAT_ID,
                "text": notification.as_text(),
                "disable_web_page_preview": True,
            },
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()


class EmailChannel(NotificationChannel):
    name = "email"

    def is_configured(self) -> bool:
        return bool(settings.NOTIFY_EMAIL_TO and settings.DEFAULT_FROM_EMAIL)

    def send(self, notification: Notification) -> None:
        send_mail(
            subject=f"[{notification.severity.value}] {notification.title}",
            message=notification.as_text(),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[settings.NOTIFY_EMAIL_TO],
            fail_silently=False,
        )


CHANNELS: dict[str, type[NotificationChannel]] = {
    ConsoleChannel.name: ConsoleChannel,
    NtfyChannel.name: NtfyChannel,
    TelegramChannel.name: TelegramChannel,
    EmailChannel.name: EmailChannel,
}
