"""Notification channels.

The scheduler's two worst failure modes are silent: a LinkedIn token expiring
with no refresh path, and a publication stranded mid-flight. Both were detected
and then written to a log that nobody reads. These channels are the delivery
half of that.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


@dataclass
class Notification:
    title: str
    body: str = ""
    severity: Severity = Severity.INFO
    #: Identifies the *condition*, not the occurrence. Repeated notifications
    #: with the same key are throttled so a daily check does not nag daily.
    key: str = ""
    #: Optional link the channel can attach (a permalink, an admin page).
    url: str = ""
    context: dict = field(default_factory=dict)

    @property
    def emoji(self) -> str:
        return {
            Severity.INFO: "ℹ️",
            Severity.WARNING: "⚠️",
            Severity.CRITICAL: "🚨",
        }[self.severity]

    def as_text(self) -> str:
        parts = [f"{self.emoji} {self.title}"]
        if self.body:
            parts.append(self.body)
        if self.url:
            parts.append(self.url)
        return "\n\n".join(parts)


class NotificationChannel(ABC):
    name: str

    @abstractmethod
    def send(self, notification: Notification) -> None:
        """Deliver the notification, or raise if it could not be delivered."""

    def is_configured(self) -> bool:
        """Whether this channel has what it needs to send anything."""
        return True
