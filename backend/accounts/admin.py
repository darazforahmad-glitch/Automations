from django.contrib import admin

from .models import SchedulePreference, SocialAccount


@admin.register(SocialAccount)
class SocialAccountAdmin(admin.ModelAdmin):
    list_display = (
        "platform",
        "handle",
        "status",
        "expires_at",
        "expires_in_days",
        "needs_attention",
        "last_published_at",
    )
    list_filter = ("platform", "status")
    search_fields = ("handle", "display_name", "remote_user_id")
    # Tokens stay out of the admin entirely — there is no reason to render them.
    exclude = ("access_token", "refresh_token")
    readonly_fields = (
        "platform",
        "remote_user_id",
        "author_urn",
        "scopes",
        "expires_at",
        "created_at",
        "updated_at",
    )

    @admin.display(boolean=True, description="Needs attention")
    def needs_attention(self, obj):
        return obj.needs_attention

    @admin.display(description="Expires in (days)")
    def expires_in_days(self, obj):
        return obj.expires_in_days


@admin.register(SchedulePreference)
class SchedulePreferenceAdmin(admin.ModelAdmin):
    list_display = ("user", "timezone_name", "weekdays_only")
