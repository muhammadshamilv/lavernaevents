# deploy/: templates for the Hostinger VPS

Everything here is a **template**: placeholder host names (`app.example.com`),
no secrets, no real values. Copy, edit, install. The step-by-step guide is
[docs/14_HOSTINGER_VPS_GUIDE.md](../docs/14_HOSTINGER_VPS_GUIDE.md).

| Path | Goes to |
|---|---|
| `env/laverna.env.example` | `/srv/laverna/shared/laverna.env` (mode 600, owner `laverna`) |
| `env/rclone-media.env.example` | `/srv/laverna/shared/rclone-media.env` (mode 600; only for the media copy, docs/14 section 8) |
| `nginx/laverna.conf`; `nginx/proxy.conf`, `nginx/proxy-headers.conf`, `nginx/security-headers.conf` | `/etc/nginx/sites-available/`; `/etc/nginx/snippets/laverna-*.conf` |
| `systemd/*.service`, `*.timer` | `/etc/systemd/system/` (`laverna-selfie.service` must be installed, with the sudoers file, before a deploy with this kit) |
| `logrotate/laverna` | `/etc/logrotate.d/laverna` |
| `scripts/build-release.sh` | run on your laptop / CI to make a release tarball |
| `scripts/deploy.sh`, `rollback.sh`, `manage.sh`, `lib.sh` | `/srv/laverna/bin/` |
| `sudoers.d/laverna` | `/etc/sudoers.d/laverna` (lets the deploy user restart only the Laverna units) |

Server layout:

```
/srv/laverna/
  releases/<id>/backend/   code + its own venv + collected static files
  releases/<id>/frontend/  the built website (dist)
  current -> releases/<id> (switched atomically)
  shared/laverna.env       the only place secrets live
  bin/                     the scripts
/var/lib/laverna/          beat schedule file, the PUBLIC backup key
/var/log/laverna/          log files written by logrotate-managed services (if any)
```
