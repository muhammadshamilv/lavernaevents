"""End-of-process invitation report.

Pulls together InvitationSend / Guest data into one report structure
covering: send totals by channel (first sends vs reminders), RSVP totals
(by guest count and by headcount via family_member_count), the same two
broken down per GuestCategory, and a full per-guest detail log.
The organizer can also nudge the expected headcount of any category up or
down by hand (e.g. "10 more relatives may turn up"). Those manual changes
are stored separately (ReportCountAdjustment) and layered on top of the
real figures: the guest list is never edited, the real numbers stay in the
report next to the adjusted ones, and a reset removes every adjustment.

Reading the report costs a fixed handful of queries, however many
categories or guests the event has.
"""

from django.db import IntegrityError, transaction
from django.db.models import Count, Sum
from django.utils import timezone

from guests.models import Guest, GuestCategory
from invitations.models import InvitationSend, ReportCountAdjustment

# One adjustment may move a category by at most this many people.
MAX_ADJUSTMENT = 1000


class ReportAdjustmentError(Exception):
    """Raised when a manual report adjustment cannot be saved."""

    def __init__(self, message: str, code: str = "invalid_adjustment"):
        self.message = message
        self.code = code
        super().__init__(message)


def _empty_channel_totals() -> dict:
    return {
        channel: {"sent": 0, "failed": 0, "reminders_sent": 0}
        for channel in InvitationSend.Channel.values
    }


def _add_send_row(totals: dict, row: dict) -> None:
    """Fold one grouped InvitationSend row into a channel-totals dict."""

    channel = row["channel"]

    if channel not in totals:
        return

    if row["is_reminder"]:
        if row["status"] == InvitationSend.Status.SENT:
            totals[channel]["reminders_sent"] += row["count"]
    elif row["status"] == InvitationSend.Status.SENT:
        totals[channel]["sent"] += row["count"]
    elif row["status"] == InvitationSend.Status.FAILED:
        totals[channel]["failed"] += row["count"]


def _empty_rsvp_totals() -> dict:
    return {
        status: {"guests": 0, "headcount": 0} for status in Guest.ResponseStatus.values
    }


def _add_rsvp_row(totals: dict, response_status: str, guests: int, headcount) -> None:
    if response_status not in totals:
        return

    totals[response_status]["guests"] += guests
    totals[response_status]["headcount"] += headcount or 0


def build_send_summary(event) -> dict:
    """Per-channel totals: first sends (sent/failed) and reminders sent,
    for this event as a whole."""

    totals = _empty_channel_totals()

    rows = (
        InvitationSend.objects.filter(event=event)
        .values("channel", "is_reminder", "status")
        .annotate(count=Count("id"))
    )

    for row in rows:
        _add_send_row(totals, row)

    return totals


def build_rsvp_summary(guests_queryset) -> dict:
    """RSVP totals for a given guest queryset: guest counts AND headcount
    (sum of family_member_count) per response status."""

    totals = _empty_rsvp_totals()

    rows = guests_queryset.values("response_status").annotate(
        guest_count=Count("id"), headcount=Sum("family_member_count")
    )

    for row in rows:
        _add_rsvp_row(totals, row["response_status"], row["guest_count"], row["headcount"])

    return totals


def _total_headcount(rsvp_summary: dict) -> int:
    """Everyone the guest list says is invited, whatever they answered."""

    return sum(totals["headcount"] for totals in rsvp_summary.values())


def load_adjustments(event) -> dict:
    """{category_id (or None for Uncategorized): ReportCountAdjustment}."""

    return {
        adjustment.category_id: adjustment
        for adjustment in ReportCountAdjustment.objects.filter(event=event)
    }


def _headcount_fields(actual: int, adjustment) -> dict:
    """The real / manual / adjusted headcount trio for one category."""

    delta = adjustment.delta if adjustment else 0

    return {
        "headcount_actual": actual,
        "headcount_adjustment": delta,
        # A category can never show fewer than zero people, even if guests
        # were removed after the adjustment was made.
        "headcount_adjusted": max(0, actual + delta),
        "adjustment_note": adjustment.note if adjustment else "",
    }


def build_category_breakdown(event) -> list[dict]:
    """Per-category breakdown of both send totals and RSVP totals,
    including an "Uncategorized" bucket for guests with no category, plus
    each category's real, manually adjusted and final expected headcount."""

    categories = list(
        GuestCategory.objects.filter(event=event).order_by("display_order", "name")
    )

    send_totals: dict = {}
    for row in (
        InvitationSend.objects.filter(event=event)
        .values("guest__category_id", "channel", "is_reminder", "status")
        .annotate(count=Count("id"))
    ):
        bucket = send_totals.setdefault(row["guest__category_id"], _empty_channel_totals())
        _add_send_row(bucket, row)

    rsvp_totals: dict = {}
    for row in (
        Guest.objects.filter(event=event)
        .values("category_id", "response_status")
        .annotate(guest_count=Count("id"), headcount=Sum("family_member_count"))
    ):
        bucket = rsvp_totals.setdefault(row["category_id"], _empty_rsvp_totals())
        _add_rsvp_row(bucket, row["response_status"], row["guest_count"], row["headcount"])

    adjustments = load_adjustments(event)

    breakdown = []

    for category in categories:
        rsvp_summary = rsvp_totals.get(category.id, _empty_rsvp_totals())

        breakdown.append(
            {
                "category_id": category.id,
                "category_name": category.name,
                "send_summary": send_totals.get(category.id, _empty_channel_totals()),
                "rsvp_summary": rsvp_summary,
                **_headcount_fields(_total_headcount(rsvp_summary), adjustments.get(category.id)),
            }
        )

    # Guests without a category (only listed when there are any, or when
    # the organizer already adjusted that bucket).
    if None in rsvp_totals or None in adjustments:
        rsvp_summary = rsvp_totals.get(None, _empty_rsvp_totals())

        breakdown.append(
            {
                "category_id": None,
                "category_name": "Uncategorized",
                "send_summary": send_totals.get(None, _empty_channel_totals()),
                "rsvp_summary": rsvp_summary,
                **_headcount_fields(_total_headcount(rsvp_summary), adjustments.get(None)),
            }
        )

    return breakdown


def build_guest_detail_rows(event) -> list[dict]:
    """One row per guest: invitation status, response status, channel(s)
    used, and total reminders sent (manual + automatic combined)."""

    guests = (
        Guest.objects.filter(event=event)
        .select_related("category")
        .order_by("name", "id")
    )

    reminder_counts = dict(
        InvitationSend.objects.filter(
            event=event, is_reminder=True, status=InvitationSend.Status.SENT
        )
        .values_list("guest_id")
        .annotate(count=Count("id"))
    )

    # A guest may have sends across more than one channel (e.g. retried on
    # a different channel) - collect the distinct set actually used.
    channels_used: dict = {}
    for guest_id, channel in (
        InvitationSend.objects.filter(event=event, status=InvitationSend.Status.SENT)
        .values_list("guest_id", "channel")
        .distinct()
        .order_by("guest_id", "channel")
    ):
        channels_used.setdefault(guest_id, []).append(channel)

    return [
        {
            "guest_id": guest.id,
            "guest_name": guest.name,
            "category_name": guest.category.name if guest.category else None,
            "family_member_count": guest.family_member_count,
            "invitation_status": guest.invitation_status,
            "response_status": guest.response_status,
            "channels_used": channels_used.get(guest.id, []),
            "reminders_sent": reminder_counts.get(guest.id, 0),
        }
        for guest in guests
    ]


def build_full_report(event) -> dict:
    """Assemble the complete report for one event."""

    all_guests_qs = Guest.objects.filter(event=event)

    real_headcount = (
        all_guests_qs.aggregate(total=Sum("family_member_count"))["total"] or 0
    )

    category_breakdown = build_category_breakdown(event)

    adjusted_headcount = sum(item["headcount_adjusted"] for item in category_breakdown)
    total_adjustment = adjusted_headcount - real_headcount

    return {
        "event_id": event.id,
        "event_name": event.name,
        "total_guests": all_guests_qs.count(),
        # The real figure, straight from the guest list (unchanged meaning).
        "total_expected_headcount": real_headcount,
        # What the organizer expects after their manual changes.
        "total_adjustment": total_adjustment,
        "total_expected_headcount_adjusted": adjusted_headcount,
        "has_adjustments": any(
            item["headcount_adjustment"] != 0 for item in category_breakdown
        ),
        "send_summary": build_send_summary(event),
        "rsvp_summary": build_rsvp_summary(all_guests_qs),
        "category_breakdown": category_breakdown,
        "guest_details": build_guest_detail_rows(event),
    }


# --------------------------------------------------
# Manual adjustments
# --------------------------------------------------

def set_report_adjustments(event, items: list[dict]) -> None:
    """Save the organizer's manual headcount changes for this event.

    `items` is a list of {"category_id": int | None, "delta": int,
    "note": str}. Each entry REPLACES that category's earlier adjustment;
    a delta of 0 removes it. Categories not mentioned are left alone.

    Raises ReportAdjustmentError when a category is not this event's, when
    the same category is listed twice, or when a change would push a
    category below zero people.
    """

    seen: set = set()
    valid_ids = set(GuestCategory.objects.filter(event=event).values_list("id", flat=True))

    actual_by_category: dict = {
        row["category_id"]: row["total"] or 0
        for row in Guest.objects.filter(event=event)
        .values("category_id")
        .annotate(total=Sum("family_member_count"))
    }

    for item in items:
        category_id = item["category_id"]
        delta = item["delta"]

        if category_id in seen:
            raise ReportAdjustmentError(
                "Each category can only be listed once.", code="duplicate_category"
            )

        seen.add(category_id)

        if category_id is not None and category_id not in valid_ids:
            raise ReportAdjustmentError(
                "That category does not belong to this event.", code="invalid_category"
            )

        if abs(delta) > MAX_ADJUSTMENT:
            raise ReportAdjustmentError(
                f"A change can be at most {MAX_ADJUSTMENT} people.", code="adjustment_too_large"
            )

        if actual_by_category.get(category_id, 0) + delta < 0:
            raise ReportAdjustmentError(
                "A category can't go below zero people.", code="below_zero"
            )

    with transaction.atomic():
        for item in items:
            category_id = item["category_id"]
            delta = item["delta"]

            existing = ReportCountAdjustment.objects.filter(
                event=event, category_id=category_id
            )

            if delta == 0:
                existing.delete()
                continue

            note = (item.get("note") or "").strip()[:120]

            if existing.update(delta=delta, note=note, updated_at=timezone.now()) == 0:
                try:
                    # Savepoint: a concurrent save may have created the row
                    # since the update above (partial unique constraint, F14).
                    with transaction.atomic():
                        ReportCountAdjustment.objects.create(
                            event=event, category_id=category_id, delta=delta, note=note
                        )
                except IntegrityError:
                    existing.update(delta=delta, note=note, updated_at=timezone.now())


def reset_report_adjustments(event) -> int:
    """Remove every manual change for this event; returns how many were removed."""

    deleted, _ = ReportCountAdjustment.objects.filter(event=event).delete()

    return deleted