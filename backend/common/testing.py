"""Small helpers shared by test modules (no test cases here)."""

from datetime import timedelta

from django.utils import timezone


def future_date(days: int = 30):
    """An event date that stays in the future whenever the tests run, so
    date rules (RSVP close, no sends after the event) never start failing
    old fixtures."""

    return timezone.localdate() + timedelta(days=days)
