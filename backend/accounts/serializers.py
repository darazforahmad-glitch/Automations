from rest_framework import serializers

from .models import SchedulePreference, SocialAccount


class SocialAccountSerializer(serializers.ModelSerializer):
    """Read-only view of a connection. Tokens are never serialized."""

    platform_label = serializers.CharField(source="get_platform_display", read_only=True)
    expires_in_days = serializers.IntegerField(read_only=True)
    needs_attention = serializers.BooleanField(read_only=True)
    can_refresh = serializers.BooleanField(read_only=True)

    class Meta:
        model = SocialAccount
        fields = [
            "id",
            "platform",
            "platform_label",
            "handle",
            "display_name",
            "status",
            "scopes",
            "expires_at",
            "expires_in_days",
            "needs_attention",
            "can_refresh",
            "last_error",
            "last_published_at",
            "created_at",
        ]
        read_only_fields = fields


class SchedulePreferenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = SchedulePreference
        fields = [
            "timezone_name",
            "daily_slots",
            "weekdays_only",
            "writing_voice",
            "updated_at",
        ]
        read_only_fields = ["updated_at"]

    def validate_timezone_name(self, value):
        import zoneinfo

        try:
            zoneinfo.ZoneInfo(value)
        except Exception:
            raise serializers.ValidationError(f"Unknown timezone: {value}") from None
        return value

    def validate_daily_slots(self, value):
        from datetime import datetime

        if not isinstance(value, list):
            raise serializers.ValidationError("daily_slots must be a list of HH:MM strings")
        for slot in value:
            try:
                datetime.strptime(str(slot), "%H:%M")
            except ValueError:
                raise serializers.ValidationError(
                    f"'{slot}' is not a valid HH:MM time"
                ) from None
        return value
