"""Publisher interface shared by every platform."""

import time
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field

import requests

from accounts.models import SocialAccount

REQUEST_TIMEOUT = 30


@dataclass
class PublishResult:
    remote_id: str
    permalink: str = ""
    raw: dict = field(default_factory=dict)


class PublishError(Exception):
    """A publish attempt failed.

    ``retryable`` decides whether Celery should try again. Getting this wrong in
    either direction is costly: retrying a rejected post burns the daily write
    quota, while giving up on a 503 loses the post entirely.

    ``retry_after_seconds`` carries the platform's own answer to "when?", taken
    from its rate-limit headers. Without it a 429 against a 24-hour window just
    burns every remaining attempt on a half-hour backoff and fails for good.
    """

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
        needs_reauth: bool = False,
        retry_after_seconds: int | None = None,
    ):
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code
        self.needs_reauth = needs_reauth
        self.retry_after_seconds = retry_after_seconds


#: Never wait longer than this on a platform's say-so. A malformed or hostile
#: reset header should delay a post, not park it for a week.
MAX_RETRY_AFTER_SECONDS = 24 * 60 * 60


def parse_retry_after(headers: Mapping[str, str] | None) -> int | None:
    """Seconds to wait, from whichever rate-limit header the platform sent.

    ``Retry-After`` is a delta in seconds; X instead sends
    ``x-rate-limit-reset`` as a Unix timestamp. Both appear in the wild, so
    try each and take the first that parses.
    """
    if not headers:
        return None

    raw_delta = headers.get("retry-after") or headers.get("Retry-After")
    if raw_delta:
        try:
            return max(0, min(int(float(raw_delta)), MAX_RETRY_AFTER_SECONDS))
        except (TypeError, ValueError):
            pass

    raw_reset = headers.get("x-rate-limit-reset") or headers.get("X-Rate-Limit-Reset")
    if raw_reset:
        try:
            remaining = int(float(raw_reset)) - int(time.time())
        except (TypeError, ValueError):
            return None
        if remaining > 0:
            return min(remaining, MAX_RETRY_AFTER_SECONDS)
        # A reset already in the past means the window just rolled over.
        return 0

    return None


def classify_http_error(
    status_code: int, body: str, headers: Mapping[str, str] | None = None
) -> PublishError:
    """Turn an HTTP failure into a PublishError with the right retry verdict."""
    snippet = body[:500]

    if status_code in (401, 403) and "duplicate" not in body.lower():
        return PublishError(
            f"Authorization rejected ({status_code}): {snippet}",
            retryable=False,
            status_code=status_code,
            needs_reauth=status_code == 401,
        )
    if status_code == 429:
        retry_after = parse_retry_after(headers)
        suffix = f" Retry in {retry_after}s." if retry_after else ""
        return PublishError(
            f"Rate limited ({status_code}): {snippet}{suffix}",
            retryable=True,
            status_code=status_code,
            retry_after_seconds=retry_after,
        )
    if status_code >= 500:
        return PublishError(
            f"Platform error ({status_code}): {snippet}",
            retryable=True,
            status_code=status_code,
            retry_after_seconds=parse_retry_after(headers),
        )
    # Remaining 4xx are content problems — the same payload will fail again.
    return PublishError(
        f"Request rejected ({status_code}): {snippet}",
        retryable=False,
        status_code=status_code,
    )


class BasePublisher(ABC):
    platform: str

    def __init__(self, account: SocialAccount, access_token: str):
        self.account = account
        self.access_token = access_token

    @abstractmethod
    def publish(self, text: str) -> PublishResult:
        """Send the text and return the platform's identifier for it."""

    def _post_json(self, url: str, payload: dict, headers: dict) -> requests.Response:
        try:
            return requests.post(
                url, json=payload, headers=headers, timeout=REQUEST_TIMEOUT
            )
        except requests.Timeout as exc:
            raise PublishError(f"Timed out talking to {self.platform}", retryable=True) from exc
        except requests.RequestException as exc:
            raise PublishError(
                f"Network error talking to {self.platform}: {exc}", retryable=True
            ) from exc
