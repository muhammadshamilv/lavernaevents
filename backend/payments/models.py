from common.models import PaymentProvider, TimeStampedModel
from django.db import models


class Payment(TimeStampedModel):
    """One online payment order (Razorpay) for a membership plan purchase."""

    class Status(models.TextChoices):
        CREATED = "CREATED", "Created"
        PAID = "PAID", "Paid"
        FAILED = "FAILED", "Failed"

    user = models.ForeignKey(
        "users.User",
        # Financial records are kept: suspend the user instead of deleting.
        on_delete=models.PROTECT,
        related_name="payments",
    )

    plan = models.ForeignKey(
        "memberships.MembershipPlan",
        on_delete=models.PROTECT,
        related_name="payments",
    )

    provider = models.CharField(
        max_length=20,
        choices=PaymentProvider.choices,
        default=PaymentProvider.RAZORPAY,
    )

    # The gateway's ORDER id (unique). Cashfree-era rows keep their Cashfree id.
    provider_order_id = models.CharField(
        max_length=200,
        unique=True,
    )

    # The gateway's id of the captured payment, set when the order is settled.
    provider_payment_id = models.CharField(
        max_length=200,
        blank=True,
    )

    # Why the last attempt failed (from the gateway), for support. A failed
    # attempt does not end the order: the customer may retry on it.
    last_failure_reason = models.CharField(
        max_length=255,
        blank=True,
    )

    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
    )

    currency = models.CharField(
        max_length=10,
        default="INR",
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.CREATED,
    )

    class Meta:
        db_table = "payments"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.user.mobile_number} - {self.plan.name} - {self.status}"
