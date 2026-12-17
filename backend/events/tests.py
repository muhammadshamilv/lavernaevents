from datetime import time, timedelta

from django.test import TestCase
from django.utils import timezone

from .serializers import MAX_ADDRESS_CHARS, MAX_DESCRIPTION_CHARS, EventSerializer


class EventTextLengthTests(TestCase):
    """F-13: description and address are capped (shown publicly on the
    RSVP page and in the calendar file)."""

    def data(self, **overrides):
        return {
            "name": "Wedding",
            "event_type": "WEDDING",
            "event_date": (timezone.localdate() + timedelta(days=10)).isoformat(),
            "event_time": time(18, 0).isoformat(),
            **overrides,
        }

    def test_at_the_limit_is_accepted(self):
        serializer = EventSerializer(
            data=self.data(description="d" * MAX_DESCRIPTION_CHARS, address="a" * MAX_ADDRESS_CHARS)
        )

        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_over_the_limit_is_refused(self):
        serializer = EventSerializer(
            data=self.data(description="d" * (MAX_DESCRIPTION_CHARS + 1), address="a" * (MAX_ADDRESS_CHARS + 1))
        )

        self.assertFalse(serializer.is_valid())
        self.assertIn("description", serializer.errors)
        self.assertIn("address", serializer.errors)

    def test_crlf_newlines_count_as_one_character(self):
        text = ("a\r\n" * (MAX_ADDRESS_CHARS // 2))[: MAX_ADDRESS_CHARS // 2 * 3]
        serializer = EventSerializer(data=self.data(address=text))

        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertNotIn("\r", serializer.validated_data["address"])
