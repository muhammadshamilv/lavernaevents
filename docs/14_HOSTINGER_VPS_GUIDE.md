# Hostinger VPS guide (Ubuntu 24.04, nginx, systemd)

Written in Phase 5C. Target: one Hostinger VPS running nginx, gunicorn, Celery
worker and beat, PostgreSQL and Redis, with Cloudflare R2 for media and backups.
Templates are in [`deploy/`](../deploy/README.md); nothing here contains a
secret or a real host name (`app.example.com` stands for your domain).

> **What was and was not verified.** The deploy and rollback scripts, the
> nginx file (`nginx -t` in a container with a dummy certificate), the sudoers
> file, the systemd unit syntax, the backup/restore code (real PostgreSQL 16,
> real `gpg`) and the seed command are tested. **Nothing has been run on a real
> Hostinger VPS, with real certbot, ufw, systemd, R2 or Razorpay.** The selfie
> routing and its 5-in-flight cap were checked in an nginx container with fake
> backends (5 × 200, 3 × JSON 503), not with real gunicorn or on the VPS. Treat the
> first install as a rehearsal and read each command before running it.

## 0. Sizing

* **8 GB RAM and 4 vCPU recommended; 4 GB is a fallback only.** Budget from the
  load test (docs/18 section 6, on branch `chore/load-test`; laptop numbers, recheck
  on staging):

  | Part | Budget | Basis |
  |---|---:|---|
  | `laverna-web`: 3 workers × 320 MB + master | 1.0 GB | photo-upload peak 319 MB per worker; the face library is no longer loaded here (B8 fixed) |
  | `laverna-selfie`: 2 workers × 500 MB + master | 1.0 GB (unit cap `MemoryMax=1536M`) | measured 446–454 MB per single-thread worker |
  | `laverna-worker` (Celery, concurrency 2) | 2.0 GB cap | measured peak 0.5–0.6 GB |
  | Postgres + Redis + nginx + OS | 1.4 GB | assumed |
  | **Total** | **5.4 GB with the caps, 6.2 GB with 15 % headroom** | about 4.0 GB at measured peaks |

  **4 GB fallback:** one selfie worker (`--workers 1`, `MemoryMax=768M`, nginx
  `limit_conn laverna_selfie 2`), Celery `--concurrency 1`; no headroom for an upload burst.
  CPU, not memory, limits selfie search: see section 6, "Selfie pool".
* 40 GB disk or more (the database and logs only; photos are on R2).
* Ubuntu 24.04 LTS. Add 2 GB swap as a safety net, not as capacity.

## 1. Before you touch the server

1. **Domain**: an `A` record `app.example.com` -> the VPS IPv4 (and `AAAA` if you
   use IPv6). Start with Cloudflare "DNS only" (grey cloud). If you later turn
   the proxy on, `TRUSTED_PROXY_COUNT` and the real-IP handling change (section 9).
2. **R2 buckets** (Cloudflare dashboard): `media` (public via a custom domain such
   as `media.example.com`) and `backups` (**private**, no public access, no custom
   domain). Create **two API tokens**: one for `media` (object read and write) and
   one for `backups` (object read and write, limited to that bucket).
3. Razorpay (section 10), Fast2SMS, Brevo keys ready (the same ones you use now).
4. A password manager entry for: the Django secret key, the database password, the
   Redis password, and the **backup private key** (section 8).

## 2. Base system and firewall

```bash
# as root, once
apt update && apt full-upgrade -y
timedatectl set-timezone UTC          # keep the server on UTC; Celery schedules use Asia/Kolkata itself
adduser admin && usermod -aG sudo admin        # your own login; copy your SSH public key to /home/admin/.ssh/authorized_keys
# then in /etc/ssh/sshd_config: PermitRootLogin no, PasswordAuthentication no  -> systemctl reload ssh
apt install -y ufw fail2ban unattended-upgrades
ufw default deny incoming && ufw default allow outgoing
ufw limit 22/tcp && ufw allow 80/tcp && ufw allow 443/tcp
ufw enable && ufw status verbose
dpkg-reconfigure -plow unattended-upgrades
```

Postgres (5432) and Redis (6379) are **not** opened in ufw: they listen on
127.0.0.1 only. Verify later with `ss -ltnp`.

2 GB swap, if there is none: `fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile`, and add `/swapfile none swap sw 0 0` to `/etc/fstab`.

## 3. Packages

```bash
apt install -y nginx postgresql redis-server gnupg curl git \
  python3-venv python3-dev build-essential cmake libopenblas-dev liblapack-dev \
  libjpeg-dev libpq-dev certbot python3-certbot-nginx
```

(`cmake` and the BLAS/LAPACK headers are only for compiling dlib on the first
deploy; they can stay.)

## 4. PostgreSQL

**Client version:** the `pg_dump`/`pg_restore` major version must match the server's (never newer). Install `postgresql-client-16` alongside `postgresql-16` (from the PGDG repository if your Ubuntu ships another major), and check `pg_dump --version`. A newer client writes SQL an older server rejects (restore fails with `unrecognized configuration parameter "transaction_timeout"`).

```bash
sudo -u postgres psql <<'SQL'
CREATE ROLE laverna LOGIN PASSWORD 'PUT-A-LONG-RANDOM-PASSWORD-HERE';
CREATE DATABASE laverna OWNER laverna ENCODING 'UTF8';
SQL
```

Keep `listen_addresses = 'localhost'` (the Ubuntu default). On a 4 GB machine set
in `/etc/postgresql/16/main/conf.d/laverna.conf`: `shared_buffers = 1GB`,
`effective_cache_size = 2GB`, `max_connections = 50`; then `systemctl restart postgresql`.

## 5. Redis

In `/etc/redis/redis.conf`: `bind 127.0.0.1 -::1`, `requirepass <long random>`,
`maxmemory 256mb`, `maxmemory-policy noeviction` (the broker's queue must never be
evicted). Restart. The URLs in the env file become
`redis://:PASSWORD@127.0.0.1:6379/1` (cache) and `.../0` (broker).

## 6. The application user and folders

```bash
adduser --system --group --home /srv/laverna --shell /bin/bash laverna
usermod -aG www-data laverna      # nginx reads the socket through this group
install -d -o laverna -g laverna -m 750 /srv/laverna /srv/laverna/shared /srv/laverna/bin
install -d -o laverna -g laverna -m 750 /var/lib/laverna /var/lib/laverna/gnupg
```

Copy from your checkout (as `admin`, then fix owner):

```bash
sudo cp deploy/scripts/*.sh /srv/laverna/bin/ && sudo chown laverna:laverna /srv/laverna/bin/*.sh && sudo chmod 750 /srv/laverna/bin/*.sh
sudo cp deploy/systemd/* /etc/systemd/system/
sudo install -m 440 deploy/sudoers.d/laverna /etc/sudoers.d/laverna && sudo visudo -cf /etc/sudoers.d/laverna
sudo cp deploy/logrotate/laverna /etc/logrotate.d/laverna
sudo cp deploy/nginx/proxy.conf /etc/nginx/snippets/laverna-proxy.conf
sudo cp deploy/nginx/proxy-headers.conf /etc/nginx/snippets/laverna-proxy-headers.conf
sudo cp deploy/nginx/security-headers.conf /etc/nginx/snippets/laverna-security-headers.conf
sudo cp deploy/nginx/laverna.conf /etc/nginx/sites-available/laverna.conf   # edit the host name and admin path first
```

**Install `laverna-selfie.service` and the new sudoers file BEFORE the first `deploy.sh`
that restarts four units** (every deploy from this kit version on). `deploy.sh` restarts
`laverna-web laverna-selfie laverna-worker laverna-beat` through `sudo -n`; without the
unit or the sudoers line the restart fails and the deploy rolls back. On a server that
already runs an older kit: copy the unit and the sudoers file (commands above), then
`sudo systemctl daemon-reload && sudo systemctl enable --now laverna-selfie`, copy the two
nginx snippets and `laverna.conf`, `sudo nginx -t && sudo systemctl reload nginx`, and only
then deploy.

### Selfie pool

Guest selfie search (`POST /api/qr/<token>/selfie/`) runs in its own gunicorn service,
`laverna-selfie` (2 workers, 1 thread each, `--timeout 60 --max-requests 500`, socket
`/run/laverna-selfie/gunicorn.sock`). dlib is CPU-heavy and not safe to run in two threads
at once (load test B1: worker crashes with `--threads 2`). The app also holds a lock around
every dlib call, so a selfie that reaches the main pool (e.g. on a host without nginx)
cannot crash it either. It reads the **same** `laverna.env`: there is no second secrets file.

nginx sends only the POST to this pool and allows **5 selfie searches in flight for the
whole site** (`limit_conn` on a constant key, not per IP). The 6th gets an immediate 503
with a JSON body and `Retry-After: 30`; the scan page shows "Photo search is busy right
now. Please try again in a minute." (any other 503 keeps "temporarily unavailable"). The
cap is an estimate: `cap = floor(6.7 s × selfies/s at saturation)`; re-derive it from
the staging run (docs/18 section 9) and change the number in `laverna.conf`. One extra
worker costs about 0.5 GB and a CPU core.

The environment file: copy `deploy/env/laverna.env.example` to
`/srv/laverna/shared/laverna.env`, fill it in **on the server**, then
`chown laverna:laverna` and `chmod 600`. Generate the secret key with
`python3 -c "import secrets; print(secrets.token_urlsafe(64))"`. The backend refuses to
start when something required is missing, and the error names the variable.
**`CSRF_TRUSTED_ORIGINS` must contain `https://app.example.com`**, otherwise every
cookie-authenticated write returns 403.
The template also sets six rate limits above the backend defaults (`THROTTLE_UPLOAD`,
`THROTTLE_SEND`, `THROTTLE_GUEST_PUBLIC`, `THROTTLE_ANON`, `THROTTLE_SELFIE`,
`THROTTLE_SELFIE_HOUR`). They were checked on a laptop only (docs/19): keep them, then
re-check them on staging with a test from one shared IP. A value that does not parse
(e.g. `200/mn`) turns that limit off with only a log warning, so copy them exactly.

Cap the system journal in `/etc/systemd/journald.conf` (`SystemMaxUse=500M`,
`MaxRetentionSec=1month`) and `systemctl restart systemd-journald`. Gunicorn, Celery
and the backup job log to the journal (`journalctl -u laverna-web -f`); nginx writes
files, rotated by `/etc/logrotate.d/laverna`.

## 7. First deploy

On your laptop (or CI), from a clean checkout of the commit you want to ship:

```bash
cd frontend && npm ci && VITE_API_BASE_URL=/api VITE_SITE_ORIGIN=https://app.example.com npm run build   # plus the other VITE_* names in docs/11
cd .. && deploy/scripts/build-release.sh ./out        # -> out/laverna-<utc>-<sha>.tar.gz
scp out/laverna-*.tar.gz admin@app.example.com:/tmp/
```

On the server:

```bash
sudo -u laverna cp /tmp/laverna-*.tar.gz /srv/laverna/ && cd /srv/laverna
# first run only: put ADMIN_MOBILE / ADMIN_EMAIL / ADMIN_PASSWORD in laverna.env
sudo -u laverna /srv/laverna/bin/deploy.sh /srv/laverna/laverna-<id>.tar.gz --first
# then DELETE the three ADMIN_* lines from laverna.env
sudo systemctl enable --now laverna-web laverna-selfie laverna-worker laverna-beat
sudo ln -s /etc/nginx/sites-available/laverna.conf /etc/nginx/sites-enabled/ && sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d app.example.com --redirect -m you@example.com --agree-tos
sudo systemctl status certbot.timer          # renewal is automatic
```

`deploy.sh --first` skips the pre-migration backup (there is nothing to back up) and
runs `seed_defaults`: the admin (from the env), the free plan, and the paid plans and
top-up packs **as inactive placeholders**. **Every price in the seed is a
placeholder.** Set the real prices in the admin panel and activate the plans there.

Check it:

```bash
curl -s https://app.example.com/api/health/            # {"status": "ok"}
curl -s https://app.example.com/api/health/ready/      # database, cache, broker: ok
systemctl is-active laverna-web laverna-selfie laverna-worker laverna-beat
sudo -u laverna /srv/laverna/bin/manage.sh check --deploy
```

Then raise `SECURE_HSTS_SECONDS` and the nginx `Strict-Transport-Security` from 300 to
31536000 once HTTPS has been fine for a week.

## 8. Backups

Design: the server runs `manage.py backup_database` daily. `pg_dump` is piped into
`gpg`, encrypted to a **public** key, uploaded to the **private** `backups` bucket,
with a checksum. The **private key is never on the VPS**, so a stolen server or bucket
yields nothing readable. Old backups are pruned (7 daily, 4 weekly, 6 monthly by
default). The new files appear in the bucket under `db/laverna-<UTC time>.dump.gpg`.

**One-time setup (on your own computer, not the VPS):**

```bash
gpg --quick-generate-key "Laverna backups <backups@example.com>" ed25519 encrypt 0
# Protect the private key with a passphrase when asked.
gpg --armor --export-secret-keys backups@example.com > laverna-backup-private.asc    # -> password manager, offline copy; DELETE the file from the disk afterwards
gpg --armor --export backups@example.com > laverna-backup-public.asc                 # -> the VPS
gpg --fingerprint backups@example.com                                                 # note the fingerprint
```

On the VPS:

```bash
sudo -u laverna gpg --homedir /var/lib/laverna/gnupg --import laverna-backup-public.asc
# set BACKUP_GPG_RECIPIENT=<fingerprint> and the BACKUP_S3_* names in laverna.env
sudo -u laverna /srv/laverna/bin/manage.sh backup_database          # first run by hand
sudo systemctl enable --now laverna-backup.timer && systemctl list-timers laverna-backup.timer
```

The command refuses to run if `BACKUP_S3_BUCKET` is the media bucket. Optionally set
`BACKUP_PING_URL` to a dead-man's-switch monitor so you are told when backups stop
(docs/15).

**Restore drill: do this once before launch and then every month.** On a machine that
has the private key (your laptop) and access to any empty PostgreSQL, with the backup
variables set in the environment (read-only token is enough):

```bash
gpg --import laverna-backup-private.asc        # needs the passphrase; it is asked when decrypting.
# No prompt available (a script)? set BACKUP_GPG_PASSPHRASE_FILE to a file holding it, and delete the file afterwards.
export BACKUP_S3_BUCKET=... BACKUP_S3_ENDPOINT_URL=... BACKUP_S3_ACCESS_KEY_ID=... BACKUP_S3_SECRET_ACCESS_KEY=...
createdb laverna_restore_check
python manage.py restore_database --list
python manage.py restore_database --target-db laverna_restore_check            # newest backup; checksum is verified first
psql laverna_restore_check -c "select count(*) from users; select max(created_at) from users;"
dropdb laverna_restore_check
```

Write the date and the row counts in your launch log. A backup that has never been
restored is not a backup. `restore_database` refuses the live database, refuses a
database that already has tables, and refuses a damaged or altered file.

**Disaster recovery** (the VPS is gone): build a new VPS with sections 2-6; create an
empty database (section 4); on your computer restore the newest backup into it (command
above, with `DB_HOST`, `DB_NAME` and so on pointing at the new database; add
`--i-am-recovering-the-live-database` only because the name equals the production name);
deploy with `deploy.sh --first --skip-face` (this skips the backup, runs `migrate`, which finds
the restored schema, and leaves your data alone); `systemctl enable --now` the services; point
DNS at the new server. Media is on R2 and is untouched. Expect to lose everything written
since the last backup (at most a day with the default timer).

### Media (photos) copy

`backup_database` covers the database only. Photos live in the media bucket, so they need
their own protection.

**R2 has no object versioning.** Checked 2026-12-17 against Cloudflare's R2 docs: on the
S3 API compatibility page `PutBucketVersioning` and `GetBucketVersioning` are marked
"Not Implemented", and the R2 feature and bucket pages list no versioning feature. (Docs change:
look again before you rely on this.) So a deleted or overwritten photo cannot be recovered
from the bucket itself. The documented fallback is a **scheduled copy to a second private
bucket**:

1. Create a second bucket (for example `laverna-media-copy`), **private**, no public
   domain. Create two R2 API tokens: one that can only **read** the media bucket, one that
   can only **write** the copy bucket. Neither is the app's media token or the database
   backup token.
2. `sudo apt install rclone` (rclone needs no config file: the env file defines the two
   remotes, `SRC` and `DST`).
3. Install the templates:
```
sudo install -m 600 -o laverna -g laverna deploy/env/rclone-media.env.example /srv/laverna/shared/rclone-media.env
sudo nano /srv/laverna/shared/rclone-media.env     # fill in the endpoint, keys, bucket names
sudo cp deploy/systemd/laverna-media-sync.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start laverna-media-sync.service && journalctl -u laverna-media-sync -n 30   # first run; long if there is a lot of media
sudo systemctl enable --now laverna-media-sync.timer
```
4. It uses `rclone copy --ignore-existing`: it only **adds** files. It never deletes and
   never overwrites in the copy, which is the point (a mistaken delete or overwrite in the
   live bucket does not spread). The cost is that the copy keeps files deleted on purpose,
   including photos removed for privacy reasons. When a user's photos are deleted for a
   privacy request, delete them from the copy bucket too, by hand.
5. Restore a file or a folder: `rclone copy DST:laverna-media-copy/gallery/ SRC:media/gallery/ --ignore-existing`
   (needs a token that can write the media bucket; use a temporary one).
6. Drill once before launch: delete a test photo from the media bucket, restore it from the
   copy, open it through the media domain.
7. Optional: set `MEDIA_SYNC_PING_URL` to a heartbeat monitor so a missed night is noticed.
   Also compare object counts monthly (`rclone size SRC:media` and `rclone size DST:laverna-media-copy`).

Not verified: the unit passes `systemd-analyze verify`, but rclone is **not installed on the
development machine, so the copy and restore commands were never run**, against R2 or locally.
Do the drill in step 6 before relying on it. R2 also has a "bucket lock" feature (retention
rules); I did not evaluate it.

## 9. Cloudflare in front (optional)

With DNS-only records nginx sees visitors directly: keep `TRUSTED_PROXY_COUNT=1`. If you
turn the orange-cloud proxy on, the address nginx sees is Cloudflare's: the client IP
must then come from `CF-Connecting-IP` (install `ngx_http_realip_module` settings with
Cloudflare's published ranges) or rate limits will treat everybody as one visitor. Do
not enable the proxy until that is done and tested.

## 10. Razorpay: moving from test to live

Do these in order. Keys, webhook secret and real payments are yours to enter; nothing
in this repository or in the automated tests uses live keys.

1. KYC and account activation completed in the Razorpay dashboard.
2. Generate **live** keys (`rzp_live_...`). Put `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`
   in `laverna.env`. The mode follows the key prefix; there is no other switch.
3. Webhook: URL `https://app.example.com/api/payments/webhook/`, events
   `payment.captured`, `order.paid`, `payment.failed`; set a new secret and put it in
   `RAZORPAY_WEBHOOK_SECRET`. The secret is not the key secret.
4. **No webhook IP allow-list.** Do not add one for now (decision 2026-12-17). The webhook is
   authenticated by its signature (`RAZORPAY_WEBHOOK_SECRET`), and a wrong IP list silently drops
   real payments. Revisit only if the owner decides to.
   If the Razorpay account has *API IP restriction* enabled for calls **from** you, whitelist
   the VPS's public **IPv4** (`curl -4 https://ifconfig.me`) and check it does not also call
   out over IPv6.
5. Restart: `sudo systemctl restart laverna-web laverna-worker`.
6. Set the real plan prices in the admin panel and activate the plans (the seed ones are
   inactive placeholders).
7. **You** make one small real payment on the cheapest plan, then check: the
   subscription is ACTIVE, the payment row is SUCCESS, the webhook delivery shows 200 in
   the Razorpay dashboard. Refund it from the dashboard and confirm the app copes.
8. Confirm the reconcile job runs: `journalctl -u laverna-worker | grep reconcile`.
9. Keep the test keys somewhere safe so you can switch back during an incident.

## 11. Everyday operations

| Task | Command |
|---|---|
| Deploy | build on laptop -> `scp` -> `sudo -u laverna /srv/laverna/bin/deploy.sh <tar.gz>` |
| Roll back code | `sudo -u laverna /srv/laverna/bin/rollback.sh [release-id]` |
| Django command | `sudo -u laverna /srv/laverna/bin/manage.sh <command>` |
| Logs | `journalctl -u laverna-web -u laverna-selfie -u laverna-worker -u laverna-beat -f` |
| Backup now | `sudo -u laverna /srv/laverna/bin/manage.sh backup_database` |
| Orphan-file report / delete | `manage.sh sweep_orphan_files` / `... --apply` |
| Anonymise a user | `manage.sh anonymize_user <id>` (dry run) / `--apply` |

### Deploy, rollback and migrations

`deploy.sh` unpacks into `releases/<id>`, builds its own virtualenv, runs `check`, takes
a backup, runs `migrate`, collects static files, switches `current` atomically, restarts
the four services and calls `/api/health/ready/` through **both** gunicorn sockets (web
and selfie). If either pool does not become healthy it switches back to the previous release by itself and
exits with an error. The last 5 releases are kept.

**Rollback is code-only.** The project rule is that migrations are additive (no drops or
renames), so the previous code keeps working on the newer schema. If a release ever
contains a destructive migration, a code rollback is not enough: restore from the backup
the deploy took just before migrating (section 8) into a new database, and point the
service at it. Say so in the release notes of any such release, and take the backup by
hand first.

## 12. Troubleshooting

* **502 from nginx**: `systemctl status laverna-web`, `journalctl -u laverna-web -n 100`;
  startup refuses to run with a bad env and names the variable.
* **403 on every login or save**: `CSRF_TRUSTED_ORIGINS` is missing the site origin.
* **Everyone is rate limited as one person**: the proxy count or real-IP setting is wrong.
* **Reminders, face scans or schedules do nothing**: `systemctl status laverna-worker laverna-beat`,
  `redis-cli -a ... ping`, and `/api/health/ready/` (broker check).
* **Worker keeps being killed**: not enough RAM (section 0); lower `--concurrency` to 1.
* **Guests see "Photo search is temporarily unavailable"**: either nginx's selfie cap (a
  503 with `"errors": {"selfie": ["busy"]}` and `Retry-After`, logged as 503 in the nginx
  access log on `/api/qr/.../selfie/`) or the face library is missing (a 503 from the app).
  Many cap 503s during an event: the pool is saturated; see section 6, "Selfie pool".
  `systemctl status laverna-selfie` shows its memory against `MemoryMax`;
  `journalctl -u laverna-selfie` shows worker restarts (`SIGKILL` = the memory cap).
* **Disk filling**: `journalctl --disk-usage`, `du -sh /var/lib/postgresql /var/log/nginx`.
