# backend/payments/tests.py
"""Razorpay payment flow tests. No real Razorpay call and no real money:
``razorpay.Client`` is replaced by ``FakeRazorpay`` (an in-memory gateway);
signatures are checked by the real SDK utility.

Run:  python manage.py test payments --settings=config.test_settings
"""

import hashlib
import hmac
import io
import json
from datetime import timedelta
from decimal import Decimal
from unittest import mock

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from razorpay.errors import BadRequestError, SignatureVerificationError
from razorpay.utility.utility import Utility
from rest_framework.test import APIClient

from common.models import PaymentProvider
from memberships.models import MembershipPlan, Subscription
from memberships.topup_models import TopupPack, TopupPurchase

from . import services
from .models import Payment

KEY_ID = "rzp_test_unit123"
KEY_SECRET = "unit-key-secret"
WEBHOOK_SECRET = "unit-webhook-secret"


def sign_checkout(order_id: str, payment_id: str, secret: str = KEY_SECRET) -> str:
    return hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()


def sign_webhook(body: bytes, secret: str = WEBHOOK_SECRET) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class FakeRazorpay:
    """An in-memory Razorpay: orders, their payments, and a call log."""

    def __init__(self):
        self.orders = {}
        self.payments = {}
        self.calls = []
        self.down = False  # True -> every call fails like a network error

    # -- what razorpay.Client(auth=...) returns --------------------------
    def client(self, auth=None, **options):
        gateway = self

        class _Orders:
            def create(self, data, timeout=None):
                gateway._call("create", data)
                order_id = f"order_{len(gateway.orders) + 1:04d}"
                gateway.orders[order_id] = {
                    "id": order_id,
                    "entity": "order",
                    "amount": data["amount"],
                    "currency": data["currency"],
                    "receipt": data["receipt"],
                    "notes": data["notes"],
                    "status": "created",
                }
                return dict(gateway.orders[order_id])

            def fetch(self, order_id, timeout=None):
                gateway._call("fetch", order_id)
                if order_id not in gateway.orders:
                    raise BadRequestError("The id provided does not exist")
                return dict(gateway.orders[order_id])

            def payments(self, order_id, timeout=None):
                gateway._call("payments", order_id)
                items = [dict(p) for p in gateway.payments.get(order_id, [])]
                return {"entity": "collection", "count": len(items), "items": items}

        class _Client:
            def __init__(self):
                self.auth = auth
                self.order = _Orders()
                self.utility = Utility(self)

        return _Client()

    def _call(self, name, arg):
        self.calls.append((name, arg))
        if self.down:
            raise requests.ConnectionError("gateway unreachable")

    def call_names(self):
        return [name for name, _ in self.calls]

    # -- what a customer does on the checkout ---------------------------
    def pay(self, order_id, status="captured", amount=None, currency="INR"):
        order = self.orders[order_id]
        payment = {
            "id": f"pay_{sum(len(v) for v in self.payments.values()) + 1:04d}",
            "entity": "payment",
            "order_id": order_id,
            "status": status,
            "amount": order["amount"] if amount is None else amount,
            "currency": currency,
        }
        self.payments.setdefault(order_id, []).append(payment)
        order["status"] = "paid" if status == "captured" else "attempted"
        return payment


@override_settings(
    RAZORPAY_KEY_ID=KEY_ID,
    RAZORPAY_KEY_SECRET=KEY_SECRET,
    RAZORPAY_WEBHOOK_SECRET=WEBHOOK_SECRET,
    PAYMENTS_ENABLED=True,
)
class RazorpayTestBase(TestCase):
    def setUp(self):
        cache.clear()  # throttle counters
        self.user = self.make_organizer("9000000051", "org51@example.com")
        self.plan = MembershipPlan.objects.create(
            name="Gold", slug="gold", price=Decimal("999.00"), duration_days=30,
            total_invitations=100, voice_call_limit=10,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

        self.gateway = FakeRazorpay()
        patcher = mock.patch.object(services.razorpay, "Client", side_effect=self.gateway.client)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def make_organizer(mobile, email):
        user = get_user_model().objects.create_user(
            mobile_number=mobile, password="Strong@Pass91", full_name="Org One", email=email,
        )
        # Only verified organizer accounts may buy (see check_can_purchase).
        user.role = "ORGANIZER"
        user.is_verified = True
        user.save()
        return user

    def create_plan_order(self, slug="gold", client=None):
        response = (client or self.client).post(
            "/api/payments/create-checkout-session/", {"plan_slug": slug}, format="json"
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["data"]["order_id"]

    def status_of(self, order_id):
        response = self.client.get(f"/api/payments/status/{order_id}/")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["data"]

    def active_subscriptions(self, user=None):
        return Subscription.objects.filter(user=user or self.user, status=Subscription.Status.ACTIVE)


# ---------------------------------------------------------------------
# Creating orders
# ---------------------------------------------------------------------

class CreateOrderTests(RazorpayTestBase):
    def test_creates_order_in_paise_and_returns_checkout_info(self):
        response = self.client.post(
            "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
        )

        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()["data"]
        self.assertEqual(data["amount"], 99900)
        self.assertEqual(data["currency"], "INR")
        self.assertEqual(data["key_id"], KEY_ID)
        self.assertEqual(data["mode"], "test")
        self.assertEqual(data["kind"], "PLAN")
        self.assertEqual(data["prefill"]["contact"], "+919000000051")

        sent = self.gateway.calls[0][1]
        self.assertEqual(sent["amount"], 99900)
        self.assertEqual(sent["currency"], "INR")
        self.assertTrue(sent["receipt"].startswith("plan_"))
        self.assertLessEqual(len(sent["receipt"]), 40)
        self.assertEqual(sent["notes"], {"user_id": str(self.user.pk), "kind": "PLAN", "plan_slug": "gold"})
        self.assertEqual(sent["payment"]["capture"], "automatic")

        payment = Payment.objects.get()
        self.assertEqual(payment.provider_order_id, data["order_id"])
        self.assertEqual(payment.provider, PaymentProvider.RAZORPAY)
        self.assertEqual(payment.status, Payment.Status.CREATED)
        self.assertEqual(payment.amount, Decimal("999.00"))

    def test_client_cannot_choose_the_amount(self):
        self.client.post(
            "/api/payments/create-checkout-session/",
            {"plan_slug": "gold", "amount": 1, "price": "1.00"},
            format="json",
        )

        self.assertEqual(self.gateway.calls[0][1]["amount"], 99900)

    def test_response_never_contains_a_secret(self):
        response = self.client.post(
            "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
        )

        self.assertNotIn(KEY_SECRET.encode(), response.content)
        self.assertNotIn(WEBHOOK_SECRET.encode(), response.content)

    def test_paise_conversion_is_exact(self):
        self.assertEqual(services.to_paise(Decimal("0.29")), 29)
        self.assertEqual(services.to_paise("1234.56"), 123456)
        self.assertEqual(services.to_paise(Decimal("100")), 10000)

    @override_settings(RAZORPAY_KEY_ID="rzp_live_unit123")
    def test_live_key_reports_live_mode(self):
        response = self.client.post(
            "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
        )

        self.assertEqual(response.json()["data"]["mode"], "live")

    @override_settings(RAZORPAY_KEY_ID="key_unit123")
    def test_unknown_key_prefix_is_503_and_calls_nothing(self):
        response = self.client.post(
            "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.gateway.calls, [])
        self.assertFalse(Payment.objects.exists())

    @override_settings(RAZORPAY_KEY_SECRET="")
    def test_missing_secret_is_503(self):
        response = self.client.post(
            "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
        )

        self.assertEqual(response.status_code, 503)

    @override_settings(PAYMENTS_ENABLED=False)
    def test_payments_switched_off_is_503(self):
        response = self.client.post(
            "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.gateway.calls, [])

    def test_free_plan_is_refused(self):
        MembershipPlan.objects.create(name="Free", slug="free", price=Decimal("0"))

        response = self.client.post(
            "/api/payments/create-checkout-session/", {"plan_slug": "free"}, format="json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.gateway.calls, [])

    def test_unknown_plan_is_404(self):
        response = self.client.post(
            "/api/payments/create-checkout-session/", {"plan_slug": "nope"}, format="json"
        )

        self.assertEqual(response.status_code, 404)

    def test_gateway_failure_is_502_and_stores_nothing(self):
        self.gateway.down = True

        response = self.client.post(
            "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
        )

        self.assertEqual(response.status_code, 502)
        self.assertFalse(Payment.objects.exists())

    def test_unexpected_create_reply_is_502(self):
        with mock.patch.object(
            services, "_gateway_call", return_value={"id": "order_x", "amount": 1, "currency": "INR"}
        ):
            response = self.client.post(
                "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
            )

        self.assertEqual(response.status_code, 502)
        self.assertFalse(Payment.objects.exists())

    def test_already_on_this_plan_is_409(self):
        Subscription.objects.create(
            user=self.user, plan=self.plan, status=Subscription.Status.ACTIVE,
            expires_at=timezone.now() + timedelta(days=5),
        )

        response = self.client.post(
            "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
        )

        self.assertEqual(response.status_code, 409)

    def test_requires_login(self):
        response = APIClient().post(
            "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
        )

        self.assertEqual(response.status_code, 401)

    def test_non_organizer_is_403(self):
        self.user.role = "GUEST"
        self.user.save()

        response = self.client.post(
            "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
        )

        self.assertEqual(response.status_code, 403)


class OneOpenOrderTests(RazorpayTestBase):
    """M1: never two open orders for the same plan / pack."""

    def test_second_click_reuses_the_open_order(self):
        first = self.create_plan_order()
        second = self.create_plan_order()

        self.assertEqual(first, second)
        self.assertEqual(self.gateway.call_names().count("create"), 1)
        self.assertEqual(Payment.objects.count(), 1)

    def test_changed_price_closes_the_open_order_and_makes_a_new_one(self):
        first = self.create_plan_order()
        self.plan.price = Decimal("1299.00")
        self.plan.save()

        second = self.create_plan_order()

        self.assertNotEqual(first, second)
        old = Payment.objects.get(provider_order_id=first)
        self.assertEqual(old.status, Payment.Status.FAILED)
        self.assertIn("price changed", old.last_failure_reason)
        self.assertEqual(Payment.objects.get(provider_order_id=second).amount, Decimal("1299.00"))
        self.assertEqual(self.gateway.orders[second]["amount"], 129900)

    def test_open_order_paid_meanwhile_is_settled_not_charged_again(self):
        first = self.create_plan_order()
        self.gateway.pay(first)

        response = self.client.post(
            "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(Payment.objects.get().status, Payment.Status.PAID)
        self.assertEqual(self.active_subscriptions().count(), 1)
        self.assertEqual(self.gateway.call_names().count("create"), 1)

    def test_open_order_being_paid_is_409(self):
        first = self.create_plan_order()
        self.gateway.pay(first, status="authorized")

        response = self.client.post(
            "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(Payment.objects.count(), 1)

    def test_day_old_open_order_is_not_reused(self):
        first = self.create_plan_order()
        Payment.objects.filter(provider_order_id=first).update(
            created_at=timezone.now() - timedelta(hours=25)
        )

        self.assertNotEqual(self.create_plan_order(), first)

    def test_other_users_open_order_is_never_reused(self):
        other = self.make_organizer("9000000052", "org52@example.com")
        other_client = APIClient()
        other_client.force_authenticate(other)

        self.assertNotEqual(self.create_plan_order(), self.create_plan_order(client=other_client))


# ---------------------------------------------------------------------
# Checkout result (verify)
# ---------------------------------------------------------------------

class VerifyTests(RazorpayTestBase):
    def verify(self, order_id, payment_id, signature, client=None):
        return (client or self.client).post(
            "/api/payments/verify/",
            {
                "razorpay_order_id": order_id,
                "razorpay_payment_id": payment_id,
                "razorpay_signature": signature,
            },
            format="json",
        )

    def test_good_signature_settles_after_refetch(self):
        order_id = self.create_plan_order()
        paid = self.gateway.pay(order_id)

        response = self.verify(order_id, paid["id"], sign_checkout(order_id, paid["id"]))

        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()["data"]
        self.assertEqual((data["kind"], data["status"], data["gateway_state"]), ("PLAN", "PAID", "paid"))
        payment = Payment.objects.get()
        self.assertEqual(payment.provider_payment_id, paid["id"])
        self.assertEqual(self.active_subscriptions().get().plan, self.plan)
        self.assertIn("fetch", self.gateway.call_names())

    def test_bad_signature_is_400_and_changes_nothing(self):
        order_id = self.create_plan_order()
        paid = self.gateway.pay(order_id)
        calls_before = len(self.gateway.calls)

        response = self.verify(order_id, paid["id"], sign_checkout(order_id, paid["id"], "wrong"))

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)
        self.assertEqual(len(self.gateway.calls), calls_before)

    def test_tampered_payment_id_is_400(self):
        order_id = self.create_plan_order()
        paid = self.gateway.pay(order_id)

        response = self.verify(order_id, "pay_forged", sign_checkout(order_id, paid["id"]))

        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.active_subscriptions().exists())

    def test_non_ascii_signature_is_400_not_500(self):
        order_id = self.create_plan_order()

        response = self.verify(order_id, "pay_1", "é" * 64)

        self.assertEqual(response.status_code, 400)

    def test_valid_signature_but_not_captured_is_not_settled(self):
        # The browser's success claim alone never activates anything.
        order_id = self.create_plan_order()
        attempt = self.gateway.pay(order_id, status="authorized")

        response = self.verify(order_id, attempt["id"], sign_checkout(order_id, attempt["id"]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["gateway_state"], "pending")
        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)
        self.assertFalse(self.active_subscriptions().exists())

    def test_other_users_order_is_404(self):
        order_id = self.create_plan_order()
        paid = self.gateway.pay(order_id)
        other = self.make_organizer("9000000052", "org52@example.com")
        other_client = APIClient()
        other_client.force_authenticate(other)

        response = self.verify(order_id, paid["id"], sign_checkout(order_id, paid["id"]), other_client)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)

    def test_missing_fields_are_400(self):
        response = self.client.post("/api/payments/verify/", {}, format="json")

        self.assertEqual(response.status_code, 400)

    def test_signature_helper_agrees_with_the_sdk(self):
        signature = sign_checkout("order_1", "pay_1")

        client = FakeRazorpay().client(auth=(KEY_ID, KEY_SECRET))
        self.assertTrue(client.utility.verify_payment_signature({
            "razorpay_order_id": "order_1", "razorpay_payment_id": "pay_1", "razorpay_signature": signature,
        }))
        with self.assertRaises(SignatureVerificationError):
            client.utility.verify_payment_signature({
                "razorpay_order_id": "order_1", "razorpay_payment_id": "pay_2", "razorpay_signature": signature,
            })


# ---------------------------------------------------------------------
# Status page (and the H1 reconciliation fix)
# ---------------------------------------------------------------------

class StatusTests(RazorpayTestBase):
    def test_paid_order_activates_plan_once(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id)

        first = self.status_of(order_id)
        second = self.status_of(order_id)

        self.assertEqual((first["status"], first["gateway_state"]), ("PAID", "paid"))
        self.assertEqual(second["status"], "PAID")
        self.assertEqual(Subscription.objects.filter(user=self.user).count(), 1)

    def test_unpaid_order_stays_created_and_says_unpaid(self):
        order_id = self.create_plan_order()

        data = self.status_of(order_id)

        self.assertEqual((data["status"], data["gateway_state"]), ("CREATED", "unpaid"))

    def test_only_failed_attempts_is_unpaid_and_order_stays_open(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id, status="failed")

        data = self.status_of(order_id)

        self.assertEqual((data["status"], data["gateway_state"]), ("CREATED", "unpaid"))

    def test_attempt_in_progress_is_pending_never_unpaid(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id, status="authorized")

        self.assertEqual(self.status_of(order_id)["gateway_state"], "pending")

    def test_failed_row_paid_later_is_settled_by_the_poll(self):
        order_id = self.create_plan_order()
        Payment.objects.update(status=Payment.Status.FAILED)
        self.gateway.pay(order_id)

        data = self.status_of(order_id)

        self.assertEqual(data["status"], "PAID")
        self.assertTrue(self.active_subscriptions().exists())

    def test_week_old_failed_row_is_not_rechecked(self):
        order_id = self.create_plan_order()
        Payment.objects.update(
            status=Payment.Status.FAILED, created_at=timezone.now() - timedelta(days=8)
        )
        calls_before = len(self.gateway.calls)

        data = self.status_of(order_id)

        self.assertEqual((data["status"], data["gateway_state"]), ("FAILED", "unknown"))
        self.assertEqual(len(self.gateway.calls), calls_before)

    def test_gateway_down_is_unknown_not_unpaid(self):
        order_id = self.create_plan_order()
        self.gateway.down = True

        data = self.status_of(order_id)

        self.assertEqual((data["status"], data["gateway_state"]), ("CREATED", "unknown"))

    def test_wrong_amount_is_never_activated(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id, amount=100)
        self.gateway.orders[order_id]["amount"] = 100

        data = self.status_of(order_id)

        self.assertEqual((data["status"], data["gateway_state"]), ("CREATED", "unknown"))
        self.assertFalse(self.active_subscriptions().exists())

    def test_wrong_currency_is_never_activated(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id, currency="USD")

        self.assertEqual(self.status_of(order_id)["status"], "CREATED")
        self.assertFalse(self.active_subscriptions().exists())

    def test_other_users_order_is_404(self):
        order_id = self.create_plan_order()
        other = self.make_organizer("9000000052", "org52@example.com")
        client = APIClient()
        client.force_authenticate(other)

        self.assertEqual(client.get(f"/api/payments/status/{order_id}/").status_code, 404)

    def test_cashfree_history_row_is_never_sent_to_razorpay(self):
        Payment.objects.create(
            user=self.user, plan=self.plan, provider=PaymentProvider.CASHFREE,
            provider_order_id="PLAN_cf1", amount=Decimal("999.00"), status=Payment.Status.CREATED,
        )

        data = self.status_of("PLAN_cf1")

        self.assertEqual(data["gateway_state"], "unknown")
        self.assertEqual(self.gateway.calls, [])

    def test_paid_row_is_not_rechecked(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id)
        self.status_of(order_id)
        calls_before = len(self.gateway.calls)

        self.assertEqual(self.status_of(order_id)["gateway_state"], "paid")
        self.assertEqual(len(self.gateway.calls), calls_before)


class SamePlanSettleTests(RazorpayTestBase):
    """M1 (b): paying again for the current plan extends it, keeping usage."""

    def test_same_plan_settle_extends_and_keeps_usage(self):
        current = Subscription.objects.create(
            user=self.user, plan=self.plan, status=Subscription.Status.ACTIVE,
            expires_at=timezone.now() + timedelta(days=10), invitations_used=40,
        )
        old_expiry = current.expires_at
        # A second order for the same plan (e.g. opened before the first
        # one was paid) that is paid now.
        order = services._client().order.create(
            {"amount": 99900, "currency": "INR", "receipt": "plan_x", "notes": {}}
        )
        Payment.objects.create(
            user=self.user, plan=self.plan, provider_order_id=order["id"], amount=Decimal("999.00"),
        )
        self.gateway.pay(order["id"])

        self.assertEqual(services.settle_from_gateway(order["id"]), "paid")

        current.refresh_from_db()
        self.assertEqual(current.status, Subscription.Status.ACTIVE)
        self.assertEqual(current.expires_at, old_expiry + timedelta(days=30))
        self.assertEqual(current.invitations_used, 40)
        self.assertEqual(Subscription.objects.filter(user=self.user).count(), 1)

    def test_different_plan_still_replaces(self):
        silver = MembershipPlan.objects.create(name="Silver", slug="silver", price=Decimal("499.00"))
        Subscription.objects.create(
            user=self.user, plan=silver, status=Subscription.Status.ACTIVE,
            expires_at=timezone.now() + timedelta(days=10),
        )
        order_id = self.create_plan_order()
        self.gateway.pay(order_id)

        self.status_of(order_id)

        self.assertEqual(self.active_subscriptions().get().plan, self.plan)


# ---------------------------------------------------------------------
# Webhook
# ---------------------------------------------------------------------

class WebhookTests(RazorpayTestBase):
    def post_webhook(self, payload, signature=None, raw=None):
        body = raw if raw is not None else json.dumps(payload).encode()
        return APIClient().post(
            "/api/payments/webhook/",
            data=body,
            content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE=signature if signature is not None else sign_webhook(body),
            HTTP_X_RAZORPAY_EVENT_ID="evt_unit",
        )

    @staticmethod
    def captured_event(order_id, payment_id="pay_x", event="payment.captured", amount=99900):
        payment = {"id": payment_id, "order_id": order_id, "amount": amount, "status": "captured"}
        payload = {"payment": {"entity": payment}}
        if event == "order.paid":
            payload["order"] = {"entity": {"id": order_id, "status": "paid"}}
        return {"entity": "event", "event": event, "payload": payload}

    def test_payment_captured_settles(self):
        order_id = self.create_plan_order()
        paid = self.gateway.pay(order_id)

        response = self.post_webhook(self.captured_event(order_id, paid["id"]))

        self.assertEqual(response.status_code, 200)
        payment = Payment.objects.get()
        self.assertEqual(payment.status, Payment.Status.PAID)
        self.assertEqual(payment.provider_payment_id, paid["id"])

    def test_order_paid_settles(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id)

        response = self.post_webhook(self.captured_event(order_id, event="order.paid"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Payment.objects.get().status, Payment.Status.PAID)

    def test_duplicate_delivery_is_harmless(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id)

        with mock.patch.object(
            services, "activate_or_extend_paid_plan", wraps=services.activate_or_extend_paid_plan
        ) as activate:
            self.post_webhook(self.captured_event(order_id))
            self.post_webhook(self.captured_event(order_id))
            self.post_webhook(self.captured_event(order_id, event="order.paid"))

        activate.assert_called_once()
        self.assertEqual(Subscription.objects.filter(user=self.user).count(), 1)

    def test_bad_signature_is_refused_and_changes_nothing(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id)
        body = json.dumps(self.captured_event(order_id)).encode()

        response = self.post_webhook(None, signature=sign_webhook(body, "wrong"), raw=body)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)

    def test_key_secret_is_not_the_webhook_secret(self):
        order_id = self.create_plan_order()
        body = json.dumps(self.captured_event(order_id)).encode()

        response = self.post_webhook(None, signature=sign_webhook(body, KEY_SECRET), raw=body)

        self.assertEqual(response.status_code, 400)

    def test_missing_signature_is_refused(self):
        response = self.post_webhook({"event": "payment.captured"}, signature="")

        self.assertEqual(response.status_code, 400)

    def test_non_ascii_signature_is_400_not_500(self):
        response = self.post_webhook({"event": "payment.captured"}, signature="é" * 64)

        self.assertEqual(response.status_code, 400)

    def test_tampered_body_is_refused(self):
        order_id = self.create_plan_order()
        body = json.dumps(self.captured_event(order_id)).encode()
        signature = sign_webhook(body)
        tampered = body.replace(b"99900", b"10000")

        response = self.post_webhook(None, signature=signature, raw=tampered)

        self.assertEqual(response.status_code, 400)

    def test_webhook_never_trusts_its_own_body(self):
        # The event claims "captured" but Razorpay itself says unpaid.
        order_id = self.create_plan_order()

        response = self.post_webhook(self.captured_event(order_id))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)
        self.assertFalse(self.active_subscriptions().exists())

    def test_amount_mismatch_is_acknowledged_but_not_settled(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id, amount=500)

        response = self.post_webhook(self.captured_event(order_id, amount=500))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)
        self.assertFalse(self.active_subscriptions().exists())

    def test_failed_event_records_reason_and_keeps_order_open(self):
        order_id = self.create_plan_order()
        failed = self.gateway.pay(order_id, status="failed")
        event = {
            "event": "payment.failed",
            "payload": {"payment": {"entity": {
                "id": failed["id"], "order_id": order_id, "status": "failed",
                "error_description": "Payment was declined by the bank.",
            }}},
        }

        self.assertEqual(self.post_webhook(event).status_code, 200)
        payment = Payment.objects.get()
        self.assertEqual(payment.status, Payment.Status.CREATED)
        self.assertEqual(payment.last_failure_reason, "Payment was declined by the bank.")

        # The customer retries on the same order and succeeds.
        self.gateway.pay(order_id)
        self.post_webhook(self.captured_event(order_id))
        self.assertEqual(Payment.objects.get().status, Payment.Status.PAID)

    def test_unknown_order_is_acknowledged(self):
        response = self.post_webhook(self.captured_event("order_unknown"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.gateway.calls, [])

    def test_other_events_are_ignored(self):
        response = self.post_webhook({"event": "refund.created", "payload": {}})

        self.assertEqual(response.status_code, 200)

    def test_gateway_down_asks_razorpay_to_retry(self):
        order_id = self.create_plan_order()
        self.gateway.down = True

        response = self.post_webhook(self.captured_event(order_id))

        self.assertEqual(response.status_code, 503)
        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)

    def test_invalid_json_with_valid_signature_is_400(self):
        body = b"not json"

        response = self.post_webhook(None, raw=body)

        self.assertEqual(response.status_code, 400)

    @override_settings(RAZORPAY_WEBHOOK_SECRET="")
    def test_unconfigured_webhook_is_503(self):
        self.assertEqual(self.post_webhook({"event": "payment.captured"}).status_code, 503)

    def test_signature_check_matches_the_sdk(self):
        body = json.dumps(self.captured_event("order_1")).encode()
        signature = sign_webhook(body)

        self.assertTrue(services.verify_webhook_signature(body, signature))
        self.assertTrue(Utility(None).verify_webhook_signature(body.decode(), signature, WEBHOOK_SECRET))
        self.assertFalse(services.verify_webhook_signature(body, ""))
        self.assertFalse(services.verify_webhook_signature(body + b" ", signature))


# ---------------------------------------------------------------------
# Topups
# ---------------------------------------------------------------------

class TopupTests(RazorpayTestBase):
    def setUp(self):
        super().setUp()
        self.subscription = Subscription.objects.create(
            user=self.user, plan=self.plan, status=Subscription.Status.ACTIVE,
            expires_at=timezone.now() + timedelta(days=20),
        )
        self.pack = TopupPack.objects.create(
            name="100 invites", kind=TopupPack.Kind.INVITATIONS, quantity=100, price=Decimal("199.00")
        )

    def create_topup_order(self):
        response = self.client.post(
            "/api/payments/topup/create-checkout-session/", {"pack_id": self.pack.pk}, format="json"
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["data"]

    def topup_status(self, order_id):
        response = self.client.get(f"/api/payments/topup/status/{order_id}/")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["data"]

    def test_topup_order_in_paise_with_pack_notes(self):
        data = self.create_topup_order()

        self.assertEqual((data["kind"], data["amount"]), ("TOPUP", 19900))
        sent = self.gateway.calls[0][1]
        self.assertTrue(sent["receipt"].startswith("topup_"))
        self.assertLessEqual(len(sent["receipt"]), 40)
        self.assertEqual(sent["notes"]["pack_id"], str(self.pack.pk))

    def test_topup_second_click_reuses_the_open_order(self):
        self.assertEqual(self.create_topup_order()["order_id"], self.create_topup_order()["order_id"])
        self.assertEqual(TopupPurchase.objects.count(), 1)

    def test_paid_topup_credits_exactly_once(self):
        order_id = self.create_topup_order()["order_id"]
        paid = self.gateway.pay(order_id)

        self.topup_status(order_id)
        self.topup_status(order_id)
        WebhookTests.post_webhook(self, WebhookTests.captured_event(order_id, paid["id"], amount=19900))
        self.client.post(
            "/api/payments/verify/",
            {"razorpay_order_id": order_id, "razorpay_payment_id": paid["id"],
             "razorpay_signature": sign_checkout(order_id, paid["id"])},
            format="json",
        )

        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.invitations_topup, 100)
        self.assertEqual(TopupPurchase.objects.get().status, TopupPurchase.Status.PAID)

    def test_verify_reports_topup_kind(self):
        order_id = self.create_topup_order()["order_id"]
        paid = self.gateway.pay(order_id)

        response = self.client.post(
            "/api/payments/verify/",
            {"razorpay_order_id": order_id, "razorpay_payment_id": paid["id"],
             "razorpay_signature": sign_checkout(order_id, paid["id"])},
            format="json",
        )

        self.assertEqual(response.json()["data"]["kind"], "TOPUP")

    def test_topup_credit_locks_the_user_first(self):
        order_id = self.create_topup_order()["order_id"]
        self.gateway.pay(order_id)

        with mock.patch.object(services, "lock_user", wraps=services.lock_user) as lock:
            self.topup_status(order_id)

        self.assertIn(mock.call(self.user), lock.call_args_list)

    def test_topup_wrong_amount_not_credited(self):
        order_id = self.create_topup_order()["order_id"]
        self.gateway.pay(order_id, amount=100)

        self.assertEqual(self.topup_status(order_id)["status"], "CREATED")
        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.invitations_topup, 0)

    def test_failed_topup_paid_later_is_credited(self):
        order_id = self.create_topup_order()["order_id"]
        TopupPurchase.objects.update(status=TopupPurchase.Status.FAILED)
        self.gateway.pay(order_id)

        self.assertEqual(self.topup_status(order_id)["status"], "PAID")
        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.invitations_topup, 100)

    def test_voice_pack_is_refused_and_nothing_is_ordered(self):
        self.plan.voice_call_limit = 50
        self.plan.save()
        voice = TopupPack.objects.create(
            name="20 calls", kind=TopupPack.Kind.VOICE_CALLS, quantity=20, price=Decimal("99.00")
        )

        response = self.client.post(
            "/api/payments/topup/create-checkout-session/", {"pack_id": voice.pk}, format="json"
        )

        self.assertEqual(response.status_code, 409)
        self.assertIn("Voice call packs are not available", response.json()["message"])
        self.assertEqual(self.gateway.calls, [])
        self.assertFalse(TopupPurchase.objects.exists())

    def test_voice_packs_are_not_listed(self):
        TopupPack.objects.create(name="20 calls", kind=TopupPack.Kind.VOICE_CALLS, quantity=20, price=Decimal("99.00"))

        listed = self.client.get("/api/memberships/topup-packs/").json()["data"]

        self.assertEqual([row["kind"] for row in listed], ["INVITATIONS"])

    def test_topup_needs_active_plan(self):
        self.subscription.delete()

        response = self.client.post(
            "/api/payments/topup/create-checkout-session/", {"pack_id": self.pack.pk}, format="json"
        )

        self.assertEqual(response.status_code, 409)

    def test_paid_topup_without_plan_stays_paid_for_support(self):
        order_id = self.create_topup_order()["order_id"]
        self.gateway.pay(order_id)
        self.subscription.delete()

        self.assertEqual(self.topup_status(order_id)["status"], "PAID")


# ---------------------------------------------------------------------
# reconcile_payments command (H1 safety net; Phase 5 schedules it)
# ---------------------------------------------------------------------

class ReconcileCommandTests(RazorpayTestBase):
    def run_command(self, *args):
        out, err = io.StringIO(), io.StringIO()
        call_command("reconcile_payments", *args, stdout=out, stderr=err)
        return out.getvalue(), err.getvalue()

    def age(self, order_id, **delta):
        Payment.objects.filter(provider_order_id=order_id).update(created_at=timezone.now() - timedelta(**delta))

    def test_failed_then_paid_is_settled(self):
        order_id = self.create_plan_order()
        Payment.objects.update(status=Payment.Status.FAILED)
        self.gateway.pay(order_id)

        out, err = self.run_command()

        self.assertEqual(Payment.objects.get().status, Payment.Status.PAID)
        self.assertTrue(self.active_subscriptions().exists())
        self.assertIn("settled 1", out)
        self.assertEqual(err, "")

    def test_paid_topup_is_credited(self):
        Subscription.objects.create(
            user=self.user, plan=self.plan, status=Subscription.Status.ACTIVE,
            expires_at=timezone.now() + timedelta(days=20),
        )
        pack = TopupPack.objects.create(
            name="50", kind=TopupPack.Kind.INVITATIONS, quantity=50, price=Decimal("99.00")
        )
        response = self.client.post(
            "/api/payments/topup/create-checkout-session/", {"pack_id": pack.pk}, format="json"
        )
        self.gateway.pay(response.json()["data"]["order_id"])

        self.run_command()
        self.run_command()

        self.assertEqual(self.active_subscriptions().get().invitations_topup, 50)

    def test_old_unpaid_order_is_closed_young_one_is_left_open(self):
        old = self.create_plan_order()
        self.age(old, hours=25)
        Payment.objects.filter(provider_order_id=old).update(plan=MembershipPlan.objects.create(
            name="Silver", slug="silver", price=Decimal("999.00")
        ))
        young = self.create_plan_order()

        self.run_command()

        closed = Payment.objects.get(provider_order_id=old)
        self.assertEqual(closed.status, Payment.Status.FAILED)
        self.assertEqual(closed.last_failure_reason, "Closed unpaid after 24 hours.")
        self.assertEqual(Payment.objects.get(provider_order_id=young).status, Payment.Status.CREATED)

    def test_closed_order_paid_later_is_still_settled(self):
        order_id = self.create_plan_order()
        self.age(order_id, hours=25)
        self.run_command()
        self.gateway.pay(order_id)

        self.run_command()

        self.assertEqual(Payment.objects.get().status, Payment.Status.PAID)

    def test_payment_in_progress_is_left_alone(self):
        order_id = self.create_plan_order()
        self.age(order_id, hours=25)
        self.gateway.pay(order_id, status="authorized")

        self.run_command()

        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)

    def test_idempotent_and_quiet(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id)

        first, _ = self.run_command()
        second, second_err = self.run_command()
        third, _ = self.run_command()

        self.assertIn("settled 1", first)
        self.assertEqual((second, second_err, third), ("", "", ""))
        self.assertEqual(Subscription.objects.filter(user=self.user).count(), 1)

    def test_nothing_to_do_prints_nothing(self):
        self.create_plan_order()  # young and unpaid

        self.assertEqual(self.run_command(), ("", ""))

    def test_verbose_prints_a_summary(self):
        out, _ = self.run_command("-v", "2")

        self.assertIn("checked 0", out)

    def test_dry_run_changes_nothing(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id)

        out, _ = self.run_command("--dry-run")

        self.assertIn("dry run", out)
        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)

    def test_gateway_down_is_reported_and_changes_nothing(self):
        self.create_plan_order()
        self.gateway.down = True

        out, err = self.run_command()

        self.assertIn("errors 1", err)
        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)

    def test_old_and_cashfree_rows_are_not_sent_to_razorpay(self):
        old = self.create_plan_order()
        self.age(old, days=8)
        Payment.objects.create(
            user=self.user, plan=MembershipPlan.objects.create(name="S", slug="s", price=Decimal("9.00")),
            provider=PaymentProvider.CASHFREE, provider_order_id="PLAN_cf", amount=Decimal("9.00"),
        )
        calls_before = len(self.gateway.calls)

        self.run_command()

        self.assertEqual(len(self.gateway.calls), calls_before)

    def test_limit_caps_the_work(self):
        self.create_plan_order()
        TopupPurchase.objects.create(
            user=self.user,
            pack=TopupPack.objects.create(name="p", kind=TopupPack.Kind.INVITATIONS, quantity=1, price=1),
            provider_order_id=services._client().order.create(
                {"amount": 100, "currency": "INR", "receipt": "topup_x", "notes": {}}
            )["id"],
            amount=Decimal("1.00"),
        )
        self.gateway.calls.clear()

        out, _ = self.run_command("--limit", "1", "-v", "2")

        self.assertIn("checked 1", out)

    @override_settings(PAYMENTS_ENABLED=False)
    def test_payments_off_is_silent(self):
        self.assertEqual(self.run_command(), ("", ""))
        self.assertEqual(self.gateway.calls, [])

    @override_settings(RAZORPAY_KEY_SECRET="")
    def test_misconfigured_keys_fail_loudly(self):
        with self.assertRaises(CommandError):
            self.run_command()


# ---------------------------------------------------------------------
# Throttles (M5)
# ---------------------------------------------------------------------

def _rates(**overrides):
    rest = dict(settings.REST_FRAMEWORK)
    rest["DEFAULT_THROTTLE_RATES"] = {**rest["DEFAULT_THROTTLE_RATES"], **overrides}
    return rest


class ThrottleTests(RazorpayTestBase):
    def test_default_rates(self):
        rates = settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]

        self.assertEqual(rates["payment_create"], "10/min")
        self.assertEqual(rates["payment_status"], "60/min")

    def test_create_is_limited_per_user(self):
        with override_settings(REST_FRAMEWORK=_rates(payment_create="2/min")):
            codes = [
                self.client.post(
                    "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
                ).status_code
                for _ in range(3)
            ]

            # Another user has their own allowance.
            other = self.make_organizer("9000000052", "org52@example.com")
            other_client = APIClient()
            other_client.force_authenticate(other)
            other_code = other_client.post(
                "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
            ).status_code

        self.assertEqual(codes, [201, 201, 429])
        self.assertEqual(other_code, 201)

    def test_topup_create_shares_the_create_limit(self):
        with override_settings(REST_FRAMEWORK=_rates(payment_create="1/min")):
            self.client.post(
                "/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json"
            )
            response = self.client.post(
                "/api/payments/topup/create-checkout-session/", {"pack_id": 1}, format="json"
            )

        self.assertEqual(response.status_code, 429)

    def test_status_and_verify_are_limited(self):
        order_id = self.create_plan_order()

        with override_settings(REST_FRAMEWORK=_rates(payment_status="2/min")):
            codes = [self.client.get(f"/api/payments/status/{order_id}/").status_code for _ in range(2)]
            codes.append(self.client.post("/api/payments/verify/", {}, format="json").status_code)
            codes.append(self.client.get(f"/api/payments/topup/status/{order_id}/").status_code)

        self.assertEqual(codes, [200, 200, 429, 429])

    def test_webhook_is_never_throttled(self):
        body = b'{"event": "refund.created", "payload": {}}'

        with override_settings(REST_FRAMEWORK=_rates(anon="1/min")):
            codes = [
                APIClient().post(
                    "/api/payments/webhook/", data=body, content_type="application/json",
                    HTTP_X_RAZORPAY_SIGNATURE=sign_webhook(body),
                ).status_code
                for _ in range(3)
            ]

        self.assertEqual(codes, [200, 200, 200])


# ---------------------------------------------------------------------
# History and helpers
# ---------------------------------------------------------------------

class HistoryTests(RazorpayTestBase):
    def test_history_lists_razorpay_and_cashfree_rows(self):
        self.create_plan_order()
        Payment.objects.create(
            user=self.user, plan=self.plan, provider=PaymentProvider.CASHFREE,
            provider_order_id="PLAN_cf_old", amount=Decimal("999.00"), status=Payment.Status.PAID,
        )

        response = self.client.get("/api/payments/history/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["data"]), 2)

    def test_mode_follows_the_key_prefix(self):
        self.assertEqual(services.get_razorpay_mode("rzp_test_x"), "test")
        self.assertEqual(services.get_razorpay_mode("rzp_live_x"), "live")
        self.assertIsNone(services.get_razorpay_mode("rzp_x"))
        self.assertIsNone(services.get_razorpay_mode(""))
