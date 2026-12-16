import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import PaymentStatusCard, { PaymentLink } from "@/components/payment/PaymentStatusCard";
import { getPaymentStatus, getTopupPurchaseStatus } from "@/api/payments.api";
import type { GatewayState, PaymentStatus } from "@/types/payment.types";

interface OrderCheck {
  status: PaymentStatus;
  gateway_state: GatewayState;
}

export default function PaymentCancelled() {
  const [searchParams] = useSearchParams();
  const isTopup = searchParams.get("type") === "topup";
  const failed = searchParams.get("reason") === "failed";
  const sessionId = searchParams.get("session_id") ?? undefined;

  // Ask the server (which asks Razorpay) before saying anything about money.
  const check = useQuery<OrderCheck>({
    queryKey: ["payments", isTopup ? "topup-status" : "status", sessionId, "cancelled"],
    queryFn: () =>
      isTopup ? getTopupPurchaseStatus(sessionId as string) : getPaymentStatus(sessionId as string),
    enabled: !!sessionId,
    retry: 1,
  });

  const backTo = isTopup ? "/portal/billing" : "/pricing";
  const backLabel = isTopup ? "Back to billing" : "Back to pricing";
  const actions = (
    <>
      <PaymentLink to={backTo} primary>
        {backLabel}
      </PaymentLink>
      <PaymentLink to="/contact">Need help?</PaymentLink>
    </>
  );

  if (sessionId && check.isPending) {
    return (
      <PaymentStatusCard
        tone="loading"
        title="Checking your payment..."
        message="One moment while we confirm nothing went through."
      />
    );
  }

  const result = check.data;

  if (result && (result.status === "PAID" || result.gateway_state === "paid")) {
    const successPage = isTopup ? "/payment/topup-success" : "/payment/success";

    return (
      <PaymentStatusCard
        tone="success"
        title="Your payment went through"
        message={
          isTopup
            ? "The payment was received after all. Your credits are being added."
            : "The payment was received after all. Your plan is being activated."
        }
        actions={
          <PaymentLink to={`${successPage}?session_id=${encodeURIComponent(sessionId ?? "")}`} primary>
            See the details
          </PaymentLink>
        }
      />
    );
  }

  if (result?.gateway_state === "pending") {
    return (
      <PaymentStatusCard
        tone="pending"
        title="Payment still processing"
        message={
          isTopup
            ? "Your bank is still processing this payment. If it completes, the credits are added automatically. You don't need to pay again."
            : "Your bank is still processing this payment. If it completes, your plan is activated automatically. You don't need to pay again."
        }
        actions={actions}
        note="If money was taken and nothing shows up within an hour, contact us with the date and amount."
      />
    );
  }

  if (result?.gateway_state === "unpaid") {
    return (
      <PaymentStatusCard
        tone="cancelled"
        title={failed ? "Payment didn't go through" : "Payment was cancelled"}
        message={
          isTopup
            ? "No charge was made. You can buy a topup pack again from Billing whenever you're ready."
            : "No charge was made. You can pick a plan again whenever you're ready."
        }
        actions={actions}
      />
    );
  }

  // Not confirmed by the server (no order id, network error, gateway down):
  // never claim that nothing was charged.
  return (
    <PaymentStatusCard
      tone="cancelled"
      title={failed ? "Payment didn't go through" : "Payment not completed"}
      message={
        isTopup
          ? "The payment was not completed. If money was taken, the credits are added automatically within a few minutes."
          : "The payment was not completed. If money was taken, your plan is activated automatically within a few minutes."
      }
      actions={actions}
      note="If money was taken and nothing shows up within an hour, contact us with the date and amount."
    />
  );
}
