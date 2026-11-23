"""
REAL CONCURRENCY TEST SUITE: TOKEN_VERSION ATOMIC INCREMENTS (BUG-080)
======================================================================
Tests:
  - 10 concurrent threads with independent DB sessions synchronized by Barrier
  - Verification of no lost updates (initial 0 -> final 10)
  - Concurrent logout scenario
  - Concurrent role change vs password reset
  - Rollback isolation (rolled back increment does not persist, committed increment does)
  - Refresh and ORM identity map synchronization

Isolation Compliance (Safety Policy 2.1):
  - Uses ephemeral Docker container on port 5434 (language_center_concurrency_test_5434)
  - Zero connection to application DB on port 5432 or language_center.db
  - Zero application settings or .env connection string used
  - Ephemeral container automatically destroyed in tearDownClass
"""

import os
import sys
import time
import unittest
import threading
import subprocess
from pathlib import Path

backend_dir = str(Path(__file__).resolve().parent.parent)
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker, Session
import app.models  # Load all models for SQLAlchemy mapper resolution
from app.core.database import Base
from app.modules.accounts.models import User
from app.modules.accounts.service import AccountService
from app.core.permissions import RoleEnum
from app.core.security import get_password_hash
from app.core.exceptions import NotFoundException


CONTAINER_NAME = "language_center_concurrency_test_5434"
EPHEMERAL_PORT = 5434
TEST_DB_NAME = "test_concurrency_isolated"
TEST_DB_USER = "test_pg_user"
TEST_DB_PASS = "test_pg_pass_secure_2026"
POSTGRES_URL = f"postgresql://{TEST_DB_USER}:{TEST_DB_PASS}@localhost:{EPHEMERAL_PORT}/{TEST_DB_NAME}"


class RealConcurrencyTokenVersionTestCase(unittest.TestCase):
    engine = None
    SessionLocal = None
    docker_container_started = False
    using_postgres = False

    @classmethod
    def setUpClass(cls):
        # 1. Start ephemeral PostgreSQL container
        print("\n[ISOLATION] Starting ephemeral PostgreSQL container on port 5434...")
        # Remove any lingering container first
        subprocess.run(
            ["docker", "rm", "-f", CONTAINER_NAME],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
        
        run_cmd = [
            "docker", "run", "-d",
            "--name", CONTAINER_NAME,
            "-e", f"POSTGRES_USER={TEST_DB_USER}",
            "-e", f"POSTGRES_PASSWORD={TEST_DB_PASS}",
            "-e", f"POSTGRES_DB={TEST_DB_NAME}",
            "-p", f"{EPHEMERAL_PORT}:5432",
            "postgres:16-alpine"
        ]
        res = subprocess.run(run_cmd, capture_output=True, text=True)
        if res.returncode != 0:
            print(f"[WARNING] Could not start ephemeral Docker container: {res.stderr}")
            print("[FALLBACK] Using isolated SQLite for comparison only (NOT PostgreSQL verified).")
            cls.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
            cls.using_postgres = False
        else:
            cls.docker_container_started = True
            # Poll for PostgreSQL readiness
            connected = False
            for attempt in range(20):
                time.sleep(0.5)
                try:
                    engine_probe = create_engine(POSTGRES_URL, pool_pre_ping=True)
                    with engine_probe.connect() as conn:
                        conn.execute(text("SELECT 1;"))
                    connected = True
                    engine_probe.dispose()
                    break
                except Exception:
                    continue

            if connected:
                print(f"[ISOLATION VERIFIED] Ephemeral PostgreSQL ready on port {EPHEMERAL_PORT}!")
                cls.engine = create_engine(
                    POSTGRES_URL,
                    pool_size=20,
                    max_overflow=10,
                    pool_pre_ping=True
                )
                cls.using_postgres = True
            else:
                print("[ERROR] Ephemeral PostgreSQL failed to become ready.")
                cls.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
                cls.using_postgres = False

        # Create schema in the isolated database
        Base.metadata.create_all(bind=cls.engine)
        cls.SessionLocal = sessionmaker(bind=cls.engine, autocommit=False, autoflush=False)

    @classmethod
    def tearDownClass(cls):
        if cls.engine:
            cls.engine.dispose()
        if cls.docker_container_started:
            print(f"\n[CLEANUP] Destroying ephemeral container {CONTAINER_NAME}...")
            subprocess.run(
                ["docker", "rm", "-f", CONTAINER_NAME],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
            print("[CLEANUP] Ephemeral container destroyed. No residual state.")

    def setUp(self):
        db = self.SessionLocal()
        db.execute(text('DELETE FROM "NGUOI_DUNG";'))
        db.commit()
        db.close()

    def _create_user(self, initial_tv=0) -> int:
        db = self.SessionLocal()
        user = User(
            username=f"concurrency_user_{int(time.time() * 1000)}",
            email=f"concurrency_{int(time.time() * 1000)}@test.local",
            full_name="Concurrency Test User",
            hashed_password=get_password_hash("pass123"),
            role=RoleEnum.STUDENT,
            is_active=True,
            token_version=initial_tv
        )
        db.add(user)
        db.commit()
        user_id = user.id
        db.close()
        return user_id

    # =========================================================================
    # TEST 1: 10 CONCURRENT INDEPENDENT WORKERS (SYNCHRONIZED BARRIER)
    # =========================================================================
    def test_concurrent_10_increments_no_lost_updates(self):
        """
        Verify that 10 truly concurrent transactions using independent sessions
        increment token_version without lost updates (0 -> 10).
        """
        user_id = self._create_user(initial_tv=0)
        num_workers = 10
        barrier = threading.Barrier(num_workers)
        errors = []
        recorded_versions = []
        lock = threading.Lock()

        def worker_task(worker_id):
            session: Session = self.SessionLocal()
            try:
                # Wait for all workers to synchronize before firing
                barrier.wait(timeout=10)
                # Execute atomic increment
                new_tv = AccountService.increment_token_version(session, user_id)
                session.commit()
                with lock:
                    recorded_versions.append(new_tv)
            except Exception as e:
                with lock:
                    errors.append(f"Worker {worker_id}: {str(e)}")
                session.rollback()
            finally:
                session.close()

        threads = [threading.Thread(target=worker_task, args=(i,)) for i in range(num_workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [], f"Errors occurred during concurrent execution: {errors}")
        self.assertEqual(len(recorded_versions), num_workers)

        # Check final token_version in DB
        verify_session = self.SessionLocal()
        final_user = verify_session.query(User).filter(User.id == user_id).first()
        self.assertIsNotNone(final_user)
        self.assertEqual(
            final_user.token_version, 10,
            f"Lost update detected! Expected 10, got {final_user.token_version}"
        )
        verify_session.close()

    # =========================================================================
    # TEST 2: CONCURRENT LOGOUTS (TWO SIMULTANEOUS SESSIONS REVOKING)
    # =========================================================================
    def test_concurrent_two_logouts(self):
        """
        Simultaneous logout calls for the same user from 2 devices must both succeed
        and increment token_version by 2 without deadlock or lost update.
        """
        user_id = self._create_user(initial_tv=1)
        barrier = threading.Barrier(2)
        errors = []

        def logout_worker():
            session = self.SessionLocal()
            try:
                barrier.wait(timeout=5)
                AccountService.increment_token_version(session, user_id)
                session.commit()
            except Exception as e:
                errors.append(str(e))
                session.rollback()
            finally:
                session.close()

        t1 = threading.Thread(target=logout_worker)
        t2 = threading.Thread(target=logout_worker)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        self.assertEqual(errors, [])
        verify_session = self.SessionLocal()
        user = verify_session.query(User).filter(User.id == user_id).first()
        self.assertEqual(user.token_version, 3, f"Expected 3, got {user.token_version}")
        verify_session.close()

    # =========================================================================
    # TEST 3: CONCURRENT ROLE CHANGE AND PASSWORD RESET
    # =========================================================================
    def test_concurrent_role_change_and_password_reset(self):
        """
        Simultaneous admin role change and password reset on the same user.
        Both operations must increment token_version atomically.
        """
        user_id = self._create_user(initial_tv=5)
        barrier = threading.Barrier(2)
        errors = []

        def op_role_change():
            session = self.SessionLocal()
            try:
                barrier.wait(timeout=5)
                AccountService.update_user_role(session, user_id, RoleEnum.TEACHER, current_user_id=999)
                session.commit()
            except Exception as e:
                errors.append(f"Role change: {e}")
                session.rollback()
            finally:
                session.close()

        def op_password_reset():
            session = self.SessionLocal()
            try:
                barrier.wait(timeout=5)
                AccountService.admin_reset_password(session, user_id, "NewSecurePassword2026!")
                session.commit()
            except Exception as e:
                errors.append(f"Password reset: {e}")
                session.rollback()
            finally:
                session.close()

        t1 = threading.Thread(target=op_role_change)
        t2 = threading.Thread(target=op_password_reset)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        self.assertEqual(errors, [])
        verify_session = self.SessionLocal()
        user = verify_session.query(User).filter(User.id == user_id).first()
        self.assertEqual(user.token_version, 7, f"Expected 7, got {user.token_version}")
        self.assertEqual(user.role, RoleEnum.TEACHER)
        verify_session.close()

    # =========================================================================
    # TEST 4: TRANSACTION ROLLBACK ISOLATION
    # =========================================================================
    def test_rollback_vs_commit_isolation(self):
        """
        Verify transaction boundaries: if Transaction A increments and rolls back,
        while Transaction B increments and commits, the rolled-back increment does NOT
        pollute the persistent state.
        """
        user_id = self._create_user(initial_tv=0)

        # Worker A increments then rolls back
        session_a = self.SessionLocal()
        AccountService.increment_token_version(session_a, user_id)
        session_a.rollback()
        session_a.close()

        # Worker B increments then commits
        session_b = self.SessionLocal()
        new_tv = AccountService.increment_token_version(session_b, user_id)
        session_b.commit()
        session_b.close()

        verify_session = self.SessionLocal()
        user = verify_session.query(User).filter(User.id == user_id).first()
        self.assertEqual(user.token_version, 1, f"Expected 1, got {user.token_version}")
        verify_session.close()

    # =========================================================================
    # TEST 5: ORM IDENTITY MAP REFRESH & ROWCOUNT VALIDATION
    # =========================================================================
    def test_orm_identity_map_refresh_on_loaded_instance(self):
        """
        When user instance is already loaded in Session identity map,
        increment_token_version refreshes the instance in memory so user.token_version
        reflects the updated DB value immediately.
        """
        user_id = self._create_user(initial_tv=3)
        session = self.SessionLocal()
        # Pre-load user into identity map
        user = session.query(User).filter(User.id == user_id).first()
        self.assertEqual(user.token_version, 3)

        updated_tv = AccountService.increment_token_version(session, user_id)
        session.commit()

        # In-memory user object must reflect updated token_version
        self.assertEqual(updated_tv, 4)
        self.assertEqual(user.token_version, 4)
        session.close()

    def test_increment_nonexistent_user_raises_not_found(self):
        """increment_token_version on non-existent user raises NotFoundException via rowcount check."""
        session = self.SessionLocal()
        with self.assertRaises(NotFoundException):
            AccountService.increment_token_version(session, 99999999)
        session.close()


if __name__ == "__main__":
    unittest.main()
