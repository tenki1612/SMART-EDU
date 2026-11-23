from datetime import datetime, timezone
from enum import Enum
from typing import List, Optional
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session
from app.core.database import get_db
from app.core.security import decode_access_token

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)

class RoleEnum(str, Enum):
    ADMIN = "ADMIN"
    ACADEMIC_STAFF = "ACADEMIC_STAFF"
    TEACHER = "TEACHER"
    STUDENT = "STUDENT"
    PARENT = "PARENT"

def get_optional_user_payload(
    token: Optional[str] = Depends(oauth2_scheme),
    db: Session = Depends(get_db)
) -> Optional[dict]:
    if not token:
        return None
    try:
        return get_current_user_payload(token=token, db=db)
    except HTTPException:
        return None
    except Exception:
        return None

def get_current_user_payload(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db)
) -> dict:
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Yêu cầu đăng nhập để truy cập tài nguyên này",
            headers={"WWW-Authenticate": "Bearer"},
        )
    payload = decode_access_token(token)
    if not payload or "sub" not in payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token không hợp lệ hoặc đã hết hạn",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # D-04 & BUG-001: Reject tokens missing required claims (sub, role, tv)
    if "tv" not in payload or "role" not in payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token không hợp lệ hoặc thiếu thông tin phiên đăng nhập (tv)",
            headers={"WWW-Authenticate": "Bearer"},
        )

    tv_val = payload.get("tv")
    if isinstance(tv_val, bool) or not isinstance(tv_val, int):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token không hợp lệ (sai định dạng phiên đăng nhập)",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        user_id = int(payload["sub"])
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token không hợp lệ (sub không hợp lệ)",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Per-request reload user from Database (BUG-001)
    from app.modules.accounts.models import User
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Người dùng không tồn tại trong hệ thống",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if getattr(user, "is_deleted", False):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tài khoản đã bị xóa khỏi hệ thống",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not getattr(user, "is_active", True):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tài khoản đã bị khóa hoặc vô hiệu hóa",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if getattr(user, "locked_until", None):
        now = datetime.now(timezone.utc)
        locked_time = user.locked_until
        if locked_time.tzinfo is None:
            locked_time = locked_time.replace(tzinfo=timezone.utc)
        if locked_time > now:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Tài khoản đang bị khóa tạm thời do nhập sai mật khẩu",
                headers={"WWW-Authenticate": "Bearer"},
            )

    # Compare token_version
    user_tv = getattr(user, "token_version", 0) or 0
    if tv_val != user_tv:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Phiên đăng nhập đã bị thu hồi hoặc không còn hiệu lực. Vui lòng đăng nhập lại.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Load current role from database to avoid stale role authorization (BUG-001)
    current_role = user.role.value if hasattr(user.role, "value") else str(user.role)
    payload["role"] = current_role
    payload["sub"] = str(user.id)
    payload["user_id"] = user.id
    payload["tv"] = user_tv
    return payload

def require_roles(allowed_roles: List[RoleEnum]):
    """Kiểm tra quyền truy cập theo vai trò (FR-03, FR-04)"""
    def role_checker(payload: dict = Depends(get_current_user_payload)):
        user_role = payload.get("role")
        allowed_values = [r.value if hasattr(r, "value") else str(r) for r in allowed_roles]
        if user_role not in allowed_values:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Quyền truy cập bị từ chối. Vai trò của bạn ({user_role}) không được phép thực hiện thao tác này."
            )
        return payload
    return role_checker

