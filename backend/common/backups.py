"""Encrypted PostgreSQL backups to a private bucket (or a local folder).

* ``pg_dump`` output is piped straight into ``gpg`` (public-key encryption),
  so an unencrypted dump never exists on disk.
* Only the PUBLIC key is on the server. The private key lives off the VPS
  (password manager / offline); without it nobody, including someone who
  steals the server or the bucket, can read a dump. Restores are done on a
  machine that has the private key.
* The destination is any S3-compatible bucket (Cloudflare R2) or, for tests
  and a first dry run, a plain folder. The backup bucket must be PRIVATE and
  different from the media bucket; the code refuses to use the media bucket.
* Names carry a UTC timestamp; ``select_keep`` is the retention rule.

Settings are read from the environment when used (names in
backend/.env.example, section "Backups"); nothing here prints a secret.
"""

import hashlib
import logging
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from decouple import config
from django.conf import settings

logger = logging.getLogger(__name__)

NAME_RE = re.compile(r"^(?P<prefix>.*?)laverna-(?P<stamp>\d{8}T\d{6}Z)\.dump\.gpg$")
# A real dump of this schema is far larger; anything smaller means pg_dump produced nothing.
MIN_BACKUP_BYTES = 1024
STAMP_FORMAT = "%Y%m%dT%H%M%SZ"


class BackupError(Exception):
    """A backup, restore or prune step failed; the message names the step and never a secret."""


# ---------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------

@dataclass
class BackupConfig:
    recipient: str
    local_dir: str
    bucket: str
    endpoint_url: str
    access_key: str
    secret_key: str
    region: str
    prefix: str
    keep_daily: int
    keep_weekly: int
    keep_monthly: int
    gnupg_home: str
    passphrase_file: str
    ping_url: str

    @property
    def uses_bucket(self) -> bool:
        return bool(self.bucket)


def load_config() -> BackupConfig:
    prefix = config("BACKUP_PREFIX", default="db/").strip().lstrip("/")

    if prefix and not prefix.endswith("/"):
        prefix += "/"

    return BackupConfig(
        recipient=config("BACKUP_GPG_RECIPIENT", default="").strip(),
        local_dir=config("BACKUP_LOCAL_DIR", default="").strip(),
        bucket=config("BACKUP_S3_BUCKET", default="").strip(),
        endpoint_url=config("BACKUP_S3_ENDPOINT_URL", default="").strip(),
        access_key=config("BACKUP_S3_ACCESS_KEY_ID", default="").strip(),
        secret_key=config("BACKUP_S3_SECRET_ACCESS_KEY", default="").strip(),
        region=config("BACKUP_S3_REGION", default="auto").strip() or "auto",
        prefix=prefix,
        keep_daily=config("BACKUP_KEEP_DAILY", default=7, cast=int),
        keep_weekly=config("BACKUP_KEEP_WEEKLY", default=4, cast=int),
        keep_monthly=config("BACKUP_KEEP_MONTHLY", default=6, cast=int),
        gnupg_home=config("BACKUP_GNUPGHOME", default="").strip(),
        passphrase_file=config("BACKUP_GPG_PASSPHRASE_FILE", default="").strip(),
        ping_url=config("BACKUP_PING_URL", default="").strip(),
    )


def validate_config(cfg: BackupConfig, *, need_recipient=True) -> None:
    if need_recipient and not cfg.recipient:
        raise BackupError("BACKUP_GPG_RECIPIENT is not set (the PUBLIC key to encrypt to).")

    if not cfg.uses_bucket and not cfg.local_dir:
        raise BackupError("Set BACKUP_S3_BUCKET (private bucket) or BACKUP_LOCAL_DIR.")

    if cfg.uses_bucket:
        media_bucket = getattr(settings, "AWS_STORAGE_BUCKET_NAME", "") or ""

        if cfg.bucket == media_bucket:
            raise BackupError(
                "BACKUP_S3_BUCKET is the media bucket. Backups need their own PRIVATE bucket."
            )

        if not (cfg.access_key and cfg.secret_key):
            raise BackupError("BACKUP_S3_ACCESS_KEY_ID and BACKUP_S3_SECRET_ACCESS_KEY are required.")

    if min(cfg.keep_daily, cfg.keep_weekly, cfg.keep_monthly) < 0 or cfg.keep_daily < 1:
        raise BackupError("BACKUP_KEEP_DAILY must be at least 1 and the others 0 or more.")


# ---------------------------------------------------------------------
# Stores
# ---------------------------------------------------------------------

class LocalStore:
    def __init__(self, directory: str, prefix: str):
        self.root = Path(directory)
        self.prefix = prefix
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key):
        path = (self.root / key).resolve()

        if self.root.resolve() not in path.parents:
            raise BackupError("Refusing a path outside the backup folder.")

        return path

    def put(self, source: Path, key: str) -> None:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)

    def get(self, key: str, target: Path) -> None:
        shutil.copyfile(self._path(key), target)

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def keys(self) -> list[str]:
        base = self.root / self.prefix
        return sorted(
            str(p.relative_to(self.root)) for p in base.rglob("*") if p.is_file()
        ) if base.exists() else []


class S3Store:
    def __init__(self, cfg: BackupConfig, client=None):
        self.bucket = cfg.bucket
        self.prefix = cfg.prefix

        if client is None:
            import boto3

            client = boto3.client(
                "s3",
                endpoint_url=cfg.endpoint_url or None,
                aws_access_key_id=cfg.access_key,
                aws_secret_access_key=cfg.secret_key,
                region_name=cfg.region,
            )

        self.client = client

    def put(self, source: Path, key: str) -> None:
        self.client.upload_file(str(source), self.bucket, key)

    def get(self, key: str, target: Path) -> None:
        self.client.download_file(self.bucket, key, str(target))

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def keys(self) -> list[str]:
        found, token = [], None

        while True:
            args = {"Bucket": self.bucket, "Prefix": self.prefix}

            if token:
                args["ContinuationToken"] = token

            page = self.client.list_objects_v2(**args)
            found += [item["Key"] for item in page.get("Contents", [])]

            if not page.get("IsTruncated"):
                return sorted(found)

            token = page["NextContinuationToken"]


def open_store(cfg: BackupConfig):
    return S3Store(cfg) if cfg.uses_bucket else LocalStore(cfg.local_dir, cfg.prefix)


# ---------------------------------------------------------------------
# Names and retention
# ---------------------------------------------------------------------

def backup_key(prefix: str, now: datetime) -> str:
    return f"{prefix}laverna-{now.astimezone(timezone.utc).strftime(STAMP_FORMAT)}.dump.gpg"


def parse_stamp(key: str):
    match = NAME_RE.match(key)

    if not match:
        return None

    return datetime.strptime(match.group("stamp"), STAMP_FORMAT).replace(tzinfo=timezone.utc)


def select_keep(keys, *, now, daily, weekly, monthly) -> set:
    """Which backup keys to KEEP. Keeps the newest backup of each of the last
    ``daily`` days, ``weekly`` ISO weeks and ``monthly`` months, and always the
    newest one of all. Keys that are not ours are ignored (never listed)."""

    dated = sorted(((parse_stamp(k), k) for k in keys if parse_stamp(k)), reverse=True)

    if not dated:
        return set()

    keep = {dated[0][1]}

    def newest_per(bucket_of, limit):
        seen = {}

        for stamp, key in dated:
            seen.setdefault(bucket_of(stamp), key)

        for bucket in sorted(seen, reverse=True)[:limit]:
            keep.add(seen[bucket])

    # "last N days" counts calendar days that have a backup, newest first.
    newest_per(lambda s: s.date(), daily)
    newest_per(lambda s: tuple(s.isocalendar()[:2]), weekly)
    newest_per(lambda s: (s.year, s.month), monthly)

    return keep


def prune(store, cfg: BackupConfig, *, now=None, dry_run=False) -> list[str]:
    """Delete backups outside the retention rule. Returns the deleted (or, in a
    dry run, the would-be-deleted) keys. Never touches a key that does not
    look like one of our dumps, and never deletes the newest backup."""

    now = now or datetime.now(timezone.utc)
    ours = [k for k in store.keys() if parse_stamp(k)]
    keep = select_keep(ours, now=now, daily=cfg.keep_daily, weekly=cfg.keep_weekly, monthly=cfg.keep_monthly)
    doomed = [k for k in ours if k not in keep]

    if ours and not keep:
        raise BackupError("Retention would delete every backup; refusing.")

    for key in doomed:
        if not dry_run:
            store.delete(key)
            store.delete(key + ".sha256")

    return doomed


# ---------------------------------------------------------------------
# Database connection
# ---------------------------------------------------------------------

def db_params(name: str | None = None) -> dict:
    db = settings.DATABASES["default"]

    if "postgresql" not in db["ENGINE"]:
        raise BackupError("Backups need PostgreSQL; this database is not PostgreSQL.")

    return {
        "host": db.get("HOST") or "localhost",
        "port": str(db.get("PORT") or "5432"),
        "user": db.get("USER") or "",
        "password": db.get("PASSWORD") or "",
        "name": name or db["NAME"],
    }


def _pg_env(params) -> dict:
    env = dict(os.environ)
    env["PGPASSWORD"] = params["password"]
    env["PGCONNECT_TIMEOUT"] = "15"
    return env


def _pg_args(params, name=None):
    # --no-password: never wait for a prompt (a timer has no terminal).
    return ["--no-password", "-h", params["host"], "-p", params["port"], "-U", params["user"], "-d", name or params["name"]]


def _gpg_base(cfg: BackupConfig) -> list[str]:
    command = ["gpg", "--batch", "--yes", "--no-tty", "--quiet"]

    if cfg.gnupg_home:
        command += ["--homedir", cfg.gnupg_home]

    return command


# ---------------------------------------------------------------------
# Backup
# ---------------------------------------------------------------------

def _sha256(path: Path) -> str:
    digest = hashlib.sha256()

    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()


def _run_pipe(first, second, *, first_env=None, second_env=None, label_first, label_second):
    """first | second, waiting for both and reporting which one failed."""

    p1 = subprocess.Popen(first, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=first_env)
    p2 = subprocess.Popen(second, stdin=p1.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=second_env)
    p1.stdout.close()
    _, err2 = p2.communicate()
    err1 = p1.stderr.read()
    p1.stderr.close()
    p1.wait()

    if p1.returncode != 0:
        raise BackupError(f"{label_first} failed (exit {p1.returncode}): {err1.decode(errors='replace').strip()[:300]}")

    if p2.returncode != 0:
        raise BackupError(f"{label_second} failed (exit {p2.returncode}): {err2.decode(errors='replace').strip()[:300]}")


def create_backup(cfg: BackupConfig | None = None, *, store=None, now=None) -> dict:
    cfg = cfg or load_config()
    validate_config(cfg)
    params = db_params()
    store = store or open_store(cfg)
    now = now or datetime.now(timezone.utc)
    key = backup_key(cfg.prefix, now)

    workdir = Path(tempfile.mkdtemp(prefix="laverna-backup-"))
    os.chmod(workdir, 0o700)

    try:
        encrypted = workdir / "dump.gpg"
        dump = ["pg_dump", "--format=custom", "--no-owner", "--no-acl", *_pg_args(params)]
        encrypt = _gpg_base(cfg) + [
            "--trust-model", "always", "--compress-algo", "none",
            "--recipient", cfg.recipient, "--output", str(encrypted), "--encrypt",
        ]

        _run_pipe(dump, encrypt, first_env=_pg_env(params), label_first="pg_dump", label_second="gpg")

        size = encrypted.stat().st_size

        if size < MIN_BACKUP_BYTES:
            raise BackupError("The encrypted dump is suspiciously small; not uploading it.")

        checksum = _sha256(encrypted)
        sidecar = workdir / "dump.sha256"
        sidecar.write_text(f"{checksum}  {Path(key).name}\n")

        store.put(encrypted, key)
        store.put(sidecar, key + ".sha256")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    return {"key": key, "bytes": size, "sha256": checksum}


# ---------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------

def latest_key(store) -> str:
    keys = [k for k in store.keys() if parse_stamp(k)]

    if not keys:
        raise BackupError("There are no backups in the destination.")

    return max(keys, key=parse_stamp)


def _target_is_empty(params) -> bool:
    import psycopg2

    connection = psycopg2.connect(
        host=params["host"], port=params["port"], user=params["user"],
        password=params["password"], dbname=params["name"], connect_timeout=15,
    )

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")
            return cursor.fetchone()[0] == 0
    finally:
        connection.close()


def restore_backup(key, *, target_db, cfg: BackupConfig | None = None, store=None,
                   allow_live=False, force=False) -> dict:
    """Decrypt a backup (needs the PRIVATE key on this machine) and restore it
    into ``target_db``. Refuses the configured live database unless
    ``allow_live``, and refuses a database that already has tables unless
    ``force``."""

    cfg = cfg or load_config()
    validate_config(cfg, need_recipient=False)
    store = store or open_store(cfg)
    live = settings.DATABASES["default"]["NAME"]

    if target_db == live and not allow_live:
        raise BackupError(
            "The target is the configured live database. Restore into a NEW database first; "
            "pass the explicit live-database flag only for a real disaster recovery."
        )

    params = db_params(target_db)

    if not force and not _target_is_empty(params):
        raise BackupError(f"Database '{target_db}' already has tables; refusing. Use an empty database.")

    key = key or latest_key(store)
    workdir = Path(tempfile.mkdtemp(prefix="laverna-restore-"))
    os.chmod(workdir, 0o700)

    try:
        encrypted = workdir / "dump.gpg"
        store.get(key, encrypted)

        sidecar = workdir / "dump.sha256"

        try:
            store.get(key + ".sha256", sidecar)
        except Exception as error:  # noqa: BLE001
            raise BackupError("The checksum file for this backup is missing; refusing to restore.") from error

        expected = sidecar.read_text().split()[0]

        if _sha256(encrypted) != expected:
            raise BackupError("Checksum mismatch: the backup is damaged or was changed. Not restoring.")

        decrypt = _gpg_base(cfg)

        if cfg.passphrase_file:
            # Only for a private key that has a passphrase and a restore run by a script.
            decrypt += ["--pinentry-mode", "loopback", "--passphrase-file", cfg.passphrase_file]

        decrypt += ["--decrypt", str(encrypted)]
        restore = ["pg_restore", "--no-owner", "--no-acl", "--exit-on-error", *_pg_args(params)]

        if force:
            restore.insert(1, "--clean")
            restore.insert(2, "--if-exists")

        _run_pipe(decrypt, restore, second_env=_pg_env(params), label_first="gpg (decrypt: is the private key available?)", label_second="pg_restore")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    return {"key": key, "database": target_db}


# ---------------------------------------------------------------------
# After a successful run
# ---------------------------------------------------------------------

def ping_success(url: str) -> bool:
    """Tell a dead-man's-switch monitor the backup finished. The URL is a
    secret: it is never logged. Returns True when delivered."""

    if not url:
        return False

    if not url.startswith("https://"):
        logger.error("BACKUP_PING_URL must be an https:// address; not pinged.")
        return False

    import requests

    try:
        return requests.get(url, timeout=10, allow_redirects=False).status_code < 400
    except requests.RequestException as error:
        logger.warning("Backup ping not delivered (%s).", type(error).__name__)
        return False
