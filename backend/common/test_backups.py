"""Phase 5C: encrypted backups. Real gpg, stub pg_dump/pg_restore, local folder as the bucket."""

import os
import shutil
import stat
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from common import backups
from common.backups import BackupConfig, BackupError, LocalStore, S3Store

UTC = timezone.utc
FAKE_DB = {"default": {
    "ENGINE": "django.db.backends.postgresql", "NAME": "laverna_live", "USER": "u",
    "PASSWORD": "pw-not-printed", "HOST": "db.internal", "PORT": "5432",
}}
DUMP_BYTES = b"PGDMP-pretend-custom-format-dump " + b"customer-row " * 200


def at(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=UTC)


def make_cfg(**over):
    base = dict(
        recipient="backup@laverna.test", local_dir="", bucket="", endpoint_url="", access_key="", secret_key="",
        region="auto", prefix="db/", keep_daily=7, keep_weekly=4, keep_monthly=6, gnupg_home="",
        passphrase_file="", ping_url="",
    )
    base.update(over)
    return BackupConfig(**base)


def gpg_available():
    return shutil.which("gpg") is not None


def new_keyring(email, passphrase=None):
    """A throwaway keyring with one key (public + private); no passphrase unless given."""

    home = tempfile.mkdtemp(prefix="gnupg-test-")
    os.chmod(home, 0o700)
    protection = "%no-protection\n" if passphrase is None else ""
    spec = (
        protection + "Key-Type: EDDSA\nKey-Curve: ed25519\nKey-Usage: sign\n"
        "Subkey-Type: ECDH\nSubkey-Curve: cv25519\nSubkey-Usage: encrypt\n"
        + (f"Passphrase: {passphrase}\n" if passphrase is not None else "")
        + f"Name-Real: Test Backup\nName-Email: {email}\nExpire-Date: 0\n%commit\n"
    )
    subprocess.run(["gpg", "--homedir", home, "--batch", "--quiet", "--pinentry-mode", "loopback", "--gen-key"], input=spec.encode(), check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return home


def export_public(private_home, email):
    out = subprocess.run(["gpg", "--homedir", private_home, "--export", email], check=True, capture_output=True).stdout
    home = tempfile.mkdtemp(prefix="gnupg-pub-")
    os.chmod(home, 0o700)
    subprocess.run(["gpg", "--homedir", home, "--batch", "--quiet", "--import"], input=out, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return home


# ---------------------------------------------------------------------
# Retention (pure)
# ---------------------------------------------------------------------

class RetentionTests(SimpleTestCase):
    def keys(self, days, hour="03:00", start="2026-12-17"):
        base = datetime.strptime(start, "%Y-%m-%d").replace(tzinfo=UTC)
        return [backups.backup_key("db/", base - timedelta(days=d, hours=-int(hour[:2]))) for d in range(days)]

    def keep(self, keys, **over):
        args = dict(now=at("2026-12-17 04:00"), daily=7, weekly=4, monthly=6)
        args.update(over)
        return backups.select_keep(keys, **args)

    def test_keeps_the_last_seven_days_plus_weekly_and_monthly(self):
        keys = self.keys(200)
        kept = self.keep(keys)

        newest7 = set(sorted(keys, reverse=True)[:7])
        self.assertTrue(newest7 <= kept)
        self.assertLess(len(kept), 25)
        self.assertGreaterEqual(len(kept), 7 + 3)  # plus older weeks and months

    def test_old_ones_beyond_every_window_are_dropped(self):
        keys = self.keys(400)
        kept = self.keep(keys)

        oldest = sorted(keys)[0]
        self.assertNotIn(oldest, kept)

    def test_the_newest_is_always_kept(self):
        keys = self.keys(3)

        self.assertIn(sorted(keys)[-1], self.keep(keys, daily=1, weekly=0, monthly=0))

    def test_two_backups_the_same_day_keep_the_newest_only(self):
        a = backups.backup_key("db/", at("2026-12-17 01:00"))
        b = backups.backup_key("db/", at("2026-12-17 09:00"))

        self.assertEqual(self.keep([a, b], weekly=0, monthly=0), {b})

    def test_foreign_files_are_ignored(self):
        keys = self.keys(2) + ["db/notes.txt", "db/laverna-latest.dump", "other/laverna-20260101T000000Z.dump.gpg.sha256"]

        self.assertEqual(self.keep(keys), set(self.keys(2)))

    def test_nothing_in_nothing_out(self):
        self.assertEqual(self.keep([]), set())

    def test_stamp_roundtrip(self):
        key = backups.backup_key("db/", at("2026-12-17 04:05"))

        self.assertEqual(key, "db/laverna-20261217T040500Z.dump.gpg")
        self.assertEqual(backups.parse_stamp(key), at("2026-12-17 04:05"))
        self.assertIsNone(backups.parse_stamp("db/random.gpg"))


class ConfigTests(SimpleTestCase):
    def test_a_folder_destination_is_valid(self):
        backups.validate_config(make_cfg(local_dir="/tmp/x"))

    def test_needs_a_destination_and_a_recipient(self):
        with self.assertRaises(BackupError):
            backups.validate_config(make_cfg())

        with self.assertRaises(BackupError):
            backups.validate_config(make_cfg(local_dir="/tmp/x", recipient=""))

        backups.validate_config(make_cfg(local_dir="/tmp/x", recipient=""), need_recipient=False)

    @override_settings(AWS_STORAGE_BUCKET_NAME="media-bucket")
    def test_the_media_bucket_is_refused(self):
        with self.assertRaises(BackupError) as ctx:
            backups.validate_config(make_cfg(bucket="media-bucket", access_key="a", secret_key="b"))

        self.assertIn("PRIVATE", str(ctx.exception))

    @override_settings(AWS_STORAGE_BUCKET_NAME="media-bucket")
    def test_a_separate_bucket_needs_its_own_credentials(self):
        with self.assertRaises(BackupError):
            backups.validate_config(make_cfg(bucket="backups"))

        backups.validate_config(make_cfg(bucket="backups", access_key="a", secret_key="b"))

    def test_retention_numbers_are_checked(self):
        with self.assertRaises(BackupError):
            backups.validate_config(make_cfg(local_dir="/tmp/x", keep_daily=0))

    @override_settings(DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}})
    def test_sqlite_is_refused_clearly(self):
        with self.assertRaises(BackupError):
            backups.db_params()


# ---------------------------------------------------------------------
# Stores
# ---------------------------------------------------------------------

class LocalStoreTests(SimpleTestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = LocalStore(str(self.dir), "db/")

    def test_put_get_list_delete(self):
        src = self.dir / "src.bin"
        src.write_bytes(b"abc")
        self.store.put(src, "db/laverna-20261217T030000Z.dump.gpg")

        self.assertEqual(self.store.keys(), ["db/laverna-20261217T030000Z.dump.gpg"])
        target = self.dir / "out.bin"
        self.store.get("db/laverna-20261217T030000Z.dump.gpg", target)
        self.assertEqual(target.read_bytes(), b"abc")
        self.store.delete("db/laverna-20261217T030000Z.dump.gpg")
        self.assertEqual(self.store.keys(), [])

    def test_path_escape_is_refused(self):
        with self.assertRaises(BackupError):
            self.store.delete("../../etc/passwd")

    def test_prune_deletes_old_dumps_and_their_checksums_only(self):
        src = self.dir / "src.bin"
        src.write_bytes(b"x")
        cfg = make_cfg(local_dir=str(self.dir), keep_daily=2, keep_weekly=0, keep_monthly=0)
        now = at("2026-12-17 05:00")

        for day in (17, 16, 15, 14):
            key = backups.backup_key("db/", at(f"2026-12-{day} 03:00"))
            self.store.put(src, key)
            self.store.put(src, key + ".sha256")

        self.store.put(src, "db/README.txt")

        dry = backups.prune(self.store, cfg, now=now, dry_run=True)
        self.assertEqual(len(dry), 2)
        self.assertEqual(len(self.store.keys()), 9)  # nothing deleted yet

        done = backups.prune(self.store, cfg, now=now)

        self.assertEqual(len(done), 2)
        left = self.store.keys()
        self.assertIn("db/README.txt", left)
        self.assertEqual(sorted(k for k in left if k.endswith(".gpg")), [
            "db/laverna-20261216T030000Z.dump.gpg", "db/laverna-20261217T030000Z.dump.gpg"])
        self.assertFalse([k for k in left if "1214" in k or "1215" in k])


class S3StoreTests(SimpleTestCase):
    def test_uses_the_client_with_bucket_and_prefix(self):
        client = mock.Mock()
        client.list_objects_v2.side_effect = [
            {"Contents": [{"Key": "db/b"}], "IsTruncated": True, "NextContinuationToken": "t"},
            {"Contents": [{"Key": "db/a"}], "IsTruncated": False},
        ]
        store = S3Store(make_cfg(bucket="backups"), client=client)

        self.assertEqual(store.keys(), ["db/a", "db/b"])
        self.assertEqual(client.list_objects_v2.call_args_list[0].kwargs, {"Bucket": "backups", "Prefix": "db/"})
        self.assertEqual(client.list_objects_v2.call_args_list[1].kwargs["ContinuationToken"], "t")

        store.put(Path("/tmp/x"), "db/k")
        client.upload_file.assert_called_once_with("/tmp/x", "backups", "db/k")
        store.delete("db/k")
        client.delete_object.assert_called_once_with(Bucket="backups", Key="db/k")


# ---------------------------------------------------------------------
# Encrypt / upload / decrypt / restore with stubs for the two Postgres tools
# ---------------------------------------------------------------------

@override_settings(DATABASES=FAKE_DB)
class BackupRoundTripTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        if not gpg_available():
            return

        cls.private_home = new_keyring("backup@laverna.test")
        cls.public_home = export_public(cls.private_home, "backup@laverna.test")

    @classmethod
    def tearDownClass(cls):
        for home in (getattr(cls, "private_home", None), getattr(cls, "public_home", None)):
            if home:
                shutil.rmtree(home, ignore_errors=True)

        super().tearDownClass()

    def setUp(self):
        if not gpg_available():
            self.skipTest("gpg is not installed")

        self.work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.work, True)
        self.bin = self.work / "bin"
        self.bin.mkdir()
        self.bucket = self.work / "bucket"
        self.restored = self.work / "restored.bin"
        self.pg_args = self.work / "pg_args.txt"
        (self.work / "dump.bin").write_bytes(DUMP_BYTES)

        self.stub("pg_dump", f'echo "$@" > "{self.pg_args}"\necho "pw=$PGPASSWORD" >> "{self.pg_args}"\ncat "{self.work}/dump.bin"')
        self.stub("pg_restore", f'echo "$@" > "{self.work}/pg_restore_args.txt"\necho "pw=$PGPASSWORD" >> "{self.work}/pg_restore_args.txt"\ncat > "{self.restored}"')

        patcher = mock.patch.dict(os.environ, {"PATH": f"{self.bin}:{os.environ['PATH']}"})
        patcher.start()
        self.addCleanup(patcher.stop)

        self.pub = make_cfg(local_dir=str(self.bucket), gnupg_home=self.public_home)
        self.priv = make_cfg(local_dir=str(self.bucket), gnupg_home=self.private_home)

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def run_backup(self, now="2026-12-17 03:00", cfg=None):
        return backups.create_backup(cfg or self.pub, now=at(now))

    def test_backup_is_encrypted_and_uploaded_with_a_checksum(self):
        result = self.run_backup()

        stored = self.bucket / result["key"]
        data = stored.read_bytes()
        self.assertNotIn(b"customer-row", data)
        self.assertNotIn(b"PGDMP", data)
        self.assertTrue((self.bucket / (result["key"] + ".sha256")).exists())
        self.assertEqual(result["key"], "db/laverna-20261217T030000Z.dump.gpg")

    def test_no_plaintext_dump_is_left_behind_in_the_temp_folder(self):
        before = set(Path(tempfile.gettempdir()).glob("laverna-backup-*"))

        self.run_backup()

        self.assertEqual(set(Path(tempfile.gettempdir()).glob("laverna-backup-*")), before)

    def test_the_database_password_goes_in_the_environment_not_the_arguments(self):
        self.run_backup()

        lines = self.pg_args.read_text().splitlines()
        self.assertNotIn("pw-not-printed", lines[0])
        self.assertEqual(lines[1], "pw=pw-not-printed")
        self.assertIn("--format=custom", lines[0])
        self.assertIn("-h db.internal", lines[0])
        self.assertIn("--no-password", lines[0])

    def test_restore_decrypts_exactly(self):
        result = self.run_backup()

        with mock.patch.object(backups, "_target_is_empty", return_value=True):
            backups.restore_backup(result["key"], target_db="laverna_restore", cfg=self.priv)

        self.assertEqual(self.restored.read_bytes(), DUMP_BYTES)
        args = (self.work / "pg_restore_args.txt").read_text()
        self.assertIn("laverna_restore", args)
        self.assertIn("pw=pw-not-printed", args)  # restore must authenticate too (found by the real-Postgres test)

    def test_restore_defaults_to_the_newest_backup(self):
        self.run_backup("2026-12-16 03:00")
        (self.work / "dump.bin").write_bytes(b"NEWER-DUMP " * 200)
        self.run_backup("2026-12-17 03:00")

        with mock.patch.object(backups, "_target_is_empty", return_value=True):
            result = backups.restore_backup("", target_db="r", cfg=self.priv)

        self.assertIn("20261217", result["key"])
        self.assertTrue(self.restored.read_bytes().startswith(b"NEWER-DUMP"))

    def test_the_server_keyring_cannot_decrypt_its_own_backups(self):
        """Only the public key is on the VPS: a stolen server and bucket are not enough."""

        result = self.run_backup()
        server_side = make_cfg(local_dir=str(self.bucket), gnupg_home=self.public_home)

        with mock.patch.object(backups, "_target_is_empty", return_value=True):
            with self.assertRaises(BackupError) as ctx:
                backups.restore_backup(result["key"], target_db="r", cfg=server_side)

        self.assertIn("gpg", str(ctx.exception))
        self.assertFalse(self.restored.exists() and self.restored.stat().st_size)

    def test_a_passphrase_protected_private_key_restores_with_a_passphrase_file(self):
        protected = new_keyring("backup@laverna.test", passphrase="correct horse battery")
        public = export_public(protected, "backup@laverna.test")
        self.addCleanup(lambda: [subprocess.run(["gpgconf", "--homedir", h, "--kill", "all"], capture_output=True) or shutil.rmtree(h, True) for h in (protected, public)])
        result = backups.create_backup(make_cfg(local_dir=str(self.bucket), gnupg_home=public), now=at("2026-12-17 03:00"))
        passfile = self.work / "pass.txt"
        passfile.write_text("correct horse battery\n")

        with mock.patch.object(backups, "_target_is_empty", return_value=True):
            with self.assertRaises(BackupError):  # wrong or no passphrase: cannot decrypt in batch mode
                backups.restore_backup(result["key"], target_db="r", cfg=make_cfg(local_dir=str(self.bucket), gnupg_home=protected))

            backups.restore_backup(result["key"], target_db="r", cfg=make_cfg(
                local_dir=str(self.bucket), gnupg_home=protected, passphrase_file=str(passfile)))

        self.assertEqual(self.restored.read_bytes(), DUMP_BYTES)

    def test_a_different_private_key_cannot_decrypt(self):
        result = self.run_backup()
        other = new_keyring("someone-else@laverna.test")
        self.addCleanup(shutil.rmtree, other, True)

        with mock.patch.object(backups, "_target_is_empty", return_value=True):
            with self.assertRaises(BackupError):
                backups.restore_backup(result["key"], target_db="r", cfg=make_cfg(local_dir=str(self.bucket), gnupg_home=other))

    def test_a_tampered_backup_is_refused_before_anything_runs(self):
        result = self.run_backup()
        path = self.bucket / result["key"]
        path.write_bytes(path.read_bytes()[:-5] + b"XXXXX")

        with mock.patch.object(backups, "_target_is_empty", return_value=True):
            with self.assertRaises(BackupError) as ctx:
                backups.restore_backup(result["key"], target_db="r", cfg=self.priv)

        self.assertIn("Checksum", str(ctx.exception))
        self.assertFalse(self.restored.exists())

    def test_a_missing_checksum_file_is_refused(self):
        result = self.run_backup()
        (self.bucket / (result["key"] + ".sha256")).unlink()

        with mock.patch.object(backups, "_target_is_empty", return_value=True):
            with self.assertRaises(BackupError):
                backups.restore_backup(result["key"], target_db="r", cfg=self.priv)

    def test_the_live_database_is_never_the_default_target(self):
        result = self.run_backup()

        with self.assertRaises(BackupError) as ctx:
            backups.restore_backup(result["key"], target_db="laverna_live", cfg=self.priv)

        self.assertIn("live", str(ctx.exception))
        self.assertFalse(self.restored.exists())

    def test_a_database_with_tables_is_refused_without_force(self):
        result = self.run_backup()

        with mock.patch.object(backups, "_target_is_empty", return_value=False):
            with self.assertRaises(BackupError):
                backups.restore_backup(result["key"], target_db="r", cfg=self.priv)

    def test_a_failing_pg_dump_uploads_nothing(self):
        self.stub("pg_dump", 'echo "connection refused" >&2\nexit 2')

        with self.assertRaises(BackupError) as ctx:
            self.run_backup()

        self.assertIn("pg_dump", str(ctx.exception))
        self.assertEqual(list(self.bucket.rglob("*.gpg")) if self.bucket.exists() else [], [])

    def test_an_empty_dump_is_not_uploaded(self):
        self.stub("pg_dump", "true")

        with self.assertRaises(BackupError):
            self.run_backup()

        self.assertEqual(list(self.bucket.rglob("*.gpg")) if self.bucket.exists() else [], [])

    def test_encrypting_to_an_unknown_recipient_fails(self):
        with self.assertRaises(BackupError) as ctx:
            backups.create_backup(make_cfg(local_dir=str(self.bucket), gnupg_home=self.public_home, recipient="nobody@nowhere.test"), now=at("2026-12-17 03:00"))

        self.assertIn("gpg", str(ctx.exception))

    def test_commands_backup_prune_list_restore(self):
        env = {
            "BACKUP_GPG_RECIPIENT": "backup@laverna.test", "BACKUP_LOCAL_DIR": str(self.bucket),
            "BACKUP_GNUPGHOME": self.public_home, "BACKUP_KEEP_DAILY": "7",
        }
        out = mock.MagicMock()

        with mock.patch.dict(os.environ, env):
            from io import StringIO

            out = StringIO()
            call_command("backup_database", stdout=out)
            self.assertIn("backup ok: db/laverna-", out.getvalue())
            self.assertNotIn("pw-not-printed", out.getvalue())

            out = StringIO()
            call_command("prune_backups", stdout=out)
            self.assertIn("would delete (dry run) 0", out.getvalue())

        with mock.patch.dict(os.environ, {**env, "BACKUP_GNUPGHOME": self.private_home}):
            out = StringIO()
            call_command("restore_database", "--target-db", "x", "--list", stdout=out)
            self.assertIn("laverna-", out.getvalue())

            with self.assertRaises(CommandError):
                call_command("restore_database", "--target-db", "laverna_live", stdout=StringIO())

    def test_backup_command_pings_the_monitor_only_on_success_and_never_prints_the_url(self):
        env = {
            "BACKUP_GPG_RECIPIENT": "backup@laverna.test", "BACKUP_LOCAL_DIR": str(self.bucket),
            "BACKUP_GNUPGHOME": self.public_home, "BACKUP_PING_URL": "https://monitor.example.com/SECRET-PING",
        }
        from io import StringIO

        with mock.patch.dict(os.environ, env), mock.patch("requests.get", return_value=mock.Mock(status_code=200)) as get:
            out = StringIO()
            call_command("backup_database", stdout=out)

        get.assert_called_once()
        self.assertNotIn("SECRET-PING", out.getvalue())

        self.stub("pg_dump", "exit 2")

        with mock.patch.dict(os.environ, env), mock.patch("requests.get") as get:
            with self.assertRaises(CommandError):
                call_command("backup_database", stdout=StringIO())

        get.assert_not_called()


class PingTests(SimpleTestCase):
    def test_off_https_only_and_no_url_in_logs(self):
        self.assertFalse(backups.ping_success(""))
        self.assertFalse(backups.ping_success("http://x.example/p"))

        import requests

        with mock.patch("requests.get", side_effect=requests.ConnectionError("failed https://x.example/SECRET")), \
             self.assertLogs("common.backups", "WARNING") as logs:
            self.assertFalse(backups.ping_success("https://x.example/SECRET"))

        self.assertNotIn("SECRET", "".join(logs.output))
