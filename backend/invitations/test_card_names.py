import io
import re
from datetime import date, time

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.test import TestCase, override_settings

from events.models import Event
from guests.models import Guest
from invitations.models import Invitation, InvitationTemplate
from invitations.services import card_filename

# No local paths exist in this storage, like a bucket: path() raises.
MEMORY_STORAGE = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

RANDOM_NAME = re.compile(r"^invitations/generated/images/[0-9a-f]{32}\.jpg$")


@override_settings(STORAGES=MEMORY_STORAGE)
class CardNameTests(TestCase):
    def setUp(self):
        organizer = get_user_model().objects.create_user(
            mobile_number="+919000000002", email="cards@example.com", password="pass-12345", full_name="Org"
        )
        self.event = Event.objects.create(
            organizer=organizer, name="Wedding", event_date=date(2027, 1, 1),
            event_time=time(18, 0), venue_name="Hall",
        )
        self.template = InvitationTemplate.objects.create(name="T", channel="EMAIL", body_text="Hi")
        self.count = 0

    def _invitation(self):
        self.count += 1
        guest = Guest.objects.create(event=self.event, name="G", mobile_number=f"987654321{self.count}")
        invitation = Invitation.objects.create(
            event=self.event, guest=guest, template=self.template, response_token=f"token-{self.count}" * 4
        )
        invitation.image_file.save(f"invitation_{invitation.pk}.jpg", ContentFile(b"card"), save=True)
        return invitation

    def _run(self, *args):
        out, err = io.StringIO(), io.StringIO()
        call_command("randomize_invitation_card_names", *args, stdout=out, stderr=err)
        return out.getvalue(), err.getvalue()

    def test_card_filename_is_random(self):
        first, second = card_filename(), card_filename()

        self.assertRegex(first, r"^[0-9a-f]{32}\.jpg$")
        self.assertNotEqual(first, second)

    def test_default_is_a_dry_run(self):
        invitation = self._invitation()
        old_name = invitation.image_file.name

        out, _ = self._run()
        invitation.refresh_from_db()

        self.assertIn("would rename 1", out)
        self.assertEqual(invitation.image_file.name, old_name)
        self.assertTrue(default_storage.exists(old_name))

    def test_apply_renames_the_file_and_row_then_is_a_no_op(self):
        invitation = self._invitation()
        old_name, updated_at = invitation.image_file.name, invitation.updated_at

        self._run("--apply")
        invitation.refresh_from_db()

        self.assertRegex(invitation.image_file.name, RANDOM_NAME)
        self.assertEqual(invitation.updated_at, updated_at)
        self.assertFalse(default_storage.exists(old_name))
        with default_storage.open(invitation.image_file.name) as handle:
            self.assertEqual(handle.read(), b"card")

        out, _ = self._run("--apply")
        self.assertIn("renamed 0, already random 1", out)

    def test_keep_old_keeps_the_old_file(self):
        old_name = self._invitation().image_file.name

        self._run("--apply", "--keep-old")

        self.assertTrue(default_storage.exists(old_name))

    def test_one_missing_file_does_not_stop_the_rest(self):
        broken, good = self._invitation(), self._invitation()
        default_storage.delete(broken.image_file.name)

        out, err = self._run("--apply")
        good.refresh_from_db()

        self.assertIn("renamed 1, already random 0, failed 1", out)
        self.assertIn("FAILED", err)
        self.assertRegex(good.image_file.name, RANDOM_NAME)
