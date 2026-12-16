# CLAUDE.md: LavernaEvents project rules

**Every session: read this file and `PHASE_LOG.md` before doing anything else.**

## 1. Project overview

LavernaEvents is an event-management SaaS for India. Organizers create events, import guests, send invitation cards (SMS, WhatsApp hand-off, email, voice), collect RSVPs, view reports, buy plans, and share event photos (QR + selfie face search).

**Stack**
- Backend: Django 6 + DRF + Celery, in `backend/` (apps: `users`, `events`, `guests`, `invitations`, `notifications`, `responses`, `memberships`, `payments`, `gallery`, `photographers`, `qr_codes`, `reviews`, `dashboard`, `admin_panel`, `common`; settings in `backend/config/`).
- Frontend: React 19 + TypeScript + Vite, in `frontend/` (`src/api`, `src/queries`, `src/types`, `src/pages`, `src/components`). Cloudflare Pages `/api` proxy function: `frontend/functions/api/[[path]].ts`.
- Other folders: `docs/` (setup guides), `audit/` (local audit reports, git-ignored), `test-files/` (local only, git-ignored).

**Git remotes (real names)**

| Remote name | URL | What deploys from it |
|---|---|---|
| `origin` | `github.com/mohamedswafvanp/lavernaevents` | Render deploys the backend from the **`backend-dev`** branch |
| `myfork` | `github.com/muhammadshamilv/lavernaevents` | Cloudflare Pages deploys the frontend |

Pushing `origin/backend-dev` triggers a Render deploy.

**Scope: WEB ONLY until launch.** Do not touch the Android/Capacitor work (`capacitor.config.ts`, any `android/` folder, Capacitor packages).

## 2. Target stack (decided)

| Area | Target | Notes |
|---|---|---|
| SMS / OTP / voice | **Fast2SMS** with Jio DLT, header **`LAVERN`**, DLT templates | **Plivo and Twilio are to be removed.** |
| Payments | **Razorpay** on web | Replaces Cashfree. |
| Email | **Brevo** | |
| Media | S3-compatible bucket | Supabase Storage now, Cloudflare R2 later. |
| Database | Postgres | Supabase now, Hostinger VPS later. |
| Frontend hosting | Cloudflare Pages | With the `/api` proxy function. |

**Hosting is temporary.** Render, Supabase and Cloudflare Pages are test hosts only. After all 5 phases, everything moves to a Hostinger VPS (gunicorn + nginx + Postgres + Redis + Celery), with Cloudflare R2 for media storage and backups. So: no new Render-specific or Supabase-specific code or config; keep everything provider-neutral; storage code must work with any S3-compatible bucket (R2) and with local storage, through Django's storage API.

## 3. Safety rules (never break)

- **Secrets:** never print, repeat, log or commit secrets. Show values as `***`. Keys live only in `backend/.env` (git-ignored), Render environment and Cloudflare Pages variables. If a key is needed, give the exact variable name and where to set it. Never put real keys in code, tests, docs or `.env.example`.
- **No real side effects:** never run tests or commands against the real database. Always run backend tests with
  `python manage.py test --settings=config.test_settings`.
  Never send real SMS, email, calls or payments: use mocks and sandbox/test keys only.
- **Destructive commands:** never run `rm -rf`. Never edit or delete `venv/`, `node_modules/`, `.git/`, `dist/`. Never use `git push --force`, `git reset --hard`, or rewrite history.
- **Behaviour:** do not change working behaviour or design unless the current phase says so. UI work means "make it perfect, don't break the flow".
- **Truthfulness:** if something is unverified, say so. Never claim a test passed without running it.

## 4. Workflow rules for every phase

a. **Plan first.** Read the code and give a written plan: files to change, new migrations, env variables needed, risks, test plan. **Stop and wait for approval. Make no edits until the user says "approved".**
b. **Backend first, then frontend.** Small steps; run the tests after each step:
   - Backend: `python manage.py test --settings=config.test_settings` (from `backend/`).
   - Frontend (from `frontend/`): `npx tsc -b --noEmit`, `npm run lint`, `npm run build`.
c. Add or update tests for everything you change.
d. **End-of-phase report:** what changed, test results (exact counts), anything not verified, env variables the user must set, and the deploy order.
e. Update `PHASE_LOG.md` at the end of every phase.

## 5. Git rules

- Work on a branch named `phase-<N>-<short-name>`, created from the current `backend-dev` (say so first if the base should be different).
- You may commit on that branch yourself: clear conventional messages (`feat:`, `fix:`, `chore:`, `test:`, `docs:`), small logical commits. A migration and the model change it belongs to go in the **same** commit.
- Never commit `.env` files, `audit/`, database files (`*.sqlite3`), media, or `test-files/`. Run `git status` before each commit.
- **Pushing:** ask before every push, and say exactly what will be pushed and what it will deploy. Never push to or merge into `backend-dev` or `main` without the user's explicit "push" or "merge". Because pushing `backend-dev` triggers a Render deploy, always state the migration and deploy order first (frontend first, or together, when the backend needs the new frontend).

## 6. Coding conventions

- Follow the existing style in each app: business logic in `services.py`, HTTP in `views.py`, validation/shape in `serializers.py`.
- Keep the API response envelope:
  - success: `{"success": true, "message": "...", "data": ...}` (paginated lists add `"pagination": {...}`, see `common/pagination.py`);
  - error: `{"success": false, "message": "...", "errors": {...}}` (see `common/exceptions.py`).
- Migrations are additive only (no destructive drops/renames without a phase that says so).
- Tests live next to the app (`<app>/tests.py` or `<app>/test_<topic>.py`).

## 7. Phase map

| Phase | Name | Content |
|---|---|---|
| 1 | Foundation and data safety | |
| 2 | Cashfree → Razorpay | |
| 3 | Messaging | OTP on DLT, Fast2SMS voice, remove Plivo/Twilio, reminders, idempotency |
| 4 | Frontend, content and legal | |
| 5 | Production readiness | Tests, workers, Redis, Sentry, backups, final audit, launch checklist |

Item details: `audit/07_ACTION_PLAN.md` and the notes in `audit/work/` (W1–W7). Note that the audit predates the stack decisions above (it still assumes Cashfree and Plivo); the target stack in section 2 wins.
