#!/usr/bin/env bash
# Run manage.py of the live release with the production environment.
#   /srv/laverna/bin/manage.sh createsuperuser | sweep_orphan_files --apply | ...
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"
load_env
cd "$LAVERNA_ROOT/current/backend"
exec venv/bin/python manage.py "$@"
