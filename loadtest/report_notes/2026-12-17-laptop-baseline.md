<!--
Hand-written parts of docs/18, placed by loadtest/report.py:
  report:preamble  after the title line
  report:memory    body of section 6 (replaces the automatic estimate)
  report:analysis  sections 7 and 8 (text before the first marker also counts as analysis)
  report:staging   appended to section 9
  report:caveats   "- " lines appended to section 10
-->

<!-- report:preamble -->

**Revised after review (2026-12-17):** the login target (section 2), the memory budget (section 6), B5, B7, the new B8, R1–R5, the client-IP check in section 9 and the last caveats were rewritten from the same run data and a code check. They live in `loadtest/report_notes/2026-12-17-laptop-baseline.md`, so `report.py` reproduces them.

<!-- report:memory -->

Written by hand from the sampler data. The automatic estimate (every worker at the 640 MB selfie peak) overstated the main pool, and "86 MB per worker" holds only for light traffic.

**Measured per web worker** (sampler, 1 s rows; RSS):

| Traffic | Largest worker | Average over the 3 workers | Source |
|---|---:|---:|---|
| RSVP, bulk send, login + dashboards | 85–86 MB | about 85 MB | runs a, a2, d, e |
| Photo upload (3 MB JPEGs decoded for thumbnails) | **319 MB peak**, 205 MB mean over the run | **216 MB peak**; settles at about 150 MB afterwards (Python keeps the memory) | run `20261217-214730` |
| After a selfie, `--threads 1` | 446–454 MB | n/a | b4/b5, run `20261217-213426` |
| After a selfie, `--threads 2` (two dlib calls at once) | 593–640 MB | n/a | b, b2, b3 |
| Face library import alone (`import face_recognition`) | +125 MB | n/a | measured in the backend venv; one detection on a 1600×1200 image adds 57 MB more |

The upload peak had **no** face library loaded (uploads only import OpenCV, about 16 MB). A main worker that also serves the organizer's face-scan status loads the library (B8) and can reach about **450 MB**.

**Budget for 8 GB** (assumed, not measured: Postgres shared_buffers + connections 0.7 GB, Redis 0.1 GB, nginx + OS 0.6 GB; 15 % headroom on top):

| Part | Budget | Basis |
|---|---:|---|
| Main pool: 3 workers × 320 MB + master | 1.0 GB | upload peak 319 MB; **1.4 GB** (3 × 450 MB) until B8 is fixed |
| Selfie pool: 2 workers × 500 MB (`--threads 1`) + master | 1.0 GB | measured 454 MB; 3 workers = 1.5 GB |
| Celery worker (concurrency 2) | 2.0 GB cap | measured peak 494 MB (cgroup), 634 MB RSS |
| Postgres + Redis + nginx + OS | 1.4 GB | assumed |
| **Total with the Celery cap** | **5.4 GB**, 6.2 GB with headroom | 6.7 GB with headroom if B8 is not fixed |
| Total at measured peaks | about 4.0 GB | |

**4 GB:** 85 % of 4 GB is 3.5 GB; the main pool, Postgres, Redis and OS already take 2.4 GB, leaving 1.1 GB for the selfie pool and Celery together. One selfie worker (0.5 GB) plus Celery at its measured 0.5–0.6 GB fills that with no headroom. 4 GB is therefore a fallback only: one selfie worker (cap 2–3 in flight, R3), Celery `--concurrency 1`, B8 fixed.

(CPU, not memory, limits the selfie pool: see R1–R3.)

<!-- report:analysis -->

## 7. Findings: bugs and bottlenecks

Nothing below has been fixed. Each item has its evidence and a proposed fix that waits for approval.
Throttle changes are proposed **through environment variables only**.

### B1. Concurrent selfie searches crash web workers (blocker)

**Evidence.** Baseline run `20261217-205525` (`--workers 3 --threads 2`, the deploy unit's flags):
during the 7-minute selfie scenario gunicorn logged **46 × SIGSEGV and 24 × SIGABRT**, i.e. 68 new
worker processes. 219 of 581 selfie requests and 118 of 2,088 probe requests (health check and RSVP
page, not selfie related) failed with "connection reset by peer"/EOF: a crashing worker takes down the
request on its other thread too. The diagnostic run `20261217-213426`, identical except
`--threads 1`, had **0 crashes and 0 failed requests** under the same load (sections b4/b5). The smoke
run (2 concurrent selfies) never triggered it.

**Cause.** `qr_codes/services.py` calls `face_recognition.face_locations()` / `face_encodings()`
(dlib) with no lock. With gthread workers two selfies can run inside dlib in one process at the same
time, and dlib's detector/encoder are not safe for that. The Celery face scan is not affected (prefork
processes, one task each).

**Proposed fix.** (a) A process-wide `threading.Lock` around the dlib calls in
`qr_codes/services.py` (small, safe, keeps `--threads 2` for everything else); and (b) the selfie pool
of recommendation R1, so dlib never runs in the main workers at all.

### B2. Selfie search slows the whole site down

**Evidence.** With `--threads 1` (no crashes), 10 concurrent selfies gave selfie p95 6.1 s and the
probe (health + RSVP page) p95 **8.5 s, median 3.3 s**; at 20 concurrent selfie p95 10.8 s. The
concurrency ramp (b5) shows the pool saturating at about **1.3 selfies per second** for 3 workers on
this laptop (about 1.1–2.5 s of CPU per selfie at low load); beyond that every extra concurrent
selfie only adds queueing, and ordinary pages queue behind it (probe p95 2 s at 10, 7.8 s at 20,
19 s at 40 concurrent). Selfies were generated images (section b): real faces add encoding with 10
jitters, so real selfies are at least this slow.

**Proposed fix.** A separate selfie pool with a concurrency cap (R1, R3). Moving selfie search to
Celery (asynchronous) would also isolate it, but the decision of 2026-12-17 was to keep it
synchronous; revisit only if the pool is not enough.

### B3. Photo upload: most of a 100-photo batch is refused

**Evidence.** Upload run `20261217-214730`: 5 organizers × 100 photos, 3 at a time like
`useUploadQueue.ts`: **342 of 500 uploads answered 429**; each organizer ended with 30–32 photos
stored. The `upload` throttle is 30/min per user; three parallel uploads of a 3 MB photo take about
0.3–2 s each on this machine, so the page reaches 30 within the first minute. The page does not retry,
so the organizer must press "Retry failed" repeatedly. (6 more uploads show as network errors: the
server answered 429 and closed the connection while the client was still sending the body; behind
nginx, which buffers the body, these arrive as plain 429s.) Uploads that were accepted were stored and
scanned (queue drained in 224 s for 152 photos, worker peak 494 MB of its 2 GB cap).

**Proposed fix.** Now, env only: `THROTTLE_UPLOAD=200/min` (the plan's storage limit stays the real
guard). Later (frontend): retry a 429 after its `Retry-After`/wait time instead of marking the photo
failed.

### B4. Bulk SMS send stops when two sends overlap; one send is close to the limit

**Evidence.** Bulk run: the single 500-guest send finished cleanly (500 of 500, quota 500 = SMS 500,
0 duplicates), but only because the mock waits about 300 ms per SMS (a 10-guest batch took 3.2–3.6 s,
about 18 batches/min). The same send started twice ("two tabs") made **both loops stop with 429 after
15 batches**: 150 of 500 guests reached, the page says "Sending was interrupted". No duplicate SMS
and the quota stayed exact (the send lock works). If Fast2SMS answers faster than about 180 ms per
SMS, a single send also passes 30 batches/min and stops.

**Proposed fix.** Env: `THROTTLE_SEND=120/min`. Frontend later: on 429 wait and continue from
`next_after_id` (safe: `skip_already_sent` prevents duplicates, as this run shows).

### B5. Guests behind one IP are throttled (venue Wi-Fi, carrier NAT)

**Evidence.** RSVP from one IP at 50 guests/min: **46 of 166 requests (28 %) answered 429**
(`guest_public` 60/min and `anon` 120/min per IP; each guest makes 2–3 requests). Selfie from one IP:
9 of 16 selfies refused in 20 s (`selfie` 6/min per IP). Indian mobile carriers put many users
behind shared addresses (CGNAT), so this happens outside venues too.

**Proposed fix.** Env: `THROTTLE_GUEST_PUBLIC=300/min`, `THROTTLE_ANON=600/min`,
`THROTTLE_SELFIE=20/min`, `THROTTLE_SELFIE_HOUR=120/hour`. Selfie CPU is protected by the pool cap
(R3), not by the per-IP limit.

**Scope check (code, `common/throttling.py` and every anonymous DRF route listed from the URL
resolver).** `RouteThrottle` applies a view's own scopes **and** the catch-all `anon` (per IP) to
every anonymous request; a request must pass all of them, so the strictest one wins and raising `anon`
never loosens a stricter scope. Signed-in requests use `user` (600/min) instead of `anon`.

| Scope | Anonymous endpoints |
|---|---|
| `guest_public` (+ `anon`) | `GET/POST /api/respond/<token>/` (RSVP page and answer), `.../calendar/`, `.../share/`, `.../opt-out/`, `GET /api/qr/<token>/`, `GET /api/reviews/` |
| `selfie` + `selfie_hour` (+ `anon`) | `POST /api/qr/<token>/selfie/` |
| `download` 60/min (+ `anon`) | `GET /api/qr/<token>/media/<id>/download/` |
| `login` 10/min per IP + `login_ident` 10/10 min per mobile | `POST /api/auth/login/`; `DeleteAccountView` also uses `login` |
| `register` 10/hour | `POST /api/auth/register/` |
| `otp` 10/min + `otp_ident` 20/hour | `verify-mobile`, `resend-otp` |
| `password_reset` 5/hour + `password_reset_ident` 5/hour | `forgot-password`, `reset-password` |
| `refresh` 60/min | `POST /api/auth/refresh/` |
| **`anon` only** | `POST /api/auth/logout/`, `GET /api/memberships/plans/`, `GET /api/memberships/plans/<slug>/` |
| none (signature-checked) | `POST /api/payments/webhook/` (exempt) |
| none (plain Django views, outside DRF) | `/api/health/`, `/api/health/ready/` |

Login, OTP and password reset keep their own stricter per-IP and per-mobile scopes, so
`THROTTLE_ANON=600/min` does not affect them. Only logout and the two plan pages fall back to `anon`
alone; all three are cheap, read-only or cookie-clearing, so 600/min per IP is acceptable for them.
Two side notes, not changed: DRF checks permissions before throttles, so anonymous calls to
protected endpoints answer 401 without being counted; and the `download` scope (60/min per IP) was
not measured from one shared IP: a venue of guests downloading their photos could reach it (check on
staging).

### B6. Several delete paths leave stored files behind (section 4)

**Evidence.** `check_file_cleanup.py` ran 14 delete paths for real. Correct: organizer event delete,
delete-my-account, admin-panel user delete, gallery media delete, organizer custom-template delete.
Wrong: admin-panel template delete (preview/background images stay), organizer guest delete
(invitation card image and PDF stay), and every Django `/admin/` delete (event page and "delete
selected", user, gallery media, template, guest). Admin-panel user delete **fails** for an organizer
whose own template was used for a card (`Invitation.template` is PROTECT), with the misleading
message "This user has payment or other records that must be kept".

**Proposed fix (approved for a separate branch `fix/delete-file-cleanup`, not started):**
`delete_guest` and admin `delete_template` remove their files after the commit; admin `delete_user`
deletes the user's events first, then the user, with a correct message when real payment rows block
it; the Django `/admin/` delete action is removed for Event, User, Guest, GalleryMedia and
InvitationTemplate; a test per path. The weekly orphan sweep (`sweep_orphan_files`, report only)
remains the backstop.

### B7. Login costs about 0.4 s of CPU (by design; accepted)

**Evidence.** 100 organizers logging in within 30 s: login p95 **1.36 s** (p50 0.72 s); one
PBKDF2 hash takes 414 ms here (Django 6 default, 1,500,000 iterations). Dashboard pages stayed fast
(p95 32–50 ms) but their p99 rose to 230–490 ms while logins held the threads. Not a bug.

**Decision (2026-12-17).** Keep PBKDF2 at Django's default; no Argon2, no change to the iterations.
The login target is **p95 < 1.5 s**, which the laptop run meets (1.36 s) with a small margin. A VPS
vCPU may hash more slowly than this laptop, so the staging run must confirm it.

### B8. The organizer's face-scan status loads the face library into main web workers

**Evidence (code).** `EventFaceScanView` (`GET` and `POST /api/events/<id>/gallery/face-scan/`,
`gallery/views.py`) calls `get_face_scan_summary()`, which calls
`face_search_available()`. That function calls `_load_library()`, which runs
`import face_recognition` and so loads dlib and its models just to answer "is it installed". The
library then stays in that worker until gunicorn recycles it. Measured in the backend venv: the import
alone adds **125 MB** RSS; `importlib.util.find_spec()` for the same modules adds 0 MB. The same
summary calls `video_scan_available()`, and every gallery upload calls it too (`_can_scan_video`):
that one imports OpenCV (`cv2`, +16 MB) for the same purpose.

**Proposed fix (not applied).** For the status only, check that the packages are installed without
importing them: `importlib.util.find_spec("face_recognition")`, `find_spec("face_recognition_models")`
and `find_spec("dlib")` all not `None` (and `find_spec("cv2")` for videos). Keep the real import
where faces are actually processed (Celery scan, selfie search), so a broken install still fails
there and shows as a FAILED scan. (The `GET` also uses `available` to decide whether to queue a scan;
with `find_spec`, an installed but broken library would queue scans that then fail, which is visible
and retryable.) Optional: the Celery worker records "library loaded OK" in the cache
after its first import, and the status shows that when present. **Saving:** about 125 MB per main
worker that serves the status page (up to about 375 MB for the 3-worker pool, or 3 × 141 MB with
OpenCV); a main worker then stays near its 320 MB upload peak instead of about 450 MB. With this
fixed, nginx no longer needs to send the status route to the selfie pool (R1).

### Ordinary traffic: plenty of headroom

RSVP burst (500 guests in 8 minutes): p95 38 ms (page) and 46 ms (answer), 0 errors, 494 of 500
guests answered (6 still reading when the run ended). Ramp (mixed RSVP, dashboard, health): p95 under
100 ms up to about **145 req/s**, under 1 s up to about **172 req/s**, past 2 s at about 182 req/s;
no errors at all, the limit is CPU queueing (89 % CPU, with k6 and Postgres on the same machine).
Launch-day RSVP peaks are a few requests per second. Postgres connections never passed 8 and swap
stayed at 0. A web worker uses about **86 MB** under this light traffic, but up to **319 MB** while
decoding uploaded photos (section 6); budget 320 MB per main worker.

## 8. Recommendations

**R1. Two gunicorn pools.** Keep the main service as it is (`--workers 3 --threads 2`); budget
**320 MB per worker** (upload peak), not 90 MB. Add a selfie service (for example
`laverna-selfie.service`, its own socket) with `--workers 2 --threads 1 --timeout 60 --max-requests 500`
and route `POST /api/qr/<token>/selfie/` to it in nginx. Each single-thread selfie worker costs about
**500 MB** once the library is loaded (measured 446–454 MB with `--threads 1`; the 640 MB peak was
two dlib calls in one worker with `--threads 2`). Until B8 is fixed, also route
`/api/events/<id>/gallery/face-scan/` to the selfie pool, so the main workers never load the library.
Add the B1 lock in any case.

**R2. VPS size: 8 GB RAM, 4 vCPU.** From the section 6 budget: main pool 1.0 GB (3 × 320 MB), selfie
pool 1.0 GB (2 × 500 MB), Celery cap 2 GB (measured 0.5–0.6 GB), Postgres, Redis, nginx and OS 1.4 GB:
**5.4 GB with the Celery cap, 6.2 GB with 15 % headroom** (6.7 GB if B8 is not fixed); about 4.0 GB
at measured peaks. That leaves about 1.8 GB spare on 8 GB, enough for a third selfie worker (+0.5 GB)
if staging shows the CPU for it. 4 GB is a fallback only (one selfie worker, Celery concurrency 1, B8
fixed, no headroom for an upload burst; section 6). This matches the launch checklist (≥ 4 GB, 8 GB
recommended).

**R3. Selfie concurrency cap (estimate until staging).** Little's law: in-flight selfies
L = throughput λ × mean time W, so W = L / λ.

- *Measured* (diagnostic run b4, 3 single-thread workers, which also served scan pages and the
  probe): at 10 VUs, λ = 1.27 selfies/s, L = 5.1 in flight, W = 4.05 s, p95 6.1 s; at 20 VUs,
  λ = 1.29/s, L = 10.1, W = 7.82 s (10.1 / 1.29 = 7.8 s, so the law holds), p95 10.9 s. Throughput
  stayed flat at about **1.28/s, so about 0.43/s per worker**, and p95 was **1.4–1.5 × the mean**.
  (The VU count is higher than L because each VU also loads the scan page and pauses 1–3 s.)
- *2 workers:* λ ≈ 0.86/s. The earlier "10 in flight" gives W ≈ 10 / 0.86 = 11.6 s mean, p95 about
  16–17 s: **it breaks the 10 s target**. For p95 < 10 s the mean must stay under about
  10 / 1.5 = 6.7 s, so L ≤ 6.7 × 0.86 ≈ 5.7: **cap 5 in flight** (W ≈ 5.8 s, p95 ≈ 8.7 s).
  Sustained capacity about 50 selfies/min.
- *3 workers:* λ ≈ 1.29/s, L ≤ 6.7 × 1.29 ≈ 8.6: **cap 8 in flight** (W ≈ 6.2 s, p95 ≈ 9.3 s), about
  77 selfies/min. That costs 0.5 GB more and a third CPU-bound process. On 4 vCPU, alongside 2 Celery
  face-scan processes and the main pool, it would compete for CPU during an event with uploads, so
  only choose it if staging shows CPU to spare.
- **Recommendation:** start with **2 workers, cap 5**. Use nginx `limit_conn` with a zone keyed on a
  constant (one counter for the whole site, not per IP) on the selfie location, `limit_conn_status 503`.
  Above the cap nginx answers 503 at once, and the scan page says "Busy, please try again in a minute".
- *Why only an estimate:* laptop cores, not VPS vCPUs (often slower per core); generated images (real
  faces add encoding with 10 jitters: the 200 answers averaged 3.9 s at L = 5 and 7.2 s at L = 10,
  close to the overall mean); the pool also served scan pages in that run. Re-derive from the staging
  run with real faces: measure λ at saturation, then cap = floor(6.7 s × λ).

**R4. Throttles (env only).** `THROTTLE_UPLOAD=200/min`, `THROTTLE_SEND=120/min`,
`THROTTLE_GUEST_PUBLIC=300/min`, `THROTTLE_ANON=600/min`, `THROTTLE_SELFIE=20/min`,
`THROTTLE_SELFIE_HOUR=120/hour`. These are starting values, to be checked again on staging. Scope
check (B5): raising `anon` does not loosen login, OTP, register, password reset or refresh, which keep
their own stricter scopes; only logout and the public plan pages rely on `anon` alone. They are only
safe once the client IP is right behind nginx (section 9); otherwise every guest shares one counter.

**R5. Order.** B1 (crash) is a launch blocker: lock + selfie pool before launch. B8 (status check
without importing dlib) is small and goes with B1. B3–B5: the env values now, frontend retry-on-429
in a later phase. B6 on its own branch. B7: decided, PBKDF2 stays, target p95 < 1.5 s.

**R6. Staging re-run** with real (consented or synthetic) face photos in `loadtest/fixtures/faces/`,
nginx in front, R2 storage and the R1 layout, using the commands in section 9.

### Run notes

- Baseline: run `20261217-205525` (all scenarios, deploy flags). Its upload step failed inside k6
  (a kit bug: k6 only lets a script open files that the first init pass opened; the smoke run used
  only 2 photos, so it did not show). After the fix, upload was measured alone in run
  `20261217-214730` (same machine, same flags). Diagnostic run `20261217-213426`: selfie scenarios
  with `--threads 1`, everything else identical.
- No face fixtures were supplied: every selfie number is from generated images (section b).
- All three runs used throwaway containers on 55432/56379, which were removed afterwards; the tagged
  data was deleted by `cleanup.py` at the end of each run (0 tagged users left).

<!-- report:staging -->

### Before the load run: check that two client IPs are throttled separately

Every per-IP throttle (B5, R4) depends on Django seeing the visitor's real address. On the VPS,
`deploy/nginx/proxy.conf` overwrites `X-Forwarded-For` with `$remote_addr` and
`deploy/env/laverna.env.example` sets `TRUSTED_PROXY_COUNT=1`; `get_client_ip()` then takes the last
address of `X-Forwarded-For`. A wrong setting puts every guest on one IP and turns every venue into
the a2/b2 result:

- `TRUSTED_PROXY_COUNT=0` (or the variable missing with DEBUG on): Django uses the socket address,
  which is nginx at 127.0.0.1, for everyone.
- Cloudflare's proxy (orange cloud) switched on without the real-IP setup
  (`docs/14_HOSTINGER_VPS_GUIDE.md`, section 9): every visitor appears as a few Cloudflare edge
  addresses.
- `TRUSTED_PROXY_COUNT` too high, or nginx appending instead of overwriting: the client can forge its
  IP with its own `X-Forwarded-For` header.

Run this check with the production client-IP settings (`PROXY_SHARED_SECRET` **unset**,
`TRUSTED_PROXY_COUNT=1`) and **before** any step that sets the secret for k6. A request with a
matching secret skips the `X-Forwarded-For` path, so the check would prove nothing. It uses
`GET /api/reviews/` (public, `guest_public` scope, no token needed):

```bash
# 1. On the VPS: lower the limit for the check only (env, not code), then restart laverna-web.
#    THROTTLE_GUEST_PUBLIC=5/min
# 2. Machine A (your laptop): 5 x 200, then 429.
for i in 1 2 3 4 5 6 7; do curl -s -o /dev/null -w '%{http_code} ' https://staging.<domain>/api/reviews/; done; echo
# 3. Same minute, machine B with a DIFFERENT public IP (phone hotspot, or curl from the VPS itself):
#    must answer 200. A 429 here means every visitor shares one counter.
curl -s -o /dev/null -w '%{http_code}\n' https://staging.<domain>/api/reviews/
# 4. Machine A again with a forged header: must still be 429 (nginx overwrites X-Forwarded-For).
curl -s -o /dev/null -w '%{http_code}\n' -H 'X-Forwarded-For: 203.0.113.9' https://staging.<domain>/api/reviews/
# 5. On the VPS: one key per real public IP; no key for 127.0.0.1, a Cloudflare address or 203.0.113.9.
redis-cli --scan --pattern '*throttle:guest_public:*'
# 6. Restore THROTTLE_GUEST_PUBLIC (unset it, or the R4 value) and restart laverna-web.
```

Pass: step 2 ends with 429, step 3 answers 200, step 4 answers 429, and step 5 lists exactly the two
real addresses. Record the result in the staging report. A fail is a launch blocker for the R4
throttle values.

<!-- report:caveats -->

- The selfie caps in R3 are Little's-law estimates from laptop throughput with generated images; the 2- and 3-worker pools were not run. The `download` throttle from one shared IP was not measured.
- B8's memory saving was measured as an import in the backend venv (125 MB, 16 MB for OpenCV), not by running gunicorn with the proposed change.
- Section 6 budgets for Postgres, Redis, nginx and the OS are assumptions, not measurements.
