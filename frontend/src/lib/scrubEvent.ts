// What may leave the browser in an error report. Kept free of imports so it
// can be checked on its own. Nothing personal is sent: no URL (guest links
// carry a secret token in the path), no headers or cookies, no user, no
// breadcrumbs, and no email, phone number or token inside an error message.

const EMAIL = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g;
const PHONE = /(?<![\w.])\+?\d(?:[\s-]?\d){9,14}(?![\w.])/g;
const JWT = /eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*/g;
const LONG_SECRET = /\b[A-Za-z0-9_-]{32,}\b/g;
// /respond/<token> and /scan/<token> in a message such as a failed fetch URL
const GUEST_LINK = /\/(respond|scan)\/[^\s/?#"')]+/gi;

export function scrubText(text: string): string {
  return text
    .replace(JWT, "[token]")
    .replace(GUEST_LINK, "/$1/[token]")
    .replace(EMAIL, "[email]")
    .replace(PHONE, "[phone]")
    .replace(LONG_SECRET, "[redacted]");
}

interface Frame {
  vars?: unknown;
  abs_path?: string;
  pre_context?: unknown;
  context_line?: unknown;
  post_context?: unknown;
}
interface ReportEvent {
  message?: string;
  request?: unknown;
  user?: unknown;
  breadcrumbs?: unknown;
  contexts?: Record<string, unknown>;
  extra?: Record<string, unknown>;
  transaction?: string;
  exception?: { values?: Array<{ value?: string; stacktrace?: { frames?: Frame[] } }> };
}

export function scrubEvent<T extends ReportEvent>(event: T): T {
  delete event.request;
  delete event.user;
  delete event.breadcrumbs;
  delete event.transaction;

  if (event.contexts) delete event.contexts.request;
  if (event.extra) event.extra = {};
  if (typeof event.message === "string") event.message = scrubText(event.message);

  for (const entry of event.exception?.values ?? []) {
    if (typeof entry.value === "string") entry.value = scrubText(entry.value);
    // File and line numbers are kept; the browser URL they come from can
    // hold a guest token, so only the file name part is.
    for (const frame of entry.stacktrace?.frames ?? []) {
      delete frame.vars;
      delete frame.pre_context;
      delete frame.context_line;
      delete frame.post_context;
      if (typeof frame.abs_path === "string") frame.abs_path = frame.abs_path.split(/[?#]/)[0];
    }
  }

  return event;
}
