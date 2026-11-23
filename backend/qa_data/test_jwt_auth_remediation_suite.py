"""
ISOLATED TEST SUITE: JWT SECURITY HARDENING & AUTHORIZATION REMEDIATION
Covers: BUG-001, BUG-072, BUG-075, BUG-076, BUG-077
Safety: Strictly isolated using in-memory SQLite (sqlite:///:memory:).
Zero access to production DB, language_center.db, PostgreSQL, or real accounts.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch, MagicMock

# Ensure backend directory is in sys.path
backend_dir = str(Path(__file__).resolve().parent.parent)
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from fastapi import HTTPException

import app.models  # Load all models for SQLAlchemy mapper resolution
from app.core.database import Base
from app.modules.accounts.models import User
from app.core.permissions import RoleEnum, get_current_user_payload, require_roles
from app.core.security import create_access_token, decode_access_token, get_password_hash
from app.modules.accounts.service import AccountService
from app.modules.auth.service import AuthService
from app.modules.auth.schemas import LoginRequest, RegisterRequest, ResetPasswordRequest
from app.core.exceptions import BusinessException, NotFoundException


class IsolatedJWTAuthTestSuite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 1. Verification of isolation: strictly in-memory SQLite
        cls.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False}
        )
        assert ":memory:" in str(cls.engine.url), "Safety violation: database is not in-memory!"
        
        # Create schema for isolated models in memory DB
        Base.metadata.create_all(bind=cls.engine)
        cls.Session = sessionmaker(bind=cls.engine, autocommit=False, autoflush=False)

    def setUp(self):
        self.db = self.Session()
        # Clean User table between tests
        self.db.execute(text('DELETE FROM "NGUOI_DUNG";'))
        self.db.commit()

    def tearDown(self):
        self.db.rollback()
        self.db.close()

    def _create_test_user(
        self,
        username="testuser",
        email="test@center.edu.vn",
        role=RoleEnum.STUDENT,
        is_active=True,
        is_deleted=False,
        token_version=0,
        locked_until=None
    ) -> User:
        user = User(
            username=username,
            email=email,
            full_name="Test User",
            hashed_password=get_password_hash("password123"),
            role=role,
            is_active=is_active,
            token_version=token_version,
            locked_until=locked_until
        )
        user.is_deleted = is_deleted
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)
        return user

    # =========================================================================
    # JWT-R01: JWT Issuance & BUG-076 (No Default token_version in Signature)
    # =========================================================================
    def test_r01_create_access_token_requires_token_version(self):
        """BUG-076: create_access_token must require token_version without Python default."""
        # Calling with valid integer token_version succeeds
        token = create_access_token(subject=1, role="STUDENT", token_version=0)
        self.assertIsInstance(token, str)
        payload = decode_access_token(token)
        self.assertEqual(payload.get("tv"), 0)
        self.assertEqual(payload.get("sub"), "1")
        self.assertEqual(payload.get("role"), "STUDENT")

        # Calling with None or invalid type raises ValueError
        with self.assertRaises(ValueError):
            create_access_token(subject=1, role="STUDENT", token_version=None) # type: ignore

        with self.assertRaises(ValueError):
            create_access_token(subject=1, role="STUDENT", token_version=True) # type: ignore

        with self.assertRaises(ValueError):
            create_access_token(subject=1, role="STUDENT", token_version="0") # type: ignore

    def test_r01_login_issues_token_with_tv(self):
        """Login flow must issue a token with user's current token_version."""
        user = self._create_test_user(token_version=5)
        creds = LoginRequest(username=user.username, password="password123")
        res = AuthService.authenticate_user(self.db, creds)
        self.assertIsNotNone(res.access_token)
        payload = decode_access_token(res.access_token)
        self.assertEqual(payload.get("tv"), 5)

    def test_r01_register_issues_token_with_tv(self):
        """Register flow must initialize token_version=0 and issue token with tv=0."""
        req = RegisterRequest(
            username="newstudent",
            password="password123",
            email="newstudent@center.edu.vn",
            full_name="New Student",
            role=RoleEnum.STUDENT
        )
        res = AuthService.register_user(self.db, req)
        self.assertIsNotNone(res.access_token)
        payload = decode_access_token(res.access_token)
        self.assertEqual(payload.get("tv"), 0)

    # =========================================================================
    # JWT-R02: JWT Validation & D-04
    # =========================================================================
    def test_r02_valid_token_accepted(self):
        """Valid token matching user's DB state is accepted."""
        user = self._create_test_user(token_version=2)
        token = create_access_token(subject=user.id, role=user.role.value, token_version=2)
        payload = get_current_user_payload(token=token, db=self.db)
        self.assertEqual(payload["sub"], str(user.id))
        self.assertEqual(payload["tv"], 2)
        self.assertEqual(payload["role"], user.role.value)

    def test_r02_token_missing_tv_rejected(self):
        """D-04: Token missing 'tv' claim must be rejected with HTTP 401."""
        # Craft a token without 'tv'
        import jwt
        from app.core.config import settings
        raw = {
            "sub": "1",
            "role": "STUDENT",
            "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            "iat": datetime.now(timezone.utc)
        }
        legacy_token = jwt.encode(raw, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=legacy_token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("tv", ctx.exception.detail)

    def test_r02_token_invalid_tv_type_rejected(self):
        """Token with boolean or non-integer tv claim must be rejected."""
        import jwt
        from app.core.config import settings
        raw = {
            "sub": "1",
            "role": "STUDENT",
            "tv": True,  # boolean should not be accepted as integer
            "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            "iat": datetime.now(timezone.utc)
        }
        token = jwt.encode(raw, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_r02_expired_token_rejected(self):
        """Expired token must be rejected with HTTP 401."""
        user = self._create_test_user(token_version=0)
        expired_delta = timedelta(minutes=-10)
        token = create_access_token(subject=user.id, role=user.role.value, token_version=0, expires_delta=expired_delta)
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_r02_invalid_signature_rejected(self):
        """Token with forged signature must be rejected with HTTP 401."""
        user = self._create_test_user(token_version=0)
        import jwt
        raw = {
            "sub": str(user.id),
            "role": "STUDENT",
            "tv": 0,
            "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            "iat": datetime.now(timezone.utc)
        }
        forged_token = jwt.encode(raw, "wrong_secret_key_12345", algorithm="HS256")
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=forged_token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_r02_mismatched_tv_rejected(self):
        """Token with tv != user.token_version must be rejected with HTTP 401."""
        user = self._create_test_user(token_version=3)
        old_token = create_access_token(subject=user.id, role=user.role.value, token_version=2)
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=old_token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("thu hồi", ctx.exception.detail)

    # =========================================================================
    # JWT-R03: Account State Validation
    # =========================================================================
    def test_r03_inactive_user_rejected(self):
        """Inactive user (is_active=False) must be rejected with HTTP 401."""
        user = self._create_test_user(is_active=False, token_version=0)
        token = create_access_token(subject=user.id, role=user.role.value, token_version=0)
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_r03_soft_deleted_user_rejected(self):
        """Soft-deleted user (is_deleted=True) must be rejected with HTTP 401."""
        user = self._create_test_user(is_deleted=True, token_version=0)
        token = create_access_token(subject=user.id, role=user.role.value, token_version=0)
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_r03_locked_user_rejected(self):
        """User with future locked_until must be rejected with HTTP 401."""
        future_lock = datetime.now(timezone.utc) + timedelta(minutes=15)
        user = self._create_test_user(locked_until=future_lock, token_version=0)
        token = create_access_token(subject=user.id, role=user.role.value, token_version=0)
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("khóa tạm thời", ctx.exception.detail)

    def test_r03_nonexistent_user_rejected(self):
        """Token for non-existent user must be rejected with HTTP 401."""
        token = create_access_token(subject=999999, role="STUDENT", token_version=0)
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

    # =========================================================================
    # JWT-R04 & JWT-R05: Revocation & Sticky Revocation (D-01, D-02, D-03)
    # =========================================================================
    def test_r04_role_change_revokes_token(self):
        """Changing user role must atomically increment token_version and revoke old token."""
        user = self._create_test_user(role=RoleEnum.STUDENT, token_version=0)
        token = create_access_token(subject=user.id, role="STUDENT", token_version=0)

        # Admin changes role to TEACHER
        AccountService.update_user_role(self.db, user.id, RoleEnum.TEACHER, current_user_id=999)
        self.db.refresh(user)
        self.assertEqual(user.token_version, 1)

        # Old token is now rejected
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_r04_lock_and_unlock_revocation(self):
        """Locking AND unlocking both increment token_version; old token does NOT revive."""
        user = self._create_test_user(token_version=0)
        token = create_access_token(subject=user.id, role="STUDENT", token_version=0)

        # Lock account
        AccountService.toggle_user_lock(self.db, user.id, current_user_id=999)
        self.db.refresh(user)
        self.assertEqual(user.token_version, 1)

        # Old token rejected
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

        # Unlock account -> increments version again to 2
        AccountService.toggle_user_lock(self.db, user.id, current_user_id=999)
        self.db.refresh(user)
        self.assertEqual(user.token_version, 2)

        # Old token still rejected! Does not revive!
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_r04_admin_password_reset_revokes_token(self):
        """D-02: Admin password reset increments token_version and revokes existing sessions."""
        user = self._create_test_user(token_version=0)
        token = create_access_token(subject=user.id, role="STUDENT", token_version=0)

        AccountService.admin_reset_password(self.db, user.id, "newsecretpassword123")
        self.db.refresh(user)
        self.assertEqual(user.token_version, 1)

        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_r04_soft_delete_revokes_token(self):
        """Soft-delete increments token_version and invalidates tokens."""
        user = self._create_test_user(token_version=0)
        token = create_access_token(subject=user.id, role="STUDENT", token_version=0)

        AccountService.delete_user(self.db, user.id, current_user_id=999)
        self.db.refresh(user)
        self.assertEqual(user.token_version, 1)

        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_r04_temporary_lockout_revokes_token(self):
        """D-03: Reaching temporary lockout threshold increments token_version."""
        user = self._create_test_user(token_version=0)
        token = create_access_token(subject=user.id, role="STUDENT", token_version=0)

        # Fail password 5 times
        creds = LoginRequest(username=user.username, password="wrongpassword")
        for _ in range(5):
            try:
                AuthService.authenticate_user(self.db, creds)
            except BusinessException:
                pass

        self.db.refresh(user)
        self.assertEqual(user.token_version, 1)
        self.assertIsNotNone(user.locked_until)

        # Old token revoked
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=token, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_r05_admin_student_admin_demotion_promotion_sticky(self):
        """ADMIN -> STUDENT -> ADMIN does NOT revive old ADMIN token."""
        user = self._create_test_user(role=RoleEnum.ADMIN, token_version=0)
        admin_token_v0 = create_access_token(subject=user.id, role="ADMIN", token_version=0)

        # Demote to STUDENT -> token_version becomes 1
        AccountService.update_user_role(self.db, user.id, RoleEnum.STUDENT, current_user_id=999)
        self.db.refresh(user)
        self.assertEqual(user.token_version, 1)

        # Promote back to ADMIN -> token_version becomes 2
        AccountService.update_user_role(self.db, user.id, RoleEnum.ADMIN, current_user_id=999)
        self.db.refresh(user)
        self.assertEqual(user.token_version, 2)

        # Old ADMIN token from version 0 must be rejected!
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=admin_token_v0, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

    # =========================================================================
    # JWT-R06: Atomic token_version Increment (BUG-075)
    # =========================================================================
    def test_r06_atomic_increment_method(self):
        """BUG-075: AccountService.increment_token_version uses atomic SQL update expression."""
        user = self._create_test_user(token_version=10)
        new_version = AccountService.increment_token_version(self.db, user.id)
        self.db.commit()
        self.assertEqual(new_version, 11)

        self.db.refresh(user)
        self.assertEqual(user.token_version, 11)

    def test_r06_atomic_increment_nonexistent_user(self):
        """Atomic increment on non-existent user raises NotFoundException."""
        with self.assertRaises(NotFoundException):
            AccountService.increment_token_version(self.db, 999999)

    def test_r06_simulated_concurrent_increments_no_lost_updates(self):
        """Simulate sequential increments to verify consistent atomic accumulator."""
        user = self._create_test_user(token_version=0)
        # Execute 5 atomic increments
        for _ in range(5):
            AccountService.increment_token_version(self.db, user.id)
        self.db.commit()

        self.db.refresh(user)
        self.assertEqual(user.token_version, 5)

    # =========================================================================
    # JWT-R07: BUG-072 RBAC Enforcement on /auth/roles-permissions
    # =========================================================================
    def test_r07_roles_permissions_rbac(self):
        """BUG-072 & D-05: /auth/roles-permissions restricted to ADMIN only."""
        admin_user = self._create_test_user(username="admin_user", role=RoleEnum.ADMIN, token_version=0)
        student_user = self._create_test_user(username="student_user", role=RoleEnum.STUDENT, token_version=0)
        staff_user = self._create_test_user(username="staff_user", role=RoleEnum.ACADEMIC_STAFF, token_version=0)

        admin_token = create_access_token(admin_user.id, role="ADMIN", token_version=0)
        student_token = create_access_token(student_user.id, role="STUDENT", token_version=0)
        staff_token = create_access_token(staff_user.id, role="ACADEMIC_STAFF", token_version=0)

        admin_checker = require_roles([RoleEnum.ADMIN])

        # 1. ADMIN allowed
        admin_payload = get_current_user_payload(token=admin_token, db=self.db)
        res = admin_checker(payload=admin_payload)
        self.assertEqual(res["role"], "ADMIN")

        # 2. STUDENT rejected (HTTP 403)
        student_payload = get_current_user_payload(token=student_token, db=self.db)
        with self.assertRaises(HTTPException) as ctx:
            admin_checker(payload=student_payload)
        self.assertEqual(ctx.exception.status_code, 403)

        # 3. ACADEMIC_STAFF rejected (HTTP 403)
        staff_payload = get_current_user_payload(token=staff_token, db=self.db)
        with self.assertRaises(HTTPException) as ctx:
            admin_checker(payload=staff_payload)
        self.assertEqual(ctx.exception.status_code, 403)

        # 4. Anonymous rejected (HTTP 401)
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token="", db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

    # =========================================================================
    # JWT-R08: BUG-077 / BUG-078 Forward-Only Deployment Gate & Rollback Safety
    # =========================================================================
    def test_r08_deployment_gate_approves_compatible_release(self):
        """BUG-077: Deployment gate passes current repository release adhering to forward-only policy."""
        from scripts.verify_deployment_compatibility import verify_release
        repo_root = Path(backend_dir).parent
        passed, results = verify_release(repo_root)
        self.assertTrue(passed, f"Gate rejected compatible release: {results}")

    def test_r08_deployment_gate_blocks_legacy_incompatible_release(self):
        """BUG-077: Deployment gate blocks rollback to any release lacking token_version enforcement."""
        import tempfile
        from scripts.verify_deployment_compatibility import verify_release
        
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            # Create a mock legacy release lacking token_version
            mock_sec = temp_path / "backend" / "app" / "core"
            mock_sec.mkdir(parents=True, exist_ok=True)
            (mock_sec / "security.py").write_text(
                "def create_access_token(subject, role, expires_delta=None):\n    return 'legacy_token'\n",
                encoding="utf-8"
            )
            mock_perm = temp_path / "backend" / "app" / "core"
            (mock_perm / "permissions.py").write_text(
                "def get_current_user_payload(token, db):\n    return {'sub': '1', 'role': 'STUDENT'}\n",
                encoding="utf-8"
            )
            mock_acc = temp_path / "backend" / "app" / "modules" / "accounts"
            mock_acc.mkdir(parents=True, exist_ok=True)
            (mock_acc / "service.py").write_text("# No increment_token_version\n", encoding="utf-8")
            
            mock_mig = temp_path / "backend" / "alembic" / "versions"
            mock_mig.mkdir(parents=True, exist_ok=True)
            (mock_mig / "0001_initial.py").write_text("# Initial without token_version\n", encoding="utf-8")

            passed, results = verify_release(temp_path)
            self.assertFalse(passed, "Gate should have rejected legacy rollback release!")
            failed_checks = [r for r in results if r.startswith("FAILED")]
            self.assertEqual(len(failed_checks), 4, f"Expected all 4 security checks to fail: {failed_checks}")

    def test_r08_rollback_vulnerability_demonstration_revoked_jwt_revival(self):
        """
        BUG-078: Demonstrate the exact security risk of legacy code rollback.
        If system rolls back to legacy authentication logic without token_version checks,
        a token revoked in DB (after logout/password reset) is wrongly accepted by legacy code.
        """
        user = self._create_test_user(token_version=0)
        # 1. User gets token at version 0
        token_v0 = create_access_token(subject=user.id, role="STUDENT", token_version=0)

        # 2. User logs out -> token_version incremented to 1
        AccountService.increment_token_version(self.db, user.id)
        self.db.commit()
        self.db.refresh(user)
        self.assertEqual(user.token_version, 1)

        # 3. New code rejects token_v0 (Revocation works)
        with self.assertRaises(HTTPException) as ctx:
            get_current_user_payload(token=token_v0, db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("thu hồi", ctx.exception.detail)

        # 4. Simulation of Legacy Code behavior (lacking token_version validation):
        def legacy_get_current_user_payload(token: str, db) -> dict:
            payload = decode_access_token(token)
            user_id = int(payload["sub"])
            from app.modules.accounts.models import User
            u = db.query(User).filter(User.id == user_id).first()
            if not u or u.is_deleted or not u.is_active:
                raise HTTPException(status_code=401, detail="Invalid user")
            # CRITICAL FLAW in legacy code: NO CHECK on tv vs u.token_version!
            return payload

        # Legacy code accepts the revoked token! This confirms the severity of BUG-077/078.
        revived_payload = legacy_get_current_user_payload(token=token_v0, db=self.db)
        self.assertEqual(revived_payload["sub"], str(user.id))
        # This proves why forward-only gate MUST prevent deployment of legacy code.


if __name__ == "__main__":
    unittest.main()
