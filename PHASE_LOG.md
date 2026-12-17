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
**Status:** 4A (backend) code complete on `phase-4-content-legal` (2026-12-17), branched from `phase-3-messaging` (stacked: Phases 1–3 merge/deploy first or together); 4B (frontend) and 4C (content/legal/SEO) code complete (2026-12-17). Not pushed, merged or deployed.

Decided 2026-12-17: voice top-ups blocked and voice rows hidden; face-data retention 90 days (`FACE_DATA_RETENTION_DAYS`); consent wording for the selfie page approved (after the in-memory fix below); "Courts at Kochi" stays, flagged for a lawyer; GST sentence kept only if nothing adds tax at checkout.

Done (4A backend):
- **F5-B**: one active template per event. `ActiveFilledTemplate.organizer` OneToOne → ForeignKey (`related_name="active_templates"`; the old reverse accessor was unused) + `UniqueConstraint(organizer, event)`. `GET/DELETE /invitation-templates/active/` and `active/preview/` take `?event=<id>` (without it: the most recent row, as before); new `GET /invitation-templates/active/list/`. Sends, bulk and reminders pick the event's row; `active_template_wrong_event` is no longer raised.
- **QR / face search**: organizer GET and switch-OFF work without a plan (`plan_includes_qr` in GET); switch-on and PNG/PDF still need it. Public scan, selfie and download answer 404 when the event is CANCELLED or the plan lacks `qr_code_enabled`. Selfie needs `consent=true` (400, `errors.consent`), answers 410 (`errors.event`) after the retention window, 413 above `MAX_SELFIE_REQUEST_BYTES`; scan landing returns `face_search_open`. Library loaded through `gallery.face_scan._load_library` (SystemExit → 503).
- **Selfies never touch disk**: found that Django spooled uploads over 5 MB (`FILE_UPLOAD_MAX_MEMORY_SIZE`) to a temp file; the selfie endpoint now uses a memory-only upload handler (`qr_codes/uploads.py`). No storage, DB or log write ever held the selfie.
- **Retention**: `manage.py purge_face_data [--days N] [--dry-run]` (batched, idempotent, photos kept); closed events are not rescanned; face-scan summary has `retention_closed`; organizer "scan again" answers 410. Events without a date are never closed (`event_date` is required today anyway).
- Small fixes: CSV `csv.Error` → 400 `invalid_csv` (F-08); plan resolved once per CSV/contact import (F-04); category choices scoped to the event, no foreign category name echoed (F-05); event description ≤ 5000 / address ≤ 1000 (F-13, serializer only); export adds `decline_reason` (escaped) and `responded_at`; per-IP review cap 3/hour (L4); organizer lock in the legacy `get_or_create_invitation` (L6, no callers); admin templates expose `channel` + `body_text` (voice refused); login returns `_user_payload` with `profile_image` (F7); voice top-up checkout refused (409 `voice_unavailable`) and voice packs left out of the organizer list.

Migrations: `invitations.0009_active_template_per_event` (AlterField OneToOne→FK + AddConstraint; brief lock on `active_filled_templates`; reversible only while each organizer has ≤ 1 row).

Checks: 575 backend tests OK (was 488), `check` clean, no migration drift.

Env (backend): `FACE_DATA_RETENTION_DAYS` (default 90).

Notes:
- **The per-IP review cap and the global hourly cap live in the cache: they hold across workers only with Redis (`REDIS_URL`).** Without it each worker counts on its own.
- Deploy backend and frontend **together** for 4A+4B: the new backend refuses selfies without `consent=true`, which the current frontend does not send.
- After deploy: `python manage.py purge_face_data --dry-run`, then without `--dry-run`; Phase 5 schedules it (daily is enough).
- Not handled: a voice top-up order opened before this deploy and paid afterwards is still credited (manual refund); no such orders are expected (test data only).
- Not verified: the migration on Postgres; row locks (SQLite in tests); the memory-only handler under gunicorn (same Django code path, tested with the test client).

Done (4B frontend):
- Per-event invitation template on the Templates and Guests pages (event picker, `?event=`).
- QR page without a QR plan offers only the off switch; face search shows the "closed" state.
- Scan page: consent notice and checkbox, selfie re-encoded to JPEG (max 1600px, EXIF dropped), messages for 404/410/413/503 and closed search.
- Logged-out hint only when the server says so; cleared end time is sent with a cover upload; 5000/1000 length caps with counters (server counts CRLF as one character).
- Report, dashboard and usage refresh after sends and guest changes (`queries/invalidate.ts`).
- Link tokens checked and encoded; failed downloads show the server message; load failures no longer look like empty/no access; dashboard lists upcoming events first; `VITE_DEFAULT_COUNTRY_CODE`.
- Voice usage rows, limits and topup packs hidden; report and dashboard show a voice row only where old history exists.
- Unused pages, hooks, API functions and image assets deleted.

Checks after 4B: 576 backend tests OK, no migration drift; `tsc -b --noEmit` clean; lint 0 errors (2 warnings that were there before); `vite build` OK. There are no frontend tests, and the screens were not clicked through in a browser; selfie re-encoding is untested in real browsers.

Env (frontend): `VITE_DEFAULT_COUNTRY_CODE` (optional, default 91; keep equal to `DEFAULT_COUNTRY_CODE`).

Left over: the admin template form has no `channel` / `body_text` fields yet; voice wording remains on marketing/legal pages (4C) and admin screens.

Done (4C content, legal, SEO):
- Marketing is truthful: "QR guest passes" and check-in claims became "Event QR code" wording; voice claims removed from Home, Features, FAQ, Pricing, Terms, Refunds and the admin screens (plan form, top-up packs, channel pools); the "Our team" section is hidden (empty list, no placeholder people); "secure event photo storage" replaced by "each plan lists its photo storage".
- Privacy now states: face data is deleted 90 days after the event (`VITE_FACE_DATA_RETENTION_DAYS`) and this applies to face data only, photos and videos stay until the organizer deletes them; the selfie is processed in memory and not stored; guest opt-out button; children's photos; processors for the target stack (Razorpay, Fast2SMS, Brevo, Cloudflare R2/CDN, Hostinger) with Supabase, Render and Cloudflare Pages in one `TEMPORARY_HOSTS` list in `Privacy.tsx` (delete it at launch).
- "Who we are" (Terms, Privacy, Contact, Footer) and the Grievance Officer section stay hidden until `VITE_LEGAL_NAME`/`VITE_LEGAL_ADDRESS` and `VITE_GRIEVANCE_NAME`/`VITE_GRIEVANCE_EMAIL` are set. "Last updated" is `siteConfig.legal.updated` (17 December 2026), one place for all three pages.
- Invitation fonts are self-hosted from `frontend/public/fonts` (the same TTFs the server uses; variable fonts cover all weights used) with the OFL licence files; no request to Google Fonts remains.
- SEO: `VITE_SITE_ORIGIN` (default `https://lavernaevents.com`) drives canonical, og:url, og:image, robots.txt and sitemap.xml (generated at build by a Vite plugin in `vite.config.ts`; the hand-written files were removed); `/respond` and `/scan` get noindex (meta + `X-Robots-Tag`); JSON-LD kept.
- Security headers: `frontend/public/_headers` and an nginx snippet in `docs/11_DEPLOYMENT_NOTES.md` section 5 (CSP Report-Only, `X-Frame-Options: DENY` enforced, HSTS, Referrer-Policy, Permissions-Policy `camera=(self)`).

FLAGGED FOR THE LAWYER (marked `LAWYER:` in the code): the face-data clauses and consent wording; the children's photos clause (DPDP Act s.9); the 30-day grievance response in `Privacy.tsx`; "Courts at Kochi, Kerala" in `Terms.tsx`; the whole Privacy page.
FLAGGED FOR THE CA (marked `CA:` in `Terms.tsx`): "The amount shown at checkout is the full amount you pay." Kept because the backend adds no tax on top of the plan price at checkout (searched `payments/`: no tax or GST code); confirm GST treatment and whether the invoice/receipt needs it.

Values to supply (names only, frontend): `VITE_LEGAL_NAME`, `VITE_LEGAL_ADDRESS`, `VITE_GRIEVANCE_NAME`, `VITE_GRIEVANCE_EMAIL`, `VITE_SITE_ORIGIN`, `VITE_FACE_DATA_RETENTION_DAYS` (only if the backend value is not 90), `VITE_CONTACT_*`, `VITE_SOCIAL_*`; plus real team members in `teamData.ts` if you want that section.

Not done / not verified: lazy-loading recharts and WebP logos (optional, skipped); the CSP has not been checked in a browser against a real payment (Report-Only); the Privacy list of processors describes the target stack, so it is ahead of today's test hosting until launch; font files are plain TTF (large; WOFF2 conversion needs a tool not installed here); voice wording is still in the organizer send screens (disabled option with a message, by the Phase 3 decision), the template upload dialog and `lib/channels.ts`.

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
