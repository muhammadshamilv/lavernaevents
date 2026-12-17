#!/usr/bin/env bash
# Build a release tarball on your laptop or in CI (never on the VPS).
#
#   deploy/scripts/build-release.sh [OUT_DIR]
#
# Needs a clean git checkout (it packs what is COMMITTED, so a file you forgot to
# commit cannot sneak in or be missing) and a built frontend in frontend/dist:
#   cd frontend && npm ci && npm run build      # with the production VITE_* variables set
# Result: OUT_DIR/laverna-<UTC timestamp>-<git sha>.tar.gz containing backend/ and frontend/.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
OUT="${1:-.}"

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "ERROR: uncommitted changes. Commit or stash first." >&2
  exit 1
fi

[ -f frontend/dist/index.html ] || { echo "ERROR: frontend/dist is missing; build the frontend first." >&2; exit 1; }

SHA="$(git rev-parse --short=10 HEAD)"
ID="$(date -u +%Y%m%dT%H%M%SZ)-$SHA"
WORK="$(mktemp -d)"
trap 'rm -r "$WORK"' EXIT

mkdir -p "$WORK/laverna-$ID"
git archive HEAD backend | tar -x -C "$WORK/laverna-$ID"
cp -R frontend/dist "$WORK/laverna-$ID/frontend"
echo "$ID" > "$WORK/laverna-$ID/RELEASE"

mkdir -p "$OUT"
tar -czf "$OUT/laverna-$ID.tar.gz" -C "$WORK" "laverna-$ID"
echo "$OUT/laverna-$ID.tar.gz"
