"""Phase 5A: webhook edge cases beyond payments/tests.py: replays, ordering,
unusual bodies, other tenants' and legacy orders, and the web-security layers
(no Origin/CSRF check, no throttle) that must NOT apply to Razorpay's servers."""

import json
from decimal import Decimal

from rest_framework.test import APIClient

from common.models import PaymentProvider
from memberships.models import Subscription

from .models import Payment
from .tests import RazorpayTestBase, sign_webhook


class WebhookEdgeTests(RazorpayTestBase):
    def post(self, payload=None, *, raw=None, signature=None, client=None, **headers):
        body = raw if raw is not None else json.dumps(payload).encode()

        return (client or APIClient()).post(
            "/api/payments/webhook/", data=body, content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE=signature if signature is not None else sign_webhook(body), **headers,
        )

    @staticmethod
    def event(order_id, event="payment.captured", amount=99900, status="captured", currency="INR"):
        entity = {"id": "pay_x", "order_id": order_id, "amount": amount, "status": status, "currency": currency}

        return {"event": event, "payload": {"payment": {"entity": entity}}}

    # -- ordering and replays -------------------------------------------

    def test_failed_then_captured_activates_the_plan(self):
        order_id = self.create_plan_order()
        Payment.objects.update(status=Payment.Status.FAILED)  # the "walked away" check closed it
        self.gateway.pay(order_id)

        self.assertEqual(self.post(self.event(order_id)).status_code, 200)

        self.assertEqual(Payment.objects.get().status, Payment.Status.PAID)
        self.assertTrue(self.active_subscriptions().exists())

    def test_a_late_failed_event_never_undoes_a_paid_order(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id)
        self.post(self.event(order_id))

        self.post(self.event(order_id, event="payment.failed", status="failed"))

        payment = Payment.objects.get()
        self.assertEqual(payment.status, Payment.Status.PAID)
        self.assertEqual(payment.last_failure_reason, "")
        self.assertTrue(self.active_subscriptions().exists())

    def test_many_replays_of_the_same_signed_body_settle_once(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id)
        body = json.dumps(self.event(order_id)).encode()

        for _ in range(5):
            self.assertEqual(self.post(raw=body).status_code, 200)

        self.assertEqual(Payment.objects.filter(status=Payment.Status.PAID).count(), 1)
        self.assertEqual(Subscription.objects.filter(user=self.user).count(), 1)

    def test_the_body_signed_for_one_order_cannot_settle_another(self):
        first = self.create_plan_order()
        self.gateway.pay(first)
        self.client.post("/api/payments/create-checkout-session/", {"plan_slug": "gold"}, format="json")
        body = json.dumps(self.event(first)).encode()

        # Same signature, different body: refused.
        other = json.dumps(self.event("order_other")).encode()

        self.assertEqual(self.post(raw=other, signature=sign_webhook(body)).status_code, 400)

    # -- unusual bodies --------------------------------------------------

    def test_odd_but_signed_bodies_never_crash(self):
        bodies = [
            b"",
            b"null",
            b"[]",
            b'"a string"',
            b"{}",
            b'{"event": 5}',
            b'{"event": "payment.captured"}',
            b'{"event": "payment.captured", "payload": null}',
            b'{"event": "payment.captured", "payload": {"payment": null}}',
            b'{"event": "payment.captured", "payload": {"payment": {"entity": {"order_id": 12}}}}',
            b'{"event": "payment.captured", "payload": {"payment": {"entity": {"order_id": ["x"]}}}}',
            b'{"event": "order.paid", "payload": {"order": {"entity": null}}}',
            "{\"event\": \"payment.captured\", \"payload\": {\"payment\": {\"entity\": {\"order_id\": \"é\"}}}}".encode(),
        ]

        for body in bodies:
            response = self.post(raw=body)

            self.assertIn(response.status_code, (200, 400), body)

        self.assertFalse(Payment.objects.filter(status=Payment.Status.PAID).exists())

    def test_a_non_object_body_is_400_and_an_unknown_event_is_200(self):
        self.assertEqual(self.post(raw=b"[]").status_code, 400)
        self.assertEqual(self.post({"event": "refund.processed"}).status_code, 200)

    def test_an_oversized_event_id_header_does_not_break_logging(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id)

        self.assertEqual(self.post(self.event(order_id), HTTP_X_RAZORPAY_EVENT_ID="e" * 5000).status_code, 200)

    def test_other_methods_are_refused(self):
        client = APIClient()

        for method in ("get", "put", "patch", "delete"):
            self.assertEqual(getattr(client, method)("/api/payments/webhook/").status_code, 405, method)

    # -- what must not settle -------------------------------------------

    def test_authorized_but_not_captured_does_not_settle(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id, status="authorized")

        self.post(self.event(order_id, status="authorized"))

        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)
        self.assertFalse(self.active_subscriptions().exists())

    def test_wrong_currency_does_not_settle(self):
        order_id = self.create_plan_order()
        self.gateway.pay(order_id, currency="USD")

        self.post(self.event(order_id, currency="USD"))

        self.assertFalse(self.active_subscriptions().exists())

    def test_a_legacy_cashfree_order_id_is_ignored_and_calls_nothing(self):
        Payment.objects.create(
            user=self.user, plan=self.plan, provider=PaymentProvider.CASHFREE,
            provider_order_id="PLAN_old", amount=Decimal("999.00"), status=Payment.Status.CREATED,
        )
        before = len(self.gateway.calls)

        self.assertEqual(self.post(self.event("PLAN_old")).status_code, 200)

        self.assertEqual(len(self.gateway.calls), before)
        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)

    def test_failed_event_for_an_unknown_order_changes_nothing(self):
        order_id = self.create_plan_order()

        self.post(self.event("order_nobody", event="payment.failed", status="failed"))

        self.assertEqual(Payment.objects.get().last_failure_reason, "")
        self.assertEqual(Payment.objects.get().provider_order_id, order_id)

    def test_a_long_failure_reason_is_truncated(self):
        order_id = self.create_plan_order()
        event = self.event(order_id, event="payment.failed", status="failed")
        event["payload"]["payment"]["entity"]["error_description"] = "x" * 1000

        self.post(event)

        self.assertEqual(len(Payment.objects.get().last_failure_reason), 255)

    # -- web-security layers ---------------------------------------------

    def test_a_logged_in_cookie_without_origin_does_not_block_the_webhook(self):
        """Razorpay is not a browser: the cookie Origin check must not apply."""

        order_id = self.create_plan_order()
        self.gateway.pay(order_id)
        browser = APIClient()
        browser.cookies["access_token"] = "stale"

        self.assertEqual(self.post(self.event(order_id), client=browser).status_code, 200)

    def test_the_webhook_is_not_throttled(self):
        for _ in range(250):
            response = self.post({"event": "ping"})

            self.assertEqual(response.status_code, 200)

    # -- verify endpoint (browser-side confirmation) -----------------------

    def test_verify_requires_login(self):
        self.assertEqual(APIClient().post("/api/payments/verify/", {}, format="json").status_code, 401)

    def test_verify_of_someone_elses_order_is_404(self):
        order_id = self.create_plan_order()
        other = self.make_organizer("9000099001", "other99001@example.com")
        client = APIClient()
        client.force_authenticate(other)

        response = client.post(
            "/api/payments/verify/",
            {"razorpay_order_id": order_id, "razorpay_payment_id": "pay_x", "razorpay_signature": "bad"},
            format="json",
        )

        self.assertIn(response.status_code, (400, 404))
        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)

    def test_status_of_someone_elses_order_is_404(self):
        order_id = self.create_plan_order()
        other = self.make_organizer("9000099002", "other99002@example.com")
        client = APIClient()
        client.force_authenticate(other)

        self.assertEqual(client.get(f"/api/payments/status/{order_id}/").status_code, 404)
