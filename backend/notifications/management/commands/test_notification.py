"""Send a test notification, to prove the channel works before you rely on it.

A notification path you have never exercised is indistinguishable from a broken
one, and you find out which during the incident it was meant to warn you about.
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from notifications import Severity, notify


class Command(BaseCommand):
    help = "Send a test notification through every configured channel."

    def add_arguments(self, parser):
        parser.add_argument(
            "--severity",
            choices=[s.value for s in Severity],
            default=Severity.WARNING.value,
        )

    def handle(self, *args, **options):
        self.stdout.write(f"Configured channels: {', '.join(settings.NOTIFY_CHANNELS)}")

        delivered = notify(
            "Test notification",
            "If you are reading this on your phone, alerting works. "
            "This is what a dying LinkedIn token will look like.",
            severity=Severity(options["severity"]),
            # Bypasses the throttle so repeated runs always send.
            force=True,
            url=f"{settings.FRONTEND_BASE_URL.rstrip('/')}/accounts",
        )

        if not delivered:
            self.stdout.write(
                self.style.ERROR(
                    "Nothing was delivered. Check the log above for the channel error."
                )
            )
            return

        self.stdout.write(self.style.SUCCESS(f"Delivered via: {', '.join(delivered)}"))
        if delivered == ["console"] and settings.NOTIFY_CHANNELS == ["console"]:
            self.stdout.write(
                self.style.WARNING(
                    "Only the console channel is enabled, so alerts go to the log "
                    "and nowhere else. Set NOTIFY_CHANNELS=ntfy and NTFY_TOPIC in "
                    ".env to get them on your phone."
                )
            )
