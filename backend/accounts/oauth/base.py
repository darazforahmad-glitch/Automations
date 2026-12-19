"""Shared plumbing for the LinkedIn and X OAuth 2.0 flows."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

import requests
from django.conf import settings

REQUEST_TIMEOUT = 20


class OAuthError(Exception):
    """Raised when a provider rejects an authorization or token request."""


@dataclass
class TokenBundle:
    access_token: str
    refresh_token: str = ""
    expires_in: int | None = None
    scopes: list[str] = field(default_factory=list)


@dataclass
class RemoteProfile:
    remote_user_id: str
    handle: str = ""
    display_name: str = ""
    author_urn: str = ""


@dataclass
class AuthorizeRequest:
    """An authorize URL plus whatever must survive until the callback."""

    url: str
    state: str
    extras: dict[str, str] = field(default_factory=dict)


class OAuthProvider(ABC):
    platform: str
    authorize_endpoint: str
    token_endpoint: str
    scopes: list[str] = []

    @property
    def client_id(self) -> str:
        raise NotImplementedError

    @property
    def client_secret(self) -> str:
        raise NotImplementedError

    @property
    def redirect_uri(self) -> str:
        base = settings.OAUTH_REDIRECT_BASE.rstrip("/")
        return f"{base}/api/v1/accounts/{self.platform}/callback/"

    def ensure_configured(self) -> None:
        if not self.client_id or not self.client_secret:
            raise OAuthError(
                f"{self.platform} is not configured — set "
                f"{self.platform.upper()}_CLIENT_ID and "
                f"{self.platform.upper()}_CLIENT_SECRET in your .env"
            )

    @abstractmethod
    def build_authorize_request(self, state: str) -> AuthorizeRequest: ...

    @abstractmethod
    def exchange_code(self, code: str, extras: dict[str, str]) -> TokenBundle: ...

    @abstractmethod
    def fetch_profile(self, access_token: str) -> RemoteProfile: ...

    def refresh(self, refresh_token: str) -> TokenBundle:
        raise OAuthError(f"{self.platform} does not support token refresh")

    # -- helpers ------------------------------------------------------------

    def _post_token(self, data: dict, auth: tuple[str, str] | None = None) -> TokenBundle:
        response = requests.post(
            self.token_endpoint,
            data=data,
            auth=auth,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=REQUEST_TIMEOUT,
        )
        if response.status_code >= 400:
            raise OAuthError(
                f"{self.platform} token request failed "
                f"({response.status_code}): {response.text[:500]}"
            )
        payload = response.json()
        scope = payload.get("scope", "")
        return TokenBundle(
            access_token=payload["access_token"],
            refresh_token=payload.get("refresh_token", ""),
            expires_in=payload.get("expires_in"),
            scopes=scope.split() if isinstance(scope, str) else list(scope),
        )
