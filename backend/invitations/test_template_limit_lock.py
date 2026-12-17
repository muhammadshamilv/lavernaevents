"""Audit L6: every path that checks the template limit and then adds to
the library holds the organizer row lock in between.

SQLite has no SELECT ... FOR UPDATE, so the race itself cannot be shown
here; these tests prove the lock is taken and the limit still holds."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase

from guests.models import Guest
from memberships.models import MembershipPlan
from notifications.test_send_safety import SendFixture

from .models import InvitationTemplate
from .services import InvitationError, get_or_create_invitation


class LegacyInvitationPathLockTests(TestCase):
    def setUp(self):
        self.organizer = SendFixture.make_sender("9000008001")
        MembershipPlan.objects.filter(subscriptions__user=self.organizer).update(template_limit=1)
        self.event = SendFixture.make_event(self.organizer)
        self.guest = Guest.objects.create(event=self.event, name="Asha", mobile_number="9000008002")
        self.first = InvitationTemplate.objects.create(name="One", channel="EMAIL")
        self.second = InvitationTemplate.objects.create(name="Two", channel="EMAIL")

    def test_the_organizer_row_is_locked(self):
        manager = get_user_model().objects
        with mock.patch.object(type(manager), "select_for_update", autospec=True,
                               side_effect=lambda self_, *a, **k: get_user_model()._base_manager.all()) as lock:
            get_or_create_invitation(self.event, self.guest, self.first.pk, self.organizer)

        lock.assert_called()

    def test_the_limit_still_holds(self):
        get_or_create_invitation(self.event, self.guest, self.first.pk, self.organizer)

        with self.assertRaises(InvitationError) as raised:
            get_or_create_invitation(self.event, self.guest, self.second.pk, self.organizer)

        self.assertEqual(raised.exception.code, "template_limit_exceeded")
