"""Phase 5C: a real encrypted backup and restore with pg_dump, gpg and pg_restore.

Runs only on PostgreSQL with the client tools and gpg installed (the CI
Postgres job, or the throwaway local server: see common/test_postgres_only.py);
skipped otherwise. The "bucket" is a temporary folder.
"""

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

import psycopg2
from django.db import connection
from django.test import TransactionTestCase

from common import backups
from common.test_backups import export_public, make_cfg, new_keyring
from users.models import User


def tool_major(tool: str) -> int:
    """Major version of a PostgreSQL client tool, from `<tool> --version`."""

    out = subprocess.run([tool, "--version"], capture_output=True, text=True, check=True).stdout
    return parse_major(out)


def parse_major(text: str) -> int:
    match = re.search(r"\)\s+(\d+)", text)

    if not match:
        raise ValueError(f"cannot read a version from: {text!r}")

    return int(match.group(1))


class VersionParsingTests(TransactionTestCase):
    """Run on every database: no tools or Postgres needed."""

    def test_parse_major(self):
        self.assertEqual(parse_major("pg_dump (PostgreSQL) 16.16 (Ubuntu 16.16-1)"), 16)
        self.assertEqual(parse_major("pg_restore (PostgreSQL) 17.2"), 17)
        self.assertEqual(parse_major("pg_dump (PostgreSQL) 18beta1"), 18)

        with self.assertRaises(ValueError):
            parse_major("nonsense")


class RealBackupRestoreTests(TransactionTestCase):
    def setUp(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL only")

        for tool in ("gpg", "pg_dump", "pg_restore"):
            if shutil.which(tool) is None:
                self.skipTest(f"{tool} is not installed")

        # A client newer than the server writes SQL the server rejects (for example
        # `SET transaction_timeout`, PostgreSQL 17+), and pg_restore then fails with
        # a cryptic message. Fail early and say what to do. (Fail, not skip: a skip
        # would hide a mismatched CI or VPS setup.)
        server_major = connection.pg_version // 10000

        for tool in ("pg_dump", "pg_restore"):
            client_major = tool_major(tool)

            if client_major > server_major:
                self.fail(
                    f"{tool} is version {client_major} but the PostgreSQL server is {server_major}. "
                    f"The client major version must match the server's, never newer: "
                    f"install postgresql-client-{server_major} and put it first on PATH."
                )

        self.private = new_keyring("backup@laverna.test")
        self.public = export_public(self.private, "backup@laverna.test")
        self.bucket = Path(tempfile.mkdtemp())

        for path in (self.private, self.public, self.bucket):
            self.addCleanup(shutil.rmtree, path, True)

        self.target = "restore_check_" + os.urandom(3).hex()
        params = backups.db_params()
        self.admin = dict(host=params["host"], port=params["port"], user=params["user"], password=params["password"], dbname="postgres")
        self.addCleanup(self.drop_target)

    def sql(self, statement, dbname="postgres"):
        connection_ = psycopg2.connect(**{**self.admin, "dbname": dbname})
        connection_.autocommit = True

        try:
            with connection_.cursor() as cursor:
                cursor.execute(statement)
        finally:
            connection_.close()

    def drop_target(self):
        try:
            self.sql(f'DROP DATABASE IF EXISTS "{self.target}"')
        except Exception:  # noqa: BLE001
            pass

    def test_backup_then_restore_into_a_new_database_has_the_same_data(self):
        for number in range(3):
            User.objects.create_user(mobile_number=f"90000090{number:02d}", email=f"b{number}@x.test", full_name=f"Person {number}", password="Strong@Pass91")

        result = backups.create_backup(make_cfg(local_dir=str(self.bucket), gnupg_home=self.public))

        # The stored file is encrypted: none of the data is readable in it.
        blob = (self.bucket / result["key"]).read_bytes()
        self.assertNotIn(b"Person 1", blob)
        self.assertNotIn(b"PGDMP", blob)

        self.sql(f'CREATE DATABASE "{self.target}"')
        backups.restore_backup(result["key"], target_db=self.target, cfg=make_cfg(local_dir=str(self.bucket), gnupg_home=self.private))

        params = backups.db_params()
        restored = psycopg2.connect(host=params["host"], port=params["port"], user=params["user"], password=params["password"], dbname=self.target)

        try:
            with restored.cursor() as cursor:
                cursor.execute("SELECT full_name FROM users ORDER BY full_name")
                names = [row[0] for row in cursor.fetchall()]
                cursor.execute("SELECT count(*) FROM django_migrations")
                migrations = cursor.fetchone()[0]
        finally:
            restored.close()

        self.assertEqual(names, ["Person 0", "Person 1", "Person 2"])
        self.assertGreater(migrations, 20)

    def test_restoring_into_a_database_that_already_has_tables_is_refused(self):
        result = backups.create_backup(make_cfg(local_dir=str(self.bucket), gnupg_home=self.public))
        self.sql(f'CREATE DATABASE "{self.target}"')
        self.sql("CREATE TABLE already_here (id int)", dbname=self.target)

        with self.assertRaises(backups.BackupError):
            backups.restore_backup(result["key"], target_db=self.target, cfg=make_cfg(local_dir=str(self.bucket), gnupg_home=self.private))

    def test_the_public_key_alone_cannot_restore(self):
        result = backups.create_backup(make_cfg(local_dir=str(self.bucket), gnupg_home=self.public))
        self.sql(f'CREATE DATABASE "{self.target}"')

        with self.assertRaises(backups.BackupError):
            backups.restore_backup(result["key"], target_db=self.target, cfg=make_cfg(local_dir=str(self.bucket), gnupg_home=self.public))
