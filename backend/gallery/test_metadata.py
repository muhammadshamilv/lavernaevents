"""Stored photos must not keep GPS or other metadata."""

import io
from datetime import date, time
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from PIL import Image, ImageCms
from PIL.PngImagePlugin import PngInfo

from events.models import Event
from gallery import services

GPS_IFD = 0x8825
ORIENTATION = 0x0112
ICC = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _exif() -> Image.Exif:
    exif = Image.Exif()
    exif[ORIENTATION] = 6  # rotate 90 degrees when shown
    exif[GPS_IFD] = {1: "N", 2: (10.0, 0.0, 0.0), 3: "E", 4: (76.0, 0.0, 0.0)}
    return exif


def _upload(image_format="JPEG", name="p.jpg", **options) -> SimpleUploadedFile:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 20), "red").save(buffer, format=image_format, **options)
    return SimpleUploadedFile(name, buffer.getvalue())


def _open(file) -> Image.Image:
    file.seek(0)
    return Image.open(io.BytesIO(file.read()))


class StripMetadataTests(SimpleTestCase):
    def test_jpeg_loses_gps_keeps_orientation_and_icc(self):
        source = _upload(exif=_exif(), icc_profile=ICC, comment=b"secret")
        self.assertTrue(_open(source).getexif().get_ifd(GPS_IFD))

        image = _open(services.strip_image_metadata(source))

        self.assertEqual(dict(image.getexif()), {})
        self.assertNotIn("comment", image.info)
        self.assertEqual(image.size, (20, 40))
        self.assertEqual(image.info.get("icc_profile"), ICC)

    def test_png_and_webp_lose_exif_and_text(self):
        text = PngInfo()
        text.add_text("Location", "10N 76E")

        for source in (
            _upload("PNG", "p.png", exif=_exif(), pnginfo=text),
            _upload("WEBP", "p.webp", exif=_exif()),
        ):
            image = _open(services.strip_image_metadata(source))

            self.assertEqual(dict(image.getexif()), {})
            self.assertFalse(getattr(image, "text", None))
            self.assertEqual(image.size, (20, 40))

    def test_clean_file_is_stored_byte_for_byte(self):
        source = _upload()

        self.assertIs(services.strip_image_metadata(source), source)


class UploadStripsMetadataTests(TestCase):
    def test_stored_original_and_client_thumbnail_have_no_metadata(self):
        organizer = get_user_model().objects.create_user(
            mobile_number="+919000000003", email="exif@example.com", password="pass-12345", full_name="Org"
        )
        event = Event.objects.create(
            organizer=organizer, name="Wedding", event_date=date(2027, 1, 1),
            event_time=time(18, 0), venue_name="Hall",
        )
        plan = SimpleNamespace(storage_limit_mb=None, qr_code_enabled=False)

        with mock.patch.object(services, "_require_gallery_plan", return_value=plan):
            media = services.upload_media(
                event, organizer, "IMAGE", _upload(exif=_exif()), thumbnail=_upload(exif=_exif())
            )

        for field in (media.file, media.thumbnail):
            with field.open("rb") as handle:
                self.assertEqual(dict(Image.open(handle).getexif()), {})

        self.assertEqual(media.file_size, media.file.size)
