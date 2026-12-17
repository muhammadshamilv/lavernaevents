"""Erase a person's account on request (DPDP Act "right to erasure").

The User row is NOT deleted: Payment, TopupPurchase and Subscription point at
it with PROTECT (financial records must be kept), so the row stays as an
anonymous shell. Everything that identifies the person, or that the person
created, is removed:

* name, email and mobile are replaced, the password is made unusable, the
  profile image is deleted, the account is deactivated and every session is
  revoked (no rotation grace);
* the organizer's events with their guests, invitations, gallery files,
  QR codes and generated cards, custom templates, notifications, OTP codes;
* a photographer's access grants (files they uploaded to someone else's
  event belong to that event and stay; their uploader link now points at the
  anonymous shell).

Kept on purpose: payments, top-up purchases, subscriptions (and with them the
plan name, amounts and dates), and public reviews (they carry only a
display name and are not linked to an account).

Nothing here refunds money or cancels anything at the payment provider. An
active PAID subscription needs an explicit acknowledgement and is then closed
locally (status CANCELLED) with no refund.
"""

import logging

from django.db import transaction
from django.utils import timezone

from common.file_cleanup import delete_files_on_commit, event_files, stored_files

from .models import User

logger = logging.getLogger(__name__)


class AnonymizeError(Exception):
    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.message = message
        self.code = code


def active_paid_subscription(user: User):
    """The user's current subscription when it is ACTIVE, not yet expired and
    its plan costs money; otherwise None."""

    from memberships.models import Subscription

    return (
        Subscription.objects.select_related("plan")
        .filter(
            user=user,
            status=Subscription.Status.ACTIVE,
            expires_at__gt=timezone.now(),
            plan__price__gt=0,
        )
        .order_by("-created_at")
        .first()
    )


def anonymize_user(user: User, *, acknowledge_paid_subscription: bool = False, dry_run: bool = False) -> dict:
    """Erase `user`. Returns counts of what was (or, with dry_run, would be) removed.

    Raises AnonymizeError for an ADMIN account, or for an active paid
    subscription that has not been acknowledged. Running it again on an
    already anonymized account changes nothing.
    """

    from invitations.models import ActiveFilledTemplate, InvitationTemplate
    from events.models import Event
    from memberships.models import OrganizerTemplateLibrary, Subscription
    from notifications.models import OrganizerNotification
    from photographers.models import PhotographerEventAccess
    from .models import MobileOTP
    from .services import revoke_user_sessions

    if user.anonymized_at is not None:
        return {"already_anonymized": True}

    if user.role == User.Role.ADMIN or user.is_staff or user.is_superuser:
        raise AnonymizeError("Admin accounts cannot be erased this way.", "admin_account")

    with transaction.atomic():
        locked = User.objects.select_for_update().get(pk=user.pk)

        if locked.anonymized_at is not None:
            return {"already_anonymized": True}

        paid = active_paid_subscription(locked)

        if paid is not None and not acknowledge_paid_subscription and not dry_run:
            raise AnonymizeError(
                "You have an active paid plan. Erasing the account ends it with no refund.",
                "paid_subscription_active",
            )

        events = Event.objects.filter(organizer=locked)
        templates = InvitationTemplate.objects.filter(owner=locked)
        files = (
            event_files(events)
            + stored_files(templates, "preview_image", "background_image")
            + stored_files(User.objects.filter(pk=locked.pk), "profile_image")
        )

        summary = {
            "already_anonymized": False,
            "events": events.count(),
            "templates": templates.count(),
            "notifications": OrganizerNotification.objects.filter(organizer=locked).count(),
            "photographer_grants": PhotographerEventAccess.objects.filter(photographer=locked).count(),
            "files": len(files),
            "paid_subscription_closed": paid is not None,
        }

        if dry_run:
            return summary

        # Events first: their cascade removes the invitations that PROTECT
        # the custom templates deleted next.
        events.delete()
        ActiveFilledTemplate.objects.filter(organizer=locked).delete()
        templates.delete()
        OrganizerTemplateLibrary.objects.filter(organizer=locked).delete()
        OrganizerNotification.objects.filter(organizer=locked).delete()
        PhotographerEventAccess.objects.filter(photographer=locked).delete()
        MobileOTP.objects.filter(user=locked).delete()

        if paid is not None:
            Subscription.objects.filter(pk=paid.pk).update(
                status=Subscription.Status.CANCELLED, updated_at=timezone.now()
            )

        revoke_user_sessions(locked)

        locked.full_name = "Deleted user"
        locked.email = f"deleted-{locked.pk}@anonymized.invalid"
        locked.mobile_number = f"deleted-{locked.pk}"
        locked.profile_image = None
        locked.set_unusable_password()
        locked.is_active = False
        locked.is_verified = False
        locked.anonymized_at = timezone.now()
        locked.save()

        delete_files_on_commit(files)

    logger.info("Account %s anonymized.", user.pk)

    return summary
