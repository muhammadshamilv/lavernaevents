import os

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from common.phone import canonical_mobile
from common.seed_data import PLACEHOLDER_NOTE, PLANS, TOPUP_PACKS
from memberships.models import MembershipPlan, TopupPack


class Command(BaseCommand):
    help = (
        "First-run data: the ADMIN account (from the environment), the plans and the "
        "top-up packs. Idempotent: it only creates what is missing and never changes or "
        "deletes anything that exists, so it is safe on every deploy. Prices are "
        "PLACEHOLDERS and paid plans/packs are created inactive. Admin variables "
        "(names only): ADMIN_MOBILE, ADMIN_EMAIL, ADMIN_NAME, ADMIN_PASSWORD."
    )

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report what would be created; change nothing.")
        parser.add_argument("--skip-admin", action="store_true")
        parser.add_argument("--skip-catalog", action="store_true", help="Skip plans and top-up packs.")

    def handle(self, *args, **options):
        dry = options["dry_run"]
        prefix = "[dry run] would create" if dry else "created"

        with transaction.atomic():
            if not options["skip_catalog"]:
                self.seed_catalog(dry, prefix)

            if not options["skip_admin"]:
                self.seed_admin(dry, prefix)

        if not options["skip_catalog"]:
            self.stdout.write(self.style.WARNING(PLACEHOLDER_NOTE))

    # -- plans and packs ---------------------------------------------------

    def seed_catalog(self, dry, prefix):
        made = 0

        for plan in PLANS:
            exists = MembershipPlan.objects.filter(slug=plan["slug"]).exists() or MembershipPlan.objects.filter(name=plan["name"]).exists()

            if exists:
                continue

            made += 1
            self.stdout.write(f"plan {plan['slug']}: {prefix} (active={plan['is_active']})")

            if not dry:
                MembershipPlan.objects.create(**plan)

        for pack in TOPUP_PACKS:
            if TopupPack.objects.filter(kind=pack["kind"], quantity=pack["quantity"]).exists():
                continue

            made += 1
            self.stdout.write(f"top-up pack {pack['name']}: {prefix} (active={pack['is_active']})")

            if not dry:
                TopupPack.objects.create(**pack)

        if not made:
            self.stdout.write("plans and top-up packs: already present, nothing to do")

    # -- admin ---------------------------------------------------------------

    def seed_admin(self, dry, prefix):
        User = get_user_model()
        mobile_raw = os.environ.get("ADMIN_MOBILE", "").strip()
        email = os.environ.get("ADMIN_EMAIL", "").strip()
        name = os.environ.get("ADMIN_NAME", "").strip() or "Administrator"

        if not mobile_raw:
            self.stdout.write("admin: ADMIN_MOBILE is not set, skipped")
            return

        mobile = canonical_mobile(mobile_raw)
        existing = User.objects.filter(mobile_number=mobile).first()

        if existing is not None:
            if existing.role != User.Role.ADMIN:
                raise CommandError(
                    "ADMIN_MOBILE belongs to an existing account that is not an admin. "
                    "Nothing was changed; promote it by hand if that is intended."
                )

            self.stdout.write("admin: already exists, password and details left unchanged")
            return

        password = os.environ.get("ADMIN_PASSWORD", "")

        if not email or not password:
            raise CommandError("ADMIN_EMAIL and ADMIN_PASSWORD are required to create the admin.")

        if User.objects.filter(email__iexact=email).exists():
            raise CommandError("ADMIN_EMAIL is already used by another account. Nothing was changed.")

        try:
            validate_password(password)
        except ValidationError as error:
            raise CommandError("ADMIN_PASSWORD is too weak: " + " ".join(error.messages)) from error

        self.stdout.write(f"admin: {prefix} (mobile ending {mobile[-4:]})")

        if not dry:
            User.objects.create_superuser(mobile_number=mobile, email=email, full_name=name, password=password)
