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
**Status:** not started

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
