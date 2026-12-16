from rest_framework import serializers

from .reports import MAX_ADJUSTMENT


class ReportAdjustmentItemSerializer(serializers.Serializer):
    """One category's manual headcount change.

    `category_id` is null for the "Uncategorized" bucket. `delta` may be
    negative; 0 clears that category's adjustment.
    """

    category_id = serializers.IntegerField(allow_null=True)
    delta = serializers.IntegerField(min_value=-MAX_ADJUSTMENT, max_value=MAX_ADJUSTMENT)
    note = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=120, trim_whitespace=True
    )


class SaveReportAdjustmentsSerializer(serializers.Serializer):
    """Body of PUT /events/<id>/invitations/report/adjustments/."""

    adjustments = ReportAdjustmentItemSerializer(many=True, allow_empty=True, max_length=200)