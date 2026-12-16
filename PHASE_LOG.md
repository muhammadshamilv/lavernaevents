# Phase log

Every session must read `CLAUDE.md` and this file first. Update this file at the end of every phase.

## Phase 1: Foundation and data safety
**Status:** code complete on `phase-1-foundation` (2026-12-16); not pushed, merged or deployed.

Done: existing work committed (decline reasons + inbox, report adjustments, DLT / `?t=` links); `wa_link` TextField; random invitation card names + `randomize_invitation_card_names` (dry run by default, not yet run on real data); photo metadata stripping; file cleanup on event/user delete; payment FKs PROTECT; production startup guards; env examples; DB password replaced in tracked files; `.python-version`; `build.sh` no longer migrates; `docs/11_DEPLOYMENT_NOTES.md`.

Checks: 327 backend tests OK (was 299), `check` clean, no migration drift, `tsc` and `vite build` OK, lint 0 errors / 2 existing warnings.

Not verified: anything on real Postgres, S3/R2 or the hosting dashboards.

## Phase 2: Cashfree to Razorpay
**Status:** not started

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
