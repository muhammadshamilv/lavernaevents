# 19. Load-test re-run on the fixed code

**Date:** 2026-12-17/18. **Branch:** `chore/load-test-rerun`, from `origin/main` 7782e3d
(PR #50 load-test kit, PR #51 selfie hardening, PR #52 delete file cleanup). **No application code was changed for this re-run.**
Baseline: run `20261217-205525` and the diagnostic runs `20261217-213426` / `20261217-214730`, reported in
`docs/18_LOAD_TEST_REPORT.md` (not changed by this re-run).

> **Read this first.** Every number here comes from **one run on one laptop** (the same laptop as the
> baseline), not from the Hostinger VPS. Selfies are **generated images without a real face**
> (`loadtest/fixtures/faces/` is empty), so real face encoding, matching and group photos were **not
> exercised**. Treat the numbers as "before vs after on the same machine", not as production capacity.

## 1. Runs

| Run | What | gunicorn | Machine load at start (1/5/15 min) | Result |
|---|---|---|---|---|
| `20261217-231833-smoke` | kit check of the new selfie-pool mode | 3×2 + selfie pool 2×1 | n/a | kit OK, numbers not used |
| **A** `20261217-232055` | all scenarios, the OLD crash setup | `--workers 3 --threads 2` (as baseline) | 1.71 / 1.51 / 1.22 | **upload and ramp INVALID** (disk full, see below); everything else valid |
| **A2** `20261218-001449` | `upload ramp` again, same flags as A | `--workers 3 --threads 2` | 0.53 / 0.98 / 1.50 | replaces A's upload and ramp |
| **B** `20261218-004334` | `selfie selfie_ramp` in the deploy topology | main 3×2, **selfie pool 2×1** behind **nginx** | 1.66 / 2.75 / 2.36 | valid |

**Run A's upload and ramp are invalid.** The laptop's disk filled up during run A: 128 uploads failed with
`OSError: [Errno 28] No space left on device` (370 of 500 stored), and the ramp's raw data was cut off.
Those two scenarios were run again in A2 with the same flags and throttle values. Run A's folder is kept
unchanged, and its report was regenerated with `report.py --replace upload=… --replace ramp=…` (A2).
The kit now refuses to start with less than 5 GB free (section 6).

Same machine for all runs and the baseline: Intel i5-1135G7 (8 threads), 31 GB RAM, 2.8 GB swap, Postgres 16
and Redis 7 in throwaway Docker containers, SMS mocked, local media storage, k6 2.4.0 in Docker. During the
runs the usual desktop programs were open (VS Code, Chrome, GNOME, the user's dev `runserver`/`vite`); the
load average before each run (table above) was 0.5–1.7 on 8 threads. Top processes are listed in each run's
`machine_load_start.txt`/`machine_load_end.txt` (their `ps` CPU figure is a lifetime average, at most 6 %).
Other programs' activity during the runs was not measured separately; the sampler's CPU column includes it.
Free disk never went below 3.66 GB after the space was freed (A2 and B).

**Throttle values (env only, all runs):** `THROTTLE_UPLOAD=200/min`, `THROTTLE_SEND=120/min`,
`THROTTLE_GUEST_PUBLIC=300/min`, `THROTTLE_ANON=600/min`, `THROTTLE_SELFIE=20/min`,
`THROTTLE_SELFIE_HOUR=120/hour` (checked in each run's `environment.json`). The baseline used the code
defaults (30, 30, 60, 120, 6/min, 40/hour).

## 2. Baseline vs now

| # | Scenario | Target | Baseline (docs/18) | Now | Result |
|---|---|---|---|---|---|
| 1 | Selfie, 3×2 workers (A): worker crashes | 0 | **46 SIGSEGV + 24 SIGABRT** | **0 SIGSEGV, 0 SIGABRT**, 0 SIGKILL, 0 timeouts (whole run A, also A2 and B) | **PASS** (B1 fixed) |
| 1 | Selfie, 3×2 (A): 5xx / dropped connections | 0 | 377 | 0 | **PASS** |
| 1 | Selfie, 3×2 (A): p95, 10 concurrent | < 10 s | 7.05 s | 10.89 s | **FAIL** |
| 1 | Selfie, 3×2 (A): p95, 20 concurrent | < 10 s | 16.32 s | 16.02 s | **FAIL** |
| 1 | Selfie, 3×2 (A): probe p95 while selfies run | < 1 s | 9.62 s | 12.48 s | **FAIL** (expected without the pool) |
| 1 | Selfie ramp, 3×2 (A) | find the limit | stopped at 10 concurrent by 5xx | no 5xx up to 35; stopped by p95 > 20 s (26.6 s at 30) | no crash; still slow |
| 2 | Selfie pool + nginx (B): crashes, app 5xx | 0 | n/a | 0 in both pools, 0 5xx from the app | **PASS** |
| 2 | Selfie pool + nginx (B): probe p95 (health + RSVP page) while selfies run (B2) | < 1 s | 9.62 s | **32 ms** (10→20 concurrent), 29 ms (ramp to 40) | **PASS** (B2 fixed) |
| 2 | Selfie pool + nginx (B): admitted selfie p95, 10 / 20 concurrent | < 10 s | 7.05 s / 16.32 s | 7.24 s / 6.45 s; ramp to 40: 6.17 s | **PASS** |
| 2 | Selfie pool + nginx (B): busy answers | JSON + `Retry-After: 30` | n/a | 3,630 × 503, all JSON with `Retry-After: 30` (0 malformed); all from `limit_conn`, 0 from `limit_req` | **PASS** |
| 2 | Selfie pool + nginx (B): share of selfie attempts refused as busy, 10→20 concurrent | measured | n/a | **82 %** (1,513 of 1,844 regular selfie requests) | measured, see 4.2 |
| 2 | ~8 MB camera selfies (B): answered | all | n/a | 6 of 6 (3 × 1 file, 3 × 3 files), 0 gave up after busy retries; p95 12.06 s | **PASS** |
| 2 | Selfie pool memory (B) vs `MemoryMax=1536M` | < 1536 MB | n/a | **cgroup peak 894 MB** (58 %); largest worker 500 MB RSS; no swap | **PASS** |
| 3 | Real faces: detected / matched / group | measured | not run | **not run: `loadtest/fixtures/faces/` is empty** | **NOT VERIFIED** |
| 4 | Upload 5 × 100 photos (A2) | all succeed | 152 / 500 (342 × 429) | **500 / 500** (0 errors); all 500 stored and face-scanned, 0 missing files | **PASS** (B3 fixed) |
| 4 | Upload: face-scan queue drains (A2) | drains | 224 s for 152 photos | 884 s for 500 photos | **PASS** |
| 4 | Upload: Celery worker memory (A2) | < 2 GB | 494 MB | 491 MB | **PASS** |
| 4 | Bulk send, single (A) | 500 reached, no duplicates, quota = sent | 500 / 500, PASS | 500 / 500, 0 duplicates, quota 500 = sent 500 = mock 500 | **PASS** |
| 4 | Bulk send, double (A) | every guest reached | **150 / 500** (stopped at 150) | **500 / 500**, 0 duplicates, quota 500 = sent 500 = mock 500 | **PASS** (B4 fixed) |
| 4 | RSVP from one IP (A, venue Wi-Fi) | measured | **28 % refused** (46 of 166 × 429) | **0 %** (0 of 168) | **PASS** (B5 fixed for this load) |
| 4 | Selfie from one IP (A, venue Wi-Fi, 20 s) | measured | 9 of 16 refused (429) | 0 of 10 refused | **PASS** (B5) |
| 5 | Delete paths reachable through the app and admin panel (A) | 0 files left | several paths left files (B6) | **8 of 8 leave 0 files** | **PASS** (B6 fixed) |
| 5 | Django `/admin/` delete paths (A) | 0 files left | left files | delete is now **switched off** there; the check script still calls the internal methods directly and reports files left (section 4.4) | **PASS (path closed)** |
| 6 | RSVP burst (A): errors / `rsvp_get` p95 / `rsvp_post` p95 | < 1 %, < 1 s | 0 %, 38 ms, 46 ms | 0 %, 42 ms, 51 ms | **PASS** |
| 6 | Login + dashboard (A): errors / `login` p95 | < 1 %, < 1.5 s | 0 %, 1.36 s | 0 %, 843 ms | **PASS** |
| 6 | Login + dashboard (A): `me` / `overview` / `invitation_overview` / `event_dashboard` / `event_charts` p95 | < 500 ms | 33 / 39 / 50 / 39 / 32 ms | 71 / 82 / 102 / 84 / 86 ms | **PASS** |
| 6 | Ramp, mixed traffic (A2) | find the limit | sustainable to about 172 req/s; 1 dropped connection | sustainable to about 174 req/s; 0 errors in 63,649 requests | same limit |

## 3. Details

### 3.1 Item 1: the old crash setup (3 workers × 2 threads), run A

- `gunicorn-error.log`: `was sent SIGSEGV` 0, `was sent SIGABRT` 0, `was sent SIGKILL` 0, `WORKER TIMEOUT` 0
  (`gunicorn-error.crashes.json`). Baseline: 46 + 24. The dlib lock (PR #51) removes the crash.
- Without the separate pool, selfies still slow down everything on the same workers: the probe p95 went
  from 9.62 s to 12.48 s. The lock lets only one dlib call run per process at a time, so the second
  thread of a worker now waits instead of crashing. Requests that used to fail (377 dropped) now finish,
  slowly. This is why production must route selfies to their own pool (item 2), not run them on the web
  workers.
- Of 470 selfies, 376 answered 400 `no_face_detected` and 94 answered 200, where the detector found a false
  "face" in a generated image, so encoding and matching ran for those.

### 3.2 Item 2: deploy topology, run B

- **Setup:** main gunicorn `--workers 3 --threads 2` on 127.0.0.1:18000, and a selfie gunicorn with
  `laverna-selfie.service`'s flags (`--workers 2 --threads 1 --timeout 60 --max-requests 500`) on
  127.0.0.1:18001 under `MemoryMax=1536M` (systemd user scope). nginx 1.30.9 (`nginx:stable-alpine`, host
  network) runs on 127.0.0.1:18080 with a config **rendered from `deploy/nginx/laverna.conf`**: only the
  upstreams (TCP instead of unix sockets), the listen line and the TLS/redirect lines differ
  (`nginx/laverna.diff` in the run folder; a kit test checks the selfie location is identical).
  k6 spread its connections over 127.0.1.1–127.0.1.250, so nginx's per-IP `limit_req` saw many
  clients.
- **Routing:** the selfie pool's access log has all 586 selfie POSTs and the main pool has 0. GET on the
  scan page and the probes went to the main pool.
- **B2:** probe p95 32 ms (health 2.7 ms, RSVP page 36 ms) while 10 and then 20 guests searched; baseline
  9.62 s. During the ramp to 40 concurrent: 29 ms.
- **Busy answers:** the nginx error log has 3,630 `limiting connections` and 0 `limiting requests`, so every
  refusal came from the selfie cap of 5, not from per-IP limits. k6 checked each one: JSON body and
  `Retry-After: 30`.
- **Admitted selfies:** p95 7.24 s (10 concurrent), 6.45 s (20 concurrent), 6.17 s (ramp to 40). The pool
  never queued more than 5, so latency stays flat while the refusals grow.
- **Camera-sized selfies:** 4 generated JPEGs of 4000×3000 at 7.80–7.93 MiB (just under the 8 MiB limit),
  sent as 3 × 1-file and 3 × 3-file requests. 6 of 6 answered 200 after 21 busy refusals in total (retried
  every 5 s), with p95 12.06 s. **Peak memory of the selfie pool's cgroup: 894 MB of 1,536 MB** (the cgroup
  counts page cache too); largest single worker 500 MB RSS; no swap used. The main pool stayed at
  281 MB RSS in total.
- The main pool's 2 new worker PIDs during the ramp are `--max-requests` recycles ("Autorestarting
  worker"), not crashes.

### 3.3 Item 4: throttles at the proposed env values

- **Upload (A2):** 505 requests, 0 % failed, p95 1.13 s; 500 of 500 photos stored and face-scanned (verify:
  0 missing files). The scan queue drained in 884 s (about 0.57 photos/s with worker concurrency 2;
  baseline about 0.68/s for 152 photos). So an organizer who uploads 500 photos waits about 15 minutes
  until every photo is searchable on this laptop.
- **Bulk send (A):** single and double both reached 500 of 500 guests, 0 duplicate sends, 0 duplicate SMS
  at the mock, quota used = SMS sent = mock count (1,000 mock SMS in total).
- **Shared IP (A):** RSVP from one IP at 50 guests/min: 0 of 168 refused (baseline 46 of 166). Selfie from
  one IP, 20 s: 0 of 10 refused (baseline 9 of 16). This load is below the new per-IP limits. A bigger
  venue (more than about 100 guests answering in the same minute from one IP) was not tested.

### 3.4 Item 6: comparison scenarios

RSVP burst and the ramp are unchanged within run-to-run noise (ramp limit 172 → 174 req/s). Login p95 went
down (1.36 s → 843 ms), and the dashboard reads went up (33–50 ms → 71–102 ms p95) but stay far under
500 ms. From one run each, these differences are noise, not a change in the code.

## 4. What still needs attention

1. **Selfies must never run on the web workers.** With 3×2 and no pool (run A), nothing crashes any more,
   but every page slows to 12 s p95 while 10–20 guests search. Only the pool + nginx routing (run B) fixes
   B2. Check on the VPS that nginx really sends `POST /api/qr/<token>/selfie/` to the selfie socket.
2. **The selfie cap turns most attempts into "busy" at 20 concurrent guests.** The 2-worker pool handled
   about 0.8 selfies/s on this laptop (586 POSTs admitted in about 12.6 min of load), so 82 % of regular selfie requests at 10→20
   concurrent searchers got the 503 and must retry after 30 s. That keeps the site fast, but guests wait.
   The scan page shows its own fixed "temporarily unavailable" text (noted in PHASE_LOG); a retry hint or
   automatic retry would help. Whether 2 workers are enough must be decided on the VPS with real faces.
3. **Big selfies:** about 12 s each and about 0.9 GB peak for the pool with 3-file requests. The cap is not
   reached, but real 8 MB photos with real faces (encoding with 10 jitters) will be slower and may use more
   memory.
4. **Django `/admin/` delete, and the check script.** `check_file_cleanup.py` calls
   `ModelAdmin.delete_model` / `delete_queryset` directly, so it bypasses the permission check and still
   reports files left for 6 Django-admin cases. Through the real admin these paths are closed: a separate
   check (`config.test_settings`, no database writes) showed `has_delete_permission` = False **even for a
   superuser**, and no "delete selected" action, for Event, User, Guest, GalleryMedia and
   InvitationTemplate. If delete is ever switched back on there, those methods still leave files. The
   check script was not changed in this re-run; it could learn to report "closed" for these cases.

## 5. Not verified

- **Real faces:** `loadtest/fixtures/faces/` is empty. Face detection ran on generated images; encoding and
  matching ran only on false detections (94 in A; 121 in B, including the 6 camera-sized ones). Real matches, group selfies and the
  "detected / matched / group" numbers were **not measured**.
- **Laptop, not the VPS; single run per scenario.** The load generator, the app, Postgres, Redis and nginx
  share one CPU. No variance was measured; differences of a few tens of percent are within noise.
- **nginx:** run in Docker over TCP and plain HTTP; the VPS uses unix sockets, TLS and http2. The k6 clients
  came from 127.0.1.x, not real public IPs, so the per-IP `limit_req` did not trigger (0 times), and its
  behaviour with real clients was not tested.
- **MemoryMax** was enforced by a systemd **user** scope, not by the system unit; the OOM-kill path inside
  the pool was not triggered (the peak was 58 % of the cap).
- **Real 8 MB phone photos** (real EXIF, real faces) were not used; the camera-sized selfies are generated.
- The **background scan thread** (only without Celery) can still run dlib beside a selfie in one web process;
  Celery was on in all runs, so this was not exercised.
- Larger shared-IP crowds than the scenarios (more than 50 guests/min from one IP for RSVP, longer than 20 s
  for selfies) were not tested at the new throttle values.
- Bulk send to real Fast2SMS (latency, provider rate limits): SMS was mocked (about 300 ms).
- R2 / S3 storage: local file storage only.

## 6. Kit changes on this branch (load-test kit only)

- `LOADTEST_SELFIE_POOL=1` mode in `loadtest/run.sh`: the selfie pool and nginx described above, with a
  separate sampler (`resources-selfie-pool.csv`, `gunicorn_cgroup_peak_mb`) and crash counts per gunicorn log
  (`*.crashes.json`).
- `loadtest/nginx/render_conf.py` + `loadtest/test_nginx_conf.py`: the rendered config keeps the deploy file's
  selfie location, maps, zones and busy handler byte for byte.
- `loadtest/k6/selfie.js`: `SELFIE_BUSY_EXPECTED` (nginx busy 503 counted apart and checked) and `SELFIE_BIG`
  (camera-sized selfies, 1 and 3 files per request); `seed.py --big-selfies`; `images.camera_selfie()`.
- `run.sh` removes the throwaway containers **with their volumes** (`docker rm -f -v`), refuses to start below
  5 GB free (`LOADTEST_MIN_FREE_GB`), and logs the free space at start and end, plus a machine-load snapshot.
  The pre-flight check was tested on the full disk: it refused with exit 2 and started nothing.
- Checks: kit unit tests 37 OK; `run.sh` shellcheck clean; `nginx -t` OK for the rendered config.

Run folders (git-ignored, on the laptop): `loadtest/results/20261217-232055/`, `20261218-001449/`,
`20261218-004334/`, each with `REPORT.md`, `environment.json`, k6 summaries, resource samples and logs.
