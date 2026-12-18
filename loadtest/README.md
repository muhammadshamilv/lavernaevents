# Load-test kit

Measures the web backend under the loads we expect at launch and writes
`docs/18_LOAD_TEST_REPORT.md`. Tool: **k6** (`grafana/k6:2.4.0`, run in Docker;
nothing is installed and nothing is added to `requirements.txt`).

## Safety (read first)

- **Targets:** `guard.py` allows only `localhost`/`127.0.0.1`/`::1`. Any other host must be listed
  exactly in `LOADTEST_ALLOWED_HOSTS` **and** the run needs `LOADTEST_CONFIRM=yes`. Production and
  test-hosting domains (`lavernaevents.com`, `*.supabase.co`, `*.onrender.com`, `*.pages.dev`) are
  refused even when listed. Ports 5432, 5433 and 6379 are always refused.
- **Local runs never read `backend/.env`.** `lt_django/loadtest_settings.py` makes python-decouple read
  the process environment only, and forces every provider name: throwaway Postgres
  `127.0.0.1:55432`, throwaway Redis `127.0.0.1:56379`, local media storage in the run folder,
  dummy email backend, Razorpay test placeholder with payments off, and HTTP(S) proxies pointed at a
  closed port so any un-mocked outgoing call fails.
- **SMS is mocked:** `loadtest_app` replaces Fast2SMS's single HTTP function with `sms_mock.py`
  (about 300 ms latency, writes hashed numbers to `results/<run>/sms_mock.jsonl`). The guard refuses
  the run if the mock is not active, or if a live Razorpay key, a real Fast2SMS key, Brevo or SMTP is
  configured. It prints variable names only, never values.
- **Tagged data:** users `@loadtest.invalid`, mobiles `70001…`/`70002…`, events and templates
  `[LOADTEST] …`, plan slug `loadtest` (inactive). `cleanup.py` deletes exactly that.
- **No real faces:** photos and selfies are generated images. Face encoding and matching are only
  exercised if you put consented or synthetic face photos in `loadtest/fixtures/faces/`
  (git-ignored). Otherwise the report says that this path was not exercised.
- The backend test `common/test_loadtest_isolation.py` proves the project settings never load the mock.

## Local run (laptop baseline)

Needs Docker and the backend venv (`backend/venv`). From the repo root:

```bash
loadtest/run.sh --smoke all     # ~10 min kit check with tiny data
loadtest/run.sh all             # full baseline (about 1 h 15 min)
loadtest/run.sh rsvp login      # selected scenarios
LOADTEST_REPORT_OUT=docs/18_LOAD_TEST_REPORT.md loadtest/run.sh all
```

`run.sh` checks the target and the settings, starts `postgres:16` and `redis:7-alpine` (containers
`laverna-loadtest-pg`/`-redis`), migrates, seeds, starts gunicorn on `127.0.0.1:18000` with the deploy
unit's flags (`--workers 3 --threads 2 --timeout 90 --max-requests 2000`, override with
`LOADTEST_WORKERS`/`LOADTEST_THREADS`) and a Celery worker (`--concurrency 2`, under a 2 GB
`systemd-run --user --scope` like `MemoryMax=2G` when available), samples resources, runs the
scenarios, checks the results in the database, deletes the tagged data, stops everything and
**removes the containers** with their anonymous data volumes (`docker rm -f -v`; `--keep` leaves them).
It refuses to start with less than 5 GB free on the results folder or Docker's data folder
(`LOADTEST_MIN_FREE_GB`), and logs the free space at the start and the end of `run.log`. Results: `loadtest/results/<run>/` (git-ignored).

| Scenario | What | Targets |
|---|---|---|
| `rsvp` | ~490 guests open their link and answer over 8 min (peak 120/min) | errors < 1 %, p95 < 1 s |
| `rsvp_venue` | 100 guests from one IP (venue Wi-Fi) | measured (throttling) |
| `selfie` | 10 then 20 concurrent selfie searches + 5 req/s probe | no 5xx, p95 < 10 s, probe p95 < 1 s |
| `selfie_venue` | selfies from one IP | measured (throttling) |
| `selfie_ramp` | 1 → 40 concurrent selfies | finds the concurrency limit |
| `upload` | 5 organizers × 100 photos (~3 MB), 3 at a time, no retry; then wait for the face-scan queue | all succeed, queue drains, worker < 2 GB |
| `bulk` | 500-guest SMS bulk send, and the same send started twice at once | no duplicates, quota = SMS sent |
| `login` | 100 organizers log in and browse dashboards | p95 < 500 ms (login itself < 1.5 s) |
| `ramp` | mixed traffic +10 req/s every 30 s until 5 % errors or p95 > 2 s | finds the limit |
| `file_cleanup` | every delete path, checks which leave stored files behind | correctness |

### Selfie pool + nginx (deploy topology)

```bash
LOADTEST_SELFIE_POOL=1 loadtest/run.sh selfie selfie_ramp
```

Adds, locally only, what the deploy kit runs for guest selfies:

- a second gunicorn on `127.0.0.1:18001` with `laverna-selfie.service`'s flags (`--workers 2 --threads 1
  --timeout 60 --max-requests 500`), under `MemoryMax=1536M` (systemd user scope when available);
- nginx (`nginx:stable-alpine`, container `laverna-loadtest-nginx`, host network) on `127.0.0.1:18080`
  with a config **rendered from `deploy/nginx/laverna.conf`** by `nginx/render_conf.py`. Only the
  upstreams (TCP instead of unix sockets), the listen line and the TLS/redirect lines change; the run
  folder keeps the rendered file, a diff against the deploy file and the `nginx -t` output.
  `test_nginx_conf.py` checks that the selfie location, the maps, the busy handler and the zones are
  identical to the deploy file.

The selfie scenarios then go through nginx; k6 spreads its connections over `127.0.1.1–127.0.1.250`
(`--local-ips`) so nginx's per-IP `limit_req` sees many clients. nginx's own JSON 503 "busy" is counted
as `selfie_busy` (each one checked for `Retry-After: 30` and JSON; any other 5xx still fails), and the
latency targets use `selfie_admitted` (answers from the pool). The `selfie` scenario adds 6
camera-sized selfies just under the 8 MiB limit (seed `--big-selfies 4`; 1 and 3 files per request,
retried while busy). A second sampler writes `resources-selfie-pool.csv` with the pool's cgroup memory
(`gunicorn_cgroup_peak_mb`, compare with the 1536M cap). Crash counts per pool: `*.crashes.json`.
Every run also writes `machine_load_start.txt`/`machine_load_end.txt` (load average, top processes).

Other files: `seed.py`, `cleanup.py` (dry run by default), `verify.py` (after-run database checks),
`sampler.py` (CPU, RAM, swap, gunicorn workers/RSS/restarts, Celery RSS and cgroup memory, DB
connections, queue length, photos waiting for a scan), `report.py` (writes the report; `--notes`
adds the written parts: a notes file can hold `<!-- report:NAME -->` sections `preamble`, `memory`
(replaces the automatic section 6), `analysis` (sections 7–8), `staging` (added to section 9) and
`caveats`), `check_file_cleanup.py`, `test_guard.py`, `test_report.py` (notes sections; and, when the
2026-12-17 run folders are present, that `docs/18` equals a fresh regeneration):

```bash
backend/venv/bin/python -m unittest discover -s loadtest -p 'test_*.py'
```

## Staging VPS

Only after staging exists, with **staging** env values: no live Razorpay key, `FAST2SMS_API_KEY` and
`BREVO_API_KEY`/`EMAIL_HOST` empty (the guard refuses otherwise), a staging database (never the
production one).

1. Copy `loadtest/` to the VPS (for example `/srv/laverna/loadtest`).
2. Client IPs: either set `PROXY_SHARED_SECRET` on staging and pass the same value as
   `LOADTEST_PROXY_SECRET` (each virtual user then has its own IP, like real guests), or raise the
   throttles **through the environment only**, for example `THROTTLE_GUEST_PUBLIC=100000/min`,
   `THROTTLE_ANON=100000/min`, `THROTTLE_LOGIN=100000/min`, `THROTTLE_SELFIE=100000/min`,
   `THROTTLE_SELFIE_HOUR=100000/hour`, then restart `laverna-web`. Never change throttles in code.
   Put the values back afterwards.
3. On the VPS: seed, start the sampler, and after the run clean up:
   ```bash
   cd /srv/laverna/current/backend && set -a && . /srv/laverna/shared/laverna.env && set +a
   export LOADTEST_CONFIRM=yes PYTHONPATH=.:/srv/laverna/loadtest
   venv/bin/python /srv/laverna/loadtest/seed.py --remote --run-dir /srv/laverna/loadtest/results/staging-seed
   venv/bin/python /srv/laverna/loadtest/sampler.py --out /srv/laverna/loadtest/results/staging-seed/resources.csv \
     --gunicorn-pid "$(systemctl show -p MainPID --value laverna-web)" \
     --celery-pid "$(systemctl show -p MainPID --value laverna-worker)" \
     --psql 'sudo -u postgres psql -d laverna -tAc' --db-name laverna --redis redis-cli &
   # ... run k6 from your machine (step 4) ...
   kill %1; venv/bin/python /srv/laverna/loadtest/cleanup.py --remote --apply
   ```
4. On your machine, with the copied `staging-seed/` folder:
   ```bash
   LOADTEST_TARGET=https://staging.<domain> LOADTEST_ALLOWED_HOSTS=staging.<domain> LOADTEST_CONFIRM=yes \
   LOADTEST_ORIGIN=https://staging.<domain> LOADTEST_PROXY_SECRET=<if step 2 used the secret> \
   LOADTEST_HOST_KIND='staging VPS' loadtest/run.sh --remote --seed-dir staging-seed all
   ```
   The bulk send is skipped on a remote target (it would need the SMS mock on staging; set
   `LOADTEST_ALLOW_REMOTE_SEND=yes` only if staging runs it). `file_cleanup` is local only.
5. Send back `loadtest/results/<run>-remote/` together with the VPS `resources.csv`.
