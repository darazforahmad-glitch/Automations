"""X (Twitter) OAuth 2.0 Authorization Code flow with PKCE.

X requires PKCE even for confidential clients, and rotates the refresh token on
every refresh — the new one must be persisted or the connection dies.
"""

import base64
import hashlib
import secrets
from urllib.parse import urlencode

import requests
from django.conf import settings

from core.enums import Platform

from .base import (
    REQUEST_TIMEOUT,
    AuthorizeRequest,
    OAuthError,
    OAuthProvider,
    RemoteProfile,
    TokenBundle,
)


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:128]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


class XOAuth(OAuthProvider):
    platform = Platform.X
    authorize_endpoint = "https://x.com/i/oauth2/authorize"
    token_endpoint = "https://api.x.com/2/oauth2/token"
    me_endpoint = "https://api.x.com/2/users/me"
    # offline.access is what gets us a refresh token; without it the connection
    # expires in two hours and never comes back.
    scopes = ["tweet.read", "tweet.write", "users.read", "offline.access"]

    @property
    def client_id(self) -> str:
        return settings.X_CLIENT_ID

    @property
    def client_secret(self) -> str:
        return settings.X_CLIENT_SECRET

    def build_authorize_request(self, state: str) -> AuthorizeRequest:
        self.ensure_configured()
        verifier, challenge = _pkce_pair()
        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": " ".join(self.scopes),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return AuthorizeRequest(
            url=f"{self.authorize_endpoint}?{urlencode(params)}",
            state=state,
            extras={"code_verifier": verifier},
        )

    def exchange_code(self, code: str, extras: dict[str, str]) -> TokenBundle:
        self.ensure_configured()
        verifier = extras.get("code_verifier")
        if not verifier:
            raise OAuthError("Missing PKCE code_verifier for the X callback")
        return self._post_token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
                "code_verifier": verifier,
                "client_id": self.client_id,
            },
            auth=(self.client_id, self.client_secret),
        )

    def refresh(self, refresh_token: str) -> TokenBundle:
        self.ensure_configured()
        return self._post_token(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self.client_id,
            },
            auth=(self.client_id, self.client_secret),
        )

    def fetch_profile(self, access_token: str) -> RemoteProfile:
        response = requests.get(
            self.me_endpoint,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=REQUEST_TIMEOUT,
        )
        if response.status_code >= 400:
            raise OAuthError(
                f"X profile lookup failed ({response.status_code}): {response.text[:300]}"
            )
        data = response.json().get("data", {})
        return RemoteProfile(
            remote_user_id=str(data.get("id", "")),
            handle=f"@{data['username']}" if data.get("username") else "",
            display_name=data.get("name", ""),
        )
