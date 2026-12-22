"""Account connection and token lifecycle."""

import logging
import secrets
from datetime import timedelta

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from .models import SocialAccount
from .oauth import OAuthError, TokenBundle, get_provider

logger = logging.getLogger(__name__)

STATE_TTL_SECONDS = 600
STATE_CACHE_PREFIX = "oauth:state:"


class TokenRefreshError(Exception):
    """The account's token could not be renewed without the user."""


def _state_key(state: str) -> str:
    return f"{STATE_CACHE_PREFIX}{state}"


def start_connect(platform: str, user_id: int) -> str:
    """Return the provider authorize URL and stash the CSRF state server-side."""
    provider = get_provider(platform)
    state = secrets.token_urlsafe(32)
    request = provider.build_authorize_request(state)
    cache.set(
        _state_key(state),
        {"platform": platform, "user_id": user_id, "extras": request.extras},
        timeout=STATE_TTL_SECONDS,
    )
    return request.url


def pop_state(state: str) -> dict:
    """Consume a stored state exactly once."""
    key = _state_key(state)
    payload = cache.get(key)
    if payload is None:
        raise OAuthError("Authorization state is missing or expired — start over.")
    cache.delete(key)
    return payload


def apply_tokens(account: SocialAccount, bundle: TokenBundle) -> None:
    """Copy a token bundle onto the account without clobbering what it omits."""
    account.access_token = bundle.access_token
    # X rotates refresh tokens on every use and returns the new one. LinkedIn
    # omits the field entirely, in which case keep whatever we already had.
    if bundle.refresh_token:
        account.refresh_token = bundle.refresh_token
    if bundle.expires_in:
        account.expires_at = timezone.now() + timedelta(seconds=bundle.expires_in)
    if bundle.scopes:
        account.scopes = bundle.scopes
    account.status = SocialAccount.Status.ACTIVE
    account.last_error = ""


@transaction.atomic
def complete_connect(platform: str, code: str, state_payload: dict) -> SocialAccount:
    """Exchange the callback code and upsert the resulting account."""
    provider = get_provider(platform)
    bundle = provider.exchange_code(code, state_payload.get("extras") or {})
    profile = provider.fetch_profile(bundle.access_token)

    if not profile.remote_user_id:
        raise OAuthError(f"{platform} did not return a user id")

    account, _created = SocialAccount.objects.select_for_update().get_or_create(
        user_id=state_payload["user_id"],
        platform=platform,
        remote_user_id=profile.remote_user_id,
    )
    account.handle = profile.handle
    account.display_name = profile.display_name
    if profile.author_urn:
        account.author_urn = profile.author_urn
    apply_tokens(account, bundle)
    account.save()
    logger.info("Connected %s account %s", platform, account.handle or account.remote_user_id)
    return account


class _NeedsReauth(Exception):
    """Internal signal: the connection cannot be repaired without the user.

    Raised inside the locked transaction and handled outside it, because the
    rollback would otherwise discard the status update (see below).
    """


def _flag_for_reauth(account_id: int, reason: str) -> None:
    """Record that an account must be reconnected.

    This has to run *outside* the transaction that discovered the problem.
    Writing the status and then raising from inside `atomic()` rolls the write
    back with everything else, so the account stays `active`, the UI never shows
    "needs reconnection", and the only symptom is posts quietly failing. A bare
    queryset update is used because the in-memory instance belongs to the
    rolled-back transaction.
    """
    SocialAccount.objects.filter(pk=account_id).update(
        status=SocialAccount.Status.NEEDS_REAUTH,
        last_error=reason[:2000],
        updated_at=timezone.now(),
    )


def ensure_fresh_token(account_id: int) -> str:
    """Return a usable access token for the account, refreshing if necessary.

    The row is locked for the duration so two concurrent publishes cannot both
    spend the same single-use X refresh token — one would invalidate the other
    and silently break the connection.
    """
    try:
        with transaction.atomic():
            account = SocialAccount.objects.select_for_update().get(pk=account_id)

            if not account.needs_refresh():
                if not account.access_token:
                    raise _NeedsReauth(f"{account} has no access token — reconnect it.")
                return account.access_token

            if not account.can_refresh:
                raise _NeedsReauth(
                    f"{account} needs to be reconnected — its token expired and "
                    f"{account.platform} issued no refresh token."
                )

            provider = get_provider(account.platform)
            try:
                bundle = provider.refresh(account.refresh_token)
            except OAuthError as exc:
                raise _NeedsReauth(str(exc)) from exc

            apply_tokens(account, bundle)
            account.save()
            logger.info("Refreshed token for %s", account)
            return account.access_token
    except _NeedsReauth as exc:
        _flag_for_reauth(account_id, str(exc))
        logger.warning("Account %s needs re-authorization: %s", account_id, exc)
        raise TokenRefreshError(str(exc)) from exc
