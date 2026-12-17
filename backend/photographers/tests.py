"""Phase 5A: photographer access over HTTP (grant, revoke, expiry, cap, plan gate),
and what a photographer can and cannot do with a grant."""

import io
from datetime import time, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from events.models import Event
from gallery.models import GalleryMedia
from memberships.models import MembershipPlan, Subscription
from users.models import User

from .models import PhotographerEventAccess
from .services import MAX_ACTIVE_PHOTOGRAPHERS_PER_EVENT

PASSWORD = "Strong@Pass91"
ORIGIN = {"HTTP_ORIGIN": "http://testserver"}


def make_user(mobile, role="ORGANIZER"):
    user = User.objects.create_user(
        mobile_number=mobile, password=PASSWORD, full_name=f"User {mobile}", email=f"u{mobile}@x.test", role=role,
    )
    user.is_verified = True
    user.save()
    return user


def png():
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), "blue").save(buffer, format="PNG")

    return SimpleUploadedFile("shot.png", buffer.getvalue(), "image/png")


class PhotographerBase(TestCase):
    def setUp(self):
        cache.clear()
        self.plan = MembershipPlan.objects.create(
            name="Pro", slug="pro", price=Decimal("999"), duration_days=30, gallery_enabled=True,
            photographer_access_enabled=True,
        )
        self.organizer = make_user("9000060001")
        self.other_organizer = make_user("9000060002")
        self.photographer = make_user("9000060003", role="PHOTOGRAPHER")

        for user in (self.organizer, self.other_organizer):
            Subscription.objects.create(
                user=user, plan=self.plan, status=Subscription.Status.ACTIVE,
                expires_at=timezone.now() + timedelta(days=20),
            )

        self.event = Event.objects.create(
            organizer=self.organizer, name="Shoot", event_type="WEDDING",
            event_date=timezone.localdate() + timedelta(days=5), event_time=time(10, 0),
        )
        self.org_client = self.client_for(self.organizer)
        self.photo_client = self.client_for(self.photographer)

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)

        return client

    def access_url(self):
        return reverse("event-photographer-access", args=[self.event.pk])

    def grant(self, mobile="9000060003", **extra):
        return self.org_client.post(self.access_url(), {"mobile_number": mobile, **extra}, format="json", **ORIGIN)

    def upload(self, client):
        return client.post(
            reverse("event-gallery", args=[self.event.pk]), {"file": png()}, format="multipart", **ORIGIN,
        )


class GrantTests(PhotographerBase):
    def test_organizer_grants_by_mobile_in_any_format(self):
        response = self.grant("+91 90000 60003")

        self.assertEqual(response.status_code, 201)
        grant = PhotographerEventAccess.objects.get()
        self.assertEqual(grant.photographer, self.photographer)
        self.assertEqual(grant.granted_by, self.organizer)
        self.assertTrue(grant.is_active)

    def test_only_photographer_accounts_can_be_granted(self):
        self.assertEqual(self.grant("9000060002").status_code, 400)  # an organizer
        self.assertEqual(self.grant("9000069999").status_code, 400)  # unknown
        self.assertFalse(PhotographerEventAccess.objects.exists())

    def test_the_unknown_and_wrong_role_answers_are_identical(self):
        self.assertEqual(self.grant("9000060002").json()["errors"], self.grant("9000069999").json()["errors"])

    def test_granting_twice_reuses_one_row(self):
        self.grant()
        self.grant()

        self.assertEqual(PhotographerEventAccess.objects.count(), 1)

    def test_expiry_must_be_in_the_future(self):
        past = (timezone.now() - timedelta(hours=1)).isoformat()

        self.assertEqual(self.grant(expires_at=past).status_code, 400)

    def test_plan_without_photographer_access_is_refused(self):
        self.plan.photographer_access_enabled = False
        self.plan.save()

        self.assertEqual(self.grant().status_code, 403)

    def test_no_plan_is_402(self):
        Subscription.objects.filter(user=self.organizer).delete()

        self.assertEqual(self.grant().status_code, 402)

    def test_the_cap_per_event(self):
        for index in range(MAX_ACTIVE_PHOTOGRAPHERS_PER_EVENT):
            PhotographerEventAccess.objects.create(
                event=self.event, photographer=make_user(f"90000610{index:02d}", role="PHOTOGRAPHER"),
                granted_by=self.organizer,
            )

        self.assertEqual(self.grant().status_code, 409)

    def test_listing_shows_the_grants_of_this_event_only(self):
        self.grant()
        other_event = Event.objects.create(
            organizer=self.other_organizer, name="Other", event_type="WEDDING",
            event_date=timezone.localdate() + timedelta(days=5), event_time=time(10, 0),
        )
        PhotographerEventAccess.objects.create(
            event=other_event, photographer=self.photographer, granted_by=self.other_organizer,
        )

        data = self.org_client.get(self.access_url()).json()["data"]

        self.assertEqual(len(data), 1)

    def test_a_photographer_cannot_grant_access(self):
        response = self.photo_client.post(
            self.access_url(), {"mobile_number": "9000060003"}, format="json", **ORIGIN,
        )

        self.assertEqual(response.status_code, 403)


class RevokeAndExpiryTests(PhotographerBase):
    def setUp(self):
        super().setUp()
        self.grant()
        self.access = PhotographerEventAccess.objects.get()

    def test_revoke_turns_access_off_and_keeps_history(self):
        response = self.org_client.post(
            reverse("revoke-photographer-access", args=[self.event.pk, self.access.pk]), **ORIGIN,
        )

        self.assertEqual(response.status_code, 200)
        self.access.refresh_from_db()
        self.assertFalse(self.access.is_active)
        self.assertEqual(self.upload(self.photo_client).status_code, 404)

    def test_revoke_is_idempotent(self):
        url = reverse("revoke-photographer-access", args=[self.event.pk, self.access.pk])

        self.assertEqual(self.org_client.post(url, **ORIGIN).status_code, 200)
        self.assertEqual(self.org_client.post(url, **ORIGIN).status_code, 200)

    def test_regrant_after_revoke_reactivates(self):
        self.org_client.post(reverse("revoke-photographer-access", args=[self.event.pk, self.access.pk]), **ORIGIN)

        self.grant()

        self.access.refresh_from_db()
        self.assertTrue(self.access.is_active)
        self.assertEqual(PhotographerEventAccess.objects.count(), 1)

    def test_an_expired_grant_stops_working_at_once(self):
        PhotographerEventAccess.objects.filter(pk=self.access.pk).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )

        self.assertEqual(self.photo_client.get(reverse("my-photographer-events")).json()["data"], [])
        self.assertEqual(self.upload(self.photo_client).status_code, 404)

    def test_a_grant_can_not_be_revoked_through_another_events_url(self):
        other = Event.objects.create(
            organizer=self.organizer, name="Second", event_type="WEDDING",
            event_date=timezone.localdate() + timedelta(days=5), event_time=time(10, 0),
        )

        response = self.org_client.post(
            reverse("revoke-photographer-access", args=[other.pk, self.access.pk]), **ORIGIN,
        )

        self.assertEqual(response.status_code, 404)


class PhotographerAccessTests(PhotographerBase):
    def setUp(self):
        super().setUp()
        self.grant()

    def test_my_events_lists_only_granted_events(self):
        Event.objects.create(
            organizer=self.organizer, name="Not Granted", event_type="WEDDING",
            event_date=timezone.localdate() + timedelta(days=5), event_time=time(10, 0),
        )

        data = self.photo_client.get(reverse("my-photographer-events")).json()["data"]

        self.assertEqual(len(data), 1)
        self.assertNotIn("Not Granted", str(data))

    def test_organizers_cannot_use_the_photographer_endpoint(self):
        self.assertEqual(self.org_client.get(reverse("my-photographer-events")).status_code, 403)

    def test_the_grant_allows_uploading_and_listing(self):
        self.assertEqual(self.upload(self.photo_client).status_code, 201)

        media = GalleryMedia.objects.get()
        self.assertEqual(media.uploaded_by, self.photographer)
        listing = self.photo_client.get(reverse("event-gallery", args=[self.event.pk]))
        self.assertEqual(listing.json()["data"]["count"], 1)
        # A photographer does not see the organizer's storage usage.
        self.assertIsNone(listing.json()["data"]["storage"])

    def test_a_photographer_without_a_grant_gets_404_not_a_hint(self):
        stranger = self.client_for(make_user("9000060009", role="PHOTOGRAPHER"))

        self.assertEqual(self.upload(stranger).status_code, 404)
        self.assertEqual(stranger.get(reverse("event-gallery", args=[self.event.pk])).status_code, 404)

    def test_a_photographer_cannot_delete_feature_or_manage_the_gallery(self):
        self.upload(self.photo_client)
        media = GalleryMedia.objects.get()

        detail = reverse("gallery-media-detail", args=[self.event.pk, media.pk])

        self.assertEqual(self.photo_client.delete(detail, **ORIGIN).status_code, 403)
        self.assertEqual(self.photo_client.patch(detail, {}, format="json", **ORIGIN).status_code, 403)
        self.assertEqual(self.photo_client.post(reverse("event-gallery-face-scan", args=[self.event.pk]), **ORIGIN).status_code, 403)
        self.assertTrue(GalleryMedia.objects.filter(pk=media.pk).exists())

    def test_a_photographer_cannot_reach_qr_guests_or_reports(self):
        for name in ("event-qr-code", "guest-list-create", "invitation-report", "event-dashboard", "event-photographer-access"):
            kwargs = {"event_id": self.event.pk} if name == "invitation-report" else {"event_pk": self.event.pk}

            self.assertEqual(self.photo_client.get(reverse(name, kwargs=kwargs)).status_code, 403, name)

    def test_an_upload_counts_against_the_organizers_plan_not_the_photographers(self):
        self.plan.storage_limit_mb = 0
        self.plan.save()

        response = self.upload(self.photo_client)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["errors"]["file"][0][:11], "The storage")
        self.assertFalse(GalleryMedia.objects.exists())

    def test_a_plan_without_the_gallery_blocks_the_photographer_too(self):
        self.plan.gallery_enabled = False
        self.plan.save()

        self.assertNotEqual(self.upload(self.photo_client).status_code, 201)
        self.assertFalse(GalleryMedia.objects.exists())

    def test_a_suspended_photographer_loses_access(self):
        User.objects.filter(pk=self.photographer.pk).update(is_suspended=True)
        # A real login: force_authenticate would bypass the suspension check.
        login = APIClient().post(
            reverse("login"), {"mobile_number": "9000060003", "password": PASSWORD}, format="json", **ORIGIN,
        )

        self.assertEqual(login.status_code, 403)
