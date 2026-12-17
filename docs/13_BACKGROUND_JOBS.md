# Background jobs (Celery worker, beat, and the no-Redis fallback)

Written in Phase 5B. Target: one Hostinger VPS running gunicorn, a Celery
worker, Celery beat, Redis and Postgres. Nothing here is specific to a host.

## What runs

| Job | Command (run by hand or by cron) | Celery task | Schedule (Asia/Kolkata) |
|---|---|---|---|
| Invitation reminders | (task only) | `invitations.send_due_reminders` | every 10 min |
| Face scan sweep | `scan_faces` | `gallery.scan_pending_faces` | every 15 min (also on each upload) |
| Settle unfinished Razorpay orders | `reconcile_payments` | `payments.reconcile_payments` | every 10 min |
| Expire overdue subscriptions | `expire_subscriptions` | `memberships.expire_subscriptions` | hourly, :07 |
| Close stale voice-call logs | `close_stale_voice_calls` | `notifications.close_stale_voice_calls` | hourly, :17 |
| Delete face data past retention | `purge_face_data` | `gallery.purge_face_data` | daily 03:30 |
| Delete expired JWT rows | `flushexpiredtokens` | `users.flush_expired_tokens` | daily 03:45 |
| Orphan file report (dry run only) | `sweep_orphan_files` | `common.sweep_orphan_files_report` | Sundays 04:15 |

Every command is safe to run repeatedly (a second run finds nothing to do) and
the Celery wrapper (`common/tasks.py`) never lets two runs of the same job
overlap. Output goes to the worker log.

Deleting orphan files is deliberately **not** scheduled. Read the weekly report
in the worker log, then run `python manage.py sweep_orphan_files --apply`.
It only looks in the folders model fields upload to (never a backup folder),
skips files younger than 24 h, refuses to delete if the database refers to no
file at all (wrong database or bucket), and deletes at most 500 per run.

## Processes (systemd units are written in Phase 5C)

```
gunicorn config.wsgi            # web
celery -A config worker -l info --concurrency 2
celery -A config beat   -l info --schedule /var/lib/laverna/celerybeat-schedule
redis-server
```

* Run **exactly one** beat process. Two beats would enqueue every job twice
  (the single-flight lock stops overlap, but not the extra noise).
* Worker memory: a face scan loads dlib and numpy. Keep `--concurrency` at 1
  or 2 on the first VPS, and see the RAM note in the launch checklist
  (at least 4 GB, 8 GB recommended). The worker restarts each child process
  after 200 tasks to bound memory growth.
* Scanning no longer holds a database transaction: a photo is claimed with a
  short lease (`FACE_SCAN_LEASE_SECONDS`, default 600) and the result is saved
  only if the lease is still ours. If a worker dies mid-scan, the photo is
  retried after the lease runs out.

## Settings (names only)

`REDIS_URL` (cache and rate limits), `CELERY_BROKER_URL`,
`CELERY_RESULT_BACKEND` (both default to `REDIS_URL`), `FACE_SCAN_IN_CELERY`
(default on when a broker is configured), `FACE_SCAN_LEASE_SECONDS`,
`HEALTH_READY_CACHE_SECONDS`, `HEALTH_CHECK_STORAGE`.

## Without Redis (fallback)

* The cache and rate-limit counters are per gunicorn worker (the real limit is
  rate x workers). Acceptable for one worker only.
* Face scanning runs in a thread inside the web process (the old behaviour).
* The scheduled jobs do not run unless you start them yourself. Use one cron
  line or systemd timer per command in the table above, e.g.

```
*/10 * * * *  cd /srv/laverna/backend && venv/bin/python manage.py reconcile_payments
7 * * * *     cd /srv/laverna/backend && venv/bin/python manage.py expire_subscriptions
30 3 * * *    cd /srv/laverna/backend && venv/bin/python manage.py purge_face_data
```

  Reminders are a Celery task only; without a worker they are not sent.

If Redis goes down while it is configured: requests keep working (the rate
limiter lets requests through and logs an error instead of failing), face scan
requests are not queued (the 15-minute sweep catches up after Redis returns),
and `/api/health/ready/` reports 503 with `cache`/`broker` failing.

## Health endpoints

* `/api/health/` - liveness. Always 200 if the process answers. **Point the
  uptime monitor here.**
* `/api/health/ready/` - readiness: database, cache and (when a broker is
  configured) the broker; the bucket only when `HEALTH_CHECK_STORAGE=True`.
  200 or 503 with `{"checks": {"database": "ok", ...}}`, never an error text.
  The answer is remembered for 30 s per gunicorn worker, so polling it does not
  load the database. It does not prove that the worker or beat processes are
  alive; watch their units (`systemctl status`) and the log.
