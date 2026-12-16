"""Deleting an event or a user removes their files, through the storage API."""

from datetime import date, time
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage, default_storage
from django.db.models.deletion import ProtectedError
from django.test import TestCase, override_settings

from admin_panel import services as admin_services
from events.models import Event
from events.services import delete_event
from gallery.models import GalleryMedia
from guests.models import Guest
from invitations.models import Invitation, InvitationTemplate

# Like a bucket: there are no local paths.
MEMORY_STORAGE = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


def _file(name="f.jpg"):
    return ContentFile(b"x", name=name)


@override_settings(STORAGES=MEMORY_STORAGE)
class FileCleanupTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.admin = users.create_user(
            mobile_number="+919000000004", email="admin@example.com", password="pass-12345",
            full_name="Admin", role="ADMIN",
        )
        self.organizer = users.create_user(
            mobile_number="+919000000005", email="del@example.com", password="pass-12345", full_name="Org",
        )
        self.organizer.profile_image.save("me.jpg", _file(), save=True)
        self.event = Event.objects.create(
            organizer=self.organizer, name="Wedding", event_date=date(2027, 1, 1),
            event_time=time(18, 0), venue_name="Hall", cover_image=_file("cover.jpg"),
        )
        media = GalleryMedia.objects.create(
            event=self.event, media_type="IMAGE", file=_file(), thumbnail=_file("t.jpg")
        )
        self.template = InvitationTemplate.objects.create(
            name="Own", channel="EMAIL", body_text="Hi", owner=self.organizer, is_custom=True,
            preview_image=_file("preview.jpg"),
        )
        platform = InvitationTemplate.objects.create(name="P", channel="EMAIL", body_text="Hi")
        guest = Guest.objects.create(event=self.event, name="G", mobile_number="9876543210")
        card = Invitation.objects.create(
            event=self.event, guest=guest, template=platform, response_token="c" * 32,
            image_file=_file("card.jpg"),
        )
        self.event_names = [self.event.cover_image.name, media.file.name, media.thumbnail.name, card.image_file.name]
        self.user_names = [self.organizer.profile_image.name, self.template.preview_image.name]

    def assertExists(self, names, expected=True):
        for name in names:
            self.assertEqual(default_storage.exists(name), expected, name)

    def test_deleting_an_event_removes_its_files_after_commit(self):
        with self.captureOnCommitCallbacks() as callbacks:
            delete_event(self.event)
        self.assertExists(self.event_names)

        for callback in callbacks:
            callback()

        self.assertExists(self.event_names, False)
        self.assertExists(self.user_names)

    def test_deleting_a_user_removes_all_their_files(self):
        with self.captureOnCommitCallbacks(execute=True):
            admin_services.delete_user(self.admin, self.organizer)

        self.assertExists(self.event_names + self.user_names, False)

    def test_storage_errors_are_logged_and_do_not_stop_the_delete(self):
        with mock.patch.object(InMemoryStorage, "delete", side_effect=OSError("down")):
            with self.assertLogs("common.file_cleanup", "WARNING"):
                with self.captureOnCommitCallbacks(execute=True):
                    delete_event(self.event)

        self.assertFalse(Event.objects.filter(pk=self.event.pk).exists())

    def test_a_refused_delete_keeps_every_file(self):
        user_model = get_user_model()

        with mock.patch.object(user_model, "delete", side_effect=ProtectedError("kept", set())):
            with self.captureOnCommitCallbacks(execute=True):
                with self.assertRaises(admin_services.AdminError):
                    admin_services.delete_user(self.admin, self.organizer)

        self.assertExists(self.event_names + self.user_names)
