// Same value as the backend's DEFAULT_COUNTRY_CODE.
const COUNTRY_CODE = (import.meta.env.VITE_DEFAULT_COUNTRY_CODE ?? "").trim() || "91";

/**
 * Turns whatever a person typed (or a phone's contact list returned) into the
 * form the server stores for a guest. Mirrors backend/guests/phone.py:
 *
 *   "+91 98765 43210", "098765 43210", "919876543210" -> "9876543210"
 *   "+44 7911 123456"                                  -> "447911123456"
 */
export function normalizeGuestMobile(raw: string): string {
    const text = (raw ?? "").replace(/[\s\-().]/g, "").trim();
    const digits = text.replace(/\D/g, "");
  
    if (!digits) return "";
  
    const stripCountryCode = (value: string) =>
      value.length === COUNTRY_CODE.length + 10 && value.startsWith(COUNTRY_CODE)
        ? value.slice(COUNTRY_CODE.length)
        : value;
  
    if (text.startsWith("+")) return stripCountryCode(digits);
  
    if (digits.startsWith("00")) return stripCountryCode(digits.slice(2));
  
    return stripCountryCode(digits.replace(/^0+/, ""));
  }
  
  export function isValidGuestMobile(value: string): boolean {
    return /^\d{10,15}$/.test(value);
  }