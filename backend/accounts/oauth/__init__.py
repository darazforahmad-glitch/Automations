from core.enums import Platform

from .base import OAuthError, OAuthProvider, RemoteProfile, TokenBundle
from .linkedin import LinkedInOAuth
from .x import XOAuth

_PROVIDERS: dict[str, type[OAuthProvider]] = {
    Platform.X: XOAuth,
    Platform.LINKEDIN: LinkedInOAuth,
}


def get_provider(platform: str) -> OAuthProvider:
    try:
        return _PROVIDERS[platform]()
    except KeyError:
        raise OAuthError(f"Unsupported platform: {platform}") from None


__all__ = [
    "LinkedInOAuth",
    "OAuthError",
    "OAuthProvider",
    "RemoteProfile",
    "TokenBundle",
    "XOAuth",
    "get_provider",
]
