from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .ai import AIConfigurationError, AIGenerationError, generate_drafts
from .models import Post, Publication, Topic
from .serializers import (
    GenerateDraftsSerializer,
    PostSerializer,
    PublicationSerializer,
    PublishLogSerializer,
    SchedulePostSerializer,
    TopicSerializer,
)
from .services import SchedulingConflict, cancel_publication, schedule_post
from .tasks import publish_publication


class TopicViewSet(viewsets.ModelViewSet):
    serializer_class = TopicSerializer
    permission_classes = [IsAuthenticated]
    filterset_fields = ["is_active"]

    def get_queryset(self):
        return Topic.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


class PostViewSet(viewsets.ModelViewSet):
    serializer_class = PostSerializer
    permission_classes = [IsAuthenticated]
    filterset_fields = ["status", "topic", "source"]
    ordering_fields = ["created_at", "updated_at"]

    def get_queryset(self):
        return (
            Post.objects.filter(user=self.request.user)
            .select_related("topic")
            .prefetch_related("publications__account")
        )

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    @action(detail=False, methods=["post"])
    def generate(self, request):
        """Generate draft posts with Claude.

        Everything created here is a DRAFT and still has to be approved and
        scheduled by hand — generated text never reaches a platform on its own.
        """
        serializer = GenerateDraftsSerializer(
            data=request.data, context=self.get_serializer_context()
        )
        serializer.is_valid(raise_exception=True)

        try:
            drafts = generate_drafts(
                request.user,
                count=serializer.validated_data["count"],
                topic=serializer.validated_data.get("topic"),
                guidance=serializer.validated_data.get("guidance", ""),
            )
        except AIConfigurationError as exc:
            return Response(
                {"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE
            )
        except AIGenerationError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)

        return Response(
            self.get_serializer(drafts, many=True).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        """Mark a draft ready to publish. The gate AI-written posts must pass."""
        post = self.get_object()
        post.status = Post.Status.APPROVED
        post.save(update_fields=["status", "updated_at"])
        return Response(self.get_serializer(post).data)

    @action(detail=True, methods=["post"])
    def schedule(self, request, pk=None):
        """Queue this post to one or more accounts."""
        post = self.get_object()
        serializer = SchedulePostSerializer(
            data=request.data, context=self.get_serializer_context()
        )
        serializer.is_valid(raise_exception=True)

        try:
            publications = schedule_post(
                post=post,
                accounts=serializer.accounts,
                scheduled_at=serializer.validated_data.get("scheduled_at"),
                texts=serializer.validated_data.get("texts"),
                queue_immediately=serializer.validated_data["queue_immediately"],
            )
        except SchedulingConflict as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)

        return Response(
            PublicationSerializer(publications, many=True).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["post"], url_path="publish-now")
    def publish_now(self, request, pk=None):
        """Schedule for right now and hand straight to a worker.

        Claims the rows here rather than waiting up to a minute for the next
        dispatcher tick.
        """
        post = self.get_object()
        serializer = SchedulePostSerializer(
            data=request.data, context=self.get_serializer_context()
        )
        serializer.is_valid(raise_exception=True)

        try:
            publications = schedule_post(
                post=post,
                accounts=serializer.accounts,
                scheduled_at=timezone.now(),
                texts=serializer.validated_data.get("texts"),
            )
        except SchedulingConflict as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)

        for publication in publications:
            claimed = Publication.objects.filter(
                pk=publication.pk, status=Publication.Status.QUEUED
            ).update(status=Publication.Status.CLAIMED, updated_at=timezone.now())
            if claimed:
                publish_publication.delay(publication.pk)

        return Response(
            PublicationSerializer(publications, many=True).data,
            status=status.HTTP_202_ACCEPTED,
        )


class PublicationViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """The queue. Publications are created through a post's schedule action."""

    serializer_class = PublicationSerializer
    permission_classes = [IsAuthenticated]
    filterset_fields = ["status", "account", "account__platform", "post"]
    ordering_fields = ["scheduled_at", "created_at"]

    def get_queryset(self):
        queryset = Publication.objects.filter(
            post__user=self.request.user
        ).select_related("account", "post")

        params = self.request.query_params
        if after := params.get("scheduled_after"):
            queryset = queryset.filter(scheduled_at__gte=after)
        if before := params.get("scheduled_before"):
            queryset = queryset.filter(scheduled_at__lte=before)
        return queryset

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        publication = self.get_object()
        try:
            cancel_publication(
                publication, reason=request.data.get("reason", "Cancelled by user")
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(self.get_serializer(publication).data)

    @action(detail=True, methods=["post"])
    def retry(self, request, pk=None):
        """Re-queue a failed publication immediately."""
        publication = self.get_object()
        if publication.status != Publication.Status.FAILED:
            return Response(
                {"detail": "Only failed publications can be retried."},
                status=status.HTTP_409_CONFLICT,
            )
        if publication.remote_id:
            return Response(
                {"detail": "This already reached the platform — retrying would duplicate it."},
                status=status.HTTP_409_CONFLICT,
            )

        # Give it a fresh budget; the user has presumably fixed the cause.
        publication.status = Publication.Status.QUEUED
        publication.scheduled_at = timezone.now()
        publication.max_attempts = publication.attempts + 1
        publication.last_error = ""
        publication.save(
            update_fields=[
                "status",
                "scheduled_at",
                "max_attempts",
                "last_error",
                "updated_at",
            ]
        )
        return Response(self.get_serializer(publication).data)

    @action(detail=True, methods=["get"])
    def logs(self, request, pk=None):
        publication = self.get_object()
        return Response(
            PublishLogSerializer(publication.logs.all(), many=True).data
        )

    @action(detail=False, methods=["get"])
    def summary(self, request):
        """Counts for the dashboard header."""
        now = timezone.now()
        queryset = self.get_queryset()
        counts = queryset.aggregate(
            queued=Count("id", filter=Q(status=Publication.Status.QUEUED)),
            published=Count("id", filter=Q(status=Publication.Status.PUBLISHED)),
            failed=Count("id", filter=Q(status=Publication.Status.FAILED)),
            upcoming=Count(
                "id",
                filter=Q(status=Publication.Status.QUEUED, scheduled_at__gte=now),
            ),
        )
        next_up = (
            queryset.filter(status=Publication.Status.QUEUED, scheduled_at__gte=now)
            .order_by("scheduled_at")
            .first()
        )
        counts["next_publication"] = (
            PublicationSerializer(next_up).data if next_up else None
        )
        return Response(counts)
