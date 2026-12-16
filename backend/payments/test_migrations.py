"""The Phase 2 column rename keeps every existing payment row readable."""

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [("payments", "0003_alter_payment_user"), ("memberships", "0007_alter_topuppurchase_user")]
AFTER = [
    ("payments", "0004_provider_neutral_columns"),
    ("memberships", "0008_topuppurchase_provider_neutral_columns"),
]


class ProviderNeutralMigrationTests(TransactionTestCase):
    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def tearDown(self):
        # Leave the schema at the latest state for the next test.
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_old_rows_keep_their_ids_and_become_cashfree_history(self):
        apps = self.migrate(BEFORE)
        Plan = apps.get_model("memberships", "MembershipPlan")
        Pack = apps.get_model("memberships", "TopupPack")
        Payment = apps.get_model("payments", "Payment")
        Purchase = apps.get_model("memberships", "TopupPurchase")

        # The users app is not rolled back: use the real model.
        user = get_user_model().objects.create_user(
            mobile_number="9000000099", password="Strong@Pass91", email="m99@example.com", full_name="Old Buyer",
        )
        plan = Plan.objects.create(name="Old", slug="old", price=10)
        pack = Pack.objects.create(name="P", kind="INVITATIONS", quantity=5, price=5)
        Payment.objects.create(
            user_id=user.pk, plan=plan, stripe_checkout_session_id="PLAN_old1",
            stripe_payment_intent_id="cf_9", amount=10, status="PAID",
        )
        Purchase.objects.create(
            user_id=user.pk, pack=pack, stripe_checkout_session_id="TOPUP_old1", amount=5, status="PAID",
        )

        apps = self.migrate(AFTER)
        payment = apps.get_model("payments", "Payment").objects.get()
        purchase = apps.get_model("memberships", "TopupPurchase").objects.get()

        self.assertEqual(
            (payment.provider, payment.provider_order_id, payment.provider_payment_id),
            ("CASHFREE", "PLAN_old1", "cf_9"),
        )
        self.assertEqual((purchase.provider, purchase.provider_order_id), ("CASHFREE", "TOPUP_old1"))
        self.assertEqual(payment.last_failure_reason, "")

        # New rows default to Razorpay.
        Payment = apps.get_model("payments", "Payment")
        new = Payment.objects.create(
            user_id=payment.user_id, plan_id=payment.plan_id, provider_order_id="order_new",
            amount=10,
        )
        self.assertEqual(new.provider, "RAZORPAY")
