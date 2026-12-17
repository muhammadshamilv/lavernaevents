"""Remove load-test data. Dry run by default.

    DJANGO_SETTINGS_MODULE=loadtest_settings python loadtest/cleanup.py           # counts only
    DJANGO_SETTINGS_MODULE=loadtest_settings python loadtest/cleanup.py --apply
    (staging VPS: add --remote, needs LOADTEST_CONFIRM=yes)

Deletes ONLY what seed.py tags: users whose email ends in @loadtest.invalid
(their events go through events.services.delete_event, which also removes
gallery files and cards; guests, invitations, templates and logs cascade), their
subscriptions, and the plan with slug "loadtest". It refuses to touch a user
without the tag, and refuses when a tagged user has a payment row (payments are
PROTECT and never created by the kit, so that would mean real data).
"""

import argparse
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "backend"))

import guard  # noqa: E402
from seed import EMAIL_DOMAIN, PLAN_SLUG, TAG  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--remote", action="store_true")
    args = parser.parse_args()

    if args.remote and os.environ.get("LOADTEST_CONFIRM") != "yes":
        sys.exit("cleanup: a remote database needs LOADTEST_CONFIRM=yes.")
    if guard._report("services", guard.check_services(guard.django_values(), remote=args.remote)):
        sys.exit(2)

    from django.contrib.auth import get_user_model
    from django.db import transaction

    from events.models import Event
    from events.services import delete_event
    from guests.models import Guest
    from memberships.models import MembershipPlan, Subscription
    from payments.models import Payment

    users = get_user_model().objects.filter(email__endswith="@" + EMAIL_DOMAIN)
    counts = {
        "users": users.count(),
        "events": Event.objects.filter(organizer__in=users).count(),
        "guests": Guest.objects.filter(event__organizer__in=users).count(),
        "subscriptions": Subscription.objects.filter(user__in=users).count(),
        "plans": MembershipPlan.objects.filter(slug=PLAN_SLUG).count(),
    }
    untagged_events = Event.objects.filter(organizer__in=users).exclude(name__startswith=TAG).count()
    payments = Payment.objects.filter(user__in=users).count()
    print("cleanup: " + ", ".join(f"{k} {v}" for k, v in counts.items()))

    if untagged_events or payments:
        sys.exit(f"cleanup: refused: {untagged_events} untagged events, {payments} payments on tagged users.")
    if not args.apply:
        print("cleanup: dry run; add --apply to delete.")
        return

    with transaction.atomic():
        Subscription.objects.filter(user__in=users).delete()
        for user in users.iterator():
            # Events first: Invitation.template is PROTECT, so a user whose own
            # template was used cannot be deleted while the invitations exist.
            # delete_event removes the stored files after the commit.
            for event in Event.objects.filter(organizer=user).iterator():
                delete_event(event)
            user.delete()
        MembershipPlan.objects.filter(slug=PLAN_SLUG, subscriptions__isnull=True).delete()

    left = get_user_model().objects.filter(email__endswith="@" + EMAIL_DOMAIN).count()
    print(f"cleanup: done; {left} tagged users left.")
    if left:
        sys.exit(1)


if __name__ == "__main__":
    main()
