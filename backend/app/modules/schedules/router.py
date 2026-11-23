from typing import List, Optional
from datetime import date
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from app.core.database import get_db
from app.core.permissions import require_roles, RoleEnum, get_current_user_payload, get_optional_user_payload
from app.common.response import ApiResponse
from app.modules.schedules.schemas import (
    ScheduleSessionCreate, ScheduleSessionUpdate, ScheduleSessionResponse,
    ScheduleRecurringCreate, ScheduleSyncRequest, ConflictCheckRequest, ConflictCheckResponse
)
from app.modules.schedules.service import ScheduleService
from app.modules.schedules.conflict_checker import ScheduleConflictChecker

router = APIRouter()

@router.post("/check-conflicts", response_model=ApiResponse[ConflictCheckResponse], summary="FR-65: Kiểm tra xung đột thời khóa biểu")
def check_conflicts(
    data: ConflictCheckRequest,
    db: Session = Depends(get_db),
    _: dict = Depends(get_current_user_payload)
):
    has_conflict, c_type, msg = ScheduleConflictChecker.check_conflicts(
        db=db,
        classroom_id=data.classroom_id,
        teacher_id=data.teacher_id,
        session_date=data.session_date,
        start_time=data.start_time,
        end_time=data.end_time,
        exclude_session_id=data.exclude_session_id,
        class_id=data.class_id
    )
    return ApiResponse(
        data=ConflictCheckResponse(
            has_conflict=has_conflict,
            conflict_type=c_type,
            message=msg
        ),
        message="Kiểm tra xung đột hoàn tất"
    )

@router.post("/", response_model=ApiResponse[ScheduleSessionResponse], summary="FR-61: Tạo thời khóa biểu")
def create_schedule_session(
    data: ScheduleSessionCreate,
    db: Session = Depends(get_db),
    _ = Depends(require_roles([RoleEnum.ADMIN, RoleEnum.ACADEMIC_STAFF]))
):
    session = ScheduleService.create_session(db, data)
    return ApiResponse(data=session, message="Thêm buổi học vào thời khóa biểu thành công")

@router.post("/recurring", summary="N-05: Tạo thời khóa biểu lặp lại theo tuần cho toàn bộ thời gian lớp học")
def create_recurring_schedule(
    data: ScheduleRecurringCreate,
    db: Session = Depends(get_db),
    _ = Depends(require_roles([RoleEnum.ADMIN, RoleEnum.ACADEMIC_STAFF]))
):
    result = ScheduleService.generate_recurring_sessions(db, data)
    return ApiResponse(
        data=result,
        message=f"Đã tạo thành công {result['created_count']} buổi học trong khoảng {result['start_date']} đến {result['end_date']}"
    )

@router.post("/sync", summary="Đồng bộ thời khóa biểu của lớp học")
def sync_class_schedule(
    data: ScheduleSyncRequest,
    db: Session = Depends(get_db),
    _ = Depends(require_roles([RoleEnum.ADMIN, RoleEnum.ACADEMIC_STAFF]))
):
    result = ScheduleService.sync_class_schedule(
        db=db,
        class_id=data.class_id,
        teacher_id=data.teacher_id,
        classroom_id=data.classroom_id,
        days_of_week=data.days_of_week,
        start_time=data.start_time,
        end_time=data.end_time,
        slot_name=data.slot_name,
        start_date=data.start_date,
        end_date=data.end_date,
        is_confirmed=data.is_confirmed
    )
    return ApiResponse(
        data=result,
        message=f"Đồng bộ thời khóa biểu thành công ({result['updated_count']} cập nhật, {result['created_count']} tạo mới)"
    )

@router.put("/{session_id}", response_model=ApiResponse[ScheduleSessionResponse], summary="FR-62: Cập nhật/Điều chỉnh thời khóa biểu")
def update_schedule_session(
    session_id: int,
    data: ScheduleSessionUpdate,
    db: Session = Depends(get_db),
    _ = Depends(require_roles([RoleEnum.ADMIN, RoleEnum.ACADEMIC_STAFF]))
):
    session = ScheduleService.update_session(db, session_id, data)
    return ApiResponse(data=session, message="Điều chỉnh lịch học thành công")

@router.get("/", response_model=ApiResponse[List[ScheduleSessionResponse]], summary="FR-63 & FR-64: Xem & Tìm kiếm thời khóa biểu")
def list_schedules(
    class_id: Optional[int] = Query(None, description="Lọc theo mã lớp"),
    teacher_id: Optional[int] = Query(None, description="Lọc theo giảng viên"),
    classroom_id: Optional[int] = Query(None, description="Lọc theo phòng học"),
    from_date: Optional[date] = Query(None, description="Từ ngày"),
    to_date: Optional[date] = Query(None, description="Đến ngày"),
    db: Session = Depends(get_db),
    payload: Optional[dict] = Depends(get_optional_user_payload)
):
    # Giảng viên chỉ có thể xem thời khóa biểu và lịch dạy của chính mình
    if payload and payload.get("role") == RoleEnum.TEACHER.value:
        from app.modules.teachers.models import Teacher
        user_id = int(payload.get("sub", 0)) if "sub" in payload else payload.get("user_id")
        teacher = db.query(Teacher).filter(Teacher.user_id == user_id, Teacher.is_deleted == False).first()
        if not teacher:
            return ApiResponse(data=[], message="Chưa tìm thấy hồ sơ giảng viên")
        sessions = ScheduleService.get_personal_schedule(
            db, user_id=user_id, role=RoleEnum.TEACHER.value, class_id=class_id, from_date=from_date, to_date=to_date
        )
        return ApiResponse(data=sessions, message="Lịch giảng dạy của giảng viên")
    elif payload and payload.get("role") in [RoleEnum.STUDENT.value, RoleEnum.PARENT.value]:
        user_id = int(payload.get("sub", 0)) if "sub" in payload else payload.get("user_id")
        role = payload.get("role")
        sessions = ScheduleService.get_personal_schedule(
            db, user_id=user_id, role=role, class_id=class_id, from_date=from_date, to_date=to_date
        )
        return ApiResponse(data=sessions, message="Thời khóa biểu cá nhân")

    sessions = ScheduleService.list_sessions(
        db, class_id=class_id, teacher_id=teacher_id, classroom_id=classroom_id, from_date=from_date, to_date=to_date
    )
    return ApiResponse(data=sessions, message="Thời khóa biểu")

@router.patch("/classes/{class_id}/confirm", response_model=ApiResponse[bool], summary="FR-66: Xác nhận thời khóa biểu chính thức")
def confirm_schedule(
    class_id: int,
    db: Session = Depends(get_db),
    _ = Depends(require_roles([RoleEnum.ADMIN, RoleEnum.ACADEMIC_STAFF]))
):
    ScheduleService.confirm_schedule(db, class_id)
    return ApiResponse(data=True, message="Đã xác nhận thời khóa biểu chính thức cho lớp học")

@router.patch("/{session_id}/cancel", response_model=ApiResponse[bool], summary="FR-67: Hủy buổi học")
def cancel_session(
    session_id: int,
    db: Session = Depends(get_db),
    _ = Depends(require_roles([RoleEnum.ADMIN, RoleEnum.ACADEMIC_STAFF]))
):
    ScheduleService.cancel_session(db, session_id)
    return ApiResponse(data=True, message="Đã hủy buổi học")

@router.delete("/{session_id}", response_model=ApiResponse[bool], summary="Xóa buổi học khỏi thời khóa biểu")
def delete_session(
    session_id: int,
    db: Session = Depends(get_db),
    _ = Depends(require_roles([RoleEnum.ADMIN, RoleEnum.ACADEMIC_STAFF]))
):
    ScheduleService.delete_session(db, session_id)
    return ApiResponse(data=True, message="Đã xóa buổi học khỏi thời khóa biểu")

@router.get("/personal", response_model=ApiResponse[List[ScheduleSessionResponse]], summary="FR-68: Xem thời khóa biểu cá nhân")
def get_personal_schedule(
    class_id: Optional[int] = Query(None, description="Lọc theo lớp học"),
    from_date: Optional[date] = Query(None, description="Từ ngày"),
    to_date: Optional[date] = Query(None, description="Đến ngày"),
    payload: dict = Depends(get_current_user_payload),
    db: Session = Depends(get_db)
):
    user_id = int(payload["sub"])
    role = payload.get("role", "")
    schedules = ScheduleService.get_personal_schedule(
        db, user_id=user_id, role=role, class_id=class_id, from_date=from_date, to_date=to_date
    )
    return ApiResponse(data=schedules, message="Thời khóa biểu cá nhân")

