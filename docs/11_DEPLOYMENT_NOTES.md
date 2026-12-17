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

Web security (Phase 5A): with `DJANGO_DEBUG` off the backend also refuses to
start if `DJANGO_ALLOWED_HOSTS` has a wildcard or only localhost, if
`CSRF_TRUSTED_ORIGINS` / `CORS_ALLOWED_ORIGINS` hold non-https origins, or if
`AUTH_COOKIE_SAMESITE` is not Lax/Strict. **`CSRF_TRUSTED_ORIGINS` must include
the frontend domain** (the frontend origin from `FRONTEND_URL` is also accepted):
a cookie-authenticated write whose `Origin`/`Referer` is not the API's own host,
a trusted origin or the frontend returns 403. HSTS defaults to one year
(`SECURE_HSTS_SECONDS=0` switches it off). Refresh tokens rotate on every
refresh; `REFRESH_REUSE_GRACE_SECONDS` (default 30) lets a second tab reuse the
old token briefly.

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

## 3. Hostinger VPS (outline; the full guide is docs/14_HOSTINGER_VPS_GUIDE.md, templates in deploy/)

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

## 5. Security headers and frontend variables

### Frontend variables (names only, set in Cloudflare Pages or the build host)

`VITE_API_BASE_URL`, `VITE_API_ORIGIN`, `VITE_SITE_ORIGIN` (canonical links,
robots.txt, sitemap.xml; default `https://lavernaevents.com`, so set it to the
real address while the site is still on `*.pages.dev`), `VITE_DEFAULT_COUNTRY_CODE`,
`VITE_FACE_DATA_RETENTION_DAYS` (keep equal to the backend's
`FACE_DATA_RETENTION_DAYS`), `VITE_LEGAL_NAME`, `VITE_LEGAL_ADDRESS`,
`VITE_GRIEVANCE_NAME`, `VITE_GRIEVANCE_EMAIL`, `VITE_CONTACT_*`, `VITE_SOCIAL_*`.
The "Who we are" and "Grievance Officer" parts of the legal pages stay hidden
until their variables are set.

### Headers

`frontend/public/_headers` carries these for Cloudflare Pages (it is copied into
the build). On the VPS put the same in the nginx `server` block that serves the
frontend files:

```nginx
add_header X-Frame-Options "DENY" always;
add_header X-Content-Type-Options "nosniff" always;
add_header Referrer-Policy "strict-origin-when-cross-origin" always;
add_header Permissions-Policy "camera=(self), microphone=(), geolocation=()" always;
# Start with a short max-age (for example 300) until HTTPS works everywhere,
# then raise it to 31536000.
add_header Strict-Transport-Security "max-age=31536000" always;
add_header Content-Security-Policy-Report-Only "default-src 'self'; script-src 'self' https://checkout.razorpay.com; frame-src https://api.razorpay.com https://checkout.razorpay.com; connect-src 'self' https://api.razorpay.com https://lumberjack.razorpay.com; img-src 'self' data: blob: https:; media-src 'self' blob: https:; style-src 'self' 'unsafe-inline'; font-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'" always;

location ~ ^/(respond|scan)/ {
    add_header X-Robots-Tag "noindex, nofollow" always;
    # add_header does not inherit into a location that sets its own: repeat
    # the headers above here, and serve index.html (try_files $uri /index.html).
}
```

- `X-Frame-Options: DENY` is enforced. The CSP is **Report-Only**: it does not
  block anything yet.
- The Razorpay hosts (`checkout.razorpay.com`, `api.razorpay.com`) are the ones
  the checkout script and frame use; the `lumberjack.razorpay.com` entry is a
  guess from Razorpay's checkout, not verified. Test a payment in the browser
  and read the console for "Report-Only" messages before enforcing.
- `img-src` and `media-src` allow any `https:` because the media host is not
  fixed yet. When the R2 public domain is known, replace `https:` with it
  (`AWS_S3_CUSTOM_DOMAIN`), and the Supabase/Render hosts are no longer needed.
- Fonts are served from this site, so `font-src 'self'` is enough.
- To tighten: add a `report-uri`/`report-to` endpoint, watch for a week, fix what
  is reported, then rename the header to `Content-Security-Policy`.
  `'unsafe-inline'` for styles can go once inline `style=` attributes are removed.
- `Permissions-Policy: camera=(self)` keeps the selfie camera working.
- The `/api` proxy function's responses are not covered by `_headers`.
