"""The organizer's portal Notifications (guest decline reasons).

Every query is scoped to request.user, so one organizer can never see or
change another organizer's notifications.
"""

from common.permissions import IsOrganizer
from django.utils import timezone
from rest_framework import status
from rest_framework.generics import ListAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .inbox_serializers import MarkNotificationsReadSerializer, OrganizerNotificationSerializer
from .models import OrganizerNotification


def _own(request):
    return OrganizerNotification.objects.filter(organizer=request.user)


class OrganizerNotificationListView(ListAPIView):
    """GET /notifications/  (query: unread=1, event=<id>, page)."""

    serializer_class = OrganizerNotificationSerializer
    permission_classes = [IsAuthenticated, IsOrganizer]

    def get_queryset(self):
        queryset = _own(self.request).select_related("event", "guest", "guest__category")

        params = self.request.query_params

        if (params.get("unread") or "").lower() in ("1", "true", "yes"):
            queryset = queryset.filter(is_read=False)

        event = (params.get("event") or "").strip()
        if event.isdigit():
            queryset = queryset.filter(event_id=int(event))

        return queryset


class NotificationUnreadCountView(APIView):
    """GET /notifications/unread-count/ - one cheap query for the badge."""

    permission_classes = [IsAuthenticated, IsOrganizer]

    def get(self, request):
        return Response(
            {
                "success": True,
                "message": "Unread count retrieved successfully.",
                "data": {"count": _own(request).filter(is_read=False).count()},
            },
            status=status.HTTP_200_OK,
        )


class MarkNotificationsReadView(APIView):
    """POST /notifications/mark-read/  body: {"ids": [1, 2]} or {"all": true}."""

    permission_classes = [IsAuthenticated, IsOrganizer]

    def post(self, request):
        serializer = MarkNotificationsReadSerializer(data=request.data)

        if not serializer.is_valid():
            return Response(
                {
                    "success": False,
                    "message": "Invalid request.",
                    "errors": serializer.errors,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        queryset = _own(request).filter(is_read=False)

        if not serializer.validated_data["all"]:
            queryset = queryset.filter(pk__in=serializer.validated_data["ids"])

        # updated_at is left alone: the inbox is ordered by it, so reading a
        # notification must not move it to the top (F16).
        updated = queryset.update(is_read=True, read_at=timezone.now())

        return Response(
            {
                "success": True,
                "message": "Marked as read.",
                "data": {
                    "updated": updated,
                    "unread_count": _own(request).filter(is_read=False).count(),
                },
            },
            status=status.HTTP_200_OK,
        )