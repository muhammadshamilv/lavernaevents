import { verifyCheckout } from "@/api/payments.api";
import type { CheckoutInfo } from "@/types/payment.types";

const CHECKOUT_SCRIPT_URL = "https://checkout.razorpay.com/v1/checkout.js";

let scriptPromise: Promise<void> | null = null;

/** Loads Razorpay's checkout script once, only when a payment starts. */
function loadCheckoutScript(): Promise<void> {
  if (window.Razorpay) return Promise.resolve();

  if (!scriptPromise) {
    scriptPromise = new Promise<void>((resolve, reject) => {
      const script = document.createElement("script");
      script.src = CHECKOUT_SCRIPT_URL;
      script.async = true;
      script.onload = () =>
        window.Razorpay ? resolve() : reject(new Error("Razorpay checkout did not load."));
      script.onerror = () => {
        // Allow a retry on the next click.
        scriptPromise = null;
        script.remove();
        reject(new Error("Razorpay checkout could not be loaded."));
      };
      document.body.appendChild(script);
    });
  }

  return scriptPromise;
}

function successPath(info: CheckoutInfo): string {
  const page = info.kind === "TOPUP" ? "/payment/topup-success" : "/payment/success";
  return `${page}?session_id=${encodeURIComponent(info.order_id)}`;
}

function cancelledPath(info: CheckoutInfo, reason: "closed" | "failed"): string {
  const type = info.kind === "TOPUP" ? "topup" : "plan";
  return `/payment/cancelled?session_id=${encodeURIComponent(info.order_id)}&type=${type}&reason=${reason}`;
}

/**
 * Opens Razorpay's checkout over the current page.
 *
 * - Paid: the three Razorpay fields go to the backend, which checks the
 *   signature and re-fetches the order before activating anything; then the
 *   success page confirms the result (it also re-checks with Razorpay, so a
 *   lost verify call is harmless).
 * - Closed, or the payment failed: the cancelled page, which asks the server
 *   whether anything was charged before saying so.
 *
 * Rejects only when the checkout script cannot load (offline, blocked, ...).
 */
export async function startRazorpayCheckout(
  info: CheckoutInfo,
  navigate: (path: string) => void
): Promise<void> {
  await loadCheckoutScript();

  const Razorpay = window.Razorpay;
  if (!Razorpay) throw new Error("Razorpay checkout could not be loaded.");

  let finished = false;
  const finish = (path: string) => {
    if (finished) return;
    finished = true;
    navigate(path);
  };

  const checkout = new Razorpay({
    key: info.key_id,
    order_id: info.order_id,
    amount: info.amount,
    currency: info.currency,
    name: info.name,
    description: info.description,
    prefill: info.prefill,
    handler: (response) => {
      if (finished) return;
      finished = true;
      verifyCheckout({
        razorpay_order_id: response.razorpay_order_id,
        razorpay_payment_id: response.razorpay_payment_id,
        razorpay_signature: response.razorpay_signature,
      })
        .catch(() => undefined)
        .finally(() => navigate(successPath(info)));
    },
    modal: {
      ondismiss: () => finish(cancelledPath(info, "closed")),
    },
  });

  checkout.on("payment.failed", () => {
    if (finished) return;
    finish(cancelledPath(info, "failed"));
    checkout.close();
  });

  checkout.open();
}

export const CHECKOUT_LOAD_ERROR =
  "Couldn't open the payment page. Check your connection and try again.";
