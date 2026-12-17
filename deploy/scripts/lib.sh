#!/usr/bin/env bash
# Shared helpers for deploy.sh / rollback.sh / manage.sh. Sourced, not run.
#
# Overridable for tests (never needed in production):
#   LAVERNA_ROOT       default /srv/laverna
#   LAVERNA_ENV_FILE   default $LAVERNA_ROOT/shared/laverna.env
#   LAVERNA_SYSTEMCTL  default "sudo -n /usr/bin/systemctl"
#   LAVERNA_SMOKE      command that returns 0 when the new release is healthy

LAVERNA_ROOT="${LAVERNA_ROOT:-/srv/laverna}"
LAVERNA_ENV_FILE="${LAVERNA_ENV_FILE:-$LAVERNA_ROOT/shared/laverna.env}"
LAVERNA_SYSTEMCTL="${LAVERNA_SYSTEMCTL:-sudo -n /usr/bin/systemctl}"
LAVERNA_UNITS="${LAVERNA_UNITS:-laverna-web laverna-worker laverna-beat}"
LAVERNA_KEEP_RELEASES="${LAVERNA_KEEP_RELEASES:-5}"

log() { printf '%s  %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { log "ERROR: $*"; exit 1; }

load_env() {
  [ -f "$LAVERNA_ENV_FILE" ] || die "missing $LAVERNA_ENV_FILE"
  # Values are read, never printed.
  set -a
  # shellcheck disable=SC1090
  . "$LAVERNA_ENV_FILE"
  set +a
}

current_release() {
  [ -L "$LAVERNA_ROOT/current" ] || return 1
  basename "$(readlink -f "$LAVERNA_ROOT/current")"
}

# Atomic switch: build the new link beside the old one, then rename over it.
switch_to() {
  local id="$1"
  [ -d "$LAVERNA_ROOT/releases/$id" ] || die "no such release: $id"
  ln -sfn "$LAVERNA_ROOT/releases/$id" "$LAVERNA_ROOT/current.new"
  mv -T "$LAVERNA_ROOT/current.new" "$LAVERNA_ROOT/current"
}

restart_units() {
  local unit
  for unit in $LAVERNA_UNITS; do
    log "restarting $unit"
    $LAVERNA_SYSTEMCTL restart "$unit" || return 1
  done
}

# Asks the app (through its socket, as nginx would) whether it is ready.
smoke_test() {
  if [ -n "${LAVERNA_SMOKE:-}" ]; then
    eval "$LAVERNA_SMOKE"
    return $?
  fi
  local host="${LAVERNA_HOST:-}"
  [ -n "$host" ] || die "LAVERNA_HOST is not set in the env file"
  for _ in $(seq 1 30); do
    if curl -fsS --max-time 5 --unix-socket /run/laverna/gunicorn.sock \
        -H "Host: $host" -H "X-Forwarded-Proto: https" \
        "http://localhost/api/health/ready/" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  return 1
}
