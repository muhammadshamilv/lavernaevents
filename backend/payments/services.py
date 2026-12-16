# backend/payments/services.py
"""Online payments through Razorpay (Orders API + Standard Checkout).

Flow
----
1. ``create_checkout_session`` / ``create_topup_checkout_session`` create a
   Razorpay ORDER (amount computed here, in paise) and store a CREATED row.
   The browser gets the order id and the PUBLIC key id, and opens Razorpay's
   checkout. An unpaid order for the same plan/pack is reused, so a customer
   never has two open orders for the same thing.
2. Money is only ever trusted from Razorpay itself. The checkout result
   (``verify_checkout``), the signed webhook, the status page and the
   ``reconcile_payments`` command all RE-FETCH the order and its payments
   from Razorpay and settle only when Razorpay says the order is paid by a
   captured payment of exactly the right amount and currency.
3. Settling is idempotent (row lock + early return when PAID), so all of
   those paths can race safely. A row marked FAILED can still become PAID:
   Razorpay orders never expire, so a customer may pay one later.

Rows of the old Cashfree integration (provider=CASHFREE) are history only:
they are shown in the billing history and never sent to Razorpay.
"""

import hashlib
import hmac
import logging
import re
import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation

import razorpay
import requests
from django.conf import settings
from django.db import models as dj_models
from django.db import transaction
from django.utils import timezone

from common.models import PaymentProvider
from memberships.models import MembershipPlan, Subscription
from memberships.services import (
    SubscriptionError,
    activate_or_extend_paid_plan,
    check_can_purchase,
    get_active_subscription,
    lock_user,
)
from memberships.topup_models import TopupPack, TopupPurchase

from .models import Payment

logger = logging.getLogger(__name__)

CURRENCY = "INR"

CHECKOUT_NAME = "LavernaEvents"

# (connect, read) seconds for each Razorpay API call.
REQUEST_TIMEOUT = (5, 10)

PLAN_RECEIPT_PREFIX = "plan_"
TOPUP_RECEIPT_PREFIX = "topup_"

# Key id prefix -> mode. There is no separate "env" setting that could
# disagree with the keys.
KEY_PREFIX_MODES = {"rzp_test_": "test", "rzp_live_": "live"}

# An unpaid order for the same plan/pack younger than this is reused.
OPEN_ORDER_REUSE_WINDOW = timedelta(hours=24)

# FAILED rows younger than this are still re-checked with Razorpay (longer
# than Razorpay's late-authorisation window of a few days).
RECONCILE_WINDOW = timedelta(days=7)

# Capture every payment automatically (otherwise an authorised payment is
# refunded after a few days). Values from Razorpay's capture-settings docs.
CAPTURE_SETTINGS = {
    "capture": "automatic",
    "capture_options": {
        "automatic_expiry_period": 12,
        "manual_expiry_period": 7200,
        "refund_speed": "normal",
    },
}

# What the gateway says about an order. Only "unpaid" may be shown to the
# customer as "nothing was charged".
GATEWAY_PAID = "paid"
GATEWAY_PENDING = "pending"
GATEWAY_UNPAID = "unpaid"
GATEWAY_UNKNOWN = "unknown"

# Payment states that mean money is, or may be, on its way.
_IN_FLIGHT_PAYMENT_STATES = frozenset({"created", "authorized", "pending"})

_GATEWAY_EXCEPTIONS = (
    razorpay.errors.BadRequestError,
    razorpay.errors.GatewayError,
    razorpay.errors.ServerError,
    requests.RequestException,
    ValueError,
)


class PaymentError(Exception):
    """Raised when a payment action cannot be completed."""

    def __init__(self, message: str, code: str = "payment_error"):
        self.message = message
        self.code = code
        super().__init__(message)


# --------------------------------------------------
# Razorpay API helpers
# --------------------------------------------------

def get_razorpay_mode(key_id: str | None = None) -> str | None:
    """"test" or "live", from the key id prefix; None for anything else."""

    if key_id is None:
        key_id = getattr(settings, "RAZORPAY_KEY_ID", "") or ""

    for prefix, mode in KEY_PREFIX_MODES.items():
        if key_id.startswith(prefix):
            return mode

    return None


def _credentials() -> tuple[str, str]:
    key_id = getattr(settings, "RAZORPAY_KEY_ID", "") or ""
    secret = getattr(settings, "RAZORPAY_KEY_SECRET", "") or ""

    if (
        not getattr(settings, "PAYMENTS_ENABLED", True)
        or not key_id
        or not secret
        or get_razorpay_mode(key_id) is None
    ):
        raise PaymentError(
            "Online payments are not configured yet. Please contact support.",
            code="payments_not_configured",
        )

    return key_id, secret


def _client() -> razorpay.Client:
    return razorpay.Client(auth=_credentials())


def _gateway_call(label: str, func, *args):
    """One Razorpay API call. Raises PaymentError(gateway_error)."""

    try:
        return func(*args, timeout=REQUEST_TIMEOUT)
    except _GATEWAY_EXCEPTIONS as error:
        # The SDK's error text is Razorpay's own description, never a key.
        logger.error("Razorpay %s failed: %s: %s", label, type(error).__name__, str(error)[:300])

        raise PaymentError(
            "We couldn't reach the payment service. Please try again in a moment.",
            code="gateway_error",
        ) from error


def _money(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


def to_paise(value) -> int:
    """Rupees (Decimal/str) -> integer paise, as Razorpay expects."""

    return int((_money(value) * 100).to_integral_value())


def _as_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError, InvalidOperation):
        return None


def _prefill(user) -> dict:
    prefill = {}

    if getattr(user, "full_name", ""):
        prefill["name"] = user.full_name[:100]

    if getattr(user, "email", ""):
        prefill["email"] = user.email

    digits = re.sub(r"\D", "", getattr(user, "mobile_number", "") or "")[-10:]

    if len(digits) == 10:
        prefill["contact"] = f"+91{digits}"

    return prefill


def _create_gateway_order(receipt: str, price, notes: dict) -> str:
    """Create the order at Razorpay; returns its id."""

    amount = to_paise(price)

    order = _gateway_call(
        "create order",
        _client().order.create,
        {
            "amount": amount,
            "currency": CURRENCY,
            "receipt": receipt,
            "notes": notes,
            "payment": CAPTURE_SETTINGS,
        },
    )

    order_id = order.get("id") if isinstance(order, dict) else None

    if (
        not order_id
        or _as_int(order.get("amount")) != amount
        or (order.get("currency") or "").upper() != CURRENCY
    ):
        logger.error("Razorpay create-order reply is not as expected (receipt %s).", receipt)

        raise PaymentError(
            "We couldn't start the payment. Please try again in a moment.",
            code="gateway_error",
        )

    logger.info("Razorpay order %s created (mode=%s, receipt %s)", order_id, get_razorpay_mode(), receipt)

    return order_id


def _checkout_info(record, kind: str, description: str) -> dict:
    """What the browser needs to open Razorpay Checkout. Never a secret."""

    key_id, _ = _credentials()

    return {
        "order_id": record.provider_order_id,
        "kind": kind,
        "amount": to_paise(record.amount),
        "currency": CURRENCY,
        "key_id": key_id,
        "mode": get_razorpay_mode(key_id),
        "name": CHECKOUT_NAME,
        "description": description,
        "prefill": _prefill(record.user),
    }


def _fetch_gateway(order_id: str) -> tuple[dict, list]:
    """Razorpay's order and its payments."""

    client = _client()
    order = _gateway_call("fetch order", client.order.fetch, order_id)
    payments = _gateway_call("fetch order payments", client.order.payments, order_id)

    items = payments.get("items") if isinstance(payments, dict) else None

    return (order if isinstance(order, dict) else {}), (items if isinstance(items, list) else [])


def _gateway_state(order: dict, payments: list) -> tuple[str, dict | None]:
    """(state, captured payment) from Razorpay's own data."""

    captured = next(
        (p for p in payments if (p.get("status") or "").lower() == "captured"),
        None,
    )
    order_paid = (order.get("status") or "").lower() == "paid"

    if order_paid and captured is not None:
        return GATEWAY_PAID, captured

    if order_paid or captured is not None or any(
        (p.get("status") or "").lower() in _IN_FLIGHT_PAYMENT_STATES for p in payments
    ):
        # Money is, or may be, on its way: never "nothing was charged".
        return GATEWAY_PENDING, None

    return GATEWAY_UNPAID, None


def _check_purchaser(user) -> None:
    try:
        check_can_purchase(user)
    except SubscriptionError as error:
        raise PaymentError(error.message, code=error.code) from error


def _new_receipt(prefix: str) -> str:
    # Razorpay: receipt at most 40 characters, unique.
    return f"{prefix}{uuid.uuid4().hex}"


# --------------------------------------------------
# Reusing an open order (one open order per plan / pack)
# --------------------------------------------------

REUSE = "reuse"
NEW = "new"
ALREADY_PAID = "already_paid"


def _open_order(queryset):
    return (
        queryset.filter(
            provider=PaymentProvider.RAZORPAY,
            status="CREATED",
            created_at__gte=timezone.now() - OPEN_ORDER_REUSE_WINDOW,
        )
        .order_by("-created_at")
        .first()
    )


def _decide_open_order(record, price) -> str:
    """What to do with an open (CREATED) order for the same plan/pack.

    Checked with Razorpay first:
    * paid -> settled now; ALREADY_PAID (the caller tells the customer);
    * being paid -> PaymentError(payment_in_progress);
    * unpaid at the same price -> REUSE (Razorpay allows retrying it);
    * unpaid at a changed price -> closed as FAILED (it can still settle if
      paid later at its own price), and NEW.
    Called with the user row locked.
    """

    if record is None:
        return NEW

    order, payments = _fetch_gateway(record.provider_order_id)
    state, captured = _gateway_state(order, payments)

    if state == GATEWAY_PAID:
        settle_order(order, captured)
        return ALREADY_PAID

    if state == GATEWAY_PENDING:
        raise PaymentError(
            "A payment for this is still being processed. Please wait a few minutes "
            "and check your billing page.",
            code="payment_in_progress",
        )

    if _money(record.amount) == _money(price):
        return REUSE

    type(record).objects.filter(pk=record.pk, status="CREATED").update(
        status="FAILED",
        last_failure_reason="Closed unpaid: the price changed.",
        updated_at=timezone.now(),
    )

    return NEW


def _already_paid_error() -> PaymentError:
    return PaymentError(
        "Your earlier payment for this went through and has now been applied.",
        code="order_already_paid",
    )


# --------------------------------------------------
# Plan purchases
# --------------------------------------------------

def create_checkout_session(user, plan_slug: str):
    """Create (or reuse) a Razorpay order for a PAID membership plan.

    Returns (payment, checkout_info).
    """

    _check_purchaser(user)

    plan = MembershipPlan.objects.filter(slug=plan_slug, is_active=True).first()

    if plan is None:
        raise PaymentError(
            "No active membership plan found with this slug.",
            code="plan_not_found",
        )

    if plan.price <= 0:
        raise PaymentError(
            "This plan is free - select it directly instead of paying.",
            code="free_plan",
        )

    current = get_active_subscription(user)

    if current is not None and current.plan_id == plan.pk:
        raise PaymentError(
            "You are already on this plan. You can buy it again after it expires "
            f"({current.expires_at:%d %b %Y}).",
            code="already_subscribed",
        )

    _credentials()  # fail fast before touching anything

    with transaction.atomic():
        # One purchase at a time per user: a double click waits here.
        lock_user(user)

        payment = _open_order(Payment.objects.filter(user=user, plan=plan))
        decision = _decide_open_order(payment, plan.price)

        if decision == NEW:
            order_id = _create_gateway_order(
                _new_receipt(PLAN_RECEIPT_PREFIX),
                plan.price,
                {"user_id": str(user.pk), "kind": "PLAN", "plan_slug": plan.slug},
            )

            payment = Payment.objects.create(
                user=user,
                plan=plan,
                provider=PaymentProvider.RAZORPAY,
                provider_order_id=order_id,
                amount=plan.price,
                currency=CURRENCY,
                status=Payment.Status.CREATED,
            )

    # Raised outside the transaction so the settlement above is kept.
    if decision == ALREADY_PAID:
        raise _already_paid_error()

    return payment, _checkout_info(payment, "PLAN", f"{plan.name} plan")


# --------------------------------------------------
# Topup pack purchases
# --------------------------------------------------

def create_topup_checkout_session(user, pack_id: int):
    """Create (or reuse) a Razorpay order for a TopupPack.

    Returns (purchase, checkout_info).
    """

    _check_purchaser(user)

    pack = TopupPack.objects.filter(pk=pack_id, is_active=True).first()

    if pack is None:
        raise PaymentError(
            "No active topup pack found with this ID.",
            code="pack_not_found",
        )

    subscription = get_active_subscription(user)

    if subscription is None:
        raise PaymentError(
            "A topup extends an active plan. Choose a plan first.",
            code="no_active_subscription",
        )

    plan = subscription.plan

    if pack.kind == TopupPack.Kind.INVITATIONS and plan.total_invitations is None:
        raise PaymentError(
            "Your plan already includes unlimited invitations.",
            code="topup_not_needed",
        )

    if pack.kind == TopupPack.Kind.VOICE_CALLS:
        if plan.voice_call_limit is None:
            raise PaymentError(
                "Your plan already includes unlimited voice calls.",
                code="topup_not_needed",
            )

        if plan.voice_call_limit == 0:
            raise PaymentError(
                "Voice calls are not part of your plan. Upgrade your plan first.",
                code="voice_not_available",
            )

    _credentials()

    with transaction.atomic():
        lock_user(user)

        purchase = _open_order(TopupPurchase.objects.filter(user=user, pack=pack))
        decision = _decide_open_order(purchase, pack.price)

        if decision == NEW:
            order_id = _create_gateway_order(
                _new_receipt(TOPUP_RECEIPT_PREFIX),
                pack.price,
                {"user_id": str(user.pk), "kind": "TOPUP", "pack_id": str(pack.pk)},
            )

            purchase = TopupPurchase.objects.create(
                user=user,
                pack=pack,
                provider=PaymentProvider.RAZORPAY,
                provider_order_id=order_id,
                amount=pack.price,
                status=TopupPurchase.Status.CREATED,
            )

    if decision == ALREADY_PAID:
        raise _already_paid_error()

    return purchase, _checkout_info(purchase, "TOPUP", pack.name)


# --------------------------------------------------
# Settling an order (plan OR topup) from Razorpay's own data
# --------------------------------------------------

def _money_matches(record, order: dict, payment: dict) -> bool:
    """Razorpay's order and captured payment are exactly ours."""

    expected = to_paise(record.amount)

    return (
        order.get("id") == record.provider_order_id
        and payment.get("order_id") == record.provider_order_id
        and _as_int(order.get("amount")) == expected
        and _as_int(payment.get("amount")) == expected
        and (order.get("currency") or "").upper() == CURRENCY
        and (payment.get("currency") or "").upper() == CURRENCY
    )


def _credit_topup(purchase: TopupPurchase) -> None:
    # Lock the user first, so a plan switch running at the same moment
    # cannot cancel the subscription this credit lands on.
    lock_user(purchase.user)

    subscription = get_active_subscription(purchase.user)
    pack = purchase.pack

    if subscription is None:
        # Rare: the plan ended between paying and confirmation. The money
        # was received, so the purchase stays PAID; support must credit it.
        logger.error(
            "Topup %s paid but user %s has no active subscription to credit.",
            purchase.pk,
            purchase.user_id,
        )
        return

    field = "invitations_topup" if pack.kind == TopupPack.Kind.INVITATIONS else "voice_calls_topup"

    Subscription.objects.filter(pk=subscription.pk).update(
        **{field: dj_models.F(field) + pack.quantity},
        updated_at=timezone.now(),
    )


def _locked_record(order_id: str):
    payment = (
        Payment.objects.select_for_update(of=("self",))
        .select_related("plan", "user")
        .filter(provider=PaymentProvider.RAZORPAY, provider_order_id=order_id)
        .first()
    )

    if payment is not None:
        return payment

    return (
        TopupPurchase.objects.select_for_update(of=("self",))
        .select_related("pack", "user")
        .filter(provider=PaymentProvider.RAZORPAY, provider_order_id=order_id)
        .first()
    )


def settle_order(order: dict, payment: dict):
    """Mark an order PAID and give the customer what they bought. Idempotent.

    ``order`` and ``payment`` must be Razorpay's own answers (Fetch Order /
    Fetch Payments of an order), never data from a browser or an
    unverified request. CREATED and FAILED rows can both become PAID.
    """

    order_id = order.get("id")

    with transaction.atomic():
        record = _locked_record(order_id) if order_id else None

        if record is None:
            raise PaymentError(
                "No payment record found for this order.",
                code="payment_not_found",
            )

        if record.status == record.Status.PAID:
            return record

        if (
            (order.get("status") or "").lower() != "paid"
            or (payment.get("status") or "").lower() != "captured"
            or not _money_matches(record, order, payment)
        ):
            logger.error(
                "Razorpay order %s does not match our record (expected %s paise %s); not settled.",
                order_id,
                to_paise(record.amount),
                CURRENCY,
            )
            raise PaymentError(
                "The paid amount does not match the price.",
                code="amount_mismatch",
            )

        record.status = record.Status.PAID
        record.provider_payment_id = str(payment.get("id") or "")
        record.save(update_fields=["status", "provider_payment_id", "updated_at"])

        if isinstance(record, Payment):
            activate_or_extend_paid_plan(record.user, record.plan)
        else:
            _credit_topup(record)

    logger.info("Razorpay order %s settled.", order_id)

    return record


def settle_from_gateway(order_id: str) -> str:
    """Ask Razorpay about one order and settle it if paid.

    Returns the gateway state. Raises PaymentError (gateway_error,
    amount_mismatch, payment_not_found).
    """

    order, payments = _fetch_gateway(order_id)
    state, captured = _gateway_state(order, payments)

    if state == GATEWAY_PAID:
        settle_order(order, captured)

    return state


def _is_recheckable(record) -> bool:
    if record.provider != PaymentProvider.RAZORPAY:
        return False

    if record.status == record.Status.CREATED:
        return True

    return (
        record.status == record.Status.FAILED
        and record.created_at >= timezone.now() - RECONCILE_WINDOW
    )


def refresh_record(record) -> str:
    """Bring one of our rows up to date with Razorpay. Never raises.

    Returns the gateway state. "unpaid" is returned ONLY when Razorpay was
    asked and confirmed nothing is paid or on its way.
    """

    if record.status == record.Status.PAID:
        return GATEWAY_PAID

    if not _is_recheckable(record):
        return GATEWAY_UNKNOWN

    try:
        state = settle_from_gateway(record.provider_order_id)
    except PaymentError as error:
        logger.warning("Could not reconcile order %s: %s", record.provider_order_id, error.code)
        state = GATEWAY_UNKNOWN

    record.refresh_from_db()

    if record.status == record.Status.PAID:
        return GATEWAY_PAID

    return state


# --------------------------------------------------
# Status (polled by the payment pages)
# --------------------------------------------------

def get_payment_status(order_id: str, user) -> Payment:
    """The plan payment for an order, scoped to the requesting user, checked
    with Razorpay when unfinished. Sets ``payment.gateway_state``."""

    payment = Payment.objects.select_related("plan", "user").filter(
        provider_order_id=order_id,
        user=user,
    ).first()

    if payment is None:
        raise PaymentError("Payment record not found.", code="payment_not_found")

    payment.gateway_state = refresh_record(payment)

    return payment


def get_topup_purchase_status(order_id: str, user) -> TopupPurchase:
    """The topup purchase for an order, scoped to the requesting user."""

    purchase = TopupPurchase.objects.select_related("pack", "user").filter(
        provider_order_id=order_id,
        user=user,
    ).first()

    if purchase is None:
        raise PaymentError(
            "Topup purchase record not found.",
            code="topup_purchase_not_found",
        )

    purchase.gateway_state = refresh_record(purchase)

    return purchase


# --------------------------------------------------
# Checkout result (Razorpay Checkout's success handler)
# --------------------------------------------------

def verify_checkout(user, order_id: str, payment_id: str, signature: str):
    """Check the signature Razorpay Checkout returned, then settle.

    The signature proves the browser's answer came from Razorpay, but money
    is still only trusted after re-fetching the order. Returns
    (record, kind, gateway_state).
    """

    record = Payment.objects.select_related("plan", "user").filter(
        provider=PaymentProvider.RAZORPAY, provider_order_id=order_id, user=user
    ).first()
    kind = "PLAN"

    if record is None:
        record = TopupPurchase.objects.select_related("pack", "user").filter(
            provider=PaymentProvider.RAZORPAY, provider_order_id=order_id, user=user
        ).first()
        kind = "TOPUP"

    if record is None:
        raise PaymentError("Payment record not found.", code="payment_not_found")

    try:
        _client().utility.verify_payment_signature(
            {
                # Our own stored order id, never one sent by the browser.
                "razorpay_order_id": record.provider_order_id,
                "razorpay_payment_id": payment_id,
                "razorpay_signature": signature,
            }
        )
    except (razorpay.errors.SignatureVerificationError, TypeError, ValueError) as error:
        logger.warning("Razorpay checkout signature rejected for order %s.", order_id)

        raise PaymentError(
            "We couldn't confirm this payment. If money was taken, it will be "
            "confirmed automatically within a few minutes.",
            code="invalid_signature",
        ) from error

    return record, kind, refresh_record(record)


# --------------------------------------------------
# Webhook
# --------------------------------------------------

def verify_webhook_signature(raw_body: bytes, signature: str) -> bool:
    """Check ``X-Razorpay-Signature``: hex HMAC-SHA256 of the RAW body,
    keyed with the webhook secret (not the API key secret).

    Same algorithm as the SDK's verify_webhook_signature, but over the raw
    bytes (the SDK needs a str) and never raising on odd input.
    """

    secret = getattr(settings, "RAZORPAY_WEBHOOK_SECRET", "") or ""

    if not secret or not signature or not isinstance(raw_body, bytes):
        return False

    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()

    return hmac.compare_digest(expected.encode(), signature.strip().encode("utf-8", "replace"))


def _record_exists(order_id: str) -> bool:
    return (
        Payment.objects.filter(provider=PaymentProvider.RAZORPAY, provider_order_id=order_id).exists()
        or TopupPurchase.objects.filter(
            provider=PaymentProvider.RAZORPAY, provider_order_id=order_id
        ).exists()
    )


SETTLE_EVENTS = frozenset({"payment.captured", "order.paid"})


def handle_webhook_event(payload: dict) -> None:
    """Process one verified webhook.

    payment.captured / order.paid -> re-fetch from Razorpay and settle.
    payment.failed -> remember the reason only: the order stays open, the
    customer can retry on it. Anything else is ignored.

    Raises PaymentError(gateway_error) when Razorpay could not be asked, so
    the view answers 5xx and Razorpay retries; other PaymentErrors (amount
    mismatch) are a problem a retry cannot fix.
    """

    event = payload.get("event") or ""
    body = payload.get("payload") or {}
    payment_entity = (body.get("payment") or {}).get("entity") or {}
    order_entity = (body.get("order") or {}).get("entity") or {}
    order_id = payment_entity.get("order_id") or order_entity.get("id")

    if event not in SETTLE_EVENTS and event != "payment.failed":
        logger.info("Razorpay webhook ignored: %s", event or "no event")
        return

    if not order_id or not _record_exists(order_id):
        logger.warning("Razorpay webhook %s for an unknown order: %s", event, order_id)
        return

    if event == "payment.failed":
        reason = str(
            payment_entity.get("error_description")
            or payment_entity.get("error_reason")
            or "Payment failed."
        )[:255]

        for model in (Payment, TopupPurchase):
            model.objects.filter(
                provider=PaymentProvider.RAZORPAY, provider_order_id=order_id
            ).exclude(status="PAID").update(last_failure_reason=reason, updated_at=timezone.now())

        logger.info("Razorpay payment failed for order %s (order stays open).", order_id)
        return

    # Never trust the webhook body for money: ask Razorpay.
    settle_from_gateway(order_id)


# --------------------------------------------------
# Reconciliation (manage.py reconcile_payments)
# --------------------------------------------------

# An unpaid CREATED order older than this is closed (FAILED). It can still
# become PAID later if the customer pays it after all.
ABANDON_AFTER = timedelta(hours=24)


def reconcile_recent_orders(*, days: int = 7, limit: int = 200, dry_run: bool = False) -> dict:
    """Re-check recent unfinished Razorpay orders. Idempotent.

    * paid at Razorpay -> settled (CREATED or FAILED rows alike);
    * unpaid and CREATED for over ABANDON_AFTER -> closed as FAILED;
    * anything else is left alone.
    Checks at most `limit` orders (newest first). Never raises for one
    order; failures are counted in "errors".
    """

    counts = {"checked": 0, "settled": 0, "closed": 0, "pending": 0, "errors": 0}

    if not getattr(settings, "PAYMENTS_ENABLED", True):
        return counts

    _credentials()  # misconfigured -> PaymentError for the caller

    now = timezone.now()
    rows = []

    for model in (Payment, TopupPurchase):
        rows.extend(
            (model, order_id, status, created_at)
            for order_id, status, created_at in model.objects.filter(
                provider=PaymentProvider.RAZORPAY,
                status__in=("CREATED", "FAILED"),
                created_at__gte=now - timedelta(days=days),
            )
            .order_by("-created_at")
            .values_list("provider_order_id", "status", "created_at")[:limit]
        )

    rows.sort(key=lambda row: row[3], reverse=True)

    for model, order_id, status, created_at in rows[:limit]:
        counts["checked"] += 1

        try:
            order, payments = _fetch_gateway(order_id)
            state, captured = _gateway_state(order, payments)

            if state == GATEWAY_PAID:
                if not dry_run:
                    settle_order(order, captured)
                counts["settled"] += 1

            elif state == GATEWAY_PENDING:
                counts["pending"] += 1

            elif status == "CREATED" and created_at < now - ABANDON_AFTER:
                if not dry_run:
                    model.objects.filter(provider_order_id=order_id, status="CREATED").update(
                        status="FAILED", updated_at=timezone.now()
                    )
                    model.objects.filter(provider_order_id=order_id, last_failure_reason="").update(
                        last_failure_reason="Closed unpaid after 24 hours."
                    )
                counts["closed"] += 1

        except PaymentError as error:
            counts["errors"] += 1
            logger.warning("reconcile_payments: order %s not checked (%s)", order_id, error.code)

    return counts


# --------------------------------------------------
# Billing history
# --------------------------------------------------

def get_payment_history(user, limit: int = 50) -> list[dict]:
    """Plan payments and topup purchases of one user, newest first."""

    items = []

    for payment in Payment.objects.filter(user=user).select_related("plan")[:limit]:
        items.append(
            {
                "id": f"plan-{payment.pk}",
                "kind": "PLAN",
                "description": f"{payment.plan.name} plan",
                "amount": payment.amount,
                "currency": payment.currency,
                "status": payment.status,
                "created_at": payment.created_at,
            }
        )

    for purchase in TopupPurchase.objects.filter(user=user).select_related("pack")[:limit]:
        items.append(
            {
                "id": f"topup-{purchase.pk}",
                "kind": "TOPUP",
                "description": purchase.pack.name,
                "amount": purchase.amount,
                "currency": CURRENCY,
                "status": purchase.status,
                "created_at": purchase.created_at,
            }
        )

    items.sort(key=lambda item: item["created_at"], reverse=True)

    return items[:limit]
