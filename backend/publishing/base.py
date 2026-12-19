"""Publisher interface shared by every platform."""

from abc import ABC, abstractmethod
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
    """

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
        needs_reauth: bool = False,
    ):
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code
        self.needs_reauth = needs_reauth


def classify_http_error(status_code: int, body: str) -> PublishError:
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
        return PublishError(
            f"Rate limited ({status_code}): {snippet}",
            retryable=True,
            status_code=status_code,
        )
    if status_code >= 500:
        return PublishError(
            f"Platform error ({status_code}): {snippet}",
            retryable=True,
            status_code=status_code,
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
