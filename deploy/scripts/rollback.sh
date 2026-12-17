#!/usr/bin/env bash
# Point `current` back at an earlier release and restart.
#
#   /srv/laverna/bin/rollback.sh [release-id]    (default: the one before the current)
#
# This changes CODE only. The database keeps every migration that ran. That is
# fine while migrations are additive (the project rule); for anything else, or
# for data damage, restore from a backup (guide: "Rollback", "Restore").
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

TARGET="${1:-}"
if [ -z "$TARGET" ]; then
  TARGET="$(tr -d '[:space:]' < "$LAVERNA_ROOT/shared/previous-release" 2>/dev/null || true)"
fi
[ -n "$TARGET" ] || die "no release given and no previous-release recorded. Releases: $(ls -1 "$LAVERNA_ROOT/releases" | sort -r | tr '\n' ' ')"

load_env
FROM="$(current_release || echo none)"
[ "$FROM" != "$TARGET" ] || die "$TARGET is already live"

log "rolling back $FROM -> $TARGET"
switch_to "$TARGET"
echo "$FROM" > "$LAVERNA_ROOT/shared/previous-release"
restart_units || die "restart failed after switching to $TARGET"
smoke_test || die "$TARGET is live but did not pass the smoke test; check 'journalctl -u laverna-web -u laverna-selfie'"
log "rolled back to $TARGET"
