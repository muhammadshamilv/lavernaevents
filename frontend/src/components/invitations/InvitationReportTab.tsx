import { useState } from "react";
import { motion } from "framer-motion";
import {
  BarChart3,
  Download,
  ListChecks,
  Minus,
  Pencil,
  Plus,
  RotateCcw,
  Send,
  SlidersHorizontal,
  Users,
} from "lucide-react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Skeleton } from "@/components/ui/skeleton";
import {
  useInvitationReport,
  useResetReportAdjustmentsMutation,
  useSaveReportAdjustmentsMutation,
} from "@/queries/useInvitationQueries";
import { downloadInvitationReportPdf } from "@/api/invitations.api";
import { toastStore } from "@/stores/toast.store";
import { getApiErrorMessage } from "@/lib/apiError";
import { cn } from "@/lib/utils";
import { IconChip } from "@/components/portal/PortalUI";
import type {
  CategoryReportBreakdown,
  InvitationChannel,
  InvitationReport,
  RsvpSummary,
  SendSummary,
} from "@/types/invitation.types";

const CHANNEL_LABEL: Record<InvitationChannel, string> = {
  WHATSAPP: "WhatsApp",
  EMAIL: "Email",
  SMS: "SMS",
  VOICE_CALL: "Voice Call",
};

const RESPONSE_LABEL: Record<string, string> = {
  PENDING: "Pending",
  ACCEPTED: "Accepted",
  REJECTED: "Declined",
  MAYBE: "Maybe",
};

const RESPONSE_BADGE_CLASS: Record<string, string> = {
  PENDING: "bg-slate-100 text-slate-600",
  ACCEPTED: "badge-success",
  REJECTED: "bg-rose-100 text-rose-700",
  MAYBE: "badge-gold",
};

function SendSummaryTable({ summary }: { summary: SendSummary }) {
  return (
    <table className="w-full min-w-[300px] text-left text-sm">
      <thead>
        <tr className="border-b border-slate-100 text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
          <th className="py-2 pr-4">Channel</th>
          <th className="py-2 pr-4">Sent</th>
          <th className="py-2 pr-4">Failed</th>
          <th className="py-2">Reminders Sent</th>
        </tr>
      </thead>
      <tbody className="divide-y divide-slate-100">
        {(Object.keys(summary) as InvitationChannel[])
          // Voice is switched off: its row shows only where there is old history.
          .filter((channel) => channel !== "VOICE_CALL" || summary[channel].sent + summary[channel].failed > 0)
          .map((channel) => (
          <tr key={channel}>
            <td className="py-2.5 pr-4 font-medium text-[var(--brand-navy)]">
              {CHANNEL_LABEL[channel]}
            </td>
            <td className="py-2 pr-4 text-slate-600">{summary[channel].sent}</td>
            <td className="py-2 pr-4 text-slate-600">{summary[channel].failed}</td>
            <td className="py-2 text-slate-600">{summary[channel].reminders_sent}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function RsvpSummaryTable({ summary }: { summary: RsvpSummary }) {
  return (
    <table className="w-full min-w-[260px] text-left text-sm">
      <thead>
        <tr className="border-b border-slate-100 text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
          <th className="py-2 pr-4">Response</th>
          <th className="py-2 pr-4">Guests</th>
          <th className="py-2">Headcount</th>
        </tr>
      </thead>
      <tbody className="divide-y divide-slate-100">
        {(Object.keys(summary) as (keyof RsvpSummary)[]).map((responseStatus) => (
          <tr key={responseStatus}>
            <td className="py-2 pr-4">
              <span
                className={cn(
                  "inline-flex rounded-full px-2.5 py-1 text-xs font-semibold",
                  RESPONSE_BADGE_CLASS[responseStatus]
                )}
              >
                {RESPONSE_LABEL[responseStatus]}
              </span>
            </td>
            <td className="py-2 pr-4 text-slate-600">{summary[responseStatus].guests}</td>
            <td className="py-2 text-slate-600">{summary[responseStatus].headcount}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function signed(value: number): string {
  return value > 0 ? `+${value}` : String(value);
}

/** How far a category may be raised above its guest-list headcount. */
const MAX_EXTRA_PEOPLE = 1000;

const categoryKey = (category: CategoryReportBreakdown) => String(category.category_id ?? "none");

/**
 * "Expected headcount": the organizer can raise or lower the number of
 * people expected in any category (e.g. 10 more relatives may turn up).
 * The guest list is never edited - the change is saved as an adjustment on
 * top of the real figure, can be reset any time, and the PDF uses it.
 */
function HeadcountPlanner({ eventId, report }: { eventId: number; report: InvitationReport }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<Record<string, number>>({});
  const [confirmReset, setConfirmReset] = useState(false);
  const saveMutation = useSaveReportAdjustmentsMutation(eventId);
  const resetMutation = useResetReportAdjustmentsMutation(eventId);

  const rows = report.category_breakdown;

  if (rows.length === 0) return null;

  const startEditing = () => {
    setDraft(Object.fromEntries(rows.map((row) => [categoryKey(row), row.headcount_adjusted])));
    setEditing(true);
  };

  const finalFor = (row: CategoryReportBreakdown) => draft[categoryKey(row)] ?? row.headcount_adjusted;

  const setFinal = (row: CategoryReportBreakdown, value: number) => {
    const clamped = Math.max(0, Math.min(Number.isFinite(value) ? value : 0, row.headcount_actual + MAX_EXTRA_PEOPLE));
    setDraft((previous) => ({ ...previous, [categoryKey(row)]: clamped }));
  };

  const draftTotal = rows.reduce((sum, row) => sum + finalFor(row), 0);
  const isDirty = rows.some((row) => finalFor(row) !== row.headcount_adjusted);
  const shownTotal = editing ? draftTotal : report.total_expected_headcount_adjusted;
  const shownChange = shownTotal - report.total_expected_headcount;

  const handleSave = () => {
    saveMutation.mutate(
      {
        adjustments: rows.map((row) => ({
          category_id: row.category_id,
          delta: finalFor(row) - row.headcount_actual,
          note: row.adjustment_note,
        })),
      },
      {
        onSuccess: () => {
          setEditing(false);
          toastStore.show("Expected headcount updated.");
        },
        onError: (error) =>
          toastStore.show(getApiErrorMessage(error, "Couldn't save your changes."), "error"),
      }
    );
  };

  const handleReset = () => {
    resetMutation.mutate(undefined, {
      onSuccess: () => {
        setConfirmReset(false);
        setEditing(false);
        toastStore.show("Back to your guest list numbers.");
      },
      onError: (error) => {
        setConfirmReset(false);
        toastStore.show(getApiErrorMessage(error, "Couldn't reset the report."), "error");
      },
    });
  };

  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-3 p-4 sm:p-5">
        <div className="flex min-w-0 items-center gap-3">
          <IconChip icon={SlidersHorizontal} accent="gold" />
          <div className="min-w-0">
            <h3 className="font-semibold text-[var(--brand-navy)]">Expected headcount</h3>
            <p className="text-xs text-slate-500">
              More guests may come? Adjust any category. Your guest list stays untouched.
            </p>
          </div>
        </div>

        {!editing && (
          <Button size="sm" variant="outline" onClick={startEditing}>
            <Pencil className="h-3.5 w-3.5" />
            Adjust counts
          </Button>
        )}
      </div>

      <div
        className="mx-4 flex items-end justify-between gap-3 rounded-2xl px-4 py-3.5 sm:mx-5"
        style={{ background: "var(--gradient-brand-soft)" }}
      >
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.16em] text-slate-500">
            {editing ? "New total" : "People expected"}
          </p>
          <motion.p
            key={shownTotal}
            initial={{ opacity: 0.4, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.25 }}
            className="text-3xl font-bold leading-tight text-[var(--brand-navy)]"
            aria-live="polite"
          >
            {shownTotal}
          </motion.p>
        </div>
        <p className="pb-1 text-right text-xs text-slate-600">
          {report.total_expected_headcount} on your guest list
          {shownChange !== 0 && (
            <span
              className={cn(
                "ml-1.5 inline-flex rounded-full px-2 py-0.5 font-semibold",
                shownChange > 0 ? "bg-emerald-100 text-emerald-700" : "bg-rose-100 text-rose-700"
              )}
            >
              {signed(shownChange)}
            </span>
          )}
        </p>
      </div>

      <ul className="mt-2 divide-y divide-slate-100 px-4 pb-1 sm:px-5">
        {rows.map((row) => {
          const final = finalFor(row);
          const change = final - row.headcount_actual;
          const shownAdjustment = editing ? change : row.headcount_adjustment;

          return (
            <li key={categoryKey(row)} className="flex items-center gap-3 py-3">
              <span className="h-2 w-2 shrink-0 rounded-full bg-[var(--brand-pink)]" />
              <div className="min-w-0 flex-1">
                <p className="truncate text-sm font-medium text-[var(--brand-navy)]">
                  {row.category_name}
                </p>
                <p className="text-xs text-slate-400">
                  Guest list: {row.headcount_actual}
                  {shownAdjustment !== 0 && (
                    <span
                      className={cn(
                        "ml-1.5 font-semibold",
                        shownAdjustment > 0 ? "text-emerald-600" : "text-rose-600"
                      )}
                    >
                      {signed(shownAdjustment)}
                    </span>
                  )}
                </p>
              </div>

              {editing ? (
                <div className="flex shrink-0 items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setFinal(row, final - 1)}
                    disabled={final <= 0}
                    aria-label={`One fewer in ${row.category_name}`}
                    className="flex h-11 w-11 items-center justify-center rounded-full border border-slate-200 bg-white text-slate-500 transition-colors active:scale-95 enabled:hover:border-[var(--brand-pink)] enabled:hover:text-[var(--brand-pink)] disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    <Minus className="h-4 w-4" />
                  </button>
                  <input
                    type="text"
                    inputMode="numeric"
                    pattern="[0-9]*"
                    value={final}
                    onChange={(event) => setFinal(row, Number(event.target.value.replace(/\D/g, "").slice(0, 4)))}
                    onFocus={(event) => event.target.select()}
                    aria-label={`Expected people in ${row.category_name}`}
                    className="h-11 w-16 rounded-2xl border border-slate-200 bg-white text-center text-base font-bold text-[var(--brand-navy)] focus:border-[var(--brand-pink)] focus:outline-none focus:ring-2 focus:ring-[var(--brand-pink)]/30"
                  />
                  <button
                    type="button"
                    onClick={() => setFinal(row, final + 1)}
                    aria-label={`One more in ${row.category_name}`}
                    className="flex h-11 w-11 items-center justify-center rounded-full border border-slate-200 bg-white text-slate-500 transition-colors active:scale-95 hover:border-[var(--brand-pink)] hover:text-[var(--brand-pink)]"
                  >
                    <Plus className="h-4 w-4" />
                  </button>
                </div>
              ) : (
                <span className="w-12 shrink-0 text-right text-lg font-bold text-[var(--brand-navy)]">
                  {row.headcount_adjusted}
                </span>
              )}
            </li>
          );
        })}
      </ul>

      {editing && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 bg-slate-50/60 p-4 sm:px-5">
          {report.has_adjustments ? (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setConfirmReset(true)}
              disabled={saveMutation.isPending}
            >
              <RotateCcw className="h-3.5 w-3.5" />
              Reset to guest list
            </Button>
          ) : (
            <span />
          )}

          <div className="flex items-center gap-2">
            <Button
              size="sm"
              variant="outline"
              onClick={() => setEditing(false)}
              disabled={saveMutation.isPending}
            >
              Cancel
            </Button>
            <Button size="sm" onClick={handleSave} isLoading={saveMutation.isPending} disabled={!isDirty}>
              Save changes
            </Button>
          </div>
        </div>
      )}

      {!editing && report.has_adjustments && (
        <p className="px-4 pb-4 pt-1 text-xs text-slate-400 sm:px-5">
          Includes your manual changes. The PDF report uses these numbers too.
        </p>
      )}

      <ConfirmDialog
        open={confirmReset}
        title="Reset to your guest list?"
        description="Every manual change will be removed and the report goes back to the real guest list numbers. Your guests are not affected."
        confirmLabel="Reset"
        destructive
        isLoading={resetMutation.isPending}
        onConfirm={handleReset}
        onCancel={() => setConfirmReset(false)}
      />
    </Card>
  );
}

function CategoryCard({ category }: { category: CategoryReportBreakdown }) {
  return (
    <Card className="p-4 sm:p-5">
      <h3 className="flex items-center gap-2 font-semibold text-[var(--brand-navy)]">
        <span className="h-2 w-2 shrink-0 rounded-full bg-[var(--brand-pink)]" />
        <span className="min-w-0 truncate">{category.category_name}</span>
      </h3>
      <div className="mt-3 grid gap-4 sm:grid-cols-2">
        <div className="min-w-0 rounded-2xl bg-slate-50/70 p-3">
          <p className="text-[11px] font-semibold uppercase tracking-[0.16em] text-slate-400">
            Sends
          </p>
          <div className="mt-2 overflow-x-auto">
            <SendSummaryTable summary={category.send_summary} />
          </div>
        </div>
        <div className="min-w-0 rounded-2xl bg-slate-50/70 p-3">
          <p className="text-[11px] font-semibold uppercase tracking-[0.16em] text-slate-400">
            RSVPs
          </p>
          <div className="mt-2 overflow-x-auto">
            <RsvpSummaryTable summary={category.rsvp_summary} />
          </div>
        </div>
      </div>
      <p className="mt-3 flex flex-wrap items-center gap-x-2 text-xs text-slate-500">
        <span>
          Expected headcount{" "}
          <span className="font-semibold text-[var(--brand-navy)]">{category.headcount_adjusted}</span>
        </span>
        {category.headcount_adjustment !== 0 && (
          <span className="text-slate-400">
            (guest list {category.headcount_actual}, adjusted {signed(category.headcount_adjustment)})
          </span>
        )}
      </p>
    </Card>
  );
}

export default function InvitationReportTab({ eventId }: { eventId: number }) {
  const { data: report, isLoading, isError } = useInvitationReport(eventId);
  const [downloading, setDownloading] = useState(false);

  const handleDownloadPdf = async () => {
    setDownloading(true);
    try {
      const objectUrl = await downloadInvitationReportPdf(eventId);
      const link = document.createElement("a");
      link.href = objectUrl;
      link.download = `${report?.event_name ?? "event"}-invitation-report.pdf`;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      // Revoking straight away can cancel the download in Safari / some
      // mobile browsers; give the browser a moment to start it.
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 10_000);
    } catch (error) {
      toastStore.show(getApiErrorMessage(error, "Couldn't download the report."), "error");
    } finally {
      setDownloading(false);
    }
  };

  if (isLoading) {
    return (
      <div className="mt-6 space-y-3">
        {Array.from({ length: 3 }).map((_, index) => (
          <Card key={index} className="p-4">
            <Skeleton className="h-4 w-40" />
            <Skeleton className="mt-2 h-3 w-24" />
          </Card>
        ))}
      </div>
    );
  }

  if (isError || !report) {
    return (
      <p className="mt-6 rounded-2xl bg-rose-50 px-4 py-3 text-center text-sm text-rose-600">
        Couldn't load the report right now. Please refresh the page.
      </p>
    );
  }

  return (
    <div className="mt-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2 rounded-full bg-white px-3.5 py-2 text-sm text-slate-600 shadow-sm ring-1 ring-slate-200">
          <Users className="h-4 w-4 text-[var(--brand-pink)]" />
          {report.total_guests} guest{report.total_guests === 1 ? "" : "s"} &middot; expected
          headcount {report.total_expected_headcount_adjusted}
          {report.has_adjustments && <span className="text-xs text-slate-400">(adjusted)</span>}
        </div>
        <Button size="sm" variant="outline" onClick={handleDownloadPdf} isLoading={downloading}>
          <Download className="h-3.5 w-3.5" />
          Download PDF
        </Button>
      </div>

      <HeadcountPlanner eventId={eventId} report={report} />

      <Card className="p-4 sm:p-5">
        <div className="flex items-center gap-3">
          <IconChip icon={Send} accent="pink" />
          <h3 className="font-semibold text-[var(--brand-navy)]">Send Summary</h3>
        </div>
        <div className="mt-4 overflow-x-auto">
          <SendSummaryTable summary={report.send_summary} />
        </div>
      </Card>

      <Card className="p-4 sm:p-5">
        <div className="flex items-center gap-3">
          <IconChip icon={BarChart3} accent="green" />
          <h3 className="font-semibold text-[var(--brand-navy)]">RSVP Summary</h3>
        </div>
        <div className="mt-4 overflow-x-auto">
          <RsvpSummaryTable summary={report.rsvp_summary} />
        </div>
      </Card>

      {report.category_breakdown.length > 0 && (
        <div className="space-y-3">
          <h3 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-slate-400">
            Breakdown by Category
          </h3>
          {report.category_breakdown.map((category) => (
            <CategoryCard key={category.category_id ?? "uncategorized"} category={category} />
          ))}
        </div>
      )}

      <Card className="overflow-hidden">
        <div className="flex items-center gap-3 border-b border-slate-100 p-4 sm:p-5">
          <IconChip icon={ListChecks} accent="navy" />
          <h3 className="font-semibold text-[var(--brand-navy)]">Guest Detail Log</h3>
        </div>

        {report.guest_details.length === 0 ? (
          <p className="p-6 text-center text-sm text-slate-500">
            No guests have been added to this event yet.
          </p>
        ) : (
          <>
            {/* Phones: one card per guest - a 6-column table is unreadable at 360px. */}
            <ul className="divide-y divide-slate-100 sm:hidden">
              {report.guest_details.map((row) => (
                <li key={row.guest_id} className="space-y-1.5 p-4">
                  <div className="flex items-start justify-between gap-3">
                    <p className="min-w-0 break-words font-medium text-[var(--brand-navy)]">
                      {row.guest_name}
                    </p>
                    <span
                      className={cn(
                        "inline-flex shrink-0 rounded-full px-2.5 py-1 text-xs font-semibold",
                        RESPONSE_BADGE_CLASS[row.response_status]
                      )}
                    >
                      {RESPONSE_LABEL[row.response_status]}
                    </span>
                  </div>
                  <p className="text-xs text-slate-500">
                    {row.category_name ?? "Uncategorized"} &middot; Invitation{" "}
                    {row.invitation_status.replace(/_/g, " ").toLowerCase()}
                  </p>
                  <p className="text-xs text-slate-500">
                    Channels:{" "}
                    {row.channels_used.length > 0
                      ? row.channels_used.map((c) => CHANNEL_LABEL[c]).join(", ")
                      : "-"}{" "}
                    &middot; Reminders: {row.reminders_sent}
                  </p>
                </li>
              ))}
            </ul>

            <div className="hidden overflow-x-auto sm:block">
              <table className="w-full min-w-[640px] text-left text-sm">
                <thead>
                  <tr className="border-b border-slate-100 text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
                    <th scope="col" className="px-4 py-3 sm:px-6">Guest</th>
                    <th scope="col" className="px-4 py-3 sm:px-6">Category</th>
                    <th scope="col" className="px-4 py-3 sm:px-6">Invitation</th>
                    <th scope="col" className="px-4 py-3 sm:px-6">Response</th>
                    <th scope="col" className="px-4 py-3 sm:px-6">Channels</th>
                    <th scope="col" className="px-4 py-3 sm:px-6">Reminders</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {report.guest_details.map((row) => (
                    <tr key={row.guest_id} className="[@media(hover:hover)]:hover:bg-slate-50">
                      <td className="px-4 py-3 font-medium text-[var(--brand-navy)] sm:px-6">
                        {row.guest_name}
                      </td>
                      <td className="px-4 py-3 text-slate-600 sm:px-6">
                        {row.category_name ?? "Uncategorized"}
                      </td>
                      <td className="px-4 py-3 text-slate-600 sm:px-6">
                        {row.invitation_status.replace(/_/g, " ")}
                      </td>
                      <td className="px-4 py-3 sm:px-6">
                        <span
                          className={cn(
                            "inline-flex rounded-full px-2.5 py-1 text-xs font-semibold",
                            RESPONSE_BADGE_CLASS[row.response_status]
                          )}
                        >
                          {RESPONSE_LABEL[row.response_status]}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-slate-600 sm:px-6">
                        {row.channels_used.length > 0
                          ? row.channels_used.map((c) => CHANNEL_LABEL[c]).join(", ")
                          : "-"}
                      </td>
                      <td className="px-4 py-3 text-slate-600 sm:px-6">{row.reminders_sent}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </Card>
    </div>
  );
}