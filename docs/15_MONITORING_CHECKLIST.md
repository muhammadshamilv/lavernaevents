# Monitoring checklist

Written in Phase 5C. Everything here is optional to switch on and **off by default**:
an empty variable means the feature does nothing. Tick each line before launch.

## 1. What watches what

| What can break | Watched by | Alert when |
|---|---|---|
| The site or API is down | **Uptime monitor** on `https://app.example.com/api/health/` | no `200` for 2 checks in a row (1-minute interval) |
| The site is up but the database, cache or broker is not | Uptime monitor on `/api/health/ready/` (keyword check on `"ready"`, 5-minute interval) | `503` or no `"ready"` |
| **Celery beat or the worker or Redis stopped** (reminders, payment reconcile, face scan, token cleanup all silently stop) | **Heartbeat**: `HEARTBEAT_URL` | the monitor hears nothing for 15 minutes |
| **Backups stopped** | `BACKUP_PING_URL` (a second heartbeat monitor) | nothing for 26 hours |
| **Media copy stopped** | `MEDIA_SYNC_PING_URL` (a third heartbeat monitor, optional) | nothing for 26 hours |
| Code errors | **Sentry** (`SENTRY_DSN`, `VITE_SENTRY_DSN`) | new issue, or an issue seen more than N times |
| Certificate about to expire | the uptime monitor's certificate check | fewer than 14 days left |
| Disk or memory full | a VPS-level alert (Hostinger panel or `df -h` check from the monitor) | disk above 80 %, memory above 90 % for 10 minutes |

## 2. Uptime monitor

Any external service that can: request a URL every minute, check the status code and a
keyword, check the TLS certificate, and send email or SMS. Create three checks:

1. `https://app.example.com/api/health/` - status 200, 1 minute. **This is the one the
   outage alert hangs on.** It touches nothing else, so it cannot be made slow by a
   database problem.
2. `https://app.example.com/api/health/ready/` - status 200 and body contains `ready`,
   5 minutes. It remembers its answer for 30 seconds, so polling it is cheap. The body
   names the failing part (`"database": "fail"`) and never an error message.
3. `https://app.example.com/` - status 200 and body contains `<div id="root">` (the web
   page itself, served by nginx).

Storage is not part of `/ready/` unless `HEALTH_CHECK_STORAGE=True` (it makes a call to the
bucket); leave it off and rely on Sentry for upload errors.

## 3. Heartbeat (is beat/worker/Redis alive?)

`ready` cannot tell you the worker or beat died. The heartbeat can:

1. In a heartbeat service (a "cron job monitor" / "dead man's switch"), create a monitor
   with a **5-minute period and 10-minute grace**. It gives you a URL.
2. Put that URL in `HEARTBEAT_URL` in `laverna.env` and `sudo systemctl restart laverna-worker laverna-beat`.
3. How it works: beat queues `common.ping_heartbeat` every 5 minutes, a worker runs it, and it
   requests the URL. If beat, the worker or Redis stops, the pings stop and the monitor
   alerts you. The URL is a secret: it is never logged, and `https://` is required.
4. Test it: `sudo systemctl stop laverna-beat`, wait for the alert, start it again.
5. Empty `HEARTBEAT_URL` = nothing is sent.

Do the same with a second monitor (period 1 day, grace 2 hours) for `BACKUP_PING_URL`,
which `backup_database` requests after every **successful** backup.

## 4. Sentry (errors)

* Backend: `SENTRY_DSN` (https), optionally `SENTRY_ENVIRONMENT`, `SENTRY_RELEASE`
  (the deploy id), `SENTRY_TRACES_SAMPLE_RATE` (leave 0). Frontend: `VITE_SENTRY_DSN`,
  `VITE_SENTRY_ENVIRONMENT`, `VITE_SENTRY_RELEASE` at **build time**.
* **What is sent**: exception type, scrubbed message, stack file names and line numbers,
  HTTP method, release, environment. **What is never sent**: request bodies, cookies,
  headers, query strings, the page URL (guest links carry a secret), the signed-in user,
  local variables, source lines, breadcrumbs, and any email, phone number, token or
  long random string inside a message. The Privacy page names Sentry as a processor.
  The same scrubbing is tested on both sides (`common/test_observability.py`, `frontend/src/lib/scrubEvent.ts`).
* If the frontend CSP is enforced later, add the Sentry ingest host to `connect-src`.
* Create alert rules: "new issue" -> email; "issue seen > 20 times in an hour" -> SMS/email.
* Check once: raise a test error from a Django shell with `SENTRY_DSN` set
  (`sentry_sdk.capture_message("test")`) and look at the event: it must contain no names or numbers.

## 5. Logs and rotation

* gunicorn, Celery, backup and deploy output go to **journald**; cap it (`SystemMaxUse=500M`,
  `MaxRetentionSec=1month` in `/etc/systemd/journald.conf`).
* nginx writes `/var/log/nginx/*.log`; `deploy/logrotate/laverna` rotates them weekly, 8 kept.
* Useful: `journalctl -u laverna-worker --since "1 hour ago" | grep -i -E "error|reconcile|heartbeat"`.
* Logs must not contain secrets or OTP codes: OTPs are only printed in DEBUG, and the
  heartbeat and backup URLs are never logged. Do not turn on `DJANGO_DEBUG`.

## 6. Launch-day checks (tick when seen)

- [ ] Uptime monitor shows green for `/api/health/`, `/api/health/ready/` and `/`.
- [ ] Stopping `laverna-beat` for 15 minutes triggered the heartbeat alert (then restarted).
- [ ] `systemctl list-timers laverna-backup.timer` shows the next run, and the last backup file is in the bucket.
- [ ] `systemctl list-timers laverna-media-sync.timer` shows the next run; one test photo was deleted and restored from the copy bucket (docs/14 section 8).
- [ ] A restore drill was done from that backup (docs/14 section 8) and the date is recorded.
- [ ] A test error reached Sentry with nothing personal in it.
- [ ] `journalctl --disk-usage` is below the cap; `df -h` has room.
- [ ] Selfie search latency is acceptable under load (it runs inside the web request): watch the p95 of
      `POST .../selfie` in the nginx log and the web worker memory during the first real event.
