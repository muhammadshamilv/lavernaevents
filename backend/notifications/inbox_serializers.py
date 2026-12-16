from rest_framework import serializers

from .models import OrganizerNotification


class OrganizerNotificationSerializer(serializers.ModelSerializer):
    """One item in the organizer's portal Notifications page."""

    event_name = serializers.CharField(source="event.name", read_only=True)
    guest_name = serializers.CharField(source="guest.name", read_only=True)
    guest_category = serializers.CharField(
        source="guest.category.name", read_only=True, default=None
    )

    class Meta:
        model = OrganizerNotification
        fields = (
            "id",
            "kind",
            "event",
            "event_name",
            "guest",
            "guest_name",
            "guest_category",
            "message",
            "is_read",
            "read_at",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


class MarkNotificationsReadSerializer(serializers.Serializer):
    """Mark some (ids) or every (all) notification as read."""

    ids = serializers.ListField(
        child=serializers.IntegerField(),
        required=False,
        default=list,
        max_length=500,
    )
    all = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs: dict) -> dict:
        if not attrs["all"] and not attrs["ids"]:
            raise serializers.ValidationError("Choose which notifications to mark as read.")

        return attrs