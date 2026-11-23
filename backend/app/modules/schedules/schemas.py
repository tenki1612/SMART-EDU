import re
from typing import Optional, List
from datetime import date
from pydantic import BaseModel, Field, field_validator, model_validator

TIME_REGEX = r"^([01]\d|2[0-3]):([0-5]\d)$"

def validate_time_str(v: Optional[str], field_name: str = "Thời gian") -> Optional[str]:
    if v is not None:
        if not isinstance(v, str) or not re.match(TIME_REGEX, v):
            raise ValueError(f"{field_name} không hợp lệ: '{v}'. Định dạng yêu cầu là HH:MM (00:00 - 23:59).")
    return v

def validate_start_before_end(start_t: Optional[str], end_t: Optional[str]):
    if start_t and end_t:
        if start_t >= end_t:
            raise ValueError(f"Thời gian bắt đầu ({start_t}) phải trước thời gian kết thúc ({end_t}).")

def validate_days(days: Optional[List[int]]) -> Optional[List[int]]:
    if days is not None:
        if len(days) == 0:
            raise ValueError("Danh sách thứ trong tuần (days_of_week) không được rỗng.")
        for d in days:
            if not isinstance(d, int) or d < 0 or d > 6:
                raise ValueError(f"Thứ trong tuần không hợp lệ: '{d}'. Giá trị hợp lệ từ 0 (Thứ 2) đến 6 (Chủ nhật).")
    return days

def validate_dates(start_d: Optional[date], end_d: Optional[date]):
    if start_d and end_d and end_d < start_d:
        raise ValueError(f"Ngày kết thúc ({end_d}) không được trước ngày bắt đầu ({start_d}).")


class ScheduleSessionCreate(BaseModel):
    class_id: int = Field(..., gt=0, description="ID lớp học")
    classroom_id: int = Field(..., gt=0, description="ID phòng học")
    teacher_id: int = Field(..., gt=0, description="ID giáo viên")
    session_date: date
    start_time: str = Field(..., pattern=TIME_REGEX, description="Thời gian bắt đầu (HH:MM)")
    end_time: str = Field(..., pattern=TIME_REGEX, description="Thời gian kết thúc (HH:MM)")
    slot_name: str = "Ca tối (18:00 - 20:00)"

    @field_validator("start_time")
    @classmethod
    def check_start_time(cls, v: str) -> str:
        return validate_time_str(v, "Thời gian bắt đầu") # type: ignore

    @field_validator("end_time")
    @classmethod
    def check_end_time(cls, v: str) -> str:
        return validate_time_str(v, "Thời gian kết thúc") # type: ignore

    @model_validator(mode="after")
    def check_chronological_order(self):
        validate_start_before_end(self.start_time, self.end_time)
        return self


class ScheduleRecurringCreate(BaseModel):
    class_id: int = Field(..., gt=0)
    classroom_id: int = Field(..., gt=0)
    teacher_id: int = Field(..., gt=0)
    days_of_week: List[int] # 0=Monday, 1=Tuesday, ..., 6=Sunday
    start_time: str = Field(..., pattern=TIME_REGEX)
    end_time: str = Field(..., pattern=TIME_REGEX)
    slot_name: str = "Ca học"
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    is_confirmed: Optional[bool] = False

    @field_validator("days_of_week")
    @classmethod
    def check_days(cls, v: List[int]) -> List[int]:
        return validate_days(v) # type: ignore

    @field_validator("start_time")
    @classmethod
    def check_start_time(cls, v: str) -> str:
        return validate_time_str(v, "Thời gian bắt đầu") # type: ignore

    @field_validator("end_time")
    @classmethod
    def check_end_time(cls, v: str) -> str:
        return validate_time_str(v, "Thời gian kết thúc") # type: ignore

    @model_validator(mode="after")
    def check_times_and_dates(self):
        validate_start_before_end(self.start_time, self.end_time)
        validate_dates(self.start_date, self.end_date)
        return self


class ScheduleSyncRequest(BaseModel):
    class_id: int = Field(..., gt=0)
    teacher_id: Optional[int] = Field(None, gt=0)
    classroom_id: Optional[int] = Field(None, gt=0)
    days_of_week: Optional[List[int]] = None
    start_time: Optional[str] = Field(None, pattern=TIME_REGEX)
    end_time: Optional[str] = Field(None, pattern=TIME_REGEX)
    slot_name: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    is_confirmed: Optional[bool] = None

    @field_validator("days_of_week")
    @classmethod
    def check_days(cls, v: Optional[List[int]]) -> Optional[List[int]]:
        return validate_days(v)

    @field_validator("start_time")
    @classmethod
    def check_start_time(cls, v: Optional[str]) -> Optional[str]:
        return validate_time_str(v, "Thời gian bắt đầu")

    @field_validator("end_time")
    @classmethod
    def check_end_time(cls, v: Optional[str]) -> Optional[str]:
        return validate_time_str(v, "Thời gian kết thúc")

    @model_validator(mode="after")
    def check_sync_validations(self):
        validate_start_before_end(self.start_time, self.end_time)
        validate_dates(self.start_date, self.end_date)
        return self


class ScheduleSessionUpdate(BaseModel):
    classroom_id: Optional[int] = Field(None, gt=0)
    teacher_id: Optional[int] = Field(None, gt=0)
    session_date: Optional[date] = None
    start_time: Optional[str] = Field(None, pattern=TIME_REGEX)
    end_time: Optional[str] = Field(None, pattern=TIME_REGEX)
    slot_name: Optional[str] = None
    status: Optional[str] = None

    @field_validator("start_time")
    @classmethod
    def check_start_time(cls, v: Optional[str]) -> Optional[str]:
        return validate_time_str(v, "Thời gian bắt đầu")

    @field_validator("end_time")
    @classmethod
    def check_end_time(cls, v: Optional[str]) -> Optional[str]:
        return validate_time_str(v, "Thời gian kết thúc")

    @model_validator(mode="after")
    def check_update_times(self):
        validate_start_before_end(self.start_time, self.end_time)
        return self


class ConflictCheckRequest(BaseModel):
    classroom_id: int = Field(..., gt=0)
    teacher_id: int = Field(..., gt=0)
    session_date: date
    start_time: str = Field(..., pattern=TIME_REGEX)
    end_time: str = Field(..., pattern=TIME_REGEX)
    exclude_session_id: Optional[int] = Field(None, gt=0)
    class_id: Optional[int] = Field(None, gt=0, description="ID lớp học để kiểm tra trùng thời gian của lớp")

    @field_validator("start_time")
    @classmethod
    def check_start_time(cls, v: str) -> str:
        return validate_time_str(v, "Thời gian bắt đầu") # type: ignore

    @field_validator("end_time")
    @classmethod
    def check_end_time(cls, v: str) -> str:
        return validate_time_str(v, "Thời gian kết thúc") # type: ignore

    @model_validator(mode="after")
    def check_conflict_times(self):
        validate_start_before_end(self.start_time, self.end_time)
        return self


class ConflictCheckResponse(BaseModel):
    has_conflict: bool
    conflict_type: Optional[str] = None # "ROOM_CONFLICT", "TEACHER_CONFLICT", "NONE"
    message: str


class ScheduleSessionResponse(BaseModel):
    id: int
    class_id: int
    class_code: str
    course_title: str
    classroom_id: int
    room_code: str
    teacher_id: int
    teacher_name: str
    session_date: date
    start_time: str
    end_time: str
    slot_name: str
    is_confirmed: bool
    status: str
    class_start_date: Optional[date] = None
    class_end_date: Optional[date] = None

    class Config:
        from_attributes = True
