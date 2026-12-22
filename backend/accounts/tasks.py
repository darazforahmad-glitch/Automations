import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from notifications import Severity, notify

from .models import SocialAccount
from .services import TokenRefreshError, ensure_fresh_token

logger = logging.getLogger(__name__)


@shared_task(name="accounts.refresh_expiring_tokens")
def refresh_expiring_tokens() -> dict:
    """Renew tokens that can be renewed, ahead of their expiry.

    Publishing refreshes on demand too; this just keeps connections warm so a
    scheduled post never pays the refresh cost (or discovers a dead token) at
    the moment it is due.
    """
    cutoff = timezone.now() + timedelta(hours=24)
    candidates = SocialAccount.objects.filter(
        status=SocialAccount.Status.ACTIVE,
        expires_at__lte=cutoff,
    ).exclude(refresh_token="")

    refreshed, failed = 0, 0
    for account in candidates:
        try:
            ensure_fresh_token(account.id)
            refreshed += 1
        except TokenRefreshError as exc:
            logger.warning("Token refresh failed for %s: %s", account, exc)
            failed += 1
    return {"refreshed": refreshed, "failed": failed}


@shared_task(name="accounts.warn_about_expiring_tokens")
def warn_about_expiring_tokens() -> dict:
    """Flag connections that will expire and cannot renew themselves.

    This is aimed squarely at LinkedIn: a 60-day token with no refresh path
    means the automation stops dead two months in, with no error until a post
    silently fails. Better to shout a week early.
    """
    horizon = timezone.now() + timedelta(days=settings.TOKEN_EXPIRY_WARNING_DAYS)
    at_risk = SocialAccount.objects.filter(
        status=SocialAccount.Status.ACTIVE,
        expires_at__lte=horizon,
        refresh_token="",
    )

    warned = []
    for account in at_risk:
        days = account.expires_in_days
        notify(
            f"Reconnect {account.get_platform_display()} within {days} day(s)",
            (
                f"{account} cannot refresh its own token. Once it expires, "
                f"scheduled posts to this account will start failing.\n\n"
                f"Reconnect it from the Accounts page."
            ),
            severity=Severity.CRITICAL if (days or 0) <= 2 else Severity.WARNING,
            # Keyed per account per day so the daily check nags once a day at
            # most, and escalating urgency still gets through.
            key=f"token-expiry:{account.pk}:{days}",
            url=f"{settings.FRONTEND_BASE_URL.rstrip('/')}/accounts",
            account=str(account),
            expires_in_days=days,
        )
        warned.append({"account": str(account), "expires_in_days": days})
    return {"warned": warned}
