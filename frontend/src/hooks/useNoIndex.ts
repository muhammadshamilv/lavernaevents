import { useEffect } from "react";

/** Asks search engines not to list this page (guest links such as /respond and
 *  /scan are private to the person who received them). */
export function useNoIndex(): void {
  useEffect(() => {
    const meta = document.createElement("meta");
    meta.name = "robots";
    meta.content = "noindex, nofollow";
    document.head.appendChild(meta);
    return () => meta.remove();
  }, []);
}
