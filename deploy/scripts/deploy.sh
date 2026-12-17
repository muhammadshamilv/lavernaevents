#!/usr/bin/env bash
# Deploy a release tarball (from build-release.sh) on the VPS, as the `laverna` user.
#
#   /srv/laverna/bin/deploy.sh /path/laverna-<id>.tar.gz [--first] [--skip-face]
#
# Order: unpack -> venv + dependencies -> check -> backup -> migrate -> collectstatic
#        -> switch `current` -> restart (web, selfie, worker, beat)
#        -> smoke test (web AND selfie socket) -> (on failure) roll back.
# laverna-selfie.service and its sudoers line must be installed first (docs/14 §6).
# Migrations are additive-only in this project, so the previous code keeps
# working on the new schema; that is what makes rollback safe. See the guide.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

TARBALL="${1:-}"; shift || true
FIRST=0; SKIP_FACE=0
for arg in "$@"; do
  case "$arg" in
    --first) FIRST=1 ;;       # empty server: nothing to back up yet
    --skip-face) SKIP_FACE=1 ;;
    *) die "unknown option: $arg" ;;
  esac
done
[ -f "$TARBALL" ] || die "usage: deploy.sh <release.tar.gz> [--first] [--skip-face]"

load_env
mkdir -p "$LAVERNA_ROOT/releases" "$LAVERNA_ROOT/shared/pip-cache"

ID="$(tar -xzOf "$TARBALL" --wildcards '*/RELEASE' | head -n1 | tr -d '[:space:]')"
[ -n "$ID" ] || die "the tarball has no RELEASE file"
DEST="$LAVERNA_ROOT/releases/$ID"
[ ! -e "$DEST" ] || die "release $ID is already unpacked; build a new one"

PREVIOUS="$(current_release || true)"
log "deploying $ID (previous: ${PREVIOUS:-none})"

mkdir -p "$DEST"
tar -xzf "$TARBALL" -C "$DEST" --strip-components=1

cd "$DEST/backend"
log "creating the virtualenv"
"${LAVERNA_PYTHON:-python3}" -m venv venv
export PIP_CACHE_DIR="$LAVERNA_ROOT/shared/pip-cache" PIP_DISABLE_PIP_VERSION_CHECK=1
venv/bin/pip install --quiet -r requirements.txt

if [ "$SKIP_FACE" = 0 ] && [ -f requirements-face.txt ]; then
  log "installing the face-search packages (first build compiles dlib: several minutes, needs cmake)"
  venv/bin/pip install --quiet cmake
  venv/bin/pip install --quiet -r requirements-face.txt \
    || log "WARNING: face-search packages failed; the site works, selfie search stays off"
fi

log "checks"
venv/bin/python manage.py check
if [ "$FIRST" = 0 ]; then
  log "backup before migrating"
  venv/bin/python manage.py backup_database
fi

log "migrate"
venv/bin/python manage.py migrate --no-input
log "collectstatic"
venv/bin/python manage.py collectstatic --no-input >/dev/null
log "seed defaults (idempotent)"
venv/bin/python manage.py seed_defaults

switch_to "$ID"
echo "${PREVIOUS:-}" > "$LAVERNA_ROOT/shared/previous-release"

if restart_units && smoke_test; then
  log "release $ID is live"
else
  log "the new release did not become healthy"
  if [ -n "$PREVIOUS" ]; then
    "$HERE/rollback.sh" "$PREVIOUS" || log "ROLLBACK ALSO FAILED: act manually (see the guide)"
  fi
  die "deploy of $ID failed"
fi

# Keep the newest N releases (never the live or the previous one).
LIVE="$ID"
KEEP="$LAVERNA_KEEP_RELEASES"
# Release ids start with a UTC timestamp, so a reverse name sort is newest first.
# shellcheck disable=SC2012
ls -1 "$LAVERNA_ROOT/releases" | sort -r | tail -n +"$((KEEP + 1))" | while read -r old; do
  if [ "$old" != "$LIVE" ] && [ "$old" != "${PREVIOUS:-}" ]; then
    log "removing old release $old"
    rm -r --one-file-system "${LAVERNA_ROOT:?}/releases/${old:?}"
  fi
done
log "done"
