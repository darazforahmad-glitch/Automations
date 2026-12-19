"""Transparent encryption for OAuth tokens stored in the database.

Tokens are the one thing in this project that must never sit in plaintext: a
leaked database dump would otherwise hand over full posting rights to the
connected LinkedIn and X accounts.
"""

import base64
import hashlib
import logging
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import models

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_fernet() -> Fernet:
    key = (settings.FERNET_KEY or "").strip()
    if not key:
        if not settings.DEBUG:
            raise ImproperlyConfigured(
                "FERNET_KEY is required when DEBUG is off. Generate one with:\n"
                '  python -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"'
            )
        # Dev convenience only: derive a stable key from SECRET_KEY so a fresh
        # clone can run migrations without extra setup. Rotating SECRET_KEY
        # makes previously stored tokens unreadable, which is fine locally.
        digest = hashlib.sha256(settings.SECRET_KEY.encode()).digest()
        key = base64.urlsafe_b64encode(digest).decode()
        logger.warning("FERNET_KEY unset — using a key derived from SECRET_KEY (dev only).")
    return Fernet(key.encode())


def encrypt(value: str) -> str:
    return get_fernet().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    return get_fernet().decrypt(value.encode()).decode()


class EncryptedTextField(models.TextField):
    """TextField whose value is Fernet-encrypted on the way to the database.

    Fernet output is non-deterministic, so these columns cannot be filtered or
    indexed on. That is intentional — we only ever read tokens by row.
    """

    description = "Text transparently encrypted at rest"

    def from_db_value(self, value, expression, connection):
        if value is None or value == "":
            return value
        try:
            return decrypt(value)
        except InvalidToken:
            # Wrong or rotated key. Returning empty rather than raising keeps
            # the admin and API usable; the account will fail its next refresh
            # and get flagged as needing re-authorization.
            logger.error("Could not decrypt a stored token — FERNET_KEY may have changed.")
            return ""

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        if value is None or value == "":
            return value
        return encrypt(value)
