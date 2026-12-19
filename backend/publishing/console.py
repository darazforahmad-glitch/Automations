"""A publisher that writes to the log instead of the internet.

This is the default (``DRY_RUN_PUBLISHING=True``) and the whole reason the
scheduler can be trusted before any OAuth app exists: the queue, the dispatcher,
retries and the state machine can all be exercised end to end without posting
anything real.
"""

import logging
import uuid

from .base import BasePublisher, PublishResult

logger = logging.getLogger("publishing")


class DryRunPublisher(BasePublisher):
    platform = "dry-run"

    def publish(self, text: str) -> PublishResult:
        fake_id = f"dryrun-{uuid.uuid4().hex[:12]}"
        logger.info(
            "[DRY RUN] would publish to %s (%s)\n--- %d chars ---\n%s\n---",
            self.account.platform,
            self.account.handle or self.account.remote_user_id,
            len(text),
            text,
        )
        return PublishResult(
            remote_id=fake_id,
            permalink=f"https://example.invalid/{fake_id}",
            raw={"dry_run": True, "characters": len(text)},
        )
