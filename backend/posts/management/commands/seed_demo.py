"""Populate a local database with enough data to click around the UI.

The social accounts created here carry fake tokens on purpose — they exist so
the queue and calendar have something in them. Nothing can reach a real
platform while DRY_RUN_PUBLISHING is on.
"""

from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import SchedulePreference, SocialAccount
from core.enums import Platform
from posts.models import Post, Publication, Topic
from posts.services import schedule_post

User = get_user_model()

SAMPLE_POSTS = [
    (
        "Consistency beats intensity",
        "Shipping one small thing a day beat every 'productivity system' I tried.\n\n"
        "The system was never the problem. The streak was.",
    ),
    (
        "What I learned debugging for 6 hours",
        "Spent six hours on a bug that turned out to be a timezone assumption.\n\n"
        "Lesson: store UTC, convert at the edges. Always.",
    ),
    (
        "The two-minute rule, honestly reviewed",
        "If it takes under two minutes, do it now. Simple, and it works — right "
        "up until everything takes two minutes and the real work never starts.",
    ),
    (
        "Automate the boring part",
        "I stopped writing posts manually and built a scheduler instead.\n\n"
        "Took a weekend. Saves twenty minutes a day. Worth it.",
    ),
]


class Command(BaseCommand):
    help = "Create a demo user, connected accounts, topics and a scheduled queue."

    def add_arguments(self, parser):
        parser.add_argument("--username", default="demo")
        parser.add_argument("--password", default="demo12345")
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Delete this user's existing posts and accounts first.",
        )

    def handle(self, *args, **options):
        if not settings.DRY_RUN_PUBLISHING:
            raise CommandError(
                "Refusing to seed with DRY_RUN_PUBLISHING off — the fake accounts "
                "this creates would be used against the real APIs."
            )

        username = options["username"]
        user, created = User.objects.get_or_create(
            username=username, defaults={"email": f"{username}@example.com"}
        )
        if created:
            user.set_password(options["password"])
            user.is_staff = True
            user.is_superuser = True
            user.save()
            self.stdout.write(
                self.style.SUCCESS(
                    f"Created superuser '{username}' / '{options['password']}'"
                )
            )
        else:
            self.stdout.write(f"Using existing user '{username}'")

        if options["reset"]:
            Post.objects.filter(user=user).delete()
            SocialAccount.objects.filter(user=user).delete()
            Topic.objects.filter(user=user).delete()
            self.stdout.write(self.style.WARNING("Cleared previous demo data"))

        preference, _ = SchedulePreference.objects.get_or_create(user=user)
        preference.timezone_name = "Asia/Karachi"
        preference.daily_slots = ["09:15", "17:30"]
        preference.weekdays_only = True
        preference.save()

        accounts = []
        for platform, handle, urn in (
            (Platform.X, "@demo_dev", ""),
            (Platform.LINKEDIN, "Demo Developer", "urn:li:person:demo123"),
        ):
            account, _ = SocialAccount.objects.update_or_create(
                user=user,
                platform=platform,
                remote_user_id=f"demo-{platform}",
                defaults={
                    "handle": handle,
                    "display_name": handle.lstrip("@"),
                    "author_urn": urn,
                    "access_token": "demo-token-not-real",
                    "refresh_token": "demo-refresh-not-real" if platform == Platform.X else "",
                    # LinkedIn's real 60-day window, so the expiry warning is visible.
                    "expires_at": timezone.now()
                    + timedelta(days=30 if platform == Platform.X else 59),
                    "scopes": ["tweet.write"] if platform == Platform.X else ["w_member_social"],
                },
            )
            accounts.append(account)

        topic, _ = Topic.objects.get_or_create(
            user=user, name="Productivity", defaults={"description": "Daily habits and systems"}
        )

        now = timezone.now()
        for index, (title, body) in enumerate(SAMPLE_POSTS):
            post, _ = Post.objects.get_or_create(
                user=user,
                title=title,
                defaults={
                    "body": body,
                    "topic": topic,
                    "status": Post.Status.APPROVED,
                    "tags": ["productivity", "buildinpublic"],
                },
            )
            if post.publications.exists():
                continue

            if index == 0:
                # One already published, so the UI shows a completed row.
                publications = schedule_post(
                    post, accounts, scheduled_at=now - timedelta(days=1)
                )
                for publication in publications:
                    publication.mark_published(
                        remote_id=f"seed-{publication.id}",
                        permalink="https://example.invalid/seeded-post",
                    )
            else:
                schedule_post(
                    post, accounts, scheduled_at=now + timedelta(days=index, hours=index)
                )

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded {Post.objects.filter(user=user).count()} posts and "
                f"{Publication.objects.filter(post__user=user).count()} publications "
                f"across {len(accounts)} accounts."
            )
        )
