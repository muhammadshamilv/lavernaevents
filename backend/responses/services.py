from django.db import transaction
from django.utils import timezone
from guests.models import Guest
from invitations.models import Invitation
from notifications.models import OrganizerNotification

# A response token is a urlsafe random string; anything much longer is not
# one of ours, so it is rejected before touching the database.
MAX_TOKEN_LENGTH = 128

# The most a guest can write when explaining why they cannot come.
MAX_REASON_LENGTH = 300


class ResponseError(Exception):
    """Raised when a guest response action cannot be completed."""

    def __init__(self, message: str, code: str = "response_error"):
        self.message = message
        self.code = code
        super().__init__(message)


def get_invitation_by_token(response_token: str) -> Invitation:
    """Return the invitation matching this response token.

    Raises ResponseError if no invitation matches -- this covers both a
    genuinely invalid token and someone guessing a random string, and
    intentionally gives no hint about which case it is.
    """

    invitation = None

    if response_token and len(response_token) <= MAX_TOKEN_LENGTH:
        invitation = (
            Invitation.objects.select_related("event", "event__organizer", "guest", "template")
            .filter(response_token=response_token)
            .first()
        )

    if invitation is None:
        raise ResponseError(
            "This invitation link is invalid or has expired.",
            code="invalid_token",
        )

    return invitation


def responses_open(event) -> bool:
    """Guests can answer (and change their answer) until the organizer
    cancels the event or marks it completed."""

    return event.status not in (event.Status.CANCELLED, event.Status.COMPLETED)


VALID_RESPONSES = {
    "ACCEPTED": Guest.ResponseStatus.ACCEPTED,
    "REJECTED": Guest.ResponseStatus.REJECTED,
    "MAYBE": Guest.ResponseStatus.MAYBE,
}


def clean_reason(value) -> str:
    """A guest's free text, made safe to store: whitespace and line breaks
    collapse to single spaces and the length is capped."""

    return " ".join(str(value or "").split())[:MAX_REASON_LENGTH]


def _sync_decline_notification(event, guest, reason: str) -> None:
    """Keep the organizer's Notifications inbox in step with the guest's
    reason: a new or edited reason shows up as unread, and a reason that no
    longer applies (the guest changed their answer) disappears."""

    if reason:
        OrganizerNotification.objects.update_or_create(
            guest=guest,
            kind=OrganizerNotification.Kind.DECLINE_REASON,
            defaults={
                "organizer_id": event.organizer_id,
                "event": event,
                "message": reason,
                "is_read": False,
                "read_at": None,
            },
        )
    else:
        OrganizerNotification.objects.filter(
            guest=guest, kind=OrganizerNotification.Kind.DECLINE_REASON
        ).delete()


def submit_guest_response(response_token: str, response_value: str, reason: str = "") -> Guest:
    """Record a guest's Accept/Reject/Maybe response using their invitation token.

    A guest may change their answer while the event is still open (people
    tap the wrong button, or their plans change). Raises ResponseError if
    the token is invalid, the value is not ACCEPTED/REJECTED/MAYBE, or the
    event is cancelled / completed.

    ``reason`` is an optional note, kept only when the answer is REJECTED:
    it is stored on the guest and sent to the organizer's Notifications.
    Any other answer clears it.

    The guest row is locked for the update so two quick taps (or two
    devices) cannot interleave, and the same answer sent twice does not
    move ``responded_at``.
    """

    if response_value not in VALID_RESPONSES:
        raise ResponseError(
            "Response must be one of: ACCEPTED, REJECTED, MAYBE.",
            code="invalid_response_value",
        )

    invitation = get_invitation_by_token(response_token)

    if not responses_open(invitation.event):
        raise ResponseError(
            "Responses are closed for this event.",
            code="event_not_active",
        )

    new_status = VALID_RESPONSES[response_value]
    new_reason = clean_reason(reason) if new_status == Guest.ResponseStatus.REJECTED else ""

    with transaction.atomic():
        guest = Guest.objects.select_for_update().get(pk=invitation.guest_id)

        status_changed = guest.response_status != new_status

        # Nothing new: same answer and no different reason. (Sending
        # "decline" again without a reason keeps the reason already given.)
        if not status_changed and (not new_reason or new_reason == guest.decline_reason):
            return guest

        update_fields = ["decline_reason", "updated_at"]

        if status_changed:
            guest.response_status = new_status
            guest.responded_at = timezone.now()
            update_fields += ["response_status", "responded_at"]

        guest.decline_reason = new_reason
        guest.save(update_fields=update_fields)

        _sync_decline_notification(invitation.event, guest, new_reason)

    return guest