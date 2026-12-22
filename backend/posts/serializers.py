from rest_framework import serializers

from accounts.models import SocialAccount
from core.enums import Platform, text_limit_for

from .models import Post, Publication, PublishLog, Topic
from .services import render_for_platform


class TopicSerializer(serializers.ModelSerializer):
    post_count = serializers.IntegerField(source="posts.count", read_only=True)

    class Meta:
        model = Topic
        fields = ["id", "name", "description", "is_active", "post_count", "created_at"]
        read_only_fields = ["id", "post_count", "created_at"]


class PublishLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = PublishLog
        fields = ["id", "event", "message", "detail", "created_at"]
        read_only_fields = fields


class PublicationSerializer(serializers.ModelSerializer):
    platform = serializers.CharField(source="account.platform", read_only=True)
    account_handle = serializers.CharField(source="account.handle", read_only=True)
    post_title = serializers.CharField(source="post.__str__", read_only=True)
    text_limit = serializers.IntegerField(read_only=True)
    character_count = serializers.SerializerMethodField()
    can_retry = serializers.BooleanField(read_only=True)

    class Meta:
        model = Publication
        fields = [
            "id",
            "post",
            "post_title",
            "account",
            "account_handle",
            "platform",
            "rendered_text",
            "character_count",
            "text_limit",
            "scheduled_at",
            "status",
            "attempts",
            "max_attempts",
            "can_retry",
            "remote_id",
            "permalink",
            "published_at",
            "last_error",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "post",
            "account",
            "status",
            "attempts",
            "remote_id",
            "permalink",
            "published_at",
            "last_error",
            "created_at",
        ]

    def get_character_count(self, obj) -> int:
        return len(obj.rendered_text)

    def validate(self, attrs):
        """Reject copy that the platform would refuse at publish time."""
        text = attrs.get("rendered_text")
        if text is None:
            return attrs
        platform = self.instance.account.platform if self.instance else None
        if platform:
            limit = text_limit_for(platform)
            if len(text) > limit:
                raise serializers.ValidationError(
                    {"rendered_text": f"{platform} allows {limit} characters; this is {len(text)}."}
                )
        return attrs


class PostSerializer(serializers.ModelSerializer):
    publications = PublicationSerializer(many=True, read_only=True)
    platform_counts = serializers.SerializerMethodField()
    topic_name = serializers.CharField(source="topic.name", read_only=True)

    # Declared explicitly so the queryset can be narrowed to the requesting
    # user. Left to ModelSerializer this becomes queryset=Topic.objects.all(),
    # which accepts any topic id in the database — including someone else's.
    # The default of none() fails closed: without a request in the context, no
    # topic validates at all.
    topic = serializers.PrimaryKeyRelatedField(
        queryset=Topic.objects.none(), required=False, allow_null=True
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request is not None and request.user.is_authenticated:
            self.fields["topic"].queryset = Topic.objects.filter(user=request.user)

    class Meta:
        model = Post
        fields = [
            "id",
            "title",
            "body",
            "topic",
            "topic_name",
            "tags",
            "platform_variants",
            "status",
            "source",
            "platform_counts",
            "publications",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "platform_counts", "publications", "created_at", "updated_at"]

    def get_platform_counts(self, obj) -> dict:
        """What this post costs on each platform, for the composer's counters.

        Reflects the stored per-platform copy where there is one, so the counts
        match what would actually be published rather than the shared body.
        """
        variants = obj.platform_variants or {}
        counts = {}
        for platform in Platform.values:
            text = variants.get(platform) or render_for_platform(obj.body, platform)
            limit = text_limit_for(platform)
            counts[platform] = {
                "characters": len(text),
                "limit": limit,
                "over_limit": len(text) > limit,
            }
        return counts


class GenerateDraftsSerializer(serializers.Serializer):
    """Input for POST /posts/generate/."""

    count = serializers.IntegerField(default=3, min_value=1, max_value=10)
    topic = serializers.PrimaryKeyRelatedField(
        queryset=Topic.objects.none(), required=False, allow_null=True
    )
    guidance = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=2000,
        help_text="Optional direction for this batch, e.g. 'focus on the Celery work'.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request is not None and request.user.is_authenticated:
            self.fields["topic"].queryset = Topic.objects.filter(user=request.user)


class SchedulePostSerializer(serializers.Serializer):
    """Input for POST /posts/{id}/schedule/."""

    account_ids = serializers.ListField(
        child=serializers.IntegerField(), allow_empty=False
    )
    scheduled_at = serializers.DateTimeField(
        required=False,
        allow_null=True,
        help_text="UTC. Omit to use the next free slot from your schedule preference.",
    )
    texts = serializers.DictField(
        child=serializers.CharField(allow_blank=True),
        required=False,
        help_text='Per-platform overrides, e.g. {"x": "short version"}.',
    )
    queue_immediately = serializers.BooleanField(default=True)

    def validate_account_ids(self, value):
        user = self.context["request"].user
        accounts = list(SocialAccount.objects.filter(id__in=value, user=user))
        missing = set(value) - {a.id for a in accounts}
        if missing:
            raise serializers.ValidationError(f"Unknown account id(s): {sorted(missing)}")

        unusable = [a for a in accounts if a.status != SocialAccount.Status.ACTIVE]
        if unusable:
            raise serializers.ValidationError(
                "These accounts need to be reconnected first: "
                + ", ".join(str(a) for a in unusable)
            )
        self._accounts = accounts
        return value

    def validate_texts(self, value):
        for platform, text in value.items():
            if platform not in Platform.values:
                raise serializers.ValidationError(f"Unknown platform '{platform}'")
            limit = text_limit_for(platform)
            if len(text) > limit:
                raise serializers.ValidationError(
                    f"{platform} allows {limit} characters; got {len(text)}."
                )
        return value

    @property
    def accounts(self) -> list[SocialAccount]:
        return self._accounts
