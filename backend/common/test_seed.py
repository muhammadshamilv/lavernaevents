"""Phase 5C: seed_defaults is idempotent, safe and never prints the password."""

import os
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from common.seed_data import PLANS, TOPUP_PACKS
from memberships.models import MembershipPlan, TopupPack

User = get_user_model()

SECRET = "Zx9!veryStrongSeedPw"
ENV = {"ADMIN_MOBILE": "9000008001", "ADMIN_EMAIL": "admin@example.test", "ADMIN_NAME": "Root", "ADMIN_PASSWORD": SECRET}


def run(*args, env=None):
    out = StringIO()
    clean = {k: "" for k in ENV}

    with mock.patch.dict(os.environ, {**clean, **(env or {})}):
        call_command("seed_defaults", *args, stdout=out, stderr=StringIO())

    return out.getvalue()


class SeedCatalogTests(TestCase):
    def test_creates_plans_and_packs(self):
        run("--skip-admin")

        self.assertEqual(MembershipPlan.objects.count(), len(PLANS))
        self.assertEqual(TopupPack.objects.count(), len(TOPUP_PACKS))

    def test_only_the_free_plan_is_active_and_packs_are_inactive(self):
        run("--skip-admin")

        self.assertEqual(
            sorted(MembershipPlan.objects.filter(is_active=True).values_list("slug", flat=True)), ["free"]
        )
        self.assertFalse(TopupPack.objects.filter(is_active=True).exists())

    def test_the_output_says_the_prices_are_placeholders(self):
        self.assertIn("PLACEHOLDER", run("--skip-admin"))

    def test_second_run_changes_nothing(self):
        run("--skip-admin")
        before = list(MembershipPlan.objects.values_list("id", "updated_at"))

        out = run("--skip-admin")

        self.assertIn("already present", out)
        self.assertEqual(list(MembershipPlan.objects.values_list("id", "updated_at")), before)
        self.assertEqual(MembershipPlan.objects.count(), len(PLANS))

    def test_it_never_overwrites_an_admins_prices(self):
        MembershipPlan.objects.create(name="Starter", slug="starter", price=Decimal("777"), is_active=True)

        run("--skip-admin")

        plan = MembershipPlan.objects.get(slug="starter")
        self.assertEqual(plan.price, Decimal("777"))
        self.assertTrue(plan.is_active)

    def test_an_existing_plan_with_the_same_name_is_not_duplicated(self):
        MembershipPlan.objects.create(name="Free", slug="free-old", price=0)

        run("--skip-admin")

        self.assertEqual(MembershipPlan.objects.filter(name="Free").count(), 1)

    def test_dry_run_creates_nothing(self):
        out = run("--dry-run", env=ENV)

        self.assertIn("dry run", out)
        self.assertEqual(MembershipPlan.objects.count(), 0)
        self.assertFalse(User.objects.exists())

    def test_skip_catalog(self):
        run("--skip-catalog")

        self.assertEqual(MembershipPlan.objects.count(), 0)


class SeedAdminTests(TestCase):
    def test_no_admin_variables_means_skipped(self):
        out = run("--skip-catalog")

        self.assertIn("skipped", out)
        self.assertFalse(User.objects.exists())

    def test_creates_the_admin_from_the_environment(self):
        run("--skip-catalog", env=ENV)

        admin = User.objects.get(mobile_number="9000008001")
        self.assertEqual(admin.role, "ADMIN")
        self.assertTrue(admin.is_superuser and admin.is_staff and admin.is_verified)
        self.assertTrue(admin.check_password(SECRET))

    def test_the_password_is_never_printed(self):
        out = run(env=ENV)

        self.assertNotIn(SECRET, out)

    def test_second_run_keeps_the_existing_admin_and_password(self):
        run("--skip-catalog", env=ENV)
        admin = User.objects.get(mobile_number="9000008001")
        admin.set_password("Another!Pass91x")
        admin.full_name = "Renamed"
        admin.save()

        out = run("--skip-catalog", env=ENV)

        admin.refresh_from_db()
        self.assertIn("already exists", out)
        self.assertEqual(admin.full_name, "Renamed")
        self.assertTrue(admin.check_password("Another!Pass91x"))
        self.assertEqual(User.objects.count(), 1)

    def test_it_refuses_to_touch_a_non_admin_account(self):
        User.objects.create_user(mobile_number="9000008001", email="o@example.test", full_name="Org", password="x")

        with self.assertRaises(CommandError):
            run("--skip-catalog", env=ENV)

        self.assertEqual(User.objects.get().role, "ORGANIZER")

    def test_a_weak_password_is_refused_without_echoing_it(self):
        with self.assertRaises(CommandError) as ctx:
            run("--skip-catalog", env={**ENV, "ADMIN_PASSWORD": "12345678"})

        self.assertNotIn("12345678", str(ctx.exception))
        self.assertFalse(User.objects.exists())

    def test_missing_email_or_password_is_refused(self):
        for drop in ("ADMIN_EMAIL", "ADMIN_PASSWORD"):
            with self.assertRaises(CommandError):
                run("--skip-catalog", env={k: v for k, v in ENV.items() if k != drop})

    def test_an_email_used_by_someone_else_is_refused(self):
        User.objects.create_user(mobile_number="9000008002", email="admin@example.test", full_name="X", password="x")

        with self.assertRaises(CommandError):
            run("--skip-catalog", env=ENV)

    def test_a_formatted_mobile_matches_the_stored_form(self):
        run("--skip-catalog", env={**ENV, "ADMIN_MOBILE": "+91 90000 08001"})
        out = run("--skip-catalog", env={**ENV, "ADMIN_MOBILE": "9000008001"})

        self.assertIn("already exists", out)
        self.assertEqual(User.objects.count(), 1)
