"""Publish to LinkedIn via the versioned Posts API."""

import logging
import re

from django.conf import settings

from core.enums import Platform

from .base import BasePublisher, PublishError, PublishResult, classify_http_error

logger = logging.getLogger("publishing")

POSTS_ENDPOINT = "https://api.linkedin.com/rest/posts"

# LinkedIn's "Little Text" format treats these as control characters in the
# `commentary` field and rejects (422) any post that uses them unescaped. This
# is the single most common reason a LinkedIn post fails that looked fine on X.
_RESERVED = r"\|{}@[]()<>#*_~"
_RESERVED_RE = re.compile(f"([{re.escape(_RESERVED)}])")


def escape_commentary(text: str) -> str:
    return _RESERVED_RE.sub(r"\\\1", text)


class LinkedInPublisher(BasePublisher):
    platform = Platform.LINKEDIN

    def publish(self, text: str) -> PublishResult:
        if not self.account.author_urn:
            raise PublishError(
                "This LinkedIn account has no author URN — reconnect it so the "
                "profile lookup can run.",
                retryable=False,
                needs_reauth=True,
            )

        payload = {
            "author": self.account.author_urn,
            "commentary": escape_commentary(text),
            "visibility": "PUBLIC",
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": [],
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        }

        response = self._post_json(
            POSTS_ENDPOINT,
            payload,
            {
                "Authorization": f"Bearer {self.access_token}",
                "Content-Type": "application/json",
                "LinkedIn-Version": settings.LINKEDIN_API_VERSION,
                "X-Restli-Protocol-Version": "2.0.0",
            },
        )

        if response.status_code >= 400:
            raise classify_http_error(
                response.status_code, response.text, response.headers
            )

        # The new post's URN comes back in a header, not the (empty) body.
        post_urn = response.headers.get("x-restli-id") or response.headers.get(
            "X-RestLi-Id", ""
        )
        return PublishResult(
            remote_id=post_urn,
            permalink=(
                f"https://www.linkedin.com/feed/update/{post_urn}/" if post_urn else ""
            ),
            raw={"status_code": response.status_code, "urn": post_urn},
        )
