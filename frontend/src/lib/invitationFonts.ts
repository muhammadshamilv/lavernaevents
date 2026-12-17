import { useEffect } from "react";

const FONT_LINK_ID = "laverna-invitation-fonts";

// Served from public/fonts (see fonts.css there): no request leaves this site.
const FONT_HREF = "/fonts/fonts.css";

/**
 * Loads the invitation fonts (the same families the server uses to draw the
 * card) once, only on the pages that need them.
 */
export function useInvitationFonts(): void {
  useEffect(() => {
    if (document.getElementById(FONT_LINK_ID)) return;

    const link = document.createElement("link");
    link.id = FONT_LINK_ID;
    link.rel = "stylesheet";
    link.href = FONT_HREF;
    document.head.appendChild(link);
  }, []);
}

export const FONT_FAMILY = {
  serif: "'Playfair Display', Georgia, serif",
  script: "'Great Vibes', cursive",
  sans: "'Montserrat', system-ui, sans-serif",
  playful: "'Dancing Script', cursive",
} as const;