import logging

from django.conf import settings

from accounts.models import SocialAccount
from accounts.services import ensure_fresh_token
from core.enums import Platform

from .base import BasePublisher, PublishError
from .console import DryRunPublisher
from .linkedin import LinkedInPublisher
from .x import XPublisher

logger = logging.getLogger("publishing")

_PUBLISHERS: dict[str, type[BasePublisher]] = {
    Platform.X: XPublisher,
    Platform.LINKEDIN: LinkedInPublisher,
}


def get_publisher(account: SocialAccount) -> BasePublisher:
    """Build the publisher for an account, with a fresh access token.

    While ``DRY_RUN_PUBLISHING`` is on this short-circuits to the console
    publisher and never touches the token, so the scheduler is testable against
    accounts that have not been connected yet.
    """
    if settings.DRY_RUN_PUBLISHING:
        return DryRunPublisher(account, access_token="")

    publisher_class = _PUBLISHERS.get(account.platform)
    if publisher_class is None:
        raise PublishError(
            f"No publisher registered for platform '{account.platform}'",
            retryable=False,
        )

    access_token = ensure_fresh_token(account.id)
    return publisher_class(account, access_token=access_token)
