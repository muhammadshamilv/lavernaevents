# backend/payments/views.py
import json
import logging

from django.conf import settings
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import (
    CreateCheckoutSessionSerializer,
    CreateTopupCheckoutSessionSerializer,
    PaymentHistoryItemSerializer,
    PaymentSerializer,
    TopupPurchaseSerializer,
    VerifyCheckoutSerializer,
)
from .services import (
    PaymentError,
    create_checkout_session,
    create_topup_checkout_session,
    get_payment_history,
    get_payment_status,
    get_topup_purchase_status,
    handle_webhook_event,
    verify_checkout,
    verify_webhook_signature,
)

logger = logging.getLogger(__name__)

PAYMENT_ERROR_STATUS_MAP = {
    "plan_not_found": status.HTTP_404_NOT_FOUND,
    "payment_not_found": status.HTTP_404_NOT_FOUND,
    "pack_not_found": status.HTTP_404_NOT_FOUND,
    "topup_purchase_not_found": status.HTTP_404_NOT_FOUND,
    "already_subscribed": status.HTTP_409_CONFLICT,
    "order_already_paid": status.HTTP_409_CONFLICT,
    "payment_in_progress": status.HTTP_409_CONFLICT,
    "no_active_subscription": status.HTTP_409_CONFLICT,
    "topup_not_needed": status.HTTP_409_CONFLICT,
    "voice_unavailable": status.HTTP_409_CONFLICT,
    "voice_not_available": status.HTTP_409_CONFLICT,
    "organizer_only": status.HTTP_403_FORBIDDEN,
    "mobile_not_verified": status.HTTP_403_FORBIDDEN,
    "payments_not_configured": status.HTTP_503_SERVICE_UNAVAILABLE,
    "gateway_error": status.HTTP_502_BAD_GATEWAY,
    "amount_mismatch": status.HTTP_409_CONFLICT,
    "invalid_signature": status.HTTP_400_BAD_REQUEST,
}


def _payment_error_response(error: PaymentError, field: str) -> Response:
    return Response(
        {
            "success": False,
            "message": error.message,
            "errors": {field: [error.message]},
        },
        status=PAYMENT_ERROR_STATUS_MAP.get(error.code, status.HTTP_400_BAD_REQUEST),
    )


def _invalid_request(serializer) -> Response:
    return Response(
        {"success": False, "message": "Invalid request.", "errors": serializer.errors},
        status=status.HTTP_400_BAD_REQUEST,
    )


class CreateCheckoutSessionView(APIView):
    """Create (or reuse) a Razorpay order for a PAID membership plan.

    Returns what Razorpay Checkout needs: order id, amount in paise,
    currency, the PUBLIC key id and the mode (test/live).
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = CreateCheckoutSessionSerializer(data=request.data)

        if not serializer.is_valid():
            return _invalid_request(serializer)

        try:
            _payment, checkout = create_checkout_session(
                user=request.user,
                plan_slug=serializer.validated_data["plan_slug"],
            )
        except PaymentError as error:
            return _payment_error_response(error, "plan_slug")

        return Response(
            {
                "success": True,
                "message": "Checkout session created successfully.",
                "data": checkout,
            },
            status=status.HTTP_201_CREATED,
        )


class PaymentStatusView(APIView):
    """Status of a plan payment; unfinished orders are checked with Razorpay."""

    permission_classes = [IsAuthenticated]

    def get(self, request, session_id):
        try:
            payment = get_payment_status(session_id, request.user)
        except PaymentError as error:
            return _payment_error_response(error, "session")

        return Response(
            {
                "success": True,
                "message": "Payment status retrieved successfully.",
                "data": PaymentSerializer(payment).data,
            },
            status=status.HTTP_200_OK,
        )


class VerifyCheckoutView(APIView):
    """Razorpay Checkout's success result, sent on by the browser.

    The signature is checked, then the order is re-fetched from Razorpay
    and settled; the browser's word alone never activates anything.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = VerifyCheckoutSerializer(data=request.data)

        if not serializer.is_valid():
            return _invalid_request(serializer)

        data = serializer.validated_data

        try:
            record, kind, gateway_state = verify_checkout(
                request.user,
                data["razorpay_order_id"],
                data["razorpay_payment_id"],
                data["razorpay_signature"],
            )
        except PaymentError as error:
            return _payment_error_response(error, "razorpay_signature")

        return Response(
            {
                "success": True,
                "message": "Payment checked successfully.",
                "data": {
                    "order_id": record.provider_order_id,
                    "kind": kind,
                    "status": record.status,
                    "gateway_state": gateway_state,
                },
            },
            status=status.HTTP_200_OK,
        )


class RazorpayWebhookView(APIView):
    """Receive and verify Razorpay webhooks.

    The signature (X-Razorpay-Signature) is checked over the RAW request
    body with the webhook secret, then the order is re-fetched from
    Razorpay before anything is settled.

    Answers 200 when the event was understood or can be ignored, 400 for a
    bad signature, and 503 when Razorpay could not be reached so that
    Razorpay retries the delivery later.
    """

    permission_classes = [AllowAny]
    authentication_classes: list = []

    def post(self, request):
        if not getattr(settings, "RAZORPAY_WEBHOOK_SECRET", ""):
            logger.error("RAZORPAY_WEBHOOK_SECRET is not configured.")

            return Response(
                {"success": False, "message": "Webhook is not configured."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        raw_body = request.body

        if not verify_webhook_signature(raw_body, request.META.get("HTTP_X_RAZORPAY_SIGNATURE", "")):
            logger.warning("Razorpay webhook signature verification failed.")

            return Response(
                {"success": False, "message": "Invalid webhook signature."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except ValueError:
            payload = None

        if not isinstance(payload, dict):
            return Response(
                {"success": False, "message": "Invalid webhook body."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        logger.info(
            "Razorpay webhook received: %s (event id %s)",
            payload.get("event"),
            request.META.get("HTTP_X_RAZORPAY_EVENT_ID", "-")[:64],
        )

        try:
            handle_webhook_event(payload)
        except PaymentError as error:
            if error.code == "gateway_error":
                # Let Razorpay retry later.
                return Response(
                    {"success": False, "message": "Please retry."},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )

            # A problem a retry cannot fix (e.g. amount mismatch): logged,
            # and not retried forever.
            logger.error("Razorpay webhook not applied (%s): %s", error.code, error.message)

        return Response({"success": True}, status=status.HTTP_200_OK)


class CreateTopupCheckoutSessionView(APIView):
    """Create (or reuse) a Razorpay order for a TopupPack."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = CreateTopupCheckoutSessionSerializer(data=request.data)

        if not serializer.is_valid():
            return _invalid_request(serializer)

        try:
            _purchase, checkout = create_topup_checkout_session(
                user=request.user,
                pack_id=serializer.validated_data["pack_id"],
            )
        except PaymentError as error:
            return _payment_error_response(error, "pack_id")

        return Response(
            {
                "success": True,
                "message": "Topup checkout session created successfully.",
                "data": checkout,
            },
            status=status.HTTP_201_CREATED,
        )


class TopupPurchaseStatusView(APIView):
    """Status of a topup purchase; unfinished orders are checked with Razorpay."""

    permission_classes = [IsAuthenticated]

    def get(self, request, session_id):
        try:
            purchase = get_topup_purchase_status(session_id, request.user)
        except PaymentError as error:
            return _payment_error_response(error, "session")

        return Response(
            {
                "success": True,
                "message": "Topup purchase status retrieved successfully.",
                "data": TopupPurchaseSerializer(purchase).data,
            },
            status=status.HTTP_200_OK,
        )


class PaymentHistoryView(APIView):
    """The logged-in user's billing history (plan payments and topups)."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        items = get_payment_history(request.user)

        return Response(
            {
                "success": True,
                "message": "Billing history retrieved successfully.",
                "data": PaymentHistoryItemSerializer(items, many=True).data,
            },
            status=status.HTTP_200_OK,
        )
