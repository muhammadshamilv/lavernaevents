// Error reporting (Sentry). Does nothing unless VITE_SENTRY_DSN is set at
// build time, and then loads the SDK in a separate chunk after the app has
// started, so it never slows the first screen. See scrubEvent.ts for what is
// (not) sent.
import { scrubEvent } from "./scrubEvent";

export function initErrorReporting(): void {
  const dsn = (import.meta.env.VITE_SENTRY_DSN as string | undefined)?.trim();
  if (!dsn || !dsn.startsWith("https://")) return;

  void import("@sentry/browser")
    .then((Sentry) => {
      Sentry.init({
        dsn,
        environment: (import.meta.env.VITE_SENTRY_ENVIRONMENT as string | undefined) || "production",
        release: (import.meta.env.VITE_SENTRY_RELEASE as string | undefined) || undefined,
        dataCollection: { userInfo: false, cookies: false, httpHeaders: false, httpBodies: [], urlQueryParams: false },
        maxBreadcrumbs: 0,
        tracesSampleRate: 0,
        // Only uncaught errors and unhandled promise rejections.
        defaultIntegrations: false,
        integrations: [
          Sentry.globalHandlersIntegration(),
          Sentry.linkedErrorsIntegration(),
          Sentry.dedupeIntegration(),
        ],
        beforeSend: (event) => scrubEvent(event),
      });
    })
    .catch(() => {
      // Reporting is optional: never break the app because it could not load.
    });
}
