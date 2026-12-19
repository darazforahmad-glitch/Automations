from django.contrib import admin

from .models import Post, Publication, PublishLog, Topic


class PublicationInline(admin.TabularInline):
    model = Publication
    extra = 0
    fields = ("account", "scheduled_at", "status", "attempts", "permalink")
    readonly_fields = ("attempts", "permalink")
    show_change_link = True


@admin.register(Topic)
class TopicAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name",)


@admin.register(Post)
class PostAdmin(admin.ModelAdmin):
    list_display = ("__str__", "user", "topic", "status", "source", "created_at")
    list_filter = ("status", "source", "topic")
    search_fields = ("title", "body")
    inlines = [PublicationInline]


class PublishLogInline(admin.TabularInline):
    model = PublishLog
    extra = 0
    fields = ("created_at", "event", "message", "detail")
    readonly_fields = fields
    can_delete = False


@admin.register(Publication)
class PublicationAdmin(admin.ModelAdmin):
    list_display = (
        "post",
        "account",
        "scheduled_at",
        "status",
        "attempts",
        "published_at",
    )
    list_filter = ("status", "account__platform")
    search_fields = ("rendered_text", "remote_id")
    date_hierarchy = "scheduled_at"
    readonly_fields = (
        "attempts",
        "remote_id",
        "permalink",
        "published_at",
        "idempotency_key",
        "last_error",
    )
    inlines = [PublishLogInline]
    actions = ["requeue_selected", "cancel_selected"]

    @admin.action(description="Re-queue selected (publish at next tick)")
    def requeue_selected(self, request, queryset):
        # Never resend something that already has a platform id.
        eligible = queryset.filter(remote_id="").exclude(
            status=Publication.Status.PUBLISHED
        )
        updated = eligible.update(status=Publication.Status.QUEUED, last_error="")
        self.message_user(request, f"Re-queued {updated} publication(s).")

    @admin.action(description="Cancel selected")
    def cancel_selected(self, request, queryset):
        updated = queryset.filter(
            status__in=Publication.CANCELLABLE_STATUSES
        ).update(status=Publication.Status.CANCELLED)
        self.message_user(request, f"Cancelled {updated} publication(s).")


@admin.register(PublishLog)
class PublishLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "publication", "event", "message")
    list_filter = ("event",)
    readonly_fields = ("publication", "event", "message", "detail", "created_at")
