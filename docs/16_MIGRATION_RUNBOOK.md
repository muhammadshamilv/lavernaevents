# Migration runbook: Supabase + Render + Cloudflare Pages -> Hostinger VPS + R2

Written in Phase 5C. Nothing here was rehearsed against the real services; **do a full
rehearsal on a throwaway VPS and a copy of the data first**, and write down how long each
step took. Placeholders: `app.example.com`, `OLD_DB_URL`, `media.example.com`.

## What moves

| Now (temporary) | Later | How |
|---|---|---|
| Supabase Postgres | PostgreSQL on the VPS | `pg_dump` the `public` schema, `pg_restore` |
| Supabase Storage (S3-compatible) | Cloudflare R2 (public media bucket) | `rclone` copy; the database keeps **relative** file names, so no URL rewrite |
| Render (gunicorn) | gunicorn behind nginx | new deploy (docs/14) |
| Cloudflare Pages (frontend + `/api` proxy) | nginx serves the built site; `/api` goes straight to gunicorn | same build, `VITE_API_BASE_URL=/api` |
| Render env / Pages variables | `/srv/laverna/shared/laverna.env` | copy names from `deploy/env/laverna.env.example` |

Nothing in the code depends on Render, Supabase or Pages. Leftover compatibility switches
(`RENDER_EXTERNAL_HOSTNAME`, `SUPABASE_PROJECT_REF`) stay unset on the VPS.

## T-14 to T-3 days: prepare

1. VPS built and hardened (docs/14 sections 0-6), **empty** database, services installed but the site not public.
2. R2 buckets (`media` public with `media.example.com`; `backups` private) and tokens.
3. First deploy of the **same commit** that runs on Render, with `--first`. Use a **new** `DJANGO_SECRET_KEY`
   (everybody has to sign in again once; the old key never leaves the old host).
3b. **Postgres client version:** `pg_dump`/`pg_restore` on the VPS must have the same major version as the VPS server, never newer; install `postgresql-client-16` with the server. When dumping the old Supabase database, use a client at least as new as *its* server, and restore into a VPS server of the same or newer major.
4. Backups running and one **restore drill** done (docs/14 section 8). Monitoring checklist (docs/15) green.
5. Rehearsal: restore a recent Supabase dump into a scratch database on the VPS, run the app against it
   (`manage.sh check`, log in as a test organizer, open a gallery, run a selfie search, send one test SMS/email
   to yourself in test mode). Time every step.
6. Copy the media once now (long, can run while the site is live):
   `rclone sync supabase:BUCKET r2:media --progress --transfers 8` (configure the two `rclone` remotes with their
   S3 endpoints; do not paste keys into shell history, use `rclone config`). Note the object count and total size on both sides.
7. Lower DNS TTL of `app.example.com` to 300 seconds, **at least 24 hours before** the cutover.
8. Choose the window: the quietest hours; no events with RSVPs closing or photo uploads in progress; tell organizers
   in advance. Prepare the maintenance notice text.
9. Write the **go / no-go list** (below) and who decides.

## Cutover day (freeze window; plan 60-90 minutes, communicate 2 hours)

1. **T-0 Freeze writes.** Put the old site in maintenance: in Cloudflare Pages deploy a static "back soon" page
   (or point the old domain at one), **and** stop Render (suspend the service) so nothing can write. From now on
   there are no writes on Supabase.
   *Payments in flight:* before freezing, check in the Razorpay dashboard that no payment is mid-way; after the freeze
   Razorpay may still deliver webhooks to the old URL: they will fail and Razorpay retries them. After cutover,
   `reconcile_payments` settles anything missed (section "After").
2. **Final database copy.** From a machine with network access to both:
   `pg_dump --format=custom --no-owner --no-acl --schema=public "$OLD_DB_URL" -f laverna-final.dump`
   (Supabase has other schemas, `auth`, `storage`, ...; only `public` is ours. Use the direct, not the pooled, connection.)
   Copy it to the VPS and restore into the **empty** `laverna` database:
   `pg_restore --no-owner --no-acl --exit-on-error -d laverna laverna-final.dump`
   (as the `postgres` user or with the `laverna` role's password).
3. **Verify the data**: row counts of `users`, `events`, `guests`, `payments`, `subscriptions`, `gallery_media` equal on both sides;
   `manage.sh migrate --check` reports nothing to apply (or apply the pending additive migrations);
   `manage.sh check --deploy`. Keep the two count listings in the log.
4. **Final media sync**: `rclone sync supabase:BUCKET r2:media` again (only the delta now). Compare object count and size.
   Open three photos through `https://media.example.com/...` (the names in the database are relative).
5. **Deploy the real release** on the VPS if it is not already the one live (it should be the same commit). Remove `--first` seeds' effect:
   `seed_defaults` only creates what is missing, so restored plans, prices and the admin are untouched.
6. **Razorpay**: change the webhook URL to `https://app.example.com/api/payments/webhook/` (signature only; no IP allow-list, see docs/14 section 10);
   keep the same webhook secret value in `laverna.env`, or generate a new one in both places.
7. **Switch DNS**: `app.example.com` -> the VPS (A record). TTL is 300, so most visitors arrive within minutes.
   Remove the Pages custom-domain attachment last. Wait for `dig +short app.example.com` to show the new address from two resolvers.
8. **Smoke test on production** (use a real browser, organizer test account and your own phone):
   - [ ] `/api/health/` and `/api/health/ready/` ok; uptime monitor green.
   - [ ] Sign in (cookies set, no 403); sign out; password reset email arrives.
   - [ ] Open an old event, a guest list, a gallery photo and its thumbnail from `media.example.com`.
   - [ ] Selfie search on a test event returns the expected photo.
   - [ ] Upload a photo; it appears; the worker scans it (`journalctl -u laverna-worker`).
   - [ ] Send one invitation to yourself (SMS or email) and open the RSVP link; the guest page works.
   - [ ] One small real payment, then refund (docs/14 section 10 step 7); webhook shows 200 in the Razorpay dashboard.
   - [ ] `manage.sh reconcile_payments -v 2` runs; beat is scheduling (`journalctl -u laverna-beat`); the heartbeat arrives.
   - [ ] Admin panel opens at the secret path; plans and prices are the real ones.
9. **Unfreeze**: remove the maintenance notice; tell organizers. Take a manual backup now: `manage.sh backup_database`.

## Go / no-go (decide before step 7, and again 30 minutes after)

**No-go before DNS** (abort, restore the old site, nothing was lost): row counts differ, restore errors, media counts differ by more
than a few objects you can explain, `check --deploy` fails, a login or media fetch fails on the VPS.

**Rollback after DNS** is only clean in the first window, **while the new site has taken almost no writes**:
1. Freeze the VPS (nginx maintenance page); count writes since cutover (new users, events, payments, uploads).
2. If there are none or they are few enough to re-enter by hand: point DNS back at Pages, resume Render, remove the maintenance page.
   Old data is exactly as it was at the freeze.
3. If there are real writes (especially **payments**): do **not** just switch back. Either fix forward on the VPS, or export the new rows
   and apply them to Supabase by hand. This is the risky case, so keep the first hours short, watch closely, and decide within 30 minutes.

Keep Supabase, Render and Pages **untouched and paused (not deleted) for 14 days** and the last Supabase dump
and `rclone` source bucket as read-only copies.

## After cutover (days 1-14)

- Day 0: `reconcile_payments` and a check of Razorpay "captured" payments against the database (nothing captured without a subscription/top-up).
- Day 1: confirm the first scheduled backup ran and appears in the bucket; check Sentry for new errors.
- Day 7: raise HSTS to a year (`SECURE_HSTS_SECONDS=31536000`, and nginx), confirm certificates renew (`certbot renew --dry-run`).
- Day 14: delete the old projects, **after** one more restore drill from a VPS backup.
- Remove `RENDER_*`, `SUPABASE_*`, `BACKEND_ORIGIN`, `PROXY_SHARED_SECRET` from places no longer used. The Pages function and its secret are no longer needed.

## Things that will change for users

* Everyone signs in again (new secret key and new cookies). Refresh tokens from the old host are not valid.
* Guest links keep working (tokens are in the database).
* Photo links (`media.example.com`) change host: anything pasted outside the app with the old Supabase URL stops working.
