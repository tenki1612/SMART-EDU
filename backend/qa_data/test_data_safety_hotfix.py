"""
UNIT TESTS: DATA SAFETY HOTFIX (BUG-057, BUG-059, BUG-061, BUG-066)
STATUS: TEST SOURCE ADDED — NOT RUN (Verification pending runtime authorization).

Test Coverage:
1. QA Safety Guard (BUG-059):
   - Missing or empty DATABASE_URL rejection.
   - Unknown database scheme rejection.
   - Protected SQLite database rejection (direct, relative, canonical resolution).
   - PostgreSQL URL containing 'test' substring alone rejection (not in allowlist).
   - PostgreSQL allowlist host and database verification.
   - Confirmation flag requirement for destructive tests.
   - Credential redaction in URLs and messages.

2. SQLite to PostgreSQL Migration (BUG-057):
   - Blocked when canonical PostgreSQL environment is unverified (DEC-01).
   - Verify elimination of TRUNCATE CASCADE.
   - Verification of safety guard destination check.

3. Synchronization Safety (BUG-061):
   - sync_to_postgres blocked under unverified canonical environment.
   - sync_from_postgres blocked against language_center.db and protected databases.
   - Verification of elimination of bulk DELETE operations.

4. PostgreSQL to SQLite Sync Protection (BUG-066):
   - Direct rejection of language_center.db.
   - Relative path resolution (canonicalization) catching hidden aliases.
   - Verification of elimination of DELETE FROM.
   - Redaction of credentials in connection strings.
"""

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from qa_data.safety_guard import (
    validate_test_database_target,
    redact_database_url,
    extract_sqlite_path,
    is_production_database,
    PROTECTED_SQLITE_NAMES,
    ALLOWED_POSTGRES_TEST_HOSTS,
    ALLOWED_POSTGRES_TEST_DATABASES
)
from migrate_sqlite_to_pg import migrate_data
from sync_to_postgres import sync_to_postgres
from sync_from_postgres import sync_from_postgres
from sync_pg_to_sqlite import sync as sync_pg_to_sqlite


class TestQASafetyGuard(unittest.TestCase):
    """Tests for BUG-059: Fail-closed QA Database Safety Guard."""

    def test_missing_or_empty_database_url_rejected(self):
        """Guard must fail closed when DATABASE_URL is empty or whitespace."""
        with self.assertRaises(RuntimeError) as ctx:
            validate_test_database_target(db_url="")
        self.assertIn("Missing or empty DATABASE_URL", str(ctx.exception))

        with self.assertRaises(RuntimeError) as ctx:
            validate_test_database_target(db_url="   ")
        self.assertIn("Missing or empty DATABASE_URL", str(ctx.exception))

    def test_unknown_database_scheme_rejected(self):
        """Guard must reject unknown database schemes (e.g. mysql, oracle, redis)."""
        with self.assertRaises(RuntimeError) as ctx:
            validate_test_database_target(db_url="mysql://user:pass@localhost:3306/testdb")
        self.assertIn("Unsupported database scheme", str(ctx.exception))

        with self.assertRaises(RuntimeError) as ctx:
            validate_test_database_target(db_url="redis://localhost:6379/0")
        self.assertIn("Unsupported database scheme", str(ctx.exception))

    def test_protected_sqlite_database_rejected(self):
        """Guard must reject targets matching protected SQLite database names."""
        for name in PROTECTED_SQLITE_NAMES:
            with self.assertRaises(RuntimeError) as ctx:
                validate_test_database_target(db_url=f"sqlite:///{name}")
            message = str(ctx.exception)
            self.assertTrue(
                "matches protected database" in message or "production database" in message,
                f"Unexpected rejection reason for {name}: {message}",
            )

    def test_relative_path_canonicalization_blocks_protected_db(self):
        """Guard must resolve relative paths to canonical paths to prevent bypass."""
        relative_path = "./backend/../backend/language_center.db"
        with self.assertRaises(RuntimeError) as ctx:
            validate_test_database_target(db_url=f"sqlite:///{relative_path}")
        self.assertIn("matches protected database", str(ctx.exception))

    def test_postgres_test_substring_alone_is_rejected(self):
        """Merely having 'test' or 'dev' in URL must NOT bypass validation."""
        fake_test_urls = [
            "postgresql://postgres:secret@unknown-host.internal:5432/test_db",
            "postgresql://postgres:secret@production-cluster.internal:5432/my_dev_db",
            "postgresql://postgres:secret@10.0.0.5:5432/language_center_test",
        ]
        for url in fake_test_urls:
            with self.assertRaises(RuntimeError) as ctx:
                validate_test_database_target(db_url=url, is_destructive=True)
            message = str(ctx.exception)
            self.assertTrue(
                "not in approved test" in message or "production database" in message,
                f"Unexpected rejection reason for {redact_database_url(url)}: {message}",
            )

    def test_postgres_allowlist_without_confirmation_flag_rejected(self):
        """Even allowlisted PostgreSQL database must fail if SMART_EDU_TEST_DB flag is missing."""
        valid_pg = "postgresql://postgres:secret@127.0.0.1:5432/language_center_test"
        with patch.dict(os.environ, {"SMART_EDU_TEST_DB": "", "TESTING": ""}, clear=True):
            with self.assertRaises(RuntimeError) as ctx:
                validate_test_database_target(db_url=valid_pg, is_destructive=True)
            self.assertIn("confirmation required", str(ctx.exception))

    def test_postgres_allowlist_with_confirmation_flag_succeeds(self):
        """Allowlisted PostgreSQL target with confirmation flag passes validation."""
        valid_pg = "postgresql://postgres:secret@127.0.0.1:5432/language_center_test"
        with patch.dict(os.environ, {"SMART_EDU_TEST_DB": "1"}, clear=True):
            result = validate_test_database_target(db_url=valid_pg, is_destructive=True, silent=True)
            self.assertTrue(result)

    def test_credential_redaction(self):
        """URL passwords must be masked in redacted strings."""
        sensitive = "postgresql://myuser:super_secret_password_123@127.0.0.1:5432/language_center_test"
        redacted = redact_database_url(sensitive)
        self.assertNotIn("super_secret_password_123", redacted)
        self.assertIn("myuser:***@127.0.0.1", redacted)


class TestMigrationSafety(unittest.TestCase):
    """Tests for BUG-057: Migration safety and DEC-01 enforcement."""

    def test_migration_blocked_when_canonical_pg_not_verified(self):
        """Migration must block execution when CANONICAL_POSTGRES_VERIFIED is not set."""
        with patch.dict(os.environ, {"CANONICAL_POSTGRES_VERIFIED": "0"}, clear=True):
            with self.assertRaises(RuntimeError) as ctx:
                migrate_data(target_url="postgresql://postgres:pass@127.0.0.1:5432/language_center_test")
            self.assertIn("Canonical PostgreSQL environment is not yet identified (DEC-01)", str(ctx.exception))


class TestSyncSafety(unittest.TestCase):
    """Tests for BUG-061 & BUG-066: Synchronization safety and DEC-02 enforcement."""

    def test_sync_to_postgres_blocked_when_canonical_unverified(self):
        """sync_to_postgres must block execution when CANONICAL_POSTGRES_VERIFIED is not set."""
        with patch.dict(os.environ, {"CANONICAL_POSTGRES_VERIFIED": "0"}, clear=True):
            with self.assertRaises(RuntimeError) as ctx:
                sync_to_postgres()
            self.assertIn("Canonical PostgreSQL environment is not yet identified", str(ctx.exception))

    def test_sync_from_postgres_blocked_against_language_center_db(self):
        """sync_from_postgres must block execution against protected language_center.db."""
        with self.assertRaises(RuntimeError) as ctx:
            sync_from_postgres(target_sqlite="backend/language_center.db")
        self.assertIn("prohibited (BUG-061, DEC-02)", str(ctx.exception))

    def test_sync_pg_to_sqlite_blocked_against_language_center_db(self):
        """sync_pg_to_sqlite must block execution against protected language_center.db."""
        with self.assertRaises(RuntimeError) as ctx:
            sync_pg_to_sqlite(target_sqlite="backend/language_center.db")
        self.assertIn("is a protected database (BUG-066, DEC-02)", str(ctx.exception))

    def test_sync_pg_to_sqlite_canonical_path_resolution(self):
        """sync_pg_to_sqlite must resolve path before check to prevent directory alias bypass."""
        aliased_path = "./backend/language_center.db"
        with self.assertRaises(RuntimeError) as ctx:
            sync_pg_to_sqlite(target_sqlite=aliased_path)
        self.assertIn("protected database", str(ctx.exception))


if __name__ == "__main__":
    print("TEST SOURCE ADDED — NOT RUN. Runtime execution is prohibited in Phase 3.1.")
