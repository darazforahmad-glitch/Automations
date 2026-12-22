"""Draft generation with Claude.

Generates per-platform copy in one call rather than writing once and trimming:
280 characters of X and 3000 of LinkedIn are different formats, not the same
post at two lengths. The model returns both, and the author edits from there.

Everything lands as a DRAFT. Nothing written here can reach a platform without
passing the explicit approval gate first — unreviewed generated text going to a
real profile is the failure mode this whole module has to avoid.
"""

import logging

from django.conf import settings
from pydantic import BaseModel, Field

from core.enums import Platform, text_limit_for

from .models import Post, Topic

logger = logging.getLogger("posts.ai")


class AIConfigurationError(Exception):
    """Generation is not set up (no API key)."""


class AIGenerationError(Exception):
    """The model did not return usable drafts."""


# --- Structured output ------------------------------------------------------


class PostDraft(BaseModel):
    """One idea, written for both platforms."""

    title: str = Field(description="Short internal label. Never published.")
    linkedin_text: str = Field(
        description="LinkedIn copy. Up to 3000 characters; line breaks welcome."
    )
    x_text: str = Field(
        description="X copy. Must be 280 characters or fewer, including hashtags."
    )
    tags: list[str] = Field(
        default_factory=list, description="Two or three topical tags, no '#' prefix."
    )


class DraftBatch(BaseModel):
    drafts: list[PostDraft]


# --- Prompting --------------------------------------------------------------

SYSTEM_PROMPT = """You write short-form social posts for a software engineer's \
personal LinkedIn and X accounts.

Write like a practitioner talking to peers. A good post makes one concrete, \
specific point: something that happened, something that changed the author's \
mind, a number, a tradeoff. It earns attention by being useful, not by \
performing enthusiasm.

Hard rules:
- X copy must be {x_limit} characters or fewer, including any hashtags. Count them.
- LinkedIn copy must be {linkedin_limit} characters or fewer.
- The two versions make the same point but are written natively for each \
platform. X is one tight thought. LinkedIn can breathe across a few short \
paragraphs. Never post the same text to both.
- No engagement bait: no "thoughts?", no "agree?", no "drop a comment below", \
no "unpopular opinion", no numbered-list-of-lessons formats.
- No hashtag stuffing. Two or three at most, and only where they are genuinely \
the topic.
- No em-dashes. No emoji unless the author's voice calls for them.
- Write in first person. Be specific over sweeping — "this cut our deploy time \
from 9 minutes to 2" beats "optimization is important".

Return the requested number of distinct drafts. Distinct means different \
angles, not the same idea reworded."""


def _build_user_prompt(
    *, count: int, topic: Topic | None, guidance: str, recent_titles: list[str]
) -> str:
    parts = [f"Write {count} post drafts."]

    if topic:
        parts.append(f"Topic: {topic.name}.")
        if topic.description:
            parts.append(f"What that covers: {topic.description}")

    if guidance:
        parts.append(f"Specific direction for this batch: {guidance}")

    if recent_titles:
        # Without this the model circles the same three ideas every run.
        recent = "\n".join(f"- {title}" for title in recent_titles)
        parts.append(
            f"Already written recently — pick different angles than these:\n{recent}"
        )

    return "\n\n".join(parts)


def _voice_instruction(user) -> str:
    """The author's own description of how they write, if they set one."""
    preference = getattr(user, "schedule_preference", None)
    voice = (getattr(preference, "writing_voice", "") or "").strip()
    if not voice:
        return ""
    return f"\n\nThe author describes their own voice like this:\n{voice}"


# --- Generation -------------------------------------------------------------


def _client():
    if not settings.ANTHROPIC_API_KEY:
        raise AIConfigurationError(
            "ANTHROPIC_API_KEY is not set — add it to .env to generate drafts."
        )
    # Imported lazily so the rest of the project runs without the SDK installed.
    import anthropic

    return anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)


def generate_drafts(
    user,
    *,
    count: int = 3,
    topic: Topic | None = None,
    guidance: str = "",
) -> list[Post]:
    """Generate drafts and save them as unapproved Posts."""
    count = max(1, min(count, settings.AI_MAX_DRAFTS))
    client = _client()

    recent_titles = list(
        Post.objects.filter(user=user)
        .exclude(title="")
        .order_by("-created_at")
        .values_list("title", flat=True)[:10]
    )

    system = SYSTEM_PROMPT.format(
        x_limit=text_limit_for(Platform.X),
        linkedin_limit=text_limit_for(Platform.LINKEDIN),
    ) + _voice_instruction(user)

    response = client.messages.parse(
        model=settings.AI_MODEL,
        max_tokens=16000,
        system=system,
        messages=[
            {
                "role": "user",
                "content": _build_user_prompt(
                    count=count,
                    topic=topic,
                    guidance=guidance,
                    recent_titles=recent_titles,
                ),
            }
        ],
        output_format=DraftBatch,
    )

    # Check this before touching content: on a refusal the response is a normal
    # 200 with empty or partial content, so indexing straight into it breaks.
    if response.stop_reason == "refusal":
        detail = getattr(response.stop_details, "explanation", "") or ""
        raise AIGenerationError(f"The model declined this request. {detail}".strip())
    if response.stop_reason == "max_tokens":
        raise AIGenerationError(
            "Ran out of output tokens before finishing. Try generating fewer drafts."
        )

    batch = response.parsed_output
    if batch is None or not batch.drafts:
        raise AIGenerationError("The model returned no drafts.")

    logger.info(
        "Generated %d draft(s) for %s (model=%s, in=%d out=%d)",
        len(batch.drafts),
        user,
        settings.AI_MODEL,
        response.usage.input_tokens,
        response.usage.output_tokens,
    )
    return _save_drafts(user, topic, batch.drafts)


def _save_drafts(user, topic: Topic | None, drafts: list[PostDraft]) -> list[Post]:
    """Persist drafts, trimming any platform copy that came back over length.

    The prompt states the limits and the model respects them in practice, but a
    length overrun must not become a publish-time failure — trim here, where the
    author can still see and fix it.
    """
    saved = []
    for draft in drafts:
        variants = {}
        for platform, raw in (
            (Platform.X, draft.x_text),
            (Platform.LINKEDIN, draft.linkedin_text),
        ):
            text = (raw or "").strip()
            limit = text_limit_for(platform)
            if len(text) > limit:
                logger.warning(
                    "Generated %s copy was %d characters (limit %d) — trimming",
                    platform,
                    len(text),
                    limit,
                )
                text = text[: limit - 1].rstrip() + "…"
            variants[platform] = text

        saved.append(
            Post.objects.create(
                user=user,
                title=draft.title[:200],
                # The long form is the canonical body; the per-platform copy
                # lives in platform_variants and wins at schedule time.
                body=variants[Platform.LINKEDIN],
                platform_variants=variants,
                topic=topic,
                tags=[tag.lstrip("#") for tag in draft.tags][:5],
                source=Post.Source.AI,
                status=Post.Status.DRAFT,
            )
        )
    return saved
