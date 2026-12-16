from django.urls import path

from .inbox_views import (
    MarkNotificationsReadView,
    NotificationUnreadCountView,
    OrganizerNotificationListView,
)
from .views import (
    EventNotificationLogListView,
    MarkWhatsAppSentView,
    RetryNotificationView,
    SendBulkInvitationsView,
    SendInvitationView,
    SendPendingWhatsAppReminderView,
    PlivoCallStatusCallbackView,
    SendReminderView,
    VoiceAnswerView,
)

urlpatterns = [
    # Organizer Notifications page (guest decline reasons).
    path(
        "notifications/",
        OrganizerNotificationListView.as_view(),
        name="organizer-notification-list",
    ),
    path(
        "notifications/unread-count/",
        NotificationUnreadCountView.as_view(),
        name="organizer-notification-unread-count",
    ),
    path(
        "notifications/mark-read/",
        MarkNotificationsReadView.as_view(),
        name="organizer-notification-mark-read",
    ),
    path(
        "events/<int:event_pk>/send-invitation/",
        SendInvitationView.as_view(),
        name="send-invitation",
    ),
    path(
        "events/<int:event_pk>/send-invitations/bulk/",
        SendBulkInvitationsView.as_view(),
        name="send-invitations-bulk",
    ),
    path(
        "notification-logs/<int:log_pk>/mark-whatsapp-sent/",
        MarkWhatsAppSentView.as_view(),
        name="mark-whatsapp-sent",
    ),
    path(
        "notification-logs/<int:log_pk>/retry/",
        RetryNotificationView.as_view(),
        name="retry-notification",
    ),
    path(
        "events/<int:event_pk>/notification-logs/",
        EventNotificationLogListView.as_view(),
        name="event-notification-logs",
    ),
    # Plivo webhooks - called by Plivo's servers, not the frontend.
    path(
        "notifications/voice/answer/<int:log_pk>/",
        VoiceAnswerView.as_view(),
        name="voice-answer",
    ),
    path(
        "notifications/voice/status/<int:log_pk>/",
        PlivoCallStatusCallbackView.as_view(),
        name="voice-status-callback",
    ),
    path(
        "events/<int:event_pk>/send-reminder/",
        SendReminderView.as_view(),
        name="send-reminder",
    ),
    path(
        "pending-whatsapp-reminders/<int:pending_pk>/send/",
        SendPendingWhatsAppReminderView.as_view(),
        name="send-pending-whatsapp-reminder",
    ),
]