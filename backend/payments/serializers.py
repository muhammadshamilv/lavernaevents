from rest_framework import serializers

from .models import Payment
from memberships.topup_models import TopupPurchase


class CreateCheckoutSessionSerializer(serializers.Serializer):
    """Serializer for validating a checkout session creation request."""

    plan_slug = serializers.SlugField(required=True)


GATEWAY_STATES = ("paid", "pending", "unpaid", "unknown")


def _gateway_state(record) -> str:
    """Set by the status/verify services. "unpaid" (show "nothing was
    charged") only ever comes from Razorpay itself; anything not checked
    is "unknown"."""

    state = getattr(record, "gateway_state", None)

    if state in GATEWAY_STATES:
        return state

    return "paid" if record.status == "PAID" else "unknown"


class VerifyCheckoutSerializer(serializers.Serializer):
    """The three fields Razorpay Checkout hands to its success handler."""

    razorpay_order_id = serializers.CharField(max_length=100)
    razorpay_payment_id = serializers.CharField(max_length=100)
    razorpay_signature = serializers.CharField(max_length=200)


class PaymentSerializer(serializers.ModelSerializer):
    """Serializer for reading payment record details."""

    plan_name = serializers.CharField(
        source="plan.name",
        read_only=True,
    )

    # The payment gateway's order id.
    order_id = serializers.CharField(
        source="provider_order_id",
        read_only=True,
    )

    gateway_state = serializers.SerializerMethodField()

    class Meta:
        model = Payment
        fields = (
            "id",
            "plan_name",
            "order_id",
            "amount",
            "currency",
            "status",
            "gateway_state",
            "created_at",
        )
        read_only_fields = fields

    def get_gateway_state(self, obj) -> str:
        return _gateway_state(obj)


# ---------------------------------------------------------------------
# Phase 26: organizer topup pack purchases
# ---------------------------------------------------------------------

class CreateTopupCheckoutSessionSerializer(serializers.Serializer):
    """Serializer for validating a topup checkout session creation request."""

    pack_id = serializers.IntegerField(required=True)


class TopupPurchaseSerializer(serializers.ModelSerializer):
    """Serializer for reading topup purchase record details."""

    pack_name = serializers.CharField(
        source="pack.name",
        read_only=True,
    )

    pack_kind = serializers.CharField(
        source="pack.kind",
        read_only=True,
    )

    pack_quantity = serializers.IntegerField(
        source="pack.quantity",
        read_only=True,
    )

    order_id = serializers.CharField(
        source="provider_order_id",
        read_only=True,
    )

    gateway_state = serializers.SerializerMethodField()

    class Meta:
        model = TopupPurchase
        fields = (
            "id",
            "pack_name",
            "pack_kind",
            "pack_quantity",
            "order_id",
            "amount",
            "status",
            "gateway_state",
            "created_at",
        )
        read_only_fields = fields

    def get_gateway_state(self, obj) -> str:
        return _gateway_state(obj)


# ---------------------------------------------------------------------
# Billing history (plan payments + topup purchases in one list)
# ---------------------------------------------------------------------

class PaymentHistoryItemSerializer(serializers.Serializer):
    """One row of the organizer's billing history."""

    id = serializers.CharField()
    kind = serializers.ChoiceField(choices=["PLAN", "TOPUP"])
    description = serializers.CharField()
    amount = serializers.DecimalField(max_digits=10, decimal_places=2)
    currency = serializers.CharField()
    status = serializers.CharField()
    created_at = serializers.DateTimeField()
