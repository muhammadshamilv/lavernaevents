import type { QueryClient } from "@tanstack/react-query";
import { membershipKeys } from "@/queries/useMembershipQueries";

/**
 * Refreshes everything computed from an event's guests and sends: the
 * invitation report and history, the dashboards and, after a send, the
 * usage counters. Without an eventId every event's copy is refreshed.
 */
export function invalidateEventDerived(
  queryClient: QueryClient,
  eventId?: number,
  { quota = false }: { quota?: boolean } = {}
): void {
  const event = eventId === undefined ? [] : [eventId];

  queryClient.invalidateQueries({ queryKey: ["invitations", "report", ...event] });
  queryClient.invalidateQueries({ queryKey: ["invitations", "event", ...event] });
  queryClient.invalidateQueries({ queryKey: ["dashboard"] });

  if (quota) {
    queryClient.invalidateQueries({ queryKey: membershipKeys.myUsage });
    queryClient.invalidateQueries({ queryKey: membershipKeys.mySubscription });
  }
}
