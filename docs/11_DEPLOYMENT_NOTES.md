# Deployment notes

Render, Supabase and Cloudflare Pages are temporary test hosts. The target is a
Hostinger VPS with Cloudflare R2. Keep code and config provider-neutral.

## 1. Environment variables (names only)

`backend/.env.example` lists every variable with its default.

With `DJANGO_DEBUG` off the backend refuses to start without:
- `AWS_STORAGE_BUCKET_NAME`
- `PROXY_SHARED_SECRET` **or** `TRUSTED_PROXY_COUNT`
- `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` and `RAZORPAY_WEBHOOK_SECRET`
  (unless `PAYMENTS_ENABLED=False`). The error names the missing variables.

| Area | Variables |
|---|---|
| Django | `DJANGO_SECRET_KEY`, `DJANGO_DEBUG`, `DJANGO_ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `CORS_ALLOWED_ORIGINS` |
| Database | `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, `DB_SSLMODE` |
| Media | `AWS_STORAGE_BUCKET_NAME`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_S3_REGION_NAME`, `AWS_S3_ENDPOINT_URL`, `AWS_S3_CUSTOM_DOMAIN` |
| Proxy and cache | `PROXY_SHARED_SECRET`, `TRUSTED_PROXY_COUNT`, `REDIS_URL` |
| URLs | `FRONTEND_URL`, `PUBLIC_BACKEND_URL` |
| OTP and SMS | `OTP_DELIVERY` (`email,sms`; `console` is ignored in production), `FAST2SMS_*` |
| Email | `BREVO_API_KEY`, `DEFAULT_FROM_EMAIL` |
| Background jobs | `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND` |
| Payments | `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`, `PAYMENTS_ENABLED`, `THROTTLE_PAYMENT_CREATE`, `THROTTLE_PAYMENT_STATUS` |
| Voice (replaced in Phase 3) | `PLIVO_*` |

The build step (`collectstatic`) imports the settings, so these must be
available at build time too.

## 2. Render (temporary, assume the free plan)

- Root directory: `backend`
- Build command: `bash build.sh`
- Start command:
  `python manage.py migrate --no-input && gunicorn config.wsgi:application --workers 2 --threads 2 --timeout 60`
- Python: pinned in `backend/.python-version`. If the host ignores that file,
  set `PYTHON_VERSION=3.12.3`.

`build.sh` no longer migrates, so **the start command must be changed before
this version is deployed**. A pre-deploy command is not relied on (whether it
needs a paid plan is unverified).

## 3. Hostinger VPS (outline; full guide in Phase 5)

- Run gunicorn (same flags as above) as a systemd service.
- nginx in front must set `X-Forwarded-For` (`$proxy_add_x_forwarded_for`),
  `X-Forwarded-Proto` (`$scheme`) and `Host`.
- Set `TRUSTED_PROXY_COUNT=1` (nginx only). Add one for each further proxy.
- Run `python manage.py migrate --no-input` before restarting the service.
- Media on R2: the `AWS_*` variables with the R2 endpoint, the public domain
  and `AWS_S3_REGION_NAME=auto`.
- Postgres, Redis, Celery worker and beat on the same machine.

## 4. Payments (Razorpay, Phase 2)

**Before deploying Phase 2**, set all three on the backend host (Render
environment now, the VPS `.env` later):
`RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`.
Without them a production start fails on purpose. Remove the old
`CASHFREE_*` variables; nothing reads them any more.

- Test mode only until launch: use `rzp_test_` keys. The mode shown to the
  browser comes from the key prefix; there is no separate mode setting.
- Only the key id reaches the browser. The key secret and the webhook secret
  stay on the server.
- Razorpay Dashboard → Webhooks: URL `https://<backend host>/api/payments/webhook/`,
  events `payment.captured`, `order.paid`, `payment.failed`, and a secret
  that you then put in `RAZORPAY_WEBHOOK_SECRET`.
- `python manage.py reconcile_payments` re-checks recent unfinished orders.
  It is idempotent and silent when nothing changed; Phase 5 schedules it
  (every few minutes).
- Old Cashfree payments stay in the billing history (provider `CASHFREE`)
  and are never sent to Razorpay.
