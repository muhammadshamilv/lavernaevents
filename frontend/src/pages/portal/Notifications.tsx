import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { motion, useReducedMotion } from "framer-motion";
import { Bell, BellRing, CheckCheck, MessageSquareQuote, Users } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { PageHeader, PageNav } from "@/components/portal/PortalUI";
import {
  useMarkNotificationsReadMutation,
  useOrganizerNotifications,
  useUnreadNotificationCount,
} from "@/queries/useNotificationQueries";
import { formatRelativeTime, getInitials } from "@/lib/format";
import { getApiErrorMessage } from "@/lib/apiError";
import { toastStore } from "@/stores/toast.store";
import { cn } from "@/lib/utils";

type Filter = "all" | "unread";

const FILTERS: { value: Filter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "unread", label: "Unread" },
];

/**
 * The organizer's inbox. Today it carries one thing: the reason a guest
 * gives when they tell you they can't come. A new or edited reason shows
 * up unread; "Mark as read" clears the badge on the menu.
 */
export default function Notifications() {
  const reduceMotion = useReducedMotion();
  const [page, setPage] = useState(1);
  const [filter, setFilter] = useState<Filter>("all");

  const { data, isLoading, isError } = useOrganizerNotifications(page, filter === "unread");
  const { data: unreadCount = 0 } = useUnreadNotificationCount();
  const markRead = useMarkNotificationsReadMutation();

  const notifications = data?.notifications ?? [];
  const pagination = data?.pagination;

  // If the current page disappears (everything on it was just read while
  // viewing "Unread"), step back to the last page that still exists.
  useEffect(() => {
    if (pagination && pagination.total_pages > 0 && page > pagination.total_pages) {
      setPage(pagination.total_pages);
    }
  }, [pagination, page]);

  const changeFilter = (value: Filter) => {
    setFilter(value);
    setPage(1);
  };

  const handleMarkOne = (id: number) => {
    markRead.mutate(
      { ids: [id] },
      {
        onError: (error) =>
          toastStore.show(getApiErrorMessage(error, "Couldn't mark this as read."), "error"),
      }
    );
  };

  const handleMarkAll = () => {
    markRead.mutate(
      { all: true },
      {
        onSuccess: () => toastStore.show("All caught up."),
        onError: (error) =>
          toastStore.show(getApiErrorMessage(error, "Couldn't mark these as read."), "error"),
      }
    );
  };

  const variables = markRead.isPending ? markRead.variables : undefined;
  const pendingId = variables && "ids" in variables ? variables.ids[0] : null;
  const markingAll = !!variables && "all" in variables;

  return (
    <div className="mobile-safe-bottom px-4 py-6 sm:px-6 sm:py-10 lg:px-10">
      <div className="mx-auto max-w-3xl">
        <PageHeader
          eyebrow="Inbox"
          icon={Bell}
          title="Notifications"
          description="Reasons your guests share when they can't make it."
          actions={
            <Button
              size="sm"
              variant="outline"
              onClick={handleMarkAll}
              disabled={unreadCount === 0}
              isLoading={markingAll}
            >
              <CheckCheck className="h-3.5 w-3.5" />
              Mark all as read
            </Button>
          }
        />

        <div
          role="tablist"
          aria-label="Notification filter"
          className="mt-5 inline-grid grid-cols-2 gap-1 rounded-2xl bg-slate-100 p-1"
        >
          {FILTERS.map((item) => (
            <button
              key={item.value}
              type="button"
              role="tab"
              aria-selected={filter === item.value}
              onClick={() => changeFilter(item.value)}
              className={cn(
                "flex min-h-10 items-center justify-center gap-2 rounded-xl px-5 text-sm font-semibold transition-all",
                filter === item.value
                  ? "bg-white text-[var(--brand-pink)] shadow-sm"
                  : "text-slate-500 hover:text-[var(--brand-navy)]"
              )}
            >
              {item.label}
              {item.value === "unread" && unreadCount > 0 && (
                <span className="flex h-5 min-w-5 items-center justify-center rounded-full bg-[var(--brand-pink)] px-1.5 text-[11px] font-bold text-white">
                  {unreadCount > 99 ? "99+" : unreadCount}
                </span>
              )}
            </button>
          ))}
        </div>

        <div className="mt-5 space-y-3">
          {isError && (
            <p className="rounded-2xl bg-rose-50 px-4 py-3 text-center text-sm text-rose-600">
              Couldn't load your notifications right now. Please refresh the page.
            </p>
          )}

          {isLoading &&
            Array.from({ length: 3 }).map((_, index) => (
              <Card key={index} className="p-4 sm:p-5">
                <div className="flex items-center gap-3">
                  <Skeleton className="h-11 w-11 rounded-full" />
                  <div className="flex-1">
                    <Skeleton className="h-4 w-40" />
                    <Skeleton className="mt-2 h-3 w-28" />
                  </div>
                </div>
                <Skeleton className="mt-4 h-14 w-full rounded-2xl" />
              </Card>
            ))}

          {!isLoading && !isError && notifications.length === 0 && (
            <Card className="p-8 text-center sm:p-10">
              <span
                className="mx-auto flex h-16 w-16 items-center justify-center rounded-full text-[var(--brand-pink)]"
                style={{ background: "var(--gradient-brand-soft)" }}
              >
                <BellRing className="h-7 w-7" />
              </span>
              <p className="mt-4 font-semibold text-[var(--brand-navy)]">
                {filter === "unread" ? "You're all caught up" : "No notifications yet"}
              </p>
              <p className="mx-auto mt-2 max-w-sm text-sm text-slate-500">
                {filter === "unread"
                  ? "Nothing new to read. Switch to All to see earlier messages."
                  : "When a guest says they can't come and tells you why, their message will appear here."}
              </p>
            </Card>
          )}

          {!isLoading &&
            !isError &&
            notifications.map((item, index) => (
              <motion.div
                key={item.id}
                initial={reduceMotion ? false : { opacity: 0, y: 12 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ duration: 0.3, delay: Math.min(index, 6) * 0.04 }}
              >
                <Card
                  className={cn(
                    "relative p-4 transition-shadow hover:shadow-md sm:p-5",
                    !item.is_read && "ring-1 ring-[var(--brand-pink)]/25"
                  )}
                >
                  <div className="flex items-start gap-3">
                    <div className="relative shrink-0">
                      <div className="flex h-11 w-11 items-center justify-center rounded-full bg-[image:var(--gradient-brand)] text-sm font-semibold text-white shadow-md shadow-[var(--brand-pink)]/20">
                        {getInitials(item.guest_name)}
                      </div>
                      {!item.is_read && (
                        <span
                          className="absolute -right-0.5 -top-0.5 h-3 w-3 rounded-full border-2 border-white bg-[var(--brand-pink)]"
                          aria-label="Unread"
                        />
                      )}
                    </div>

                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                        <p className="min-w-0 truncate font-semibold text-[var(--brand-navy)]">
                          {item.guest_name}{" "}
                          <span className="font-normal text-slate-500">can't make it</span>
                        </p>
                        <time dateTime={item.updated_at} className="shrink-0 text-xs text-slate-400">
                          {formatRelativeTime(item.updated_at)}
                        </time>
                      </div>

                      <p className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-500">
                        <span className="min-w-0 truncate">{item.event_name}</span>
                        {item.guest_category && (
                          <span className="rounded-full bg-[var(--brand-navy)]/[0.06] px-2 py-0.5 text-[10px] font-semibold text-[var(--brand-navy)]/70">
                            {item.guest_category}
                          </span>
                        )}
                      </p>
                    </div>
                  </div>

                  <p className="mt-3 flex items-start gap-2 rounded-2xl bg-slate-50 px-4 py-3 text-sm leading-relaxed text-slate-700">
                    <MessageSquareQuote className="mt-0.5 h-4 w-4 shrink-0 text-[var(--brand-pink)]" />
                    <span className="min-w-0 whitespace-pre-line break-words">{item.message}</span>
                  </p>

                  <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                    <Link
                      to={`/portal/events/${item.event}/guests`}
                      className="inline-flex min-h-10 items-center gap-1.5 rounded-full px-1 text-sm font-semibold text-[var(--brand-pink)] underline-offset-4 hover:underline"
                    >
                      <Users className="h-3.5 w-3.5" />
                      View guests
                    </Link>

                    {!item.is_read && (
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => handleMarkOne(item.id)}
                        isLoading={pendingId === item.id}
                      >
                        <CheckCheck className="h-3.5 w-3.5" />
                        Mark as read
                      </Button>
                    )}
                  </div>
                </Card>
              </motion.div>
            ))}
        </div>

        {pagination && pagination.total_pages > 1 && (
          <PageNav
            className="mt-5"
            label={`Page ${pagination.current_page} of ${pagination.total_pages}`}
            onPrev={() => setPage((prev) => Math.max(1, prev - 1))}
            onNext={() => setPage((prev) => prev + 1)}
            canPrev={!!pagination.previous}
            canNext={!!pagination.next}
          />
        )}
      </div>
    </div>
  );
}