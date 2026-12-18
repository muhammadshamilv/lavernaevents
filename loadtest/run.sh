#!/usr/bin/env bash
# LavernaEvents load-test runner. See loadtest/README.md.
#
#   loadtest/run.sh [--smoke] [--keep] [scenario ...]          # local (default: all)
#   LOADTEST_SELFIE_POOL=1 loadtest/run.sh [--smoke] selfie selfie_ramp   # deploy topology (below)
#   LOADTEST_TARGET=https://staging.example.org LOADTEST_ALLOWED_HOSTS=staging.example.org \
#     LOADTEST_CONFIRM=yes loadtest/run.sh --remote --seed-dir DIR [scenario ...]
#
# Scenarios: file_cleanup login rsvp rsvp_venue bulk selfie selfie_venue selfie_ramp upload ramp
#
# Local: starts a THROWAWAY postgres:16 on 127.0.0.1:55432 and redis:7 on
# 127.0.0.1:56379 (never 5432/5433/6379), gunicorn on 127.0.0.1:18000 with the
# deploy unit's flags, a Celery worker (2 GB cap through systemd-run when
# available), seeds tagged data, runs the scenarios with k6 in Docker, samples
# resources, then stops everything and removes the containers (--keep leaves
# them for inspection). Nothing in backend/.env is read.
#
# LOADTEST_SELFIE_POOL=1 (local only) adds the deploy kit's selfie topology: a
# second gunicorn on 127.0.0.1:18001 with laverna-selfie.service's flags under
# MemoryMax=1536M, and nginx (Docker, host network) on 127.0.0.1:18080 with a
# config rendered from deploy/nginx/laverna.conf (nginx/render_conf.py). The
# selfie scenarios then go through nginx (k6 spreads its connections over
# 127.0.1.x so nginx's per-IP limit_req sees many clients); camera-sized
# selfies are added (seed --big-selfies). Other scenarios still hit :18000.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LT="$REPO/loadtest"
BACKEND="$REPO/backend"
PY="$BACKEND/venv/bin/python"
K6_IMAGE="grafana/k6:2.4.0"
PG_IMAGE="postgres:16"
REDIS_IMAGE="redis:7-alpine"
PG_NAME="laverna-loadtest-pg"
REDIS_NAME="laverna-loadtest-redis"
PG_PORT=55432
REDIS_PORT=56379
APP_PORT=18000
WORKERS="${LOADTEST_WORKERS:-3}"
THREADS="${LOADTEST_THREADS:-2}"
WORKER_CONCURRENCY="${LOADTEST_WORKER_CONCURRENCY:-2}"
SELFIE_POOL="${LOADTEST_SELFIE_POOL:-0}"
SELFIE_PORT=18001
NGINX_PORT=18080
NGINX_NAME="laverna-loadtest-nginx"
NGINX_IMAGE="${LOADTEST_NGINX_IMAGE:-nginx:stable-alpine}"
SELFIE_FLAGS=(--workers 2 --threads 1 --timeout 60 --graceful-timeout 30 --max-requests 500 --max-requests-jitter 50)
SELFIE_MEMORY_MAX="1536M"
ALL_SCENARIOS=(file_cleanup login rsvp rsvp_venue bulk selfie selfie_venue selfie_ramp upload ramp)

SMOKE=0 KEEP=0 REMOTE=0 SEED_DIR=""
SCENARIOS=()
while (($#)); do
  case "$1" in
    --smoke) SMOKE=1 ;;
    --keep) KEEP=1 ;;
    --remote) REMOTE=1 ;;
    --seed-dir) SEED_DIR="$2"; shift ;;
    -h|--help) sed -n 2,16p "$0"; exit 0 ;;
    all) SCENARIOS=("${ALL_SCENARIOS[@]}") ;;
    *) SCENARIOS+=("$1") ;;
  esac
  shift
done
((${#SCENARIOS[@]})) || SCENARIOS=("${ALL_SCENARIOS[@]}")
for s in "${SCENARIOS[@]}"; do
  [[ " ${ALL_SCENARIOS[*]} " == *" $s "* ]] || { echo "unknown scenario: $s" >&2; exit 2; }
done

RUN_ID="$(date +%Y%m%d-%H%M%S)$( ((SMOKE)) && echo -smoke || true)$( ((REMOTE)) && echo -remote || true)"
RUN_DIR="$LT/results/$RUN_ID"
log() { printf '[%s] %s\n' "$(date +%H:%M:%S)" "$*" | tee -a "$RUN_DIR/run.log"; }

# ---------------------------------------------------------------- target guard
if ((REMOTE)); then
  TARGET="${LOADTEST_TARGET:?set LOADTEST_TARGET for --remote}"
else
  TARGET="http://127.0.0.1:$APP_PORT"
fi
"$PY" "$LT/guard.py" target "$TARGET" || { echo "refused by guard: nothing was started" >&2; exit 2; }
((SELFIE_POOL)) && ((REMOTE)) && { echo "LOADTEST_SELFIE_POOL is local only" >&2; exit 2; }
((SELFIE_POOL)) && { "$PY" "$LT/guard.py" target "http://127.0.0.1:$NGINX_PORT" || exit 2; }
# Free disk space: results, uploaded media and the Docker data (Postgres, Redis)
# all grow during a run; a full disk makes uploads fail with "No space left on
# device" and invalidates the run (run 20261217-232055). Refuse below the minimum.
MIN_FREE_GB="${LOADTEST_MIN_FREE_GB:-5}"
DOCKER_ROOT="$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || true)"
free_space() {  # "<path>: <free> GB free" for the results folder and Docker's data folder
  local path
  for path in "$LT" ${DOCKER_ROOT:+"$DOCKER_ROOT"}; do
    df -Pk "$path" 2>/dev/null | awk -v p="$path" 'NR == 2 {printf "%s (%s): %.1f GB free\n", p, $6, $4 / 1048576}'
  done
}
min_free_kb() {
  local path min="" kb
  for path in "$LT" ${DOCKER_ROOT:+"$DOCKER_ROOT"}; do
    kb="$(df -Pk "$path" 2>/dev/null | awk 'NR == 2 {print $4}')"
    [[ -n "$kb" ]] && { [[ -z "$min" ]] || ((kb < min)); } && min="$kb"
  done
  echo "${min:-0}"
}
if (( $(min_free_kb) < MIN_FREE_GB * 1048576 )); then
  echo "refused: less than $MIN_FREE_GB GB free (LOADTEST_MIN_FREE_GB); nothing was started:" >&2
  free_space >&2
  exit 2
fi
mkdir -p "$RUN_DIR"

machine_load() {  # snapshot of what else the machine is doing (report: machine load)
  { echo "# $1 $(date -Is)"; uptime; echo "cores: $(nproc)"; free -m
    echo "# top CPU processes"; ps -eo pid,pcpu,pmem,rss,comm --sort=-pcpu | head -n 16; } >"$RUN_DIR/machine_load_$1.txt" 2>&1
}
machine_load start
while read -r line; do log "disk at start: $line"; done < <(free_space)

PIDS=()
cleanup() {
  local code=$?
  for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done
  if [[ -f "$RUN_DIR/gunicorn.pid" ]]; then kill -TERM "$(cat "$RUN_DIR/gunicorn.pid")" 2>/dev/null || true; fi
  if [[ -f "$RUN_DIR/celery.pid" ]]; then kill -TERM "$(cat "$RUN_DIR/celery.pid")" 2>/dev/null || true; fi
  if [[ -f "$RUN_DIR/gunicorn-selfie.pid" ]]; then kill -TERM "$(cat "$RUN_DIR/gunicorn-selfie.pid")" 2>/dev/null || true; fi
  if ((SELFIE_POOL)); then docker logs "$NGINX_NAME" >"$RUN_DIR/nginx.log" 2>&1 || true; fi
  sleep 3
  machine_load end
  while read -r line; do log "disk at end: $line"; done < <(free_space)
  if ((!REMOTE)); then
    if ((KEEP)); then
      log "--keep: containers $PG_NAME and $REDIS_NAME left running"
      ((SELFIE_POOL)) && docker rm -f -v "$NGINX_NAME" >/dev/null 2>&1 || true
    else
      # -v: also the containers' anonymous data volumes (postgres:16 and redis declare one).
      docker rm -f -v "$PG_NAME" "$REDIS_NAME" "$NGINX_NAME" >/dev/null 2>&1 || true
      log "containers removed"
    fi
  fi
  log "run finished (exit $code); results in $RUN_DIR"
}
trap cleanup EXIT

k6_env=(-e "LOADTEST_TARGET=$TARGET" -e "LOADTEST_RUN_DIR=/results"
        -e "LOADTEST_ORIGIN=${LOADTEST_ORIGIN:-http://localhost:5173}")

if ((REMOTE)); then
  # ------------------------------------------------------------ remote target
  [[ -n "$SEED_DIR" && -f "$SEED_DIR/seed.json" ]] || { echo "--remote needs --seed-dir with seed.json (README)" >&2; exit 2; }
  cp -R "$SEED_DIR"/. "$RUN_DIR"/
  [[ -n "${LOADTEST_PROXY_SECRET:-}" ]] && k6_env+=(-e "LOADTEST_PROXY_SECRET=$LOADTEST_PROXY_SECRET")
  log "remote run against an allow-listed host; resources must be sampled ON the server (README)"
else
  # ------------------------------------------------------------ local stack
  PORTS=("$PG_PORT" "$REDIS_PORT" "$APP_PORT")
  ((SELFIE_POOL)) && PORTS+=("$SELFIE_PORT" "$NGINX_PORT")
  for port in "${PORTS[@]}"; do
    if grep -qE "[:.]$port\$" <<<"$(ss -ltn | awk '{print $4}')"; then
      echo "port $port is already in use (leftover run? docker rm -f -v $PG_NAME $REDIS_NAME $NGINX_NAME)" >&2; exit 2
    fi
  done
  if grep -qE "^($PG_NAME|$REDIS_NAME|$NGINX_NAME)\$" <<<"$(docker ps -a --format '{{.Names}}')"; then
    echo "a $PG_NAME/$REDIS_NAME/$NGINX_NAME container exists; remove it first" >&2; exit 2
  fi

  LOADTEST_DB_PASSWORD="$(openssl rand -hex 24)"
  LOADTEST_PROXY_SECRET="$(openssl rand -hex 24)"
  export LOADTEST_DB_PASSWORD LOADTEST_PROXY_SECRET
  export LOADTEST_RESULTS_DIR="$RUN_DIR"
  export LOADTEST_MEDIA_ROOT="$RUN_DIR/media"
  export DJANGO_SETTINGS_MODULE=loadtest_settings
  export PYTHONPATH="$BACKEND:$LT/lt_django:$LT"
  export PYTHONWARNINGS="ignore::UserWarning"
  k6_env+=(-e "LOADTEST_PROXY_SECRET=$LOADTEST_PROXY_SECRET")

  log "starting throwaway $PG_IMAGE on 127.0.0.1:$PG_PORT and $REDIS_IMAGE on 127.0.0.1:$REDIS_PORT"
  docker run -d --name "$PG_NAME" -p "127.0.0.1:$PG_PORT:5432" -e POSTGRES_USER=laverna_loadtest \
    -e POSTGRES_DB=laverna_loadtest -e POSTGRES_PASSWORD="$LOADTEST_DB_PASSWORD" "$PG_IMAGE" \
    -c max_connections=200 >/dev/null
  docker run -d --name "$REDIS_NAME" -p "127.0.0.1:$REDIS_PORT:6379" "$REDIS_IMAGE" >/dev/null
  for _ in $(seq 60); do docker exec "$PG_NAME" pg_isready -q -U laverna_loadtest 2>/dev/null && break; sleep 1; done
  sleep 2

  cd "$BACKEND"
  "$PY" "$LT/guard.py" django
  "$PY" manage.py migrate --no-input -v0
  if ((SMOKE)); then
    SEED_ARGS=(--organizers 10 --guests-per-dashboard-event 5 --rsvp-guests 60 --bulk-guests 30
               --upload-organizers 2 --upload-images 2 --selfie-photos 20)
  else
    SEED_ARGS=()
  fi
  ((SELFIE_POOL)) && SEED_ARGS+=(--big-selfies 4)
  "$PY" "$LT/seed.py" --run-dir "$RUN_DIR" "${SEED_ARGS[@]}" 2>&1 | tee -a "$RUN_DIR/run.log"

  # Celery worker, capped like the deploy unit (MemoryMax=2G) when user scopes work.
  WORKER_CMD=("$BACKEND/venv/bin/celery" -A config worker -l warning --concurrency "$WORKER_CONCURRENCY"
              -n "loadtest@%h" --pidfile "$RUN_DIR/celery.pid")
  if systemd-run --user --scope -q -p MemoryMax=2G true 2>/dev/null; then
    WORKER_CAP="MemoryMax=2G (systemd user scope)"
    systemd-run --user --scope -q -p MemoryMax=2G --unit "laverna-loadtest-worker-$$" -- \
      "${WORKER_CMD[@]}" >"$RUN_DIR/celery.log" 2>&1 &
  else
    WORKER_CAP="none (measured only)"
    "${WORKER_CMD[@]}" >"$RUN_DIR/celery.log" 2>&1 &
  fi
  PIDS+=($!)

  GUNICORN_FLAGS=(--workers "$WORKERS" --threads "$THREADS" --timeout 90 --graceful-timeout 30
                  --max-requests 2000 --max-requests-jitter 200)
  "$BACKEND/venv/bin/gunicorn" config.wsgi:application --bind "127.0.0.1:$APP_PORT" "${GUNICORN_FLAGS[@]}" \
    --pid "$RUN_DIR/gunicorn.pid" --access-logfile "$RUN_DIR/gunicorn-access.log" \
    --error-logfile "$RUN_DIR/gunicorn-error.log" --capture-output &
  PIDS+=($!)
  for _ in $(seq 60); do curl -fs -o /dev/null "$TARGET/api/health/" && break; sleep 1; done
  curl -fs -o /dev/null "$TARGET/api/health/" || { log "gunicorn did not come up"; exit 1; }
  for _ in $(seq 30); do [[ -s "$RUN_DIR/celery.pid" ]] && break; sleep 1; done

  if ((SELFIE_POOL)); then
    # Selfie pool: laverna-selfie.service's flags and memory cap, TCP instead of its unix socket.
    SELFIE_CMD=("$BACKEND/venv/bin/gunicorn" config.wsgi:application --bind "127.0.0.1:$SELFIE_PORT" "${SELFIE_FLAGS[@]}"
                --pid "$RUN_DIR/gunicorn-selfie.pid" --access-logfile "$RUN_DIR/gunicorn-selfie-access.log"
                --error-logfile "$RUN_DIR/gunicorn-selfie-error.log" --capture-output)
    if systemd-run --user --scope -q -p MemoryMax=$SELFIE_MEMORY_MAX true 2>/dev/null; then
      SELFIE_CAP="MemoryMax=$SELFIE_MEMORY_MAX (systemd user scope)"
      systemd-run --user --scope -q -p MemoryMax=$SELFIE_MEMORY_MAX --unit "laverna-loadtest-selfie-$$" -- \
        "${SELFIE_CMD[@]}" >"$RUN_DIR/gunicorn-selfie.out" 2>&1 &
    else
      SELFIE_CAP="none (measured only)"
      "${SELFIE_CMD[@]}" >"$RUN_DIR/gunicorn-selfie.out" 2>&1 &
    fi
    PIDS+=($!)
    for _ in $(seq 60); do curl -fs -o /dev/null "http://127.0.0.1:$SELFIE_PORT/api/health/" && break; sleep 1; done
    curl -fs -o /dev/null "http://127.0.0.1:$SELFIE_PORT/api/health/" || { log "selfie pool did not come up"; exit 1; }

    # nginx with the deploy config (only upstreams/listen/TLS changed; see the .diff).
    "$PY" "$LT/nginx/render_conf.py" --out "$RUN_DIR/nginx/laverna.conf" \
      --main "127.0.0.1:$APP_PORT" --selfie "127.0.0.1:$SELFIE_PORT" --listen "127.0.0.1:$NGINX_PORT"
    NGINX_MOUNTS=(-v "$RUN_DIR/nginx/laverna.conf:/etc/nginx/conf.d/default.conf:ro"
                  -v "$REPO/deploy/nginx/proxy.conf:/etc/nginx/snippets/laverna-proxy.conf:ro"
                  -v "$REPO/deploy/nginx/proxy-headers.conf:/etc/nginx/snippets/laverna-proxy-headers.conf:ro"
                  -v "$REPO/deploy/nginx/security-headers.conf:/etc/nginx/snippets/laverna-security-headers.conf:ro")
    docker run --rm --network host "${NGINX_MOUNTS[@]}" "$NGINX_IMAGE" nginx -t >"$RUN_DIR/nginx/nginx-t.log" 2>&1 \
      || { log "nginx -t failed (see nginx/nginx-t.log)"; exit 1; }
    docker run -d --name "$NGINX_NAME" --network host "${NGINX_MOUNTS[@]}" "$NGINX_IMAGE" >/dev/null
    for _ in $(seq 30); do curl -fs -o /dev/null "http://127.0.0.1:$NGINX_PORT/api/health/" && break; sleep 1; done
    curl -fs -o /dev/null "http://127.0.0.1:$NGINX_PORT/api/health/" || { log "nginx did not come up"; exit 1; }
    printf '{"selfie_flags": "%s", "selfie_cap": "%s", "selfie_bind": "127.0.0.1:%s (TCP; deploy: unix socket)", "nginx": "%s", "nginx_image": "%s", "nginx_listen": "127.0.0.1:%s (plain HTTP; deploy: 443 ssl http2)", "k6_local_ips": "127.0.1.1-127.0.1.250"}\n' \
      "${SELFIE_FLAGS[*]}" "$SELFIE_CAP" "$SELFIE_PORT" "$(docker exec "$NGINX_NAME" nginx -v 2>&1)" "$NGINX_IMAGE" "$NGINX_PORT" \
      >"$RUN_DIR/selfie_pool.json"
    log "selfie pool up: gunicorn ${SELFIE_FLAGS[*]}, cap: $SELFIE_CAP; nginx on 127.0.0.1:$NGINX_PORT"
  fi

  # Environment record for the report (names/versions only, no values).
  GUNICORN_FLAGS_TEXT="${GUNICORN_FLAGS[*]}" WORKER_CAP="$WORKER_CAP" WORKER_CONCURRENCY="$WORKER_CONCURRENCY" \
  K6_IMAGE="$K6_IMAGE" SMOKE="$SMOKE" "$PY" - "$RUN_DIR" <<'EOF' 2>>"$RUN_DIR/environment.err"
import json, os, platform, subprocess, sys
run = sys.argv[1]
import guard  # noqa
values = guard.django_values()
from gallery.face_scan import face_search_available, video_scan_available
from django.conf import settings
def sh(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception:
        return ""
cpu = next((l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name")), "")
mem = {l.split(":")[0]: int(l.split()[1]) // 1024 for l in open("/proc/meminfo")}
info = {
    "host_kind": os.environ.get("LOADTEST_HOST_KIND", "laptop (NOT the target VPS)"),
    "cpu_model": cpu, "cpu_cores": os.cpu_count(), "ram_mb": mem["MemTotal"], "swap_mb": mem["SwapTotal"],
    "kernel": platform.release(), "python": platform.python_version(),
    "gunicorn": sh(os.path.join(os.path.dirname(sys.executable), "gunicorn"), "--version"),
    "gunicorn_flags": os.environ["GUNICORN_FLAGS_TEXT"], "gunicorn_bind": "127.0.0.1:18000 (TCP, no nginx)",
    "celery": f"on, concurrency {os.environ['WORKER_CONCURRENCY']}, memory cap {os.environ['WORKER_CAP']}",
    "celery_beat": "off (face-scan sweep not running; scans are queued by uploads)",
    "database": sh("docker", "exec", "laverna-loadtest-pg", "psql", "-U", "laverna_loadtest", "-tAc", "select version()"),
    "db_location": "Docker on the same machine, 127.0.0.1:55432, max_connections 200, CONN_MAX_AGE "
                   + str(settings.DATABASES["default"].get("CONN_MAX_AGE")),
    "redis": "redis " + sh("docker", "exec", "laverna-loadtest-redis", "redis-server", "--version").split(" v=")[-1].split()[0],
    "storage": "local file storage (MEDIA_ROOT in the run folder)",
    "debug": settings.DEBUG, "sms": "mocked (sms_mock, ~300 ms latency)", "email": "dummy backend",
    "payments": "off, Razorpay test placeholder",
    "face_library_web": face_search_available(), "video_scan": video_scan_available(),
    "k6": os.environ["K6_IMAGE"], "smoke": os.environ["SMOKE"] == "1",
    "git_commit": sh("git", "-C", os.path.dirname(run), "rev-parse", "--short", "HEAD"),
    "throttles": dict(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]),
    "guard": "services OK" if not guard.check_services(values) else "REFUSED",
}
json.dump(info, open(os.path.join(run, "environment.json"), "w"), indent=1)
EOF
  # Face library inside the worker process (same venv, separate process).
  "$PY" -c "import django; django.setup(); from gallery.face_scan import face_search_available as f; print('face_library_worker_env', f())" \
    2>/dev/null | tee -a "$RUN_DIR/run.log" >/dev/null || true
  log "stack up: gunicorn ${GUNICORN_FLAGS[*]}, worker cap: $WORKER_CAP"
fi

# ---------------------------------------------------------------- helpers
PSQL="docker exec $PG_NAME psql -U laverna_loadtest -d laverna_loadtest -tAc"
REDIS_CLI="docker exec $REDIS_NAME redis-cli"

start_sampler() {
  ((REMOTE)) && return 0
  "$PY" "$LT/sampler.py" --out "$RUN_DIR/$1/resources.csv" --gunicorn-pidfile "$RUN_DIR/gunicorn.pid" \
    --celery-pidfile "$RUN_DIR/celery.pid" --psql "$PSQL" --redis "$REDIS_CLI" &
  SAMPLER=$!
  SAMPLERS=("$SAMPLER")
  if ((SELFIE_POOL)); then
    "$PY" "$LT/sampler.py" --out "$RUN_DIR/$1/resources-selfie-pool.csv" --gunicorn-pidfile "$RUN_DIR/gunicorn-selfie.pid" \
      --gunicorn-cgroup &
    SAMPLERS+=($!)
  fi
}
stop_sampler() {
  ((REMOTE)) && return 0
  kill -TERM "${SAMPLERS[@]}" 2>/dev/null || true
  wait "${SAMPLERS[@]}" 2>/dev/null || true
}
reset_throttles() {
  # Throttle counters only (never the Celery queue), so one scenario's
  # counters do not leak into the next.
  ((REMOTE)) && return 0
  $REDIS_CLI --scan --pattern '*throttle:*' | while read -r key; do $REDIS_CLI del "$key" >/dev/null </dev/null; done
}
k6_run() {  # scenario-dir script [extra -e args...]
  local name="$1" script="$2"; shift 2
  mkdir -p "$RUN_DIR/$name"
  local code=0
  docker run --rm --network host --user "$(id -u):$(id -g)" \
    -v "$LT/k6:/scripts:ro" -v "$RUN_DIR:/results" "${k6_env[@]}" -e "LOADTEST_OUT=/results/$name" "$@" \
    "$K6_IMAGE" run --quiet "${K6_RUN_ARGS[@]}" --out "csv=/results/$name/raw.csv.gz" "/scripts/$script" \
    >"$RUN_DIR/$name/k6.log" 2>&1 || code=$?
  echo "$code" >"$RUN_DIR/$name/k6.exit"
  log "$name: k6 exit $code ($( ((code == 99)) && echo 'thresholds failed' || true)) $(tail -n 1 "$RUN_DIR/$name/k6.log")"
}
mark() { printf '{"start": %s, "end": %s}\n' "$1" "$(date +%s)" >"$RUN_DIR/$2/window.json"; }
K6_RUN_ARGS=()
smoke_env() { ((SMOKE)) && printf '%s\n' "$@" || true; }

# ---------------------------------------------------------------- scenarios
for scenario in "${SCENARIOS[@]}"; do
  mkdir -p "$RUN_DIR/$scenario"
  t0=$(date +%s)
  log "=== $scenario"
  case "$scenario" in
    file_cleanup)
      if ((REMOTE)); then log "file_cleanup: local only, skipped"; continue; fi
      (cd "$BACKEND" && "$PY" "$LT/check_file_cleanup.py" --run-dir "$RUN_DIR") 2>"$RUN_DIR/file_cleanup/stderr.log" \
        | tee -a "$RUN_DIR/run.log"
      ;;
    login)
      reset_throttles; start_sampler login
      mapfile -t extra < <(smoke_env -e LOGIN_VUS=5 -e LOGIN_RAMP=5s -e LOGIN_STEADY=20s)
      k6_run login login_dashboard.js "${extra[@]}"
      stop_sampler ;;
    rsvp)
      reset_throttles; start_sampler rsvp
      mapfile -t extra < <(smoke_env -e RSVP_PROFILE=smoke)
      k6_run rsvp rsvp.js "${extra[@]}"
      stop_sampler
      ((REMOTE)) || (cd "$BACKEND" && "$PY" "$LT/verify.py" --run-dir "$RUN_DIR" rsvp >>"$RUN_DIR/run.log")
      ;;
    rsvp_venue)
      reset_throttles; start_sampler rsvp_venue
      if ((SMOKE)); then k6_run rsvp_venue rsvp.js -e RSVP_PROFILE=smoke -e LOADTEST_SINGLE_IP=1
      else k6_run rsvp_venue rsvp.js -e RSVP_PROFILE=venue -e LOADTEST_SINGLE_IP=1; fi
      stop_sampler ;;
    bulk)
      if ((REMOTE)) && [[ "${LOADTEST_ALLOW_REMOTE_SEND:-}" != yes ]]; then
        log "bulk: skipped on a remote target (README: needs the SMS mock on staging)"; continue
      fi
      reset_throttles; start_sampler bulk
      k6_run bulk bulk_send.js
      stop_sampler
      ((REMOTE)) || (cd "$BACKEND" && "$PY" "$LT/verify.py" --run-dir "$RUN_DIR" bulk | tee -a "$RUN_DIR/run.log")
      ;;
    selfie|selfie_venue|selfie_ramp)
      reset_throttles; start_sampler "$scenario"
      case "$scenario" in
        selfie) mapfile -t extra < <( ((SMOKE)) && printf '%s\n' -e SELFIE_PROFILE=smoke || printf '%s\n' -e SELFIE_PROFILE=spec) ;;
        selfie_venue) extra=(-e SELFIE_PROFILE=smoke -e LOADTEST_SINGLE_IP=1) ;;
        selfie_ramp) mapfile -t extra < <( ((SMOKE)) && printf '%s\n' -e SELFIE_PROFILE=smoke || printf '%s\n' -e SELFIE_PROFILE=ramp) ;;
      esac
      if ((SELFIE_POOL)); then
        # Through nginx, like the deploy kit; nginx's busy 503 is expected (counted separately).
        extra+=(-e "LOADTEST_TARGET=http://127.0.0.1:$NGINX_PORT" -e SELFIE_BUSY_EXPECTED=1)
        [[ "$scenario" == selfie ]] && extra+=(-e SELFIE_BIG=1)
        K6_RUN_ARGS=(--local-ips 127.0.1.1-127.0.1.250)
      fi
      k6_run "$scenario" selfie.js "${extra[@]}"
      K6_RUN_ARGS=()
      stop_sampler ;;
    upload)
      reset_throttles; start_sampler upload
      mapfile -t extra < <( ((SMOKE)) && printf '%s\n' -e UPLOAD_ORGS=2 -e UPLOAD_PHOTOS=6 || true)
      k6_run upload upload.js "${extra[@]}"
      if ((!REMOTE)); then
        # Keep sampling until the face-scan queue is empty (target: it drains).
        limit=$(( SMOKE ? 300 : ${LOADTEST_DRAIN_TIMEOUT:-1800} )); t_up=$(date +%s); pending=-1
        while (( $(date +%s) - t_up < limit )); do
          pending=$($PSQL "select count(*) from gallery_media where face_scan_status = 'PENDING'" | tr -d '[:space:]')
          [[ "$pending" == 0 ]] && break
          sleep 5
        done
        printf '{"drained": %s, "seconds": %s, "pending_left": %s, "timeout": %s}\n' \
          "$([[ "$pending" == 0 ]] && echo true || echo false)" "$(( $(date +%s) - t_up ))" "${pending:-null}" "$limit" \
          >"$RUN_DIR/upload/drain.json"
        log "upload: face-scan queue $([[ "$pending" == 0 ]] && echo drained || echo "NOT drained ($pending left)") after $(( $(date +%s) - t_up )) s"
        (cd "$BACKEND" && "$PY" "$LT/verify.py" --run-dir "$RUN_DIR" upload >>"$RUN_DIR/run.log")
      fi
      stop_sampler ;;
    ramp)
      reset_throttles; start_sampler ramp
      mapfile -t extra < <(smoke_env -e RAMP_MAX=30 -e RAMP_STEP=15s)
      k6_run ramp ramp.js "${extra[@]}"
      stop_sampler ;;
  esac
  mark "$t0" "$scenario"
done

# Gunicorn worker timeouts / restarts for the report.
if ((!REMOTE)); then
  grep -cE "WORKER TIMEOUT|Worker \(pid:[0-9]+\) was sent SIG" "$RUN_DIR/gunicorn-error.log" >"$RUN_DIR/gunicorn-timeouts.txt" || true
  for f in gunicorn-error gunicorn-selfie-error; do
    [[ -f "$RUN_DIR/$f.log" ]] || continue
    printf '{"log": "%s.log", "SIGSEGV": %s, "SIGABRT": %s, "SIGKILL": %s, "WORKER_TIMEOUT": %s}\n' "$f" \
      "$(grep -c 'was sent SIGSEGV' "$RUN_DIR/$f.log" || true)" "$(grep -c 'was sent SIGABRT' "$RUN_DIR/$f.log" || true)" \
      "$(grep -c 'was sent SIGKILL' "$RUN_DIR/$f.log" || true)" "$(grep -c 'WORKER TIMEOUT' "$RUN_DIR/$f.log" || true)" \
      >"$RUN_DIR/$f.crashes.json"
    log "crashes in $f.log: $(cat "$RUN_DIR/$f.crashes.json")"
  done
  (cd "$BACKEND" && "$PY" "$LT/cleanup.py" --apply 2>&1 | grep cleanup: | tee -a "$RUN_DIR/run.log") || true
fi
"$PY" "$LT/report.py" --run-dir "$RUN_DIR" ${LOADTEST_REPORT_OUT:+--out "$LOADTEST_REPORT_OUT"} 2>&1 | tee -a "$RUN_DIR/run.log" || true
