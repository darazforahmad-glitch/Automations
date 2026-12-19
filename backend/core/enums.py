from django.db import models


class Platform(models.TextChoices):
    X = "x", "X (Twitter)"
    LINKEDIN = "linkedin", "LinkedIn"


# Hard character ceilings enforced by each platform. X Premium allows far more,
# but 280 is the safe default — a post that is rejected at publish time is worse
# than one trimmed at compose time.
PLATFORM_TEXT_LIMITS: dict[str, int] = {
    Platform.X: 280,
    Platform.LINKEDIN: 3000,
}


def text_limit_for(platform: str) -> int:
    return PLATFORM_TEXT_LIMITS.get(platform, 280)
