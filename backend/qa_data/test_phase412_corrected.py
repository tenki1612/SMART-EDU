import os, sys
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
B = str(Path(__file__).resolve().parents[1])
if B not in sys.path: sys.path.insert(0, B)
import unittest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from pydantic import ValidationError
import app.models
from app.core.database import Base
from app.core.permissions import RoleEnum
from app.core.exceptions import BusinessException
from app.modules.accounts.models import User
from app.modules.teachers.models import Teacher
from app.modules.students.models import Student
from app.modules.courses.models import Course
from app.modules.classrooms.models import Classroom
from app.modules.classes.models import Class, ClassStudent
from app.modules.schedules.models import ScheduleSession
from app.modules.enrollments.models import EnrollmentRequest
from app.modules.classes.service import ClassService
from app.modules.classes.schemas import ClassCreate
from app.modules.enrollments.service import EnrollmentService
from app.modules.enrollments.schemas import EnrollmentRejectRequest
from app.modules.schedules.service import ScheduleService
from app.modules.schedules.schemas import ScheduleRecurringCreate, ScheduleSyncRequest

def newdb():
    e = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(e)
    S = sessionmaker(bind=e, autocommit=False, autoflush=False)
    d = S(); d._e = e; return d

def close(d):
    d.close(); d._e.dispose()

def seed(d):
    u1 = User(id=801, username="qa_a", email="a@q.test", hashed_password="x", full_name="A", role=RoleEnum.ADMIN, is_active=True, token_version=0)
    u2 = User(id=802, username="qa_t1", email="t1@q.test", hashed_password="x", full_name="T1", role=RoleEnum.TEACHER, is_active=True, token_version=0)
    u3 = User(id=803, username="qa_t2", email="t2@q.test", hashed_password="x", full_name="T2", role=RoleEnum.TEACHER, is_active=True, token_version=0)
    u4 = User(id=804, username="qa_s", email="s@q.test", hashed_password="x", full_name="S", role=RoleEnum.STUDENT, is_active=True, token_version=0)
    d.add_all([u1, u2, u3, u4, Teacher(id=801, user_id=802, teacher_code="GV_QA801", status="ACTIVE"), Teacher(id=802, user_id=803, teacher_code="GV_QA802", status="ACTIVE"), Student(id=801, user_id=804, student_code="HV_QA801", status="ACTIVE"), Course(id=801, code="QA_B1", title="QA", target_level="B1", duration_weeks=12, is_active=True), Classroom(id=801, room_code="QA_R", capacity=50, status="AVAILABLE")]); d.commit()

def mkclass(d, code, t=801, start=None, end=None, status="OPEN_FOR_ENROLLMENT"):
    c = Class(class_code=code, course_id=801, teacher_id=t, max_capacity=30, current_enrolled=0, start_date=start, end_date=end, status=status)
    d.add(c); d.commit(); d.refresh(c); return c

class TestCorrected(unittest.TestCase):
    def setUp(self): self.d = newdb(); seed(self.d)
    def tearDown(self): close(self.d)

    def test_bug005_reject_transfer_valid_and_no_side_effect(self):
        src = mkclass(self.d, "SRC", 801, status="IN_PROGRESS")
        tgt = mkclass(self.d, "TGT", 802, status="OPEN_FOR_ENROLLMENT")
        self.d.add(ClassStudent(class_id=src.id, student_id=801, status="ENROLLED")); self.d.commit()
        req = EnrollmentRequest(student_id=801, class_id=tgt.id, status="PENDING", note="[TRANSFER_REQUEST:source_id=" + str(src.id) + "] reason")
        self.d.add(req); self.d.commit()
        res = EnrollmentService.reject_request(self.d, req.id, 801, EnrollmentRejectRequest(rejection_reason="Khong phu hop"))
        self.assertIsNotNone(res)
        self.d.refresh(req); self.assertEqual(req.status, "REJECTED")
        cs = self.d.query(ClassStudent).filter(ClassStudent.class_id == src.id, ClassStudent.student_id == 801).first()
        self.assertEqual(cs.status, "ENROLLED")
        self.assertEqual(src.current_enrolled, 0); self.assertEqual(tgt.current_enrolled, 0)

    def test_bug005_double_approve_rejected(self):
        src = mkclass(self.d, "SRC2", 801, status="IN_PROGRESS")
        tgt = mkclass(self.d, "TGT2", 802, status="OPEN_FOR_ENROLLMENT")
        self.d.add(ClassStudent(class_id=src.id, student_id=801, status="ENROLLED")); self.d.commit()
        req = EnrollmentRequest(student_id=801, class_id=tgt.id, status="PENDING", note="[TRANSFER_REQUEST:source_id=" + str(src.id) + "] reason")
        self.d.add(req); self.d.commit()
        self.assertIsNotNone(EnrollmentService.approve_request(self.d, req.id, 801))
        with self.assertRaises(BusinessException): EnrollmentService.approve_request(self.d, req.id, 801)

    def test_bug018_pending_caller_change_committed(self):
        pending = Course(code="PENDING", title="Before", target_level="B1", is_active=True)
        self.d.add(pending); self.d.flush()
        data = ClassCreate(class_code="CALLER_TX", course_id=801, teacher_id=801, classroom_id=801, max_capacity=20, opening_date=date.today(), start_date=date.today(), end_date=date.today() + timedelta(days=7), days_of_week=[date.today().weekday()], start_time="08:00", end_time="10:00")
        ClassService.create_class(self.d, data)
        self.d.rollback()
        self.assertIsNotNone(self.d.query(Course).filter(Course.code == "PENDING").first())

    def test_bug018_error_keeps_session_usable(self):
        data = ClassCreate(class_code="ERR_TX", course_id=801, teacher_id=801, classroom_id=801, max_capacity=20, opening_date=date.today(), start_date=date.today(), end_date=date.today() + timedelta(days=7), days_of_week=[date.today().weekday()], start_time="08:00", end_time="10:00")
        with patch.object(ScheduleService, "sync_class_schedule", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError): ClassService.create_class(self.d, data)
        self.assertIsNone(self.d.query(Class).filter(Class.class_code == "ERR_TX").first())
        self.assertEqual(self.d.query(Course).filter(Course.id == 801).count(), 1)

    def test_bug022_schedule_recurring_and_sync_validation(self):
        with self.assertRaises(ValidationError): ScheduleRecurringCreate(class_id=1, classroom_id=1, teacher_id=1, days_of_week=[], start_time="08:00", end_time="10:00")
        with self.assertRaises(ValidationError): ScheduleRecurringCreate(class_id=1, classroom_id=1, teacher_id=1, days_of_week=[7], start_time="08:00", end_time="10:00")
        with self.assertRaises(ValidationError): ScheduleSyncRequest(class_id=0)
        p = ScheduleSyncRequest(class_id=1, teacher_id=None, classroom_id=None, days_of_week=None, start_time=None, end_time=None)
        self.assertIsNone(p.start_time)
