#!/usr/bin/env bash
# Exercises deploy.sh / rollback.sh / manage.sh against a throwaway directory with
# stub releases and a stub systemctl. Touches nothing outside a temp dir; needs
# only bash, python3 and tar.   Run:  deploy/scripts/selftest.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
T="$(mktemp -d)"
trap 'rm -r "$T"' EXIT
PASS=0; FAIL=0
ok()   { PASS=$((PASS + 1)); echo "  ok   $*"; }
bad()  { FAIL=$((FAIL + 1)); echo "  FAIL $*"; }
check() { local what="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$what"; else bad "$what"; fi; }
live() { basename "$(readlink -f "$T/root/current")"; }

mkdir -p "$T/root/shared" "$T/pkg"
echo "LAVERNA_HOST=app.example.com" > "$T/root/shared/laverna.env"
printf '#!/bin/sh\necho "systemctl $*" >> %s/calls.log\n' "$T" > "$T/systemctl"; chmod +x "$T/systemctl"

mk() {
  local d="$T/pkg/laverna-$1"; mkdir -p "$d/backend" "$d/frontend"; echo "$1" > "$d/RELEASE"; : > "$d/backend/requirements.txt"
  printf '#!/usr/bin/env python3\nimport sys\nopen("%s/calls.log","a").write("manage "+" ".join(sys.argv[1:])+"\\n")\n' "$T" > "$d/backend/manage.py"
  echo "<html>$1</html>" > "$d/frontend/index.html"
  tar -czf "$T/$1.tar.gz" -C "$T/pkg" "laverna-$1"
}
A=20260101T000000Z-aaa; B=20260102T000000Z-bbb; C=20260103T000000Z-ccc; D=20260104T000000Z-ddd
E=20260105T000000Z-eee; F=20260106T000000Z-fff
for id in $A $B $C $D $E $F; do mk $id; done

export LAVERNA_ROOT="$T/root" LAVERNA_SYSTEMCTL="$T/systemctl" LAVERNA_SMOKE="test -f $T/healthy" LAVERNA_KEEP_RELEASES=2
touch "$T/healthy"

echo "first deploy"
"$HERE/deploy.sh" "$T/$A.tar.gz" --first --skip-face >/dev/null 2>&1
[ "$(live)" = "$A" ] && ok "current points at the first release" || bad "current points at the first release"
check "the venv was created" test -x "$T/root/releases/$A/backend/venv/bin/python"
check "no backup on the first deploy" bash -c "! grep -q backup_database '$T/calls.log'"

echo "second deploy"
"$HERE/deploy.sh" "$T/$B.tar.gz" --skip-face >/dev/null 2>&1
[ "$(live)" = "$B" ] && ok "current switched" || bad "current switched"
[ "$(tr -d '[:space:]' < "$T/root/shared/previous-release")" = "$A" ] && ok "previous release recorded" || bad "previous release recorded"
check "a backup ran before migrating" grep -q "manage backup_database" "$T/calls.log"
check "migrate ran" grep -q "manage migrate --no-input" "$T/calls.log"
check "all four units were restarted" bash -c "[ \$(grep -c '^systemctl restart' '$T/calls.log') -ge 8 ]"
for unit in laverna-web laverna-selfie laverna-worker laverna-beat; do
  check "$unit was restarted" grep -qx "systemctl restart $unit" "$T/calls.log"
done

echo "a release that does not become healthy is rolled back"
rm "$T/healthy"
"$HERE/deploy.sh" "$T/$C.tar.gz" --skip-face >/dev/null 2>&1; rc=$?
[ "$rc" -ne 0 ] && ok "deploy exits non-zero" || bad "deploy exits non-zero"
[ "$(live)" = "$B" ] && ok "the previous release is live again" || bad "the previous release is live again"
touch "$T/healthy"

echo "retention and explicit rollback"
"$HERE/deploy.sh" "$T/$D.tar.gz" --skip-face >/dev/null 2>&1
[ ! -d "$T/root/releases/$A" ] && ok "oldest release removed" || bad "oldest release removed"
check "live release kept" test -d "$T/root/releases/$D"
check "previous release kept" test -d "$T/root/releases/$B"
"$HERE/rollback.sh" "$B" >/dev/null 2>&1
[ "$(live)" = "$B" ] && ok "explicit rollback" || bad "explicit rollback"
"$HERE/rollback.sh" >/dev/null 2>&1
[ "$(live)" = "$D" ] && ok "rollback with no argument goes to the recorded previous release" || bad "rollback with no argument"

echo "refusals"
check "rolling back to the live release is refused" bash -c "! '$HERE/rollback.sh' '$D'"
check "re-deploying an unpacked release is refused" bash -c "! '$HERE/deploy.sh' '$T/$D.tar.gz' --skip-face"
check "an unknown option is refused" bash -c "! '$HERE/deploy.sh' '$T/$D.tar.gz' --nope"
check "a missing env file is refused" bash -c "! LAVERNA_ENV_FILE=/nonexistent '$HERE/manage.sh' check"

echo "manage.sh runs the live release"
"$HERE/manage.sh" showmigrations >/dev/null 2>&1
check "manage.sh passed the arguments through" bash -c "tail -1 '$T/calls.log' | grep -q 'manage showmigrations'"

echo "the real smoke test asks both gunicorn sockets"
# A stub curl: records the socket it was given; fails for sockets listed in bad-sockets.
mkdir -p "$T/stubbin"; : > "$T/bad-sockets"
cat > "$T/stubbin/curl" <<STUB
#!/usr/bin/env bash
sock=""
while [ \$# -gt 0 ]; do
  if [ "\$1" = "--unix-socket" ]; then sock="\$2"; shift; fi
  shift
done
echo "curl \$sock" >> "$T/calls.log"
! grep -qx "\$sock" "$T/bad-sockets"
STUB
chmod +x "$T/stubbin/curl"
smoke_env() { env -u LAVERNA_SMOKE PATH="$T/stubbin:$PATH" LAVERNA_SMOKE_TRIES=1 \
  LAVERNA_SOCKETS="$T/web.sock $T/selfie.sock" "$@"; }
: > "$T/calls.log"
smoke_env "$HERE/deploy.sh" "$T/$E.tar.gz" --skip-face >/dev/null 2>&1
[ "$(live)" = "$E" ] && ok "deploy with both pools healthy" || bad "deploy with both pools healthy"
check "the web socket was asked" grep -qx "curl $T/web.sock" "$T/calls.log"
check "the selfie socket was asked" grep -qx "curl $T/selfie.sock" "$T/calls.log"

echo "a release whose selfie pool is not healthy is rolled back"
echo "$T/selfie.sock" > "$T/bad-sockets"
smoke_env "$HERE/deploy.sh" "$T/$F.tar.gz" --skip-face >/dev/null 2>&1; rc=$?
[ "$rc" -ne 0 ] && ok "deploy exits non-zero" || bad "deploy exits non-zero"
[ "$(live)" = "$E" ] && ok "the previous release is live again" || bad "the previous release is live again"

echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
