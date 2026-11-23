"""
SMART-EDU QA SAFETY GUARD MODULE — FAIL-CLOSED IMPLEMENTATION
Protects canonical, production, and protected database assets against destructive operations.

Fail-Closed Invariants:
1. Rejects missing or empty DATABASE_URL.
2. Rejects unknown database schemes (only allows sqlite or postgresql/postgres).
3. Protects canonical SQLite databases (language_center.db) via canonical Path.resolve().
4. Rejects databases merely containing 'test' or 'dev' unless explicitly on the PostgreSQL test allowlist.
5. Requires explicit PostgreSQL environment identity verification against an allowlist.
6. Requires explicit confirmation flag (SMART_EDU_TEST_DB=1 or TESTING=1) for destructive operations.
7. Redacts credentials in all logs, outputs, and exception messages.
"""

import os
import sys
import re
from pathlib import Path
from urllib.parse import urlparse

# Production and sensitive environment keywords
PROD_IDENTIFIERS = [
    "production", "prod", "live", "main-db", "prod-db",
    "language_center_prod", "smartedu.vn", "aws.com", "rds", "cloud"
]

# Protected SQLite databases that must never be targeted by destructive test/sync operations
PROTECTED_SQLITE_NAMES = {
    "language_center.db",
    "production.db",
    "main.db"
}

# Explicit PostgreSQL allowlist for test/QA environments
ALLOWED_POSTGRES_TEST_HOSTS = {
    "127.0.0.1",
    "localhost"
}

ALLOWED_POSTGRES_TEST_DATABASES = {
    "language_center_test",
    "smart_edu_qa_test"
}


def redact_database_url(url: str) -> str:
    """
    Redact password and sensitive tokens from database URL.
    Example: postgresql://user:secret@localhost:5432/db -> postgresql://user:***@localhost:5432/db
    """
    if not url:
        return "<EMPTY>"
    try:
        # Match user:password@
        redacted = re.sub(r'://([^:]+):([^@]+)@', r'://\1:***@', url)
        return redacted
    except Exception:
        return "<REDACTED_URL>"


def is_production_database(db_url: str) -> tuple[bool, str]:
    """Check if environment or URL indicates a production database."""
    env = os.getenv("ENV", os.getenv("ENVIRONMENT", os.getenv("APP_ENV", ""))).strip().lower()
    if env in ("production", "prod", "live"):
        return True, f"Environment variable indicates production ('{env}')."

    if not db_url or not db_url.strip():
        return False, ""

    url_lower = db_url.lower()
    for token in PROD_IDENTIFIERS:
        if token in url_lower:
            return True, f"DATABASE_URL contains production keyword: '{token}'."

    return False, ""


def extract_sqlite_path(db_url: str) -> Path | None:
    """Extract and canonicalize SQLite file path from URL or plain path."""
    if not db_url:
        return None

    clean_url = db_url.strip()
    if clean_url.startswith("sqlite:///"):
        path_str = clean_url[len("sqlite:///"):]
    elif clean_url.startswith("sqlite://"):
        path_str = clean_url[len("sqlite://"):]
    elif clean_url.startswith("sqlite:"):
        path_str = clean_url[len("sqlite:"):]
    elif ":" not in clean_url or clean_url.endswith(".db"):
        path_str = clean_url
    else:
        return None

    # Handle memory databases
    if path_str == ":memory:" or path_str == "":
        return None

    try:
        return Path(path_str).resolve()
    except Exception:
        return None


def validate_test_database_target(
    db_url: str | None = None,
    is_destructive: bool = True,
    silent: bool = False
) -> bool:
    """
    Fail-closed validation of database target before running tests or operations.

    Rules:
    1. Rejects missing or empty database configuration.
    2. Rejects production identifiers.
    3. Rejects unknown database schemes.
    4. Rejects protected SQLite databases (e.g. language_center.db) via canonical path resolution.
    5. Rejects PostgreSQL environments not in ALLOWED_POSTGRES_TEST_HOSTS and ALLOWED_POSTGRES_TEST_DATABASES.
    6. Rejects databases merely containing 'test' or 'dev' without explicit allowlist membership.
    7. For destructive operations, requires SMART_EDU_TEST_DB=1 or TESTING=1.
    """
    if db_url is None:
        db_url = os.getenv("DATABASE_URL", "")

    # 1. Fail-closed: Reject missing or empty database URL
    if not db_url or not db_url.strip():
        msg = (
            "🚨 CRITICAL QA SAFETY GUARD: BLOCK EXECUTION!\n"
            "Reason: DATABASE_URL is missing or empty. Fail-closed policy blocks unconfigured execution."
        )
        if not silent:
            print(msg, file=sys.stderr)
        raise RuntimeError(f"Safety Violation: Missing or empty DATABASE_URL. Execution blocked under fail-closed policy.")

    redacted_url = redact_database_url(db_url)

    # 2. Check for production environment
    is_prod, prod_reason = is_production_database(db_url)
    if is_prod:
        msg = (
            "🚨 CRITICAL QA SAFETY GUARD: BLOCK EXECUTION!\n"
            f"Reason: {prod_reason}\n"
            f"Target: {redacted_url}\n"
            "Execution blocked to protect production data."
        )
        if not silent:
            print(msg, file=sys.stderr)
        raise RuntimeError(f"Safety Violation: Cannot target production database! {prod_reason}")

    # Determine scheme
    clean_url = db_url.strip().lower()
    is_sqlite = clean_url.startswith("sqlite") or clean_url.endswith(".db")
    is_postgres = clean_url.startswith("postgresql://") or clean_url.startswith("postgres://")

    # 3. Reject unknown database schemes
    if not (is_sqlite or is_postgres):
        msg = (
            "🚨 CRITICAL QA SAFETY GUARD: BLOCK EXECUTION!\n"
            f"Reason: Unknown or unsupported database scheme: {redacted_url}\n"
            "Only allowlisted PostgreSQL test databases or non-protected SQLite test databases are permitted."
        )
        if not silent:
            print(msg, file=sys.stderr)
        raise RuntimeError(f"Safety Violation: Unsupported database scheme in target: {redacted_url}")

    # 4. Validate SQLite target
    if is_sqlite:
        sqlite_path = extract_sqlite_path(db_url)
        if sqlite_path is not None:
            filename = sqlite_path.name.lower()
            if filename in PROTECTED_SQLITE_NAMES:
                msg = (
                    "🚨 CRITICAL QA SAFETY GUARD: BLOCK EXECUTION!\n"
                    f"Reason: Target SQLite database matches protected database '{filename}'\n"
                    f"Resolved canonical path: {sqlite_path}\n"
                    "Destructive operations on canonical/protected database are strictly prohibited."
                )
                if not silent:
                    print(msg, file=sys.stderr)
                raise RuntimeError(
                    f"Safety Violation: Target SQLite database matches protected database '{filename}' at {sqlite_path}."
                )

    # 5. Validate PostgreSQL target
    if is_postgres:
        parsed = urlparse(db_url)
        host = (parsed.hostname or "").lower()
        # Database name is in path, e.g. /language_center_test
        db_name = (parsed.path or "").lstrip("/").lower()

        # Reject if host is not in allowed test hosts
        if host not in ALLOWED_POSTGRES_TEST_HOSTS:
            msg = (
                "🚨 CRITICAL QA SAFETY GUARD: BLOCK EXECUTION!\n"
                f"Reason: PostgreSQL host '{host}' is NOT in allowed test hosts allowlist: {ALLOWED_POSTGRES_TEST_HOSTS}\n"
                f"Target: {redacted_url}\n"
                "Merely containing 'test' or 'dev' is insufficient. Host must be explicitly allowlisted."
            )
            if not silent:
                print(msg, file=sys.stderr)
            raise RuntimeError(
                f"Safety Violation: Host '{host}' is not in approved test hosts allowlist."
            )

        # Reject if database name is not in allowed test databases
        if db_name not in ALLOWED_POSTGRES_TEST_DATABASES:
            msg = (
                "🚨 CRITICAL QA SAFETY GUARD: BLOCK EXECUTION!\n"
                f"Reason: PostgreSQL database '{db_name}' is NOT in allowed test databases allowlist: {ALLOWED_POSTGRES_TEST_DATABASES}\n"
                f"Target: {redacted_url}\n"
                "Merely containing 'test' or 'dev' is insufficient. Database must be explicitly allowlisted."
            )
            if not silent:
                print(msg, file=sys.stderr)
            raise RuntimeError(
                f"Safety Violation: Database '{db_name}' is not in approved test databases allowlist."
            )

    # 6. For destructive operations, check explicit confirmation flag
    if is_destructive:
        is_test_flag = os.getenv("SMART_EDU_TEST_DB") == "1" or os.getenv("TESTING") == "1"
        if not is_test_flag:
            msg = (
                "⚠️ QA SAFETY GUARD: Destructive test requires explicit confirmation!\n"
                "Missing environment flag: SMART_EDU_TEST_DB=1 or TESTING=1.\n"
                f"Target: {redacted_url}"
            )
            if not silent:
                print(msg, file=sys.stderr)
            raise RuntimeError("Safety Violation: Explicit test database confirmation required (SMART_EDU_TEST_DB=1 or TESTING=1).")

    return True
