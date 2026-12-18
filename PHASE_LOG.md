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
**Status:** 5A (tests and security hardening) code complete on `phase-5-production` (2026-12-17), branched from `phase-4-content-legal`; not pushed, merged or deployed. 5B, 5C and 5D complete (see below).
**5B (workers, schedules, health) code complete 2026-12-17; not pushed.** 5C and 5D not started.
**5C (deploy kit, backups, Sentry, runbooks) code complete 2026-12-17; not pushed.** 5D not started.

Decided 2026-12-17: `pip-audit`/`npm audit` allowed, patch and minor upgrades only; throwaway `postgres:16` in Docker on port 55432 for the Postgres run (never the local 5432); selfie search stays synchronous (monitor it under load, launch checklist); refresh-rotation grace window kept in the database (`BlacklistedToken.blacklisted_at`, 30 s), not Redis; backups will be encrypted (age or gpg, key off the VPS) to a private bucket; anonymize warns and needs explicit confirmation for an active paid plan and never refunds; `CSRF_TRUSTED_ORIGINS` must include the frontend domain; `/api/health/ready/` cached about 30 s, `HEALTH_CHECK_STORAGE` off by default, uptime monitor uses `/api/health/`; seed prices stay marked as placeholders; launch checklist: Hostinger plan with at least 4 GB RAM (8 GB recommended) for the face worker.

Done (5A):
- **Tests (+217):** auth over HTTP (`users/test_auth_api.py`, 53: register, OTP expiry/attempts/lockout/cooldown, login and cookie flags, refresh rotation and grace, logout, change/reset password, Origin check); cross-tenant matrix (`common/test_idor.py`, 10: every owner-scoped route against another organizer, an anonymous caller and a photographer; **fails if a new route is not listed**); photographers (24, was 0); gallery API (14); webhook edge cases (18); public RSVP/scan/selfie/download/review throttles incl. IP-header spoofing (12); events API (18, was 3) and dashboard; web-security settings and no-DEBUG-leak (21); Postgres-only race tests (7); anonymize (24); face tasks (16).
- **Security:** cookie-authenticated writes need an allowed `Origin`/`Referer` (403 otherwise; Bearer and the webhook are exempt); refresh tokens rotate, the old one is blacklisted, and a second tab may reuse it for `REFRESH_REUSE_GRACE_SECONDS` (30) for an access token only; logout, password change/reset and account deletion revoke with **no** grace (blacklist timestamp set to 1970); startup refuses SameSite=None, wildcard or localhost-only `DJANGO_ALLOWED_HOSTS`, and non-https `CSRF_TRUSTED_ORIGINS`/`CORS_ALLOWED_ORIGINS` when DEBUG is off; HSTS defaults to one year (subdomains off, no preload); production CORS is empty by default; tests prove 404/500 leak nothing and the browsable API is off.
- **DPDP erasure:** `users/anonymize.py`, `manage.py anonymize_user <id> [--apply] [--ack-paid-subscription]` (dry run by default) and `POST /api/auth/delete-account/` (password, `confirm`; 409 with plan details for an active paid plan until `acknowledge_paid_subscription`). Payment, TopupPurchase and Subscription rows stay linked to an anonymous shell user; events, guests, files, templates, notifications, OTPs and photographer grants are removed; no refund. Frontend: "Delete my account" in Account settings; Privacy page names Sentry and explains deletion and retained payment records (`LAWYER:` marked).
- **Face scan:** `gallery.scan_pending_faces` Celery task (single flight, loops until empty, re-checks once); web code only calls `request_scan()` (enqueue); the in-process thread remains only when no broker is configured (`FACE_SCAN_IN_CELERY`, default on when `REDIS_URL` or `CELERY_BROKER_URL` is set). Beat sweep every 15 minutes.
- **CI:** `.github/workflows/ci.yml` (SQLite job, Postgres 16 service job that also migrates an empty DB and reverses/re-applies `invitations.0009`, frontend checks, report-only dependency audit). Not run on GitHub (nothing pushed).
- **Dependencies:** Django 6.1.4, DRF 3.18.2, `npm audit fix` (non-breaking); `docs/12_DEPENDENCY_AUDIT.md`.

Migrations: `users.0007_user_anonymized_at` (additive, nullable).

Checks: 793 backend tests OK on SQLite (4 Postgres-only skipped) and 793 OK on Postgres 16; was 576. `check` clean, no migration drift. `tsc -b --noEmit` clean, lint 0 errors / 2 existing warnings, `vite build` OK (scratch dir). On Postgres: migration `invitations.0009` applies, reverses and re-applies; the event-limit and send-quota races hold under real row locks. Run locally with `config.settings_pg_test` (needs `TEST_PG_*`).

Env (new): `REFRESH_REUSE_GRACE_SECONDS` (30), `SECURE_HSTS_SECONDS` (default now 31536000), `SECURE_HSTS_INCLUDE_SUBDOMAINS` (False), `FACE_SCAN_IN_CELERY`. CI only: `TEST_PG_HOST/PORT/USER/PASSWORD/NAME`.

Deploy notes: set `CSRF_TRUSTED_ORIGINS` to include the frontend domain **before** deploying (cookie writes from that origin return 403 otherwise; the origin of `FRONTEND_URL` is also accepted). Check `DJANGO_ALLOWED_HOSTS` is not localhost-only and trusted origins are https, or startup refuses. Existing sessions keep working; after the first refresh each browser gets a rotated refresh cookie. Run `pip install -r requirements.txt` (the local venv still has Django 6.1.2 / DRF 3.18.0).

**5B (2026-12-17):**
- **Pillow 13.0.0** in its own commit (`2d4f6a6`, revert it alone to fall back; then pin the latest 12.x patch). Suite passes on it; real uploads, face scan and selfie search are for the owner to test locally.
- **Face scan lease** replaces the long row lock: `gallery.GalleryMedia.face_scan_lease_until` (migration `gallery.0004`, additive, nullable). Claim = one UPDATE; scan runs with no lock and no transaction; result saved in a short transaction only if the lease is still ours (otherwise discarded). `FACE_SCAN_LEASE_SECONDS` (600). A crashed worker's photo is retried after the lease; a failed scan releases it at once.
- **Scheduled jobs** (Celery beat, `common/tasks.py`, single-flight, each a repeatable management command): reconcile_payments (10 min), expire_subscriptions (hourly), close_stale_voice_calls (hourly), purge_face_data (daily), flushexpiredtokens (daily), plus the existing reminders and face sweep. Guide: `docs/13_BACKGROUND_JOBS.md` (includes the cron fallback without Redis).
- **`sweep_orphan_files`**: dry run by default, `--apply` to delete; only upload folders, skips files under 24 h, refuses on an empty database, max 500 per run; scheduled weekly as a report only.
- **Redis**: cache and throttle counters on `REDIS_URL` (key prefix, 2 s timeouts); broker and result backend default to `REDIS_URL`; worker prefetch 1, children recycled after 200 tasks. The throttle **fails open** if the cache is down (logged), so a Redis outage does not take the API down.
- **`/api/health/ready/`**: database, cache, broker (when configured), storage only with `HEALTH_CHECK_STORAGE`; remembered 30 s; no error text in the body. `/api/health/` stays the uptime-monitor URL.
- **Privacy**: reviews are kept after account deletion (`LAWYER:` marked).
- Tests: 793 -> 855 (+14 lease, +47 background/sweeper/health/settings, +1 production settings). 855 OK on SQLite (4 Postgres-only skipped; project venv and clean scratch venv on Django 6.1.4 / Pillow 13), 855 OK on Postgres 16 (0 skipped); no migration drift; frontend tsc/lint/build OK.
- New env names: `FACE_SCAN_LEASE_SECONDS`, `HEALTH_READY_CACHE_SECONDS`, `HEALTH_CHECK_STORAGE`.
- Not verified: a real Redis, worker and beat (tests run tasks directly; the cache-down paths are mocked); `/api/health/ready/` broker check against a live broker; GitHub Actions; the Privacy and delete-account UI in a browser. The orphan sweeper was tested on local file storage only, not on an S3/R2 bucket (`listdir` and `get_modified_time` are standard storage calls, but check the dry run on R2 before `--apply`).

**5C (2026-12-17):**
- **`seed_defaults`** (`common/seed_defaults`): ADMIN from `ADMIN_MOBILE/EMAIL/NAME/PASSWORD` env, plans, top-up packs. Idempotent; never changes or deletes what exists; refuses to touch a non-admin account or a weak password; never prints the password. **All prices are placeholders**: paid plans and packs are created **inactive**, only Free is active; the command prints a placeholder warning.
- **Sentry**: backend (`config/observability.py`, `SENTRY_DSN/ENVIRONMENT/RELEASE/TRACES_SAMPLE_RATE`, sentry-sdk 2.x) and frontend (`src/lib/errorReporting.ts` + `scrubEvent.ts`, `VITE_SENTRY_*`, `@sentry/browser`, lazy chunk, removed from the bundle when no DSN at build). Off when the DSN is empty; https only. Sends no bodies, cookies, headers, URLs, users, local variables, source lines or breadcrumbs, and scrubs emails, phones, JWTs and long tokens from messages. (sentry-sdk 3.x was tried and rejected: different option names.)
- **Heartbeat**: `common.ping_heartbeat` every 5 min via beat -> worker, requests `HEARTBEAT_URL` (https, never logged); off when empty.
- **Backups** (`common/backups.py`, commands `backup_database`, `prune_backups`, `restore_database`): `pg_dump` piped straight into `gpg` (public key only on the VPS; private key off the VPS, optional passphrase file), uploaded with a sha256 file to a **private** bucket (`BACKUP_S3_*`; refuses the media bucket) or `BACKUP_LOCAL_DIR`; retention 7 daily / 4 weekly / 6 monthly; optional `BACKUP_PING_URL`. Restore verifies the checksum, refuses the live database and a non-empty one, and needs the private key. **Tested restore** with real `pg_dump`/`pg_restore`/`gpg` on Postgres 16 into a second database (same rows), plus: server keyring cannot decrypt, wrong key cannot, tampered or checksum-less file refused, empty dump not uploaded, passphrase-protected key. The real-Postgres test found a bug (restore had no database password): fixed.
- **Deploy kit** (`deploy/`, templates only, `app.example.com` placeholders): systemd units (web, worker with `MemoryMax=2G`, beat, backup service + daily timer), nginx (one host: static site + `/api` to gunicorn, rate limits, headers, admin path), env template (names only), logrotate, sudoers fragment, scripts `build-release.sh`, `deploy.sh` (unpack, own venv, check, backup, migrate, collectstatic, seed, atomic symlink switch, restart, smoke test, **automatic rollback**), `rollback.sh`, `manage.sh`, `selftest.sh` (20 checks on stub releases), CI job `deploy-kit` (shellcheck + selftest). Checked: shellcheck clean, `nginx -t` OK in a container (dummy certificate), `visudo -cf` OK, `systemd-analyze verify` only complains about paths that do not exist here.
- **Docs**: `docs/14_HOSTINGER_VPS_GUIDE.md` (Ubuntu, nginx, certbot, ufw, systemd, release-dir deploy, rollback, backups and restore drill, Razorpay live checklist; no webhook IP allow-list by decision), `docs/15_MONITORING_CHECKLIST.md` (uptime, heartbeat, backup ping, Sentry, logs), `docs/16_MIGRATION_RUNBOOK.md` (Supabase/Render/Pages -> VPS/R2 with freeze window, go/no-go and rollback).
- Tests: 855 -> 929 (+17 seed, +19 Sentry/heartbeat, +35 backups, +3 real-Postgres backup). 929 OK on SQLite (7 skipped: the Postgres-only ones) and 929 OK on Postgres 16 (0 skipped), clean venv with Django 6.1.4 / Pillow 13 / sentry-sdk 2.78; no migration drift; frontend tsc/lint (same 2 warnings)/build OK. **The project venv needs `pip install -r requirements.txt` (sentry-sdk): without it 2 Sentry tests error.** No frontend test runner exists: `scrubEvent.ts` was checked with a throwaway Node script, not a committed test.
- New env names: `SENTRY_*`, `HEARTBEAT_URL`, `BACKUP_*` (incl. `BACKUP_GNUPGHOME`, `BACKUP_GPG_PASSPHRASE_FILE`), `ADMIN_*`, frontend `VITE_SENTRY_*`; deploy-only `LAVERNA_HOST`. No migrations in 5C.
- Not verified: anything on a real Hostinger VPS (certbot, ufw, systemd start, the nginx include paths on a real box); R2 uploads (S3 store tested with a mocked client, folder store for real); Sentry delivery to a real project; heartbeat to a real monitor; Razorpay live mode and the webhook IP list (the list is not in the repo on purpose); the migration runbook was never rehearsed; the frontend Sentry path was not run in a browser; GitHub Actions has not run (the new `deploy-kit` job and the `postgresql-client` step included). The media bucket is not backed up by `backup_database`.

**5D (2026-12-17):**
- **R2 versioning checked** in Cloudflare's docs: `PutBucketVersioning`/`GetBucketVersioning` are "Not Implemented" on the S3 compatibility page and no versioning feature is listed. So media gets a **nightly additive copy** to a second private bucket: `deploy/systemd/laverna-media-sync.{service,timer}`, `deploy/env/rclone-media.env.example`, `rclone copy --ignore-existing` (never deletes or overwrites), docs/14 section 8, monitoring row in docs/15. `systemd-analyze verify` passes; **rclone is not installed here, so the copy and restore were never run**.
- **No Razorpay webhook IP allow-list** (owner decision): removed from docs/14 and docs/16; the signature is the protection.
- **docs/17_LAUNCH_CHECKLIST.md**: sizing (>= 4 GB, 8 GB recommended), Pillow 13 test slot, real prices + activate plans/packs after `seed_defaults`, Razorpay live steps, `CSRF_TRUSTED_ORIGINS`, HSTS raise, restore and media drills, selfie-latency watch, go/no-go, and the **first 48 hours** list (Sentry, heartbeat, payments reconcile, webhook deliveries, backup run, disk, CSP Report-Only warnings).
- **Final audit** `audit/08_FINAL_AUDIT.md` (git-ignored): overall 5.5 -> 7.3 (backend 8, frontend 7, security 8, tests 7, deployment 7, content/legal 7); lists what remains. Entry bundle grew to 722 kB (228 gz) from 434 kB; not investigated.
- Tests: 929 OK on SQLite (7 skipped) and 929 OK on Postgres 16 (0 skipped), same as 5C; no migration drift; tsc clean, lint 0 errors / same 2 warnings, build OK. No code changed in 5D besides deploy templates and docs.
- Not verified: everything listed under 5C, plus the media copy.

Not verified / not done:
- **Pillow** was upgraded to 13.0.0 in 5B (see above). `tar`/`glob`/`minimatch` remain via `@capacitor/cli` (out of scope).
- GitHub Actions has not run. Redis/Celery worker not exercised for real (eager mode in tests); (the face-scan row lock was replaced by a lease in 5B).
- Not tested in a browser: the delete-account dialog and the Origin check through the real Cloudflare Pages proxy (the proxy forwards `Origin`; confirm on the first deploy).
- Reviews carry only a display name and are not linked to an account, so account deletion cannot remove them (the Privacy page says to email us).
- Selfie search stays synchronous: watch its latency under load (launch checklist).

## Load test (branch `chore/load-test`, from `phase-5-production`)
**Status:** kit and laptop baseline complete (2026-12-17); not pushed.

Done: `loadtest/` kit with k6 (`grafana/k6:2.4.0` in Docker). It has a safety guard (allow-list plus `LOADTEST_CONFIRM` for remote hosts; refuses production and test-hosting domains, live/real provider config and ports 5432/5433/6379; prints names only) and settings that never read `backend/.env`. SMS is mocked, Postgres 16 (55432) and Redis (56379) are throwaway containers that are removed afterwards, test data is tagged and cleaned up. Also: seed, scenarios a–e, ramp mode, resource sampler, after-run checks, a check of every delete path, and the report generator. Report: `docs/18_LOAD_TEST_REPORT.md`.

Checks: backend 933 OK, 7 skipped (930 before; +3 `common/test_loadtest_isolation.py`, which proves the project settings never load the SMS mock); 24 guard tests OK; `run.sh` shellcheck clean.

Found (not fixed, waiting for approval):
- **B1 (blocker):** concurrent selfies crash gthread web workers. dlib is called without a lock; 70 SIGSEGV/SIGABRT with `--threads 2`, 0 with `--threads 1`.
- **B2:** selfie search starves ordinary pages.
- **B3–B5:** the upload, send and per-IP guest throttles refuse normal use. Proposed fix through env values only.
- **B6:** several delete paths leave files. The fix goes on its own branch `fix/delete-file-cleanup` (approved, not started).
- **B7:** login takes about 0.4 s of CPU (PBKDF2, by design).

Recommended: separate selfie gunicorn pool plus a lock, a selfie concurrency cap, VPS 8 GB / 4 vCPU.

Not verified: real faces (no fixtures supplied), nginx, R2, VPS numbers (laptop only). The staging re-run commands are in the report, section 9.

## Selfie hardening (branch `fix/selfie-hardening`, from `phase-5-production`)
**Status:** complete (2026-12-17); not pushed. Fixes load-test findings B1, B8 and R1–R3 (docs/18, on branch `chore/load-test`, not merged here).

Done:
- **B1:** a process-wide `threading.Lock` (`qr_codes/services.py`, `_DLIB_LOCK`) around every `face_recognition` call in selfie search (`face_locations`, the upsampled retry, `face_encodings`). Decoding and matching stay outside the lock.
- **B8:** `get_face_scan_summary()["available"]` uses `face_library_installed()`, which runs `find_spec` for `face_recognition`, `face_recognition_models` and `dlib` without importing them. `video_scan_available()` (upload path, summary) uses `find_spec("cv2")`. Real imports stay in the scan, the selfie and the `scan_faces` command.
- **R1–R3 deploy kit:**
  - `deploy/systemd/laverna-selfie.service`: 2 workers, 1 thread, `--timeout 60 --max-requests 500`, `MemoryMax=1536M`, socket `/run/laverna-selfie/gunicorn.sock` (its own RuntimeDirectory), same user/group/umask and same env file as laverna-web.
  - nginx sends only `POST /api/qr/<token>/selfie/` to it, with `limit_conn` 5 on a constant key and a JSON 503 plus `Retry-After: 30` above that. Proxy headers were split into the snippet `laverna-proxy-headers.conf`.
  - `deploy.sh`/`rollback.sh` restart four units and smoke-test both sockets; sudoers updated.
  - Docs: docs/14 (install order, selfie-pool section, RAM budget, troubleshooting) and docs/17 (sizing, staging selfie re-run, memory watch with 8 MB photos).

Checks:
- Backend 941 OK on SQLite (7 skipped) and 941 OK on Postgres 16 (throwaway container on 55432, 0 skipped). Before: 930; +3 lock tests, +8 status/upload no-import tests.
- Frontend unchanged: tsc clean, lint 0 errors with the same 2 warnings, build OK.
- Deploy kit: shellcheck clean (container) and `selftest.sh` 29/29 (was 20). `nginx -t` OK with a dummy certificate. In an nginx container with fake 2-second backends: 8 concurrent POSTs gave 5 × 200 from the selfie pool and 3 × JSON 503 with `Retry-After` and the security headers; GET on the same path and other `/api` paths went to the main pool; a forged `X-Forwarded-For` was overwritten. `systemd-analyze verify` complains only about the missing `/srv` path; `visudo -cf` OK.

Not verified:
- Real dlib under real concurrency: the lock test uses a fake library.
- nginx `limit_conn` and the two pools on the VPS with real gunicorn.
- The selfie cap of 5 (a laptop estimate) and `MemoryMax` with real 8 MB camera photos.
- The background scan thread (only when Celery is not used) can still run dlib beside a selfie in one web process; the lock covers the selfie path only.
- The scan page shows its own fixed 503 text, not nginx's JSON message.
- When merged with `chore/load-test`, both branches add a section here (expect a trivial conflict).

## Delete file cleanup (branch `fix/delete-file-cleanup`, from `phase-5-production`)
**Status:** complete (2026-12-17); not pushed. Fixes load-test finding B6 (docs/18, on branch `chore/load-test`, not merged here). Independent of `fix/selfie-hardening`.

Done:
- **Guest delete** (`guests.services.delete_guest`): the guest's invitation card images and PDFs are removed after the commit (`common/file_cleanup.py`).
- **Admin-panel template delete**: preview and background images are removed after the commit. A template that is in use is still refused with 409 and keeps its files.
- **Admin-panel user delete**: the user's events go first, through `events.services.delete_event`, then the user, so their own template on their own invitations no longer blocks the delete. It is refused **before anything is deleted**, with a correct message, when the user has:
  - a `Payment` or a `TopupPurchase` row (the rows that PROTECT the user today): "payment records…", 409 `in_use`;
  - an own template used on another organizer's invitation: 409 `template_in_use` (new code).
  
  Subscriptions (free or paid) are not a block and cascade with the user, as before (owner decision; an earlier commit on this branch had a paid-subscription block, removed in a later commit). Any other PROTECT names the records in the message.
- **Django `/admin/`**: delete is off (no delete button or page, no bulk "delete selected") for Event, User, Guest, GalleryMedia and InvitationTemplate, through `common/admin_mixins.NoDeleteAdminMixin`. The list page shows a note pointing to the admin panel. Editing, inlines and the other actions are unchanged.

Checks: backend 948 OK on SQLite (7 skipped) and 948 OK on Postgres 16 (throwaway container on 55432, removed; 0 skipped). Before: 930; +18 in `common/test_delete_paths.py`, which uses real files in a temporary local `MEDIA_ROOT`. With the fixes stashed, those tests failed (checked before the subscription block was removed). No migrations, no new dependencies, frontend untouched.

Not verified:
- On an S3/R2 bucket (the storage API calls are the same ones used by event delete).
- In a browser: the admin panel's new 409 messages and the Django admin note.
- Deleting an `Invitation` row in Django `/admin/` still leaves its card files (not in B6's list, so left as is).
- Guests have no admin-panel delete, so staff can now only delete a guest from the organizer's page.

## Load-test re-run (branch `chore/load-test-rerun`, from `origin/main` 7782e3d)
**Status:** complete (2026-12-18); not pushed. Report: `docs/19_LOAD_TEST_RERUN.md` (docs/18 unchanged). No application code changed.

Runs (laptop, one run each, generated selfies with no real faces; throttles through env: upload 200/min, send 120/min, guest_public 300/min, anon 600/min, selfie 20/min, selfie_hour 120/hour):
- A `20261217-232055`: all scenarios, `--workers 3 --threads 2`. **Its upload and ramp are invalid** (the disk filled: 128 × Errno 28); replaced by A2 `20261218-001449` (same flags).
- B `20261218-004334`: selfie pool (2×1, `MemoryMax=1536M`) behind nginx rendered from `deploy/nginx/laverna.conf`, with camera-sized selfies (7.8–7.9 MiB, 1 and 3 files).

Results vs docs/18:
- **B1:** 0 SIGSEGV/SIGABRT with 3×2 (was 46 + 24); 0 dropped connections (was 377). Selfie p95 still fails without the pool (10.9 s / 16.0 s) and the probe p95 is 12.5 s.
- **B2:** with the pool + nginx, probe p95 32 ms (was 9.62 s); admitted selfie p95 7.2 s / 6.5 s; 3,630 busy 503s, all JSON with `Retry-After: 30`, all from `limit_conn`. 82 % of selfie requests at 10→20 concurrent got "busy" (pool about 0.8 selfies/s on this laptop).
- Selfie pool memory peak 894 MB of 1,536 MB with 8 MB selfies; 6 of 6 answered (p95 12 s).
- **B3:** upload 500/500 (was 152). **B4:** double bulk send 500/500 (was 150), 0 duplicates, quota = sent. **B5:** shared-IP RSVP 0 % refused (was 28 %), selfie 0 of 10 (was 9 of 16).
- **B6:** 8 of 8 app/admin-panel delete paths leave 0 files. The 6 Django `/admin/` cases are closed (`has_delete_permission` False even for a superuser); `check_file_cleanup.py` calls `delete_model` directly and still reports them.
- RSVP, login/dashboard and the ramp (about 174 req/s) are unchanged within noise.

Kit changes: `LOADTEST_SELFIE_POOL=1` mode (selfie gunicorn + nginx container, busy-503 accounting, `--local-ips`, pool cgroup memory), `nginx/render_conf.py` + `test_nginx_conf.py`, `seed.py --big-selfies`, `docker rm -f -v`, refusal below 5 GB free (`LOADTEST_MIN_FREE_GB`), free space and machine load logged at start and end.

Checks: kit tests 37 OK; `run.sh` shellcheck clean; backend 962 OK (7 skipped) on SQLite with `config.test_settings`.

Not verified: real faces (fixtures empty), the VPS, nginx with unix sockets/TLS and real client IPs (per-IP `limit_req` never triggered), the system-level `MemoryMax`, real 8 MB phone photos, larger shared-IP crowds, variance across runs.

## Staging prep (branch `fix/staging-prep`, from `origin/main` 1b3b0d7)
**Status:** complete (2026-12-18); not pushed.

- `deploy/env/laverna.env.example`: the six rates from docs/19 are active lines: `THROTTLE_UPLOAD=200/min`, `THROTTLE_SEND=120/min`, `THROTTLE_GUEST_PUBLIC=300/min`, `THROTTLE_ANON=600/min`, `THROTTLE_SELFIE=20/min`, `THROTTLE_SELFIE_HOUR=120/hour`, marked "laptop only, re-check on staging". Names match `config/settings.py` (lines 365, 378–384); all six parse with `common.throttling.parse_rate` (line 134). A rate that does not parse turns that limit off with only a log warning (noted in docs/14). Backend defaults and `backend/.env.example` unchanged.
- docs/14 describes the six values where the env file is set up; docs/17 section C has a new item: values set, then a test from one shared IP.
- `ScanEvent.tsx`: a 503 whose `errors.selfie` contains "busy" (nginx's selfie cap) shows "Photo search is busy right now. Please try again in a minute."; any other 503 keeps "temporarily unavailable". Text only. docs/14 updated to match.

Checks: `tsc -b --noEmit` OK; `npm run lint` exit 0 (2 warnings, both already there, in other files); `vite build` OK into a scratch dir; deploy-kit shellcheck (`-x -S warning`, container) clean; `selftest.sh` 29/29. Backend not touched, suite not run.

Not verified: no frontend unit test (the project has no frontend test runner); the busy text in a browser through nginx.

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
- ~~Deleting a single guest, or deleting through Django's `/admin/`, leaves files in storage.~~ Fixed on `fix/delete-file-cleanup` (B6).
- ~~From reading the code (not tested): an organizer whose custom template was used in an invitation cannot be deleted (`Invitation.template` is PROTECT).~~ Confirmed by the load test, fixed on `fix/delete-file-cleanup` (B6).
- `build_invitation_image_link` docstring says email does not use it, but the email HTML does.
- The old local DB password is still in git history: rotate it.

Noticed during Phase 2, not fixed:
- M3: an upgrade still discards the remaining paid days (no proration). A late payment for a *different* plan (e.g. from another tab) replaces the current plan.
- Phase 5: schedule `python manage.py reconcile_payments` every few minutes (idempotent, silent unless something changed).
- M7: no admin-portal screens for payments/subscriptions; a PAID topup with no active plan still needs a manual credit.
- M2 (plan limits read live) and M6 (free-plan quota reset) are untouched.
