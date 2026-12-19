"""LinkedIn OAuth 2.0 (3-legged) for member posting.

Requires two self-serve products on the developer app: "Sign In with LinkedIn
using OpenID Connect" (for the profile lookup) and "Share on LinkedIn" (for the
``w_member_social`` scope).

Note the lifecycle trap: unless the app is approved for the Marketing Developer
Platform, LinkedIn returns a ~60 day access token and *no* refresh token. There
is no way to renew it programmatically, so the user must reconnect. The daily
``warn_about_expiring_tokens`` task exists for exactly this.
"""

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


class LinkedInOAuth(OAuthProvider):
    platform = Platform.LINKEDIN
    authorize_endpoint = "https://www.linkedin.com/oauth/v2/authorization"
    token_endpoint = "https://www.linkedin.com/oauth/v2/accessToken"
    userinfo_endpoint = "https://api.linkedin.com/v2/userinfo"
    scopes = ["openid", "profile", "w_member_social"]

    @property
    def client_id(self) -> str:
        return settings.LINKEDIN_CLIENT_ID

    @property
    def client_secret(self) -> str:
        return settings.LINKEDIN_CLIENT_SECRET

    def build_authorize_request(self, state: str) -> AuthorizeRequest:
        self.ensure_configured()
        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": " ".join(self.scopes),
            "state": state,
        }
        return AuthorizeRequest(
            url=f"{self.authorize_endpoint}?{urlencode(params)}",
            state=state,
        )

    def exchange_code(self, code: str, extras: dict[str, str]) -> TokenBundle:
        self.ensure_configured()
        return self._post_token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            }
        )

    def refresh(self, refresh_token: str) -> TokenBundle:
        # Only available to apps approved for the Marketing Developer Platform.
        # If LinkedIn did hand us a refresh token, this works; otherwise the
        # caller falls back to prompting for re-authorization.
        self.ensure_configured()
        return self._post_token(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            }
        )

    def fetch_profile(self, access_token: str) -> RemoteProfile:
        response = requests.get(
            self.userinfo_endpoint,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=REQUEST_TIMEOUT,
        )
        if response.status_code >= 400:
            raise OAuthError(
                f"LinkedIn profile lookup failed "
                f"({response.status_code}): {response.text[:300]}"
            )
        data = response.json()
        sub = data.get("sub", "")
        return RemoteProfile(
            remote_user_id=sub,
            handle=data.get("name", ""),
            display_name=data.get("name", ""),
            # Every post body must carry this as its author.
            author_urn=f"urn:li:person:{sub}" if sub else "",
        )
