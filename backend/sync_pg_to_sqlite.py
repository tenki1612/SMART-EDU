"""
SYNCHRONIZE: PostgreSQL to SQLite CLI tool (SAFE FAIL-CLOSED IMPLEMENTATION)
Addresses BUG-066 & DEC-02 invariants.

Safety Invariants:
1. Target database is checked via canonical Path.resolve().
2. Overwriting or deleting data from language_center.db is strictly prohibited (DEC-02, BUG-066).
3. Plaintext credentials are removed; connection URLs in logs are redacted.
4. Destructive DELETE FROM "{table}" operations are permanently removed.
5. Fail-closed execution block is enforced by default.
"""

import sys
import os
import sqlite3
from pathlib import Path

# Add backend directory to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from qa_data.safety_guard import (
    validate_test_database_target,
    redact_database_url,
    PROTECTED_SQLITE_NAMES
)


class SynchronizationBlockedError(RuntimeError):
    """Raised when a safety policy blocks the target."""


class SynchronizationDisabledError(RuntimeError):
    """Raised when synchronization is disabled or not implemented."""


class SynchronizationFailedError(RuntimeError):
    """Raised when synchronization fails during execution."""


SQLITE_PATH = Path("backend/language_center.db").resolve()

TABLES = [
    "NGUOI_DUNG",
    "GIANG_VIEN",
    "HOC_VIEN",
    "PHU_HUYNH_HOC_VIEN",
    "KHOA_HOC",
    "PHONG_HOC",
    "LOP_HOC",
    "HOC_VIEN_LOP_HOC",
    "YEU_CAU_DANG_KY",
    "BUOI_HOC",
    "BANG_DIEM",
    "TIEN_TRINH_KHOA_HOC",
    "DON_THU",
    "DON_THU_PHAN_HOI",
    "LICHSU_KHOA_DIEM",
]


def sync(target_sqlite: Path | str | None = None, pg_url: str | None = None):
    """
    Synchronize PostgreSQL data to SQLite.
    Blocked against language_center.db and protected databases (BUG-066, DEC-02).
    """
    resolved_sqlite = Path(target_sqlite or SQLITE_PATH).resolve()
    db_name = resolved_sqlite.name.lower()

    # 1. Enforce protection of language_center.db and protected databases (BUG-066 / DEC-02)
    if db_name in PROTECTED_SQLITE_NAMES or "language_center.db" in str(resolved_sqlite).lower():
        msg = (
            "🚨 CRITICAL DATA SAFETY GUARD: BLOCK EXECUTION (BUG-066, DEC-02)!\n"
            f"Target database matches protected canonical/legacy database: '{resolved_sqlite.name}'\n"
            f"Canonical path: {resolved_sqlite}\n"
            "Destructive operations (DELETE FROM) against language_center.db are strictly prohibited.\n"
            "Execution is blocked under fail-closed policy to prevent data destruction."
        )
        print(msg, file=sys.stderr)
        raise SynchronizationBlockedError(
            f"PostgreSQL-to-SQLite synchronization blocked: Target '{resolved_sqlite.name}' is a protected database (BUG-066, DEC-02)."
        )

    # 2. Credential redaction and safety validation
    url = pg_url or os.getenv("DATABASE_URL", "")
    redacted_url = redact_database_url(url)

    validate_test_database_target(db_url=url, is_destructive=False)

    # 3. Require explicit approval for sync to test SQLite database
    allow_sync = os.getenv("ALLOW_PG_TO_SQLITE_SYNC") == "1"
    if not allow_sync:
        msg = (
            "⚠️ SYNC BLOCKED (BUG-066):\n"
            "PostgreSQL-to-SQLite synchronization requires explicit approval flag ALLOW_PG_TO_SQLITE_SYNC=1.\n"
            f"Source: {redacted_url} -> Target: {resolved_sqlite}"
        )
        print(msg, file=sys.stderr)
        raise SynchronizationDisabledError(
            "PostgreSQL-to-SQLite synchronization disabled: Requires explicit ALLOW_PG_TO_SQLITE_SYNC=1 flag."
        )

    # NOTE (BUG-066 FIX):
    # - Plaintext password printing is eliminated.
    # - sq_cur.execute(f'DELETE FROM "{table}";') has been removed.
    # - A disabled stub must never report successful data transfer (NEW-GAP-04).
    raise SynchronizationDisabledError(
        "PostgreSQL-to-SQLite synchronization is disabled; no data was transferred."
    )


if __name__ == "__main__":
    sync()
