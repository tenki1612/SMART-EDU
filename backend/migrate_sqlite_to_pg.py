"""
MIGRATION: SQLite to PostgreSQL (SAFE FAIL-CLOSED IMPLEMENTATION)
Addresses BUG-057 & DEC-01 / DEC-02 invariants.

Safety Invariants:
1. Canonical PostgreSQL environment has not yet been identified (DEC-01).
   Live execution is blocked by default under fail-closed policy.
2. Destructive TRUNCATE TABLE ... CASCADE operations are permanently removed.
3. Destination database must be validated against the safety guard allowlist.
4. All credentials in logs and errors are strictly redacted.
5. All exceptions are preserved and handled with rollback; none are swallowed.
6. The 12 legacy English tables and data are strictly preserved (DEC-02).
"""

import sys
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")

import os
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))

import sqlite3
from sqlalchemy import create_engine, text, Boolean
from app.core.config import settings, _DEFAULT_DB
from app.core.database import Base
import app.models  # load all models for metadata
from qa_data.safety_guard import validate_test_database_target, redact_database_url

# BUG-057 / DEC-02: explicit, non-invented mapping and protected legacy table set.
LEGACY_TABLE_NAMES = (
    "users",
    "courses",
    "classrooms",
    "students",
    "teachers",
    "classes",
    "course_progressions",
    "parent_students",
    "class_students",
    "enrollment_requests",
    "schedule_sessions",
    "grade_records",
)
PROTECTED_LEGACY_TABLES = frozenset(LEGACY_TABLE_NAMES)
REQUIRED_MIGRATION_MAPPING = LEGACY_TABLE_NAMES


def validate_migration_mapping(mapping, metadata_tables):
    """Fail closed on missing mappings or protected legacy write targets."""
    if not mapping:
        raise RuntimeError("Migration blocked (BUG-057): required migration mapping is empty.")
    missing = [name for name in mapping if name not in metadata_tables]
    protected = [name for name in mapping if name in PROTECTED_LEGACY_TABLES]
    problems = []
    if missing:
        problems.append("missing required mappings: " + ", ".join(missing))
    if protected:
        problems.append("protected legacy tables (DEC-02): " + ", ".join(protected))
    if problems:
        raise RuntimeError("Migration blocked: " + "; ".join(problems) + ".")
    return True


def migrate_data(target_url: str | None = None, dry_run: bool = True):
    """
    Safely migrate SQLite data to PostgreSQL.
    Blocked by default pending DEC-01 canonical environment identification.
    """
    pg_url = target_url or settings.DATABASE_URL
    redacted_url = redact_database_url(pg_url)

    # 1. Enforcement of DEC-01 Block: Canonical PostgreSQL environment is NOT yet identified.
    # To prevent accidental data loss or targeting an unverified server, fail closed.
    env_approved = os.getenv("CANONICAL_POSTGRES_VERIFIED") == "1"
    if not env_approved:
        msg = (
            "🚨 MIGRATION BLOCKED (BUG-057, DEC-01):\n"
            "The canonical PostgreSQL environment has not yet been identified and verified.\n"
            "Destructive TRUNCATE CASCADE operations have been permanently removed.\n"
            "Live migration is disabled pending environment identification and explicit operator approval.\n"
            f"Target: {redacted_url}"
        )
        print(msg, file=sys.stderr)
        raise RuntimeError(
            "Migration execution blocked: Canonical PostgreSQL environment is not yet identified (DEC-01). "
            "Data migration requires explicit environment verification and approval."
        )

    # 2. Validate destination against QA safety guard (allowlist, non-production)
    validate_test_database_target(db_url=pg_url, is_destructive=True)

    if not pg_url.startswith("postgresql") and not pg_url.startswith("postgres"):
        print(f"❌ Error: Target URL is not PostgreSQL: {redacted_url}", file=sys.stderr)
        return False

    # BUG-057: validate required mappings before any write or dry-run success.
    validate_migration_mapping(REQUIRED_MIGRATION_MAPPING, Base.metadata.tables)

    print(f"🔗 Target verified: {redacted_url}")

    if dry_run:
        print("ℹ️ Dry-run mode active. No data written.")
        return True

    # 3. Connection and non-destructive transfer with rollback
    pg_engine = create_engine(pg_url)
    try:
        with pg_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as e:
        print(f"❌ Cannot connect to PostgreSQL ({redacted_url}): {e}", file=sys.stderr)
        raise

    sqlite_path = _DEFAULT_DB
    if not sqlite_path.exists():
        print(f"⚠️ SQLite database file not found: {sqlite_path}", file=sys.stderr)
        return False

    sqlite_conn = sqlite3.connect(str(sqlite_path))
    sqlite_conn.row_factory = sqlite3.Row
    sqlite_cur = sqlite_conn.cursor()

    tables_order = REQUIRED_MIGRATION_MAPPING

    total_rows = 0
    try:
        with pg_engine.begin() as pg_conn:
            # NOTE (BUG-057 FIX): TRUNCATE TABLE ... CASCADE has been removed.
            # Data is preserved and operations are strictly additive or transactional.
            for table_name in tables_order:
                # BUG-057/DEC-02: never generate SQL for protected legacy tables.
                if table_name in PROTECTED_LEGACY_TABLES:
                    raise RuntimeError(
                        f"Migration blocked: protected legacy table '{table_name}' cannot be written (DEC-02)."
                    )
                if table_name not in Base.metadata.tables:
                    raise RuntimeError(
                        f"Migration blocked: required mapping '{table_name}' is missing from metadata (BUG-057)."
                    )

                sa_table = Base.metadata.tables[table_name]
                boolean_cols = {col.name for col in sa_table.columns if isinstance(col.type, Boolean)}

                sqlite_cur.execute(f'SELECT * FROM "{table_name}"')
                rows = sqlite_cur.fetchall()
                if not rows:
                    continue

                col_names = [col[0] for col in sqlite_cur.description]
                cols_str = ", ".join([f'"{c}"' for c in col_names])
                placeholders = ", ".join([f":{c}" for c in col_names])
                insert_sql = text(f'INSERT INTO "{table_name}" ({cols_str}) VALUES ({placeholders})')

                for r in rows:
                    data = dict(r)
                    for bcol in boolean_cols:
                        if bcol in data and data[bcol] is not None:
                            data[bcol] = bool(data[bcol])
                    pg_conn.execute(insert_sql, data)

                total_rows += len(rows)
    except Exception as e:
        print(f"❌ Migration failed with error: {e}. Transaction rolled back.", file=sys.stderr)
        raise
    finally:
        sqlite_conn.close()

    print(f"✓ Migration completed safely: {total_rows} rows transferred.")
    return True


if __name__ == "__main__":
    migrate_data()
