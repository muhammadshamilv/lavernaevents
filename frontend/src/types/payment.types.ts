export type PaymentStatus = "CREATED" | "PAID" | "FAILED";

// What Razorpay itself says about an order (backend payments/serializers.py).
// Only "unpaid" means the server confirmed nothing was charged.
export type GatewayState = "paid" | "pending" | "unpaid" | "unknown";

export interface Payment {
  id: number;
  plan_name: string;
  order_id: string;
  amount: string;
  currency: string;
  status: PaymentStatus;
  gateway_state: GatewayState;
  created_at: string;
}

// Returned when a Razorpay order is created (or reused); passed to
// startRazorpayCheckout(). Only the PUBLIC key id, never a secret.
export interface CheckoutInfo {
  order_id: string;
  kind: "PLAN" | "TOPUP";
  amount: number; // paise
  currency: string;
  key_id: string;
  mode: "test" | "live";
  name: string;
  description: string;
  prefill: { name?: string; email?: string; contact?: string };
}

export type CreateCheckoutSessionResponse = CheckoutInfo;

// The three fields Razorpay Checkout gives its success handler.
export interface VerifyCheckoutPayload {
  razorpay_order_id: string;
  razorpay_payment_id: string;
  razorpay_signature: string;
}

export interface VerifyCheckoutResult {
  order_id: string;
  kind: "PLAN" | "TOPUP";
  status: PaymentStatus;
  gateway_state: GatewayState;
}

// ---------------------------------------------------------------------------
// Organizer topup pack purchases
// ---------------------------------------------------------------------------

export type TopupPackKind = "INVITATIONS" | "VOICE_CALLS";

// Matches TopupPurchaseSerializer exactly (backend/payments/serializers.py).
export interface TopupPurchase {
  id: number;
  pack_name: string;
  pack_kind: TopupPackKind;
  pack_quantity: number;
  order_id: string;
  amount: string;
  status: PaymentStatus;
  gateway_state: GatewayState;
  created_at: string;
}

// CreateTopupCheckoutSessionView returns the same shape as the plan checkout.
export type CreateTopupCheckoutSessionResponse = CheckoutInfo;

// ---------------------------------------------------------------------------
// Billing history (GET /payments/history/)
// ---------------------------------------------------------------------------

export interface PaymentHistoryItem {
  id: string;
  kind: "PLAN" | "TOPUP";
  description: string;
  amount: string;
  currency: string;
  status: PaymentStatus;
  created_at: string;
}