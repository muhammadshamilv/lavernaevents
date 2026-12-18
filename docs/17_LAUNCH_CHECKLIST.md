# Launch checklist (web)

Written in Phase 5D. Target: Hostinger VPS (nginx, gunicorn, Postgres, Redis, Celery
worker and beat), Cloudflare R2 for media and backups. Tick each box only when **you
have seen it work**. Items marked **(not verified)** have never been run by anyone: the
code and templates exist, the real thing has not been tried.

Detail lives in: docs/14 (VPS and Razorpay), docs/15 (monitoring), docs/16 (migration),
docs/13 (jobs), docs/11 (headers, deployment notes).

## A. Before you order or size anything

- [ ] **VPS plan: 8 GB RAM and 4 vCPU recommended; 4 GB only as a fallback** (docs/14 section 0,
      from the load test docs/18 section 6): web pool 1.0 GB (3 × 320 MB), selfie pool 1.0 GB
      (2 × 500 MB, capped at 1536 MB), Celery worker capped at 2 GB, Postgres/Redis/nginx/OS 1.4 GB:
      5.4 GB, 6.2 GB with headroom. On 4 GB: one selfie worker, selfie cap 2, Celery concurrency 1.
- [ ] Domain bought; `app.example.com` replaced everywhere you copied a template.
- [ ] R2: **three** private buckets plus one public: `media` (public domain), `laverna-backups`
      (private, database dumps), `laverna-media-copy` (private, media copy). Separate API token per
      bucket, each with the least access it needs.

## B. Decisions and tests only you can do

- [ ] **Pillow 13.0.0 local test (you):** upload JPEG and PNG photos (and a video if you sell it), run a face scan,
      do a selfie search, check thumbnails. Result: ______ (date ____). If anything fails: revert
      commit `2d4f6a6` alone and pin the latest 12.x patch in `requirements.txt`.
- [ ] Project venv refreshed: `pip install -r backend/requirements.txt` (adds `sentry-sdk`).
- [ ] **Prices.** `seed_defaults` creates **placeholder** plans and packs, all paid ones
      **inactive**. After the seed: set the **real prices and limits** in the admin panel, then
      **activate** the plans and top-up packs you want to sell. Until you do, only Free exists.
- [ ] **Razorpay live** (docs/14 section 10): KYC done; live keys in `laverna.env`; new webhook
      secret; webhook URL and events set; one small real payment, check subscription ACTIVE,
      payment SUCCESS, webhook delivery 200; refund it. **No webhook IP allow-list**:
      the signature protects the endpoint (decision 2026-12-17; revisit only if you decide to).
      **(not verified: live mode and the `capture_options` from Phase 2 against Razorpay)**
- [ ] **DLT**: OTP template approved under header `LAVERN`; invitation and reminder templates;
      one real SMS of each kind sent by you. **(not verified: the Fast2SMS payload)**
- [ ] Lawyer reviews everything marked `LAWYER:` (Privacy page, face-data and children clauses,
      30-day grievance response, "Courts at Kochi", the reviews-kept and payment-records lines).
      CA confirms the `CA:` GST sentence in Terms.
- [ ] Fill the frontend values: `VITE_LEGAL_NAME`, `VITE_LEGAL_ADDRESS`, `VITE_GRIEVANCE_NAME`,
      `VITE_GRIEVANCE_EMAIL`, `VITE_SITE_ORIGIN`, `VITE_CONTACT_*`. Delete the `TEMPORARY_HOSTS`
      list in `Privacy.tsx` once Render, Supabase and Pages are gone.

## C. Server and configuration

- [ ] Follow docs/14 in order (ufw, ssh keys, fail2ban, packages, Postgres, Redis, app user).
- [ ] `laverna.env` has every name from `deploy/env/laverna.env.example` filled in, mode 600.
- [ ] **`CSRF_TRUSTED_ORIGINS` includes the frontend domain** (https). Without it, cookie
      writes from that origin return 403. Also check `DJANGO_ALLOWED_HOSTS` and `FRONTEND_URL`.
- [ ] `TRUSTED_PROXY_COUNT=1` with nginx in front (no Cloudflare proxy), or the real-IP setup in
      docs/14 section 9 if you turn the orange cloud on. Test: two different users are not
      throttled as one.
- [ ] `THROTTLE_*` values set in the server env file (see `laverna.env.example`), then a test
      from one shared IP.
- [ ] `OTP_DELIVERY` has no `console`; `DEBUG=False`; startup passes the guards.
- [ ] `HEALTH_CHECK_STORAGE` left off (the uptime monitor uses `/api/health/`).
- [ ] First deploy `deploy.sh --first`, then `seed_defaults` output read (it warns that prices are
      placeholders). Admin password rotated after first login.
- [ ] `certbot` certificate issued and renewal tested (`certbot renew --dry-run`). **(not verified)**
- [ ] **HSTS raise:** the app sends one year by default; nginx sends its own header. Start
      with a short value (`SECURE_HSTS_SECONDS=300`, nginx the same) on day one, then raise to
      31536000 after a week of clean HTTPS. Do not enable `includeSubDomains` or preload
      unless every subdomain is https-only.
- [ ] CSP is **Report-Only**. Pay once with Razorpay and upload a photo with the browser console
      open; fix any blocked source; only then consider enforcing it.

## D. Data safety

- [ ] **Database backup** timer enabled; first run checked (file and `.sha256` in the private bucket).
- [ ] **Restore drill done from a real backup** into a scratch database, rows compared, date: ______
      (docs/14 section 8). The private key is stored **off the VPS** (password manager plus an
      offline copy) and was used successfully in the drill.
- [ ] **Media copy** (R2 has **no object versioning**, checked 2026-12-17 in Cloudflare's docs):
      `laverna-media-sync.timer` enabled, first run completed, a deleted test photo restored from the
      copy bucket. **(not verified: rclone has never been run for this project)**
- [ ] Orphan sweep dry run on R2 looked right (`manage.py sweep_orphan_files`) before anyone uses `--apply`.
- [ ] Rollback rehearsed once: `rollback.sh` to the previous release and forward again. **(not verified)**

## E. Monitoring (docs/15)

- [ ] Uptime monitor on `/api/health/` (1 min) and `/api/health/ready/` (5 min, keyword "ready").
- [ ] Heartbeat (`HEARTBEAT_URL`), backup ping (`BACKUP_PING_URL`), media ping (`MEDIA_SYNC_PING_URL`):
      each alerts when silent. Stopping beat for 15 minutes triggered the alert.
- [ ] Sentry DSNs set for backend and frontend build; a test error arrives with nothing personal.
- [ ] Disk above 80 % and memory above 90 % alert exists.
- [ ] **Both gunicorn services run:** `systemctl is-active laverna-web laverna-selfie`; the
      selfie unit and its sudoers line were installed before the first four-unit deploy (docs/14 §6).
- [ ] **Staging selfie re-run** (docs/18 section 9, scenarios b, b2, b3) through nginx with the
      selfie pool: **0** `SIGSEGV`/`SIGABRT` in `journalctl -u laverna-selfie -u laverna-web`;
      selfie p95 < 10 s below the cap; above it, immediate 503 "busy" (not timeouts); RSVP/health
      probe p95 unchanged while selfies run. Measure selfies/s at saturation and set the cap to
      `floor(6.7 × selfies/s)` in `laverna.conf`.
- [ ] **Selfie worker memory with real 8 MB camera photos:** watch `systemctl status laverna-selfie`
      (memory against `MemoryMax=1536M`) and `journalctl -u laverna-selfie` for `SIGKILL` during the
      staging run. If it gets near `MemoryMax`, consider downscaling the selfie on the server before
      matching (not built).
- [ ] **Selfie search latency:** it runs inside the request, in the selfie pool. Watch the p95 of the
      selfie endpoint and the count of 503s on it in the nginx log during the first real event. If
      the cap is hit often, add a selfie worker (if CPU allows) or move selfie search to a worker.
- [ ] Migration from Supabase/Render/Pages: docs/16 rehearsed on a copy, freeze window announced.
      **(not verified: never rehearsed)**

## F. Go / no-go

Go only if every box in A to E is ticked or consciously accepted. Known accepted risks are listed in
`PHASE_LOG.md` (Phase 5 "Not verified / not done"). No-go for any of: restore drill not done, real payment
not tested, `LAWYER:` review not done, no 4 GB RAM, selfie pool not installed.

---

# First 48 hours after launch

Keep the Razorpay dashboard, Sentry, the uptime monitor and an SSH session open.

**Every hour for the first 6 hours, then every 4 hours until hour 48:**

- [ ] **Sentry:** new issues. Group by release. Anything with "payment", "webhook", "migrate"
      or "selfie" is read at once. Check events carry no personal data.
- [ ] **Heartbeat:** no gap longer than 10 minutes. (`journalctl -u laverna-beat -n 20`)
- [ ] **Payments reconcile:** `journalctl -u laverna-worker | grep reconcile` shows runs every 10
      minutes. In the admin or shell: no payment stuck in CREATED/FAILED for a captured Razorpay payment.
      Compare today's Razorpay captured payments with `payments` rows marked SUCCESS: counts must match.
- [ ] **Webhook delivery:** Razorpay dashboard, Webhooks, recent deliveries: all 200. A 4xx/5xx
      means a bad secret or URL: fix first, then use "retry" (settlement is idempotent).
- [ ] **Backup run:** after the first 02:30 IST run, the dump and `.sha256` exist, size is plausible
      (similar to the previous), backup ping arrived. Same for the 03:30 IST media copy.
- [ ] **Disk space:** `df -h` and `journalctl --disk-usage`; Postgres and `/var/lib/laverna`
      growing as expected; nginx logs rotating.
- [ ] **CSP Report-Only console warnings:** open the site on desktop and a phone, log in, buy, upload,
      scan; list every "Content-Security-Policy-Report-Only" warning, add the legitimate sources,
      repeat. Decide on enforcing only after 48 hours of silence.
- [ ] **Memory and CPU:** `systemctl status laverna-worker laverna-selfie` (below their 2 GB and
      1536 MB caps), `free -m`; no OOM lines in `dmesg`. Selfie p95 and selfie 503s from the nginx log.
- [ ] **SMS and email:** a delivery report for the first real invitations; Fast2SMS balance; Brevo
      sending quota.
- [ ] **Auth:** register, OTP, login, refresh (stay logged in past an access-token lifetime),
      logout, password reset, all from a clean browser through the real domain.
- [ ] **Rate limits:** no spike of 429 for normal users (shared Wi-Fi at a venue).

**Hour 24:** one full backup + media copy cycle seen; restore a file from the media copy once more.
**Hour 48:** raise HSTS if HTTPS has been clean for a week (or at day 7, not before); write down what
was noisy, what was missed and what to automate; decide on CSP enforcement.

**Rollback triggers:** failed payments settling, data corruption, or the site unreachable for 15 minutes
with no quick fix: `rollback.sh` (code only; migrations are additive). If a destructive change ever
ships, restore from the pre-deploy backup.
