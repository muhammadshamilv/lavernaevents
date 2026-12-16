# Phase log

Every session must read `CLAUDE.md` and this file first. Update this file at the end of every phase.

## Phase 1: Foundation and data safety
**Status:** code complete on `phase-1-foundation` (2026-12-16); not pushed, merged or deployed.

Done: existing work committed (decline reasons + inbox, report adjustments, DLT / `?t=` links); `wa_link` TextField; random invitation card names + `randomize_invitation_card_names` (dry run by default, not yet run on real data); photo metadata stripping; file cleanup on event/user delete; payment FKs PROTECT; production startup guards; env examples; DB password replaced in tracked files; `.python-version`; `build.sh` no longer migrates; `docs/11_DEPLOYMENT_NOTES.md`.

Checks: 327 backend tests OK (was 299), `check` clean, no migration drift, `tsc` and `vite build` OK, lint 0 errors / 2 existing warnings.

Not verified: anything on real Postgres, S3/R2 or the hosting dashboards.

## Phase 2: Cashfree to Razorpay
**Status:** code complete on `phase-2-razorpay` (2026-12-16), branched from `phase-1-foundation`; not pushed, merged or deployed. Phase 1 must be merged/deployed first (or together).

Done: Razorpay Orders API via `razorpay==2.0.1` (amount in paise on the server, mode from the key prefix, only the key id reaches the browser); `POST /api/payments/verify/` (SDK signature check, then re-fetch and settle); webhook on the same path (raw-body HMAC with `RAZORPAY_WEBHOOK_SECRET`; `payment.captured`/`order.paid` settle, `payment.failed` only records the reason); provider-neutral columns `provider_order_id`/`provider_payment_id` + `provider` + `last_failure_reason` (old rows = `CASHFREE` history); H1 (FAILED can become PAID; status re-checks CREATED and FAILED < 7 days; `gateway_state`); `manage.py reconcile_payments`; M1 (one open order per plan/pack, reused; same-plan settle extends and keeps usage); M5 throttles; L1; production guard for the three RAZORPAY variables; frontend Standard Checkout, reachable `/payment/cancelled`, "nothing was charged" only when `gateway_state` is `unpaid`; Cashfree removed everywhere (code, settings, env names, package, texts).

Checks: 386 backend tests OK (was 327; payments 91, was 39), `check` clean, no migration drift; `tsc` OK, lint 0 errors / 2 existing warnings, `vite build` OK (scratch dir).

Not verified: anything against Razorpay itself (test keys), Postgres row locking under concurrency, the webhook 5 s deadline with inline re-fetch.

**Unverified: `capture_options` on create-order** (`payment.capture=automatic`, `automatic_expiry_period=12`, `manual_expiry_period=7200`, `refund_speed=normal`, from Razorpay's capture-settings docs). If Razorpay rejects them in test mode, remove `"payment": CAPTURE_SETTINGS` from `_create_gateway_order` in `backend/payments/services.py` (one line) and turn on auto-capture in the Razorpay Dashboard (Account & Settings → Payment capture).

## Phase 3: Messaging (OTP DLT, Fast2SMS voice, remove Plivo/Twilio, reminders, idempotency)
**Status:** code complete on `phase-3-messaging` (2026-12-16), backend and frontend, branched from `phase-2-razorpay` (stacked: Phases 1 and 2 must merge/deploy first or together); not pushed, merged or deployed.

Decided 2026-12-16: voice **V1** (switched off; Fast2SMS has no text-to-speech, only one pre-approved recording for every number, and no voice OTP); F5 **option A** now; `flash` dropped; RSVP closes 1 day after the event.

Done (backend): OTP SMS only on the DLT route (`FAST2SMS_OTP_TEMPLATE_ID`, code as the only variable; `q`/`otp` routes, `FAST2SMS_OTP_ROUTE`, `SMS_PROVIDER` removed; startup guard only when `sms` is in `OTP_DELIVERY` and DEBUG is off); shared helper `notifications/fast2sms.py`; invitation SMS `q` route only with DEBUG; voice refused with `voice_unavailable` (quota/pool data kept); Plivo and Twilio removed everywhere (code, webhooks/URLs, settings, env names, packages, docs); `manage.py close_stale_voice_calls`; per-guest+channel send lock (`cache.add`, 90 s) plus a 60 s database "recently sent" check on single, bulk, retry and reminders; throttles for retry (`send`) and preview/PDF (`render`, `THROTTLE_RENDER`); F22 render failure recorded; F-06 RSVP window (`RSVP_CLOSE_DAYS_AFTER_EVENT`) and no sends after the event date; F-07 explicit empty reason clears; guest opt-out (`Guest.contact_opt_out_at`, `POST /api/respond/<token>/opt-out/`, all sends skip); reminder task: provider call outside the transaction (F2), per-guest error isolation (F3), F5-A (resend the existing invitation), past events / opt-outs / voice skipped (F6), index `inv_sends_reminder_idx` (F9), atomic upserts (F14); F12 ids-only email log; F16 inbox order; F17 `dlt_time`.

Done (frontend): Voice Call shown but disabled ("Voice call invitations are not available") in the Guests channel picker and the template upload dialog, and mentioned in the reminder schedule note (which now names the right channel); RSVP page: small "Don't contact me again" link with Undo, a "this event has already taken place" closed state, and "Decline without a reason" sends an explicit empty reason; guest cards show "Opted out of contact" (not selectable, no WhatsApp send, no Remind); bulk results highlight "Asked not to be contacted." with a count; Privacy page names Brevo and Fast2SMS only; types for `contact_opt_out_at`, `contact_opted_out` and the opt-out call.

Migrations: `guests.0007_guest_contact_opt_out` (add nullable field), `invitations.0008_invitation_send_reminder_index` (add index, not CONCURRENTLY: brief lock on `invitation_sends`), `notifications.0006_provider_help_text`, `memberships.0009_provider_help_text` (help text only).

Checks: 488 backend tests OK (was 386), `check` clean, no migration drift; `tsc -b --noEmit` OK, lint 0 errors / 2 existing warnings, `vite build` OK (scratch dir). No frontend tests exist; the UI was not clicked through in a browser.

Not verified: anything against Fast2SMS itself. **The Fast2SMS DLT payload (POST JSON without `flash`, `message` = DLT Manager Message ID) is unverified against the live API; the user will test one real SMS.** The send lock holds across workers only with `REDIS_URL`; without Redis the 60 s database check is the cross-worker backstop (two requests in the same instant can both pass it). Row locking on Postgres not exercised (SQLite tests).

Deploy order: backend and frontend together, or backend first (the backend works with the old frontend: voice gives a clear error; the new frontend needs the opt-out endpoint and fields). After deploy: run `python manage.py close_stale_voice_calls` once (idempotent; `--dry-run` first). Delete env names `FAST2SMS_OTP_ROUTE`, `SMS_PROVIDER`, `PLIVO_*`, `TWILIO_*`, `VOICE_CALL_*` on Render.

**For Phase 4 (recorded on request):**
- **MUST-DO before launch: F5 option B**: one active template per event (ActiveFilledTemplate OneToOne(organizer) → ForeignKey + unique (organizer, event), additive migration; ~6 call sites; Templates and Guests pages pass the event). Until then a manual send for a second event still needs reselecting the template (reminders are covered by option A).
- Remove voice-call claims from the marketing pages, FAQ and Pricing; decide how plan voice limits are shown (data kept, channel off).
- (Done in Phase 3: voice option disabled in the send UI; Plivo removed from the Privacy page. Still Phase 4: the rest of the Privacy page, and voice wording on Billing/Dashboard/report/admin pool screens.)

Noticed during Phase 3, not fixed:
- Old voice `InvitationSend` rows were written as SENT at call placement; history is left as is (reports may over-count past voice sends).
- `_send_otp_console` prints mobile and email, but only in console mode, which is ignored when DEBUG is off.
- Reminder schedule endpoints and template upload/fill still have no API tests (W2 list); `EventInvitationListView` N+1 (F18), PDF Malayalam font (F19), F20/F21 untouched.

## Phase 4: Frontend, content and legal
**Status:** not started

## Phase 5: Production readiness (tests, workers, Redis, Sentry, backups, final audit, launch checklist)
**Status:** not started

## Decisions and notes

Decided 2026-12-16:
- **Hosting is temporary.** Render, Supabase and Cloudflare Pages are test hosts. After all 5 phases: Hostinger VPS (gunicorn, nginx, Postgres, Redis, Celery) with Cloudflare R2 for media and backups. No new Render- or Supabase-specific code or config; storage must work with any S3-compatible bucket and with local storage.
- **Startup guard:** with `DEBUG=False`, startup passes if `PROXY_SHARED_SECRET` is set **or** `TRUSTED_PROXY_COUNT` is explicitly set in the environment (the VPS has no Pages proxy). A storage bucket is still required.
- **Render is on the free plan:** do not rely on a pre-deploy command (whether it is paid-only is unverified). Start command: `python manage.py migrate --no-input && gunicorn config.wsgi:application --workers 2 --threads 2 --timeout 60`; `migrate` comes out of `build.sh`.
- **Payments PROTECT:** a user who ever opened checkout can only be suspended, never hard-deleted. A DPDP-style "delete my account" needs an anonymize-account feature (plan for Phase 4/5; not now).
- **Existing photos with GPS are not fixed** (all current data is test data). Only new uploads get stripped.

Noticed during Phase 1, not fixed:
- Videos keep their location metadata (needs ffmpeg `-map_metadata -1 -c copy` in a worker; Phase 5).
- Event covers, profile images and template images keep their EXIF.
- Deleting a single guest, or deleting through Django's `/admin/`, leaves files in storage.
- From reading the code (not tested): an organizer whose custom template was used in an invitation cannot be deleted (`Invitation.template` is PROTECT).
- `build_invitation_image_link` docstring says email does not use it, but the email HTML does.
- The old local DB password is still in git history: rotate it.

Noticed during Phase 2, not fixed:
- M3: an upgrade still discards the remaining paid days (no proration). A late payment for a *different* plan (e.g. from another tab) replaces the current plan.
- Phase 5: schedule `python manage.py reconcile_payments` every few minutes (idempotent, silent unless something changed).
- M7: no admin-portal screens for payments/subscriptions; a PAID topup with no active plan still needs a manual credit.
- M2 (plan limits read live) and M6 (free-plan quota reset) are untouched.
