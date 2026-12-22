"""Sending a notification to every configured channel."""

import hashlib
import logging

from django.conf import settings
from django.core.cache import cache

from .base import Notification, Severity
from .channels import CHANNELS, ConsoleChannel

logger = logging.getLogger("notifications")

THROTTLE_CACHE_PREFIX = "notify:sent:"


def _throttle_key(notification: Notification) -> str:
    raw = notification.key or f"{notification.severity}:{notification.title}"
    digest = hashlib.sha256(raw.encode()).hexdigest()[:24]
    return f"{THROTTLE_CACHE_PREFIX}{digest}"


def _already_sent_recently(notification: Notification) -> bool:
    """True if this condition was notified inside the throttle window.

    ``cache.add`` is atomic, so two workers reporting the same condition at the
    same moment produce one notification rather than two.
    """
    window = settings.NOTIFY_THROTTLE_SECONDS
    if window <= 0:
        return False
    return not cache.add(_throttle_key(notification), "1", timeout=window)


def _active_channels():
    configured = []
    for name in settings.NOTIFY_CHANNELS:
        channel_class = CHANNELS.get(name)
        if channel_class is None:
            logger.warning("Unknown notification channel %r — skipping", name)
            continue
        channel = channel_class()
        if not channel.is_configured():
            logger.warning(
                "Notification channel %r is enabled but not configured — skipping",
                name,
            )
            continue
        configured.append(channel)
    return configured


def notify(
    title: str,
    body: str = "",
    *,
    severity: Severity = Severity.INFO,
    key: str = "",
    url: str = "",
    force: bool = False,
    **context,
) -> list[str]:
    """Send a notification. Returns the names of the channels that accepted it.

    Never raises. A broken webhook must not take down a publish task or a
    scheduled check — the whole point of this module is the surrounding code
    carrying on while the operator finds out.
    """
    notification = Notification(
        title=title, body=body, severity=severity, key=key, url=url, context=context
    )

    if not force and _already_sent_recently(notification):
        logger.debug("Throttled duplicate notification: %s", notification.title)
        return []

    channels = _active_channels()
    if not channels:
        # Better a log line than silence, which is the bug this module exists
        # to fix.
        channels = [ConsoleChannel()]

    delivered = []
    for channel in channels:
        try:
            channel.send(notification)
            delivered.append(channel.name)
        except Exception:  # noqa: BLE001 - delivery must never propagate
            logger.exception(
                "Notification channel %r failed to send %r",
                channel.name,
                notification.title,
            )

    return delivered
