export type GuestResponseStatus = "PENDING" | "ACCEPTED" | "REJECTED" | "MAYBE";

export interface InvitationPublicDetails {
  guest_name: string;
  event_name: string;
  event_type: string;
  event_type_label: string;
  host_name: string;
  description: string;
  event_date: string;
  event_time: string;
  event_end_time: string | null;
  /** Ready-to-show time, e.g. "7:00 PM - 10:00 PM". */
  time_text: string;
  venue_name: string;
  address: string;
  google_maps_link: string;
  cover_image: string | null;
  invitation_image: string | null;
  /** The font colour the organizer picked on the card ("" if automatic). */
  accent_color: string;
  response_status: GuestResponseStatus;
  /** The reason this guest gave for not coming ("" if none). */
  decline_reason?: string;
  already_responded: boolean;
  /** False once the organizer cancelled or completed the event, or the
   *  answer window closed (the day after the event date). */
  responses_open: boolean;
  /** True when this guest asked not to be contacted again. */
  contact_opted_out?: boolean;
  is_cancelled: boolean;
  /** .ics file for Apple / Outlook calendars. */
  calendar_url: string;
  /** Opens Google Calendar with the event already filled in. */
  google_calendar_url: string;
}

/** Longest note a guest can leave for the host when they decline. */
export const MAX_DECLINE_REASON_LENGTH = 300;

export interface SubmitResponsePayload {
  response: "ACCEPTED" | "REJECTED" | "MAYBE";
  /** Optional, only kept when the response is REJECTED. Leave it out to
   *  keep the reason already given; send "" to clear it. */
  reason?: string;
}

export interface ContactOptOutResult {
  contact_opted_out: boolean;
}

export interface SubmitResponseResult {
  response_status: GuestResponseStatus;
  decline_reason?: string;
}