"""A user with payment records can only be suspended, never deleted."""

from django.contrib.auth import get_user_model
from django.db.models.deletion import ProtectedError
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from memberships.models import MembershipPlan
from memberships.topup_models import TopupPack, TopupPurchase
from payments.models import Payment


class DeleteUserWithPaymentsTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.admin = users.create_user(
            mobile_number="+919000000006", email="admin6@example.com", password="pass-12345",
            full_name="Admin", role="ADMIN",
        )
        self.organizer = users.create_user(
            mobile_number="+919000000007", email="payer@example.com", password="pass-12345", full_name="Org",
        )

    def _payment(self):
        plan = MembershipPlan.objects.create(name="Basic", slug="basic-t", price=100, duration_days=30)
        return Payment.objects.create(
            user=self.organizer, plan=plan, stripe_checkout_session_id="order_1", amount=100,
            status=Payment.Status.FAILED,
        )

    def test_payment_protects_the_user(self):
        self._payment()

        with self.assertRaises(ProtectedError):
            self.organizer.delete()

    def test_topup_purchase_protects_the_user(self):
        pack = TopupPack.objects.create(name="Pack", kind="INVITATIONS", quantity=10, price=50)
        TopupPurchase.objects.create(
            user=self.organizer, pack=pack, stripe_checkout_session_id="order_2", amount=50
        )

        with self.assertRaises(ProtectedError):
            self.organizer.delete()

    def test_admin_delete_returns_409_and_keeps_the_user(self):
        payment = self._payment()
        client = APIClient()
        client.force_authenticate(self.admin)

        response = client.delete(reverse("admin-user-detail", args=[self.organizer.pk]))

        self.assertEqual(response.status_code, 409)
        self.assertFalse(response.data["success"])
        self.assertIn("Suspend", response.data["message"])
        self.assertTrue(Payment.objects.filter(pk=payment.pk).exists())
