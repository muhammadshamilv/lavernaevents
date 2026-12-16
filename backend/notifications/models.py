from common.models import TimeStampedModel
from django.db import models


class NotificationLog(TimeStampedModel):
    """Tracks an invitation send attempt through any channel.

    Phase 21: added VOICE_CALL to Channel, and call_sid to store the voice
    provider's reference for the call (now Plivo's request id; older rows
    hold a Twilio CallSid) - used by the admin/organizer to look up a call in
    the provider's console. The row is updated by the provider's status
    callback when the call's outcome becomes known (see
    notifications/views.py's PlivoCallStatusCallbackView).
    """

    class Channel(models.TextChoices):
        WHATSAPP = "WHATSAPP", "WhatsApp"
        EMAIL = "EMAIL", "Email"
        SMS = "SMS", "SMS"
        VOICE_CALL = "VOICE_CALL", "Voice Call"

    class Status(models.TextChoices):
        LINK_GENERATED = "LINK_GENERATED", "Link Generated"
        SENT = "SENT", "Sent"
        FAILED = "FAILED", "Failed"
        # Phase 21: a voice call is asynchronous - initiating it only
        # confirms Plivo ACCEPTED the request to place the call, not
        # that the guest actually answered. The real outcome arrives
        # later via Plivo's hangup (status) callback webhook.
        CALLING = "CALLING", "Calling"

    invitation = models.ForeignKey(
        "invitations.Invitation",
        on_delete=models.CASCADE,
        related_name="notification_logs",
    )

    guest = models.ForeignKey(
        "guests.Guest",
        on_delete=models.CASCADE,
        related_name="notification_logs",
    )

    channel = models.CharField(
        max_length=20,
        choices=Channel.choices,
    )

    # TextField, not URLField: the link carries the whole URL-encoded letter,
    # which easily passes 1000 characters (Postgres enforces varchar limits).
    wa_link = models.TextField(
        blank=True,
        help_text="Populated only for the WhatsApp channel.",
    )

    call_sid = models.CharField(
        max_length=64,
        blank=True,
        help_text="Voice provider's id for this call (Plivo request id; older rows hold a Twilio CallSid). Populated only for the Voice Call channel.",
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.LINK_GENERATED,
    )

    failure_reason = models.CharField(
        max_length=255,
        blank=True,
    )

    retry_count = models.PositiveIntegerField(
        default=0,
    )

    class Meta:
        db_table = "notification_logs"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.channel} to {self.guest.name} ({self.status})"


class OrganizerNotification(TimeStampedModel):
    """A message shown to an organizer in the portal's Notifications page.

    Today it carries one kind: the reason a guest gave for not coming.
    One row per guest and kind - if the guest edits their reason the same
    row is updated and becomes unread again, so the inbox never fills with
    duplicates.
    """

    class Kind(models.TextChoices):
        DECLINE_REASON = "DECLINE_REASON", "Decline reason"

    organizer = models.ForeignKey(
        "users.User",
        on_delete=models.CASCADE,
        related_name="portal_notifications",
    )

    event = models.ForeignKey(
        "events.Event",
        on_delete=models.CASCADE,
        related_name="portal_notifications",
    )

    guest = models.ForeignKey(
        "guests.Guest",
        on_delete=models.CASCADE,
        related_name="portal_notifications",
    )

    kind = models.CharField(
        max_length=20,
        choices=Kind.choices,
        default=Kind.DECLINE_REASON,
    )

    message = models.CharField(
        max_length=300,
        blank=True,
    )

    is_read = models.BooleanField(
        default=False,
    )

    read_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    class Meta:
        db_table = "organizer_notifications"
        ordering = ["-updated_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["guest", "kind"],
                name="one_portal_notification_per_guest_kind",
            )
        ]
        indexes = [
            models.Index(
                fields=["organizer", "is_read", "-updated_at"],
                name="org_notif_inbox_idx",
            )
        ]

    def __str__(self) -> str:
        return f"{self.kind} from {self.guest.name} ({'read' if self.is_read else 'unread'})"