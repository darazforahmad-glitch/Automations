"""Publish to X via API v2 ``POST /2/tweets``."""

import logging

from core.enums import Platform

from .base import BasePublisher, PublishResult, classify_http_error

logger = logging.getLogger("publishing")

TWEETS_ENDPOINT = "https://api.x.com/2/tweets"


class XPublisher(BasePublisher):
    platform = Platform.X

    def publish(self, text: str) -> PublishResult:
        response = self._post_json(
            TWEETS_ENDPOINT,
            {"text": text},
            {
                "Authorization": f"Bearer {self.access_token}",
                "Content-Type": "application/json",
            },
        )

        if response.status_code >= 400:
            raise classify_http_error(
                response.status_code, response.text, response.headers
            )

        data = response.json().get("data", {})
        tweet_id = str(data.get("id", ""))
        handle = (self.account.handle or "i").lstrip("@")
        return PublishResult(
            remote_id=tweet_id,
            permalink=f"https://x.com/{handle}/status/{tweet_id}" if tweet_id else "",
            raw=data,
        )
