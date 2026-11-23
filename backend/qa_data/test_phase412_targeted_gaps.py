import os, sys
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
BACKEND = str(Path(__file__).resolve().parents[1])
if BACKEND not in sys.path: sys.path.insert(0, BACKEND)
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
from app.modules.classes.schemas import ClassCreate, ClassUpdate
from app.modules.enrollments.service import EnrollmentService
from app.modules.enrollments.schemas import EnrollmentRejectRequest
from app.modules.schedules.service import ScheduleService
from app.modules.schedules.schemas import ScheduleSessionCreate, ScheduleSyncRequest

def new_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    db = Session()
    db._qa_engine = engine
    return db

def close_session(db):
    db.close()
    db._qa_engine.dispose()

def seed_minimal(db):
    admin = User(id=901, username="qa_admin", email="qa_admin@example.test", hashed_password="x", full_name="QA Admin", role=RoleEnum.ADMIN, is_active=True, token_version=0)
    teacher_user = User(id=902, username="qa_teacher", email="qa_teacher@example.test", hashed_password="x", full_name="QA Teacher", role=RoleEnum.TEACHER, is_active=True, token_version=0)
    student_user = User(id=903, username="qa_student", email="qa_student@example.test", hashed_password="x", full_name="QA Student", role=RoleEnum.STUDENT, is_active=True, token_version=0)
    teacher = Teacher(id=901, user_id=teacher_user.id, teacher_code="GV_QA901", status="ACTIVE")
    student = Student(id=901, user_id=student_user.id, student_code="HV_QA901", status="ACTIVE")
    course = Course(id=901, code="QA_B1", title="QA B1", target_level="B1", duration_weeks=12, is_active=True)
    room = Classroom(id=901, room_code="QA_R901", capacity=50, status="AVAILABLE")
    db.add_all([admin, teacher_user, student_user, teacher, student, course, room])
    db.commit()

def make_class(db, code, start=None, end=None, status="OPEN_FOR_ENROLLMENT"):
    c = Class(id=abs(hash(code)) % 100000 + 1000, class_code=code, course_id=901, teacher_id=901,
              max_capacity=30, current_enrolled=0, start_date=start, end_date=end, status=status)
    db.add(c); db.commit(); db.refresh(c)
    return c

class TestBug020Gaps(unittest.TestCase):
    def setUp(self):
        self.db = new_session(); seed_minimal(self.db)
    def tearDown(self): close_session(self.db)

    def test_two_sessions_same_day_are_not_collapsed(self):
        d = date(2026, 11, 2)
        cls = make_class(self.db, "QA_MULTI_DAY", d, d + timedelta(days=7), "IN_PROGRESS")
        s1 = ScheduleSession(class_id=cls.id, classroom_id=901, teacher_id=901, session_date=d, start_time="08:00", end_time="10:00", status="SCHEDULED", is_deleted=False)
        s2 = ScheduleSession(class_id=cls.id, classroom_id=901, teacher_id=901, session_date=d, start_time="14:00", end_time="16:00", status="SCHEDULED", is_deleted=False)
        self.db.add_all([s1, s2]); self.db.commit()
        ScheduleService.sync_class_schedule(self.db, cls.id, teacher_id=901, classroom_id=901, days_of_week=[d.weekday()], start_time="08:00", end_time="10:00", start_date=d, end_date=d + timedelta(days=7))
        rows = self.db.query(ScheduleSession).filter(ScheduleSession.class_id == cls.id, ScheduleSession.is_deleted == False).all()
        self.assertEqual(len([r for r in rows if r.session_date == d]), 2)

    def test_fixed_range_2026_11_01_to_2027_01_24(self):
        start = date(2026, 11, 1); end = date(2027, 1, 24)
        cls = make_class(self.db, "QA_FIXED_RANGE", start, end, "IN_PROGRESS")
        days = sorted({start.weekday(), (start + timedelta(days=2)).weekday()})
        ScheduleService.sync_class_schedule(self.db, cls.id, teacher_id=901, classroom_id=901, days_of_week=days, start_time="08:00", end_time="10:00", start_date=start, end_date=end)
        rows = self.db.query(ScheduleSession).filter(ScheduleSession.class_id == cls.id, ScheduleSession.is_deleted == False).all()
        self.assertGreater(len(rows), 0)
        self.assertGreaterEqual(min(r.session_date for r in rows), start)
        self.assertLessEqual(max(r.session_date for r in rows), end)
        count1 = len(rows)
        ScheduleService.sync_class_schedule(self.db, cls.id, teacher_id=901, classroom_id=901, days_of_week=days, start_time="08:00", end_time="10:00", start_date=start, end_date=end)
        count2 = self.db.query(ScheduleSession).filter(ScheduleSession.class_id == cls.id, ScheduleSession.is_deleted == False).count()
        self.assertEqual(count1, count2)

    def test_completed_and_pending_same_day_kept_distinct(self):
        d = date(2026, 11, 2)
        cls = make_class(self.db, "QA_COMPLETED_PENDING", d, d + timedelta(days=7), "IN_PROGRESS")
        s_done = ScheduleSession(class_id=cls.id, classroom_id=901, teacher_id=901, session_date=d, start_time="08:00", end_time="10:00", status="COMPLETED", is_deleted=False)
        s_pend = ScheduleSession(class_id=cls.id, classroom_id=901, teacher_id=901, session_date=d, start_time="14:00", end_time="16:00", status="SCHEDULED", is_deleted=False)
        self.db.add_all([s_done, s_pend]); self.db.commit()
        ScheduleService.sync_class_schedule(self.db, cls.id, teacher_id=901, classroom_id=901, days_of_week=[d.weekday()], start_time="08:00", end_time="10:00", start_date=d, end_date=d + timedelta(days=7))
        self.db.refresh(s_done); self.db.refresh(s_pend)
        self.assertEqual(s_done.status, "COMPLETED"); self.assertEqual(s_done.start_time, "08:00")
        self.assertFalse(s_pend.is_deleted)

    def test_no_attendance_model_in_application(self):
        self.assertFalse(hasattr(app.models, "Attendance"))

class TestBug019Payloads(unittest.TestCase):
    def setUp(self):
        self.db = new_session(); seed_minimal(self.db)
        self.cls = make_class(self.db, "QA_UPDATE_PAYLOAD", date(2026, 11, 2), date(2026, 11, 16), "IN_PROGRESS")
        ScheduleService.sync_class_schedule(self.db, self.cls.id, teacher_id=901, classroom_id=901, days_of_week=[1, 3], start_time="14:00", end_time="16:00", start_date=date(2026, 11, 2), end_date=date(2026, 11, 16))
    def tearDown(self): close_session(self.db)

    def _session_ids(self):
        return {r.id for r in self.db.query(ScheduleSession).filter(ScheduleSession.class_id == self.cls.id, ScheduleSession.is_deleted == False).all()}

    def _run_payload(self, payload):
        before = self._session_ids()
        with patch.object(ScheduleService, "sync_class_schedule", return_value={}) as mock_sync:
            ClassService.update_class(self.db, self.cls.id, ClassUpdate(**payload))
        return before, self._session_ids(), mock_sync.called

    def test_max_capacity_only_does_not_sync(self):
        before, after, called = self._run_payload({"max_capacity": 31})
        self.assertFalse(called); self.assertEqual(before, after)

    def test_start_time_only_is_ignored(self):
        before, after, called = self._run_payload({"start_time": "18:00"})
        self.assertFalse(called); self.assertEqual(before, after)

    def test_end_time_only_is_ignored(self):
        before, after, called = self._run_payload({"end_time": "18:00"})
        self.assertFalse(called); self.assertEqual(before, after)

    def test_days_only_triggers_sync(self):
        before, after, called = self._run_payload({"days_of_week": [0]})
        self.assertTrue(called)

    def test_times_pair_triggers_sync(self):
        before, after, called = self._run_payload({"start_time": "18:00", "end_time": "20:00"})
        self.assertTrue(called)

    def test_null_schedule_fields_do_not_sync(self):
        before, after, called = self._run_payload({"days_of_week": None, "start_time": None, "end_time": None})
        self.assertFalse(called); self.assertEqual(before, after)

    def test_classroom_only_does_not_sync(self):
        before, after, called = self._run_payload({"classroom_id": 901})
        self.assertFalse(called)

    def test_slot_name_only_does_not_sync(self):
        before, after, called = self._run_payload({"slot_name": "Ca toi"})
        self.assertFalse(called)

    def test_pydantic_fields_set_distinguishes_absent_and_null(self):
        absent = ClassUpdate(max_capacity=31)
        explicit = ClassUpdate(days_of_week=None, start_time=None, end_time=None)
        self.assertIn("max_capacity", absent.model_fields_set)
        self.assertIn("days_of_week", explicit.model_fields_set)

    def test_empty_time_string_is_accepted_by_classupdate(self):
        payload = ClassUpdate(start_time="", end_time="20:00")
        self.assertEqual(payload.start_time, "")

class TestBug005Gaps(unittest.TestCase):
    def setUp(self):
        self.db = new_session(); seed_minimal(self.db)
        self.src = make_class(self.db, "QA_TRANSFER_SRC", date(2026, 11, 2), date(2026, 12, 2), "IN_PROGRESS")
        self.tgt = make_class(self.db, "QA_TRANSFER_TGT", date(2026, 11, 2), date(2026, 12, 2), "OPEN_FOR_ENROLLMENT")
        self.db.add(ClassStudent(class_id=self.src.id, student_id=901, status="ENROLLED")); self.db.commit()
        self.req = EnrollmentRequest(id=9501, student_id=901, class_id=self.tgt.id, status="PENDING", note="[TRANSFER_REQUEST:source_id=" + str(self.src.id) + "] reason")
        self.db.add(self.req); self.db.commit()
    def tearDown(self): close_session(self.db)

    def test_reject_transfer_valid(self):
        res = EnrollmentService.reject_request(self.db, self.req.id, EnrollmentRejectRequest(rejection_reason="Khong phu hop"))
        self.assertIsNotNone(res)
        self.db.refresh(self.req)
        self.assertEqual(self.req.status, "REJECTED")
        cs = self.db.query(ClassStudent).filter(ClassStudent.class_id == self.src.id, ClassStudent.student_id == 901).first()
        self.assertEqual(cs.status, "ENROLLED")

    def test_reject_transfer_missing_reason(self):
        with self.assertRaises(Exception):
            EnrollmentService.reject_request(self.db, self.req.id, EnrollmentRejectRequest(rejection_reason="  "))

    def test_reject_non_transfer_request(self):
        normal = EnrollmentRequest(id=9502, student_id=901, class_id=self.tgt.id, status="PENDING", note="Dang ky thuong")
        self.db.add(normal); self.db.commit()
        res = EnrollmentService.reject_request(self.db, normal.id, EnrollmentRejectRequest(rejection_reason="Ly do"))
        self.assertIsNotNone(res)
        self.db.refresh(normal); self.assertEqual(normal.status, "REJECTED")

    def test_approve_rollback_restores_pending(self):
        with patch("app.modules.classes.service.ClassService.check_transfer_conditions", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                EnrollmentService.approve_request(self.db, self.req.id, 901)
        self.db.refresh(self.req)
        self.assertEqual(self.req.status, "PENDING")
        cs = self.db.query(ClassStudent).filter(ClassStudent.class_id == self.src.id, ClassStudent.student_id == 901).first()
        self.assertEqual(cs.status, "ENROLLED")

    def test_double_approve_rejected(self):
        res = EnrollmentService.approve_request(self.db, self.req.id, 901)
        self.assertIsNotNone(res)
        with self.assertRaises(BusinessException):
            EnrollmentService.approve_request(self.db, self.req.id, 901)

class TestBug018CallerTransaction(unittest.TestCase):
    def setUp(self):
        self.db = new_session(); seed_minimal(self.db)
    def tearDown(self): close_session(self.db)

    def test_pending_caller_change_is_committed_by_create_class(self):
        pending = Course(id=902, code="QA_PENDING", title="Before", target_level="B1", is_active=True)
        self.db.add(pending); self.db.flush()
        create = ClassCreate(class_code="QA_CALLER_TX", course_id=901, teacher_id=901, classroom_id=901, max_capacity=20, start_date=date(2026, 11, 2), end_date=date(2026, 11, 16), days_of_week=[1], start_time="08:00", end_time="10:00")
        ClassService.create_class(self.db, create)
        self.db.rollback()
        after = self.db.query(Course).filter(Course.id == 902).first()
        self.assertIsNotNone(after)

    def test_create_class_error_keeps_session_usable(self):
        create = ClassCreate(class_code="QA_ERROR_TX", course_id=901, teacher_id=901, classroom_id=901, max_capacity=20, start_date=date(2026, 11, 2), end_date=date(2026, 11, 16), days_of_week=[1], start_time="08:00", end_time="10:00")
        with patch.object(ScheduleService, "sync_class_schedule", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                ClassService.create_class(self.db, create)
        orphan = self.db.query(Class).filter(Class.class_code == "QA_ERROR_TX").first()
        self.assertIsNone(orphan)
        self.assertEqual(self.db.query(Course).filter(Course.id == 901).count(), 1)

class TestBug022Compatibility(unittest.TestCase):
    def test_time_formats(self):
        ScheduleSessionCreate(class_id=1, classroom_id=1, teacher_id=1, session_date=date(2026, 11, 2), start_time="08:00", end_time="10:00")
        for bad in ["8:00", "08:00:00"]:
            with self.assertRaises(ValidationError):
                ScheduleSessionCreate(class_id=1, classroom_id=1, teacher_id=1, session_date=date(2026, 11, 2), start_time=bad, end_time="10:00")

    def test_days_and_ids(self):
        for bad in [[], [7], [-1]]:
            with self.assertRaises(ValidationError):
                ScheduleRecurringCreate(class_id=1, classroom_id=1, teacher_id=1, days_of_week=bad, start_time="08:00", end_time="10:00")
        with self.assertRaises(ValidationError):
            ScheduleSyncRequest(class_id=0)

    def test_optional_nulls_in_sync_request(self):
        payload = ScheduleSyncRequest(class_id=1, teacher_id=None, classroom_id=None, days_of_week=None, start_time=None, end_time=None)
        self.assertIsNone(payload.start_time)
        self.assertIsNone(payload.classroom_id)

if __name__ == "__main__":
    unittest.main()
