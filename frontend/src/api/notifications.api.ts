import { apiClient } from "./client";
import type { ApiResponse, PaginatedResponse, PaginationMeta } from "@/types/api.types";
import type {
  BulkSendBatchResult,
  BulkSendPayload,
  MarkNotificationsReadPayload,
  MarkNotificationsReadResult,
  NotificationLog,
  OrganizerNotification,
  SendActiveTemplatePayload,
} from "@/types/notification.types";

export async function sendInvitation(
  eventId: number,
  payload: SendActiveTemplatePayload
): Promise<NotificationLog> {
  const { data } = await apiClient.post<ApiResponse<NotificationLog>>(
    `/events/${eventId}/send-invitation/`,
    payload
  );

  return data.data;
}

/** Sends ONE batch of a bulk Email / SMS / Voice Call send. */
export async function sendBulkInvitationBatch(
  eventId: number,
  payload: BulkSendPayload
): Promise<BulkSendBatchResult> {
  const { data } = await apiClient.post<ApiResponse<BulkSendBatchResult>>(
    `/events/${eventId}/send-invitations/bulk/`,
    payload
  );

  return data.data;
}

export async function markWhatsAppSent(logId: number): Promise<NotificationLog> {
  const { data } = await apiClient.post<ApiResponse<NotificationLog>>(
    `/notification-logs/${logId}/mark-whatsapp-sent/`
  );

  return data.data;
}

export async function retryNotification(logId: number): Promise<NotificationLog> {
  const { data } = await apiClient.post<ApiResponse<NotificationLog>>(
    `/notification-logs/${logId}/retry/`
  );

  return data.data;
}

export interface NotificationLogsPage {
  logs: NotificationLog[];
  pagination: PaginationMeta;
}

export async function getEventNotificationLogs(
  eventId: number,
  page = 1
): Promise<NotificationLogsPage> {
  const { data } = await apiClient.get<PaginatedResponse<NotificationLog>>(
    `/events/${eventId}/notification-logs/`,
    { params: { page } }
  );

  return { logs: data.data, pagination: data.pagination };
}

// --------------------------------------------------
// Reminders (Phase 22)
// --------------------------------------------------

export async function sendReminder(
  eventId: number,
  payload: SendActiveTemplatePayload
): Promise<NotificationLog> {
  const { data } = await apiClient.post<ApiResponse<NotificationLog>>(
    `/events/${eventId}/send-reminder/`,
    payload
  );

  return data.data;
}

export async function sendPendingWhatsAppReminder(pendingId: number): Promise<NotificationLog> {
  const { data } = await apiClient.post<ApiResponse<NotificationLog>>(
    `/pending-whatsapp-reminders/${pendingId}/send/`
  );

  return data.data;
}

// --------------------------------------------------
// Organizer Notifications page (guest decline reasons)
// --------------------------------------------------

export interface OrganizerNotificationsPage {
  notifications: OrganizerNotification[];
  pagination: PaginationMeta;
}

export async function getOrganizerNotifications(
  page = 1,
  unreadOnly = false
): Promise<OrganizerNotificationsPage> {
  const { data } = await apiClient.get<PaginatedResponse<OrganizerNotification>>("/notifications/", {
    params: { page, ...(unreadOnly ? { unread: 1 } : {}) },
  });

  return { notifications: data.data, pagination: data.pagination };
}

/** One lightweight request for the unread badge. */
export async function getUnreadNotificationCount(): Promise<number> {
  const { data } = await apiClient.get<ApiResponse<{ count: number }>>("/notifications/unread-count/");

  return data.data.count;
}

export async function markNotificationsRead(
  payload: MarkNotificationsReadPayload
): Promise<MarkNotificationsReadResult> {
  const { data } = await apiClient.post<ApiResponse<MarkNotificationsReadResult>>(
    "/notifications/mark-read/",
    payload
  );

  return data.data;
}