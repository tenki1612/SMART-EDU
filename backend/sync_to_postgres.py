"""
SYNCHRONIZE: SQLite to PostgreSQL (SAFE FAIL-CLOSED IMPLEMENTATION)
Addresses BUG-061 & DEC-01 invariants.

Safety Invariants:
1. Canonical PostgreSQL environment has not yet been identified (DEC-01).
   Execution is blocked by default under fail-closed policy.
2. Destructive TRUNCATE TABLE ... CASCADE operations are permanently removed.
3. Destination database must be verified via safety guard.
4. Hardcoded credentials are removed; credentials in logs are redacted.
5. All exceptions are preserved and logged without leaking credentials.
"""

import sys
import os
from pathlib import Path
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")

sys.path.insert(0, str(Path(__file__).resolve().parent))

import sqlite3
from sqlalchemy import create_engine, text, Boolean
from app.core.config import _DEFAULT_DB
from app.core.database import Base
import app.models
from qa_data.safety_guard import validate_test_database_target, redact_database_url

# BUG-061: account identity conflict protection (no automatic winner/merge).
ACCOUNT_TABLE = "NGUOI_DUNG"
IDENTITY_COLUMN = "TenDangNhap"


def _identity_value(row, col_names):
    if isinstance(row, dict):
        return row.get(IDENTITY_COLUMN)
    if IDENTITY_COLUMN not in col_names:
        return None
    idx = col_names.index(IDENTITY_COLUMN)
    return row[idx] if idx < len(row) else None


def _fetch_existing_usernames(pg_conn):
    result = pg_conn.execute(text(f'SELECT "{IDENTITY_COLUMN}" FROM "{ACCOUNT_TABLE}"'))
    return {r[0] for r in result.fetchall()}


def validate_account_identities(rows, col_names, existing_usernames):
    """Reject duplicate/missing identity data without exposing credentials."""
    incoming = [_identity_value(row, col_names) for row in rows]
    incoming = [value for value in incoming if value is not None]
    seen = set()
    duplicate_count = 0
    for value in incoming:
        if value in seen:
            duplicate_count += 1
        seen.add(value)
    existing_conflicts = len(seen & set(existing_usernames))
    if duplicate_count or existing_conflicts:
        raise RuntimeError(
            "Account identity conflict blocked (BUG-061): "
            f"duplicate_in_batch={duplicate_count}, existing_conflicts={existing_conflicts}. "
            "No winner selected and no INSERT issued."
        )
    return True

SQLITE_PATH = _DEFAULT_DB


def sync_to_postgres(target_url: str | None = None, existing_identity_lookup=None):
    """
    Synchronize SQLite data to PostgreSQL.
    Permanently blocked from destructive operations (BUG-061).
    Blocked pending DEC-01 canonical environment identification.
    """
    pg_url = target_url or os.getenv("DATABASE_URL", "")
    redacted_url = redact_database_url(pg_url)

    # 1. Enforcement of DEC-01 Block: Canonical PostgreSQL environment is NOT yet identified.
    env_approved = os.getenv("CANONICAL_POSTGRES_VERIFIED") == "1"
    if not env_approved:
        msg = (
            "🚨 POSTGRESQL SYNCHRONIZATION BLOCKED (BUG-061, DEC-01):\n"
            "The canonical PostgreSQL environment has not yet been identified (DEC-01).\n"
            "Destructive operations (TRUNCATE CASCADE) have been permanently removed.\n"
            "Execution is blocked under fail-closed data safety policy.\n"
            f"Target: {redacted_url}"
        )
        print(msg, file=sys.stderr)
        raise RuntimeError(
            "PostgreSQL synchronization blocked: Canonical PostgreSQL environment is not yet identified (DEC-01). "
            "Destructive operations are prohibited under fail-closed policy."
        )

    # 2. Destination validation via QA Safety Guard
    validate_test_database_target(db_url=pg_url, is_destructive=True)

    print(f"🐘 Starting verified non-destructive sync to {redacted_url}...")
    pg_engine = create_engine(pg_url)

    # Verify connectivity
    with pg_engine.connect() as conn:
        conn.execute(text("SELECT 1"))

    # Verify SQLite source exists
    if not SQLITE_PATH.exists():
        raise FileNotFoundError(f"Source SQLite database not found at {SQLITE_PATH}")

    sqlite_conn = sqlite3.connect(str(SQLITE_PATH))
    sqlite_conn.row_factory = sqlite3.Row
    sqlite_cur = sqlite_conn.cursor()

    tables_order = [
        ("NGUOI_DUNG", "MaNguoiDung"),
        ("KHOA_HOC", "MaKhoaHoc"),
        ("PHONG_HOC", "MaPhongHoc"),
        ("HOC_VIEN", "MaHocVien"),
        ("GIANG_VIEN", "MaGiangVien"),
        ("LOP_HOC", "MaLopHoc"),
        ("TIEN_TRINH_KHOA_HOC", "MaTienTrinh"),
        ("PHU_HUYNH_HOC_VIEN", "MaPH_HV"),
        ("HOC_VIEN_LOP_HOC", "MaHV_LH"),
        ("YEU_CAU_DANG_KY", "MaYeuCau"),
        ("BUOI_HOC", "MaBuoiHoc"),
        ("BANG_DIEM", "MaBangDiem")
    ]

    total_synced = 0
    try:
        with pg_engine.begin() as pg_conn:
            # NOTE (BUG-061 FIX): TRUNCATE TABLE ... CASCADE has been removed.
            existing_usernames = (
                set(existing_identity_lookup()) if existing_identity_lookup is not None
                else _fetch_existing_usernames(pg_conn)
            )
            account_rows = None
            account_cols = None
            if ACCOUNT_TABLE in {tname for tname, _ in tables_order}:
                sqlite_cur.execute(f'SELECT * FROM "{ACCOUNT_TABLE}"')
                account_rows = sqlite_cur.fetchall()
                account_cols = [col[0] for col in sqlite_cur.description]
                validate_account_identities(account_rows, account_cols, existing_usernames)

            for tname, pk_col in tables_order:
                if tname not in Base.metadata.tables:
                    continue

                sa_table = Base.metadata.tables[tname]
                boolean_cols = {col.name for col in sa_table.columns if isinstance(col.type, Boolean)}

                if tname == ACCOUNT_TABLE and account_rows is not None:
                    rows = account_rows
                    col_names = account_cols
                else:
                    sqlite_cur.execute(f'SELECT * FROM "{tname}"')
                    rows = sqlite_cur.fetchall()
                    col_names = [col[0] for col in sqlite_cur.description]
                if not rows:
                    continue
                cols_str = ", ".join([f'"{c}"' for c in col_names])
                placeholders = ", ".join([f":{c}" for c in col_names])
                insert_sql = text(f'INSERT INTO "{tname}" ({cols_str}) VALUES ({placeholders})')

                for r in rows:
                    data = dict(r)
                    for bcol in boolean_cols:
                        if bcol in data and data[bcol] is not None:
                            data[bcol] = bool(data[bcol])
                    pg_conn.execute(insert_sql, data)

                total_synced += len(rows)
    finally:
        sqlite_conn.close()

    print(f"✓ Synchronized {total_synced} records safely.")
    return True


if __name__ == "__main__":
    sync_to_postgres()
