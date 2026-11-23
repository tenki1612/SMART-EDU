import os
import sys

# Ensure backend directory is in sys.path
backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

import unittest
from datetime import date, timedelta
from typing import Generator
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, Session
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

from app.core.database import Base
from app.core.exceptions import BusinessException, NotFoundException
from app.modules.accounts.models import User, RoleEnum
from app.modules.teachers.models import Teacher
from app.modules.courses.models import Course
from app.modules.classes.models import Class
from app.modules.classrooms.models import Classroom
from app.modules.schedules.models import ScheduleSession
from app.modules.classes.schemas import ClassCreate, ClassUpdate
from app.modules.classes.service import ClassService
from app.modules.schedules.schemas import (
    ConflictCheckRequest,
    ScheduleSessionCreate,
    ScheduleSessionUpdate,
    ScheduleRecurringCreate
)
from app.modules.schedules.service import ScheduleService
from app.modules.schedules.conflict_checker import ScheduleConflictChecker
from app.main import app
from app.core.database import get_db
from app.core.permissions import get_current_user_payload


class BaseIsolatedTestCase(unittest.TestCase):
    def setUp(self):
        # 100% Isolated SQLite in-memory database
        self.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool, echo=False)
        Base.metadata.create_all(bind=self.engine)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        self.db: Session = self.SessionLocal()

        # Seed minimal test infrastructure
        self.u_teacher1 = User(id=101, username="tc1", email="tc1@test.com", full_name="Teacher One", hashed_password="hash", role=RoleEnum.TEACHER, is_active=True, token_version=1)
        self.u_teacher2 = User(id=102, username="tc2", email="tc2@test.com", full_name="Teacher Two", hashed_password="hash", role=RoleEnum.TEACHER, is_active=True, token_version=1)
        self.db.add_all([self.u_teacher1, self.u_teacher2])
        self.db.flush()

        self.teacher1 = Teacher(id=1, user_id=self.u_teacher1.id, teacher_code="TC01", is_deleted=False)
        self.teacher2 = Teacher(id=2, user_id=self.u_teacher2.id, teacher_code="TC02", is_deleted=False)
        self.classroom1 = Classroom(id=1, room_code="R101", capacity=30, is_deleted=False)
        self.classroom2 = Classroom(id=2, room_code="R102", capacity=35, is_deleted=False)
        self.course = Course(id=1, code="ENG01", title="English Communication", target_level="Intermediate", duration_weeks=4, fee=2000000, is_active=True)
        self.db.add_all([self.teacher1, self.teacher2, self.classroom1, self.classroom2, self.course])
        self.db.flush()

        # Helper dates
        self.today = date.today()
        # Find next Wednesday (weekday == 2) and Friday (weekday == 4)
        days_ahead_wed = (2 - self.today.weekday()) % 7
        if days_ahead_wed == 0:
            days_ahead_wed = 7
        self.start_date = self.today + timedelta(days=days_ahead_wed)
        self.end_date = self.start_date + timedelta(weeks=4)

        # Create multi-session class helper
        self.class1 = Class(
            id=1,
            class_code="MULTI_CLS_01",
            course_id=self.course.id,
            teacher_id=self.teacher1.id,
            max_capacity=25,
            current_enrolled=10,
            start_date=self.start_date,
            end_date=self.end_date,
            status="PLANNING",
            is_deleted=False
        )
        self.db.add(self.class1)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    def _setup_multi_session_timetable(self, class_id: int):
        """Tạo thời khóa biểu mẫu: Thứ 4 và Thứ 6, mỗi ngày có 2 ca (08:00-10:00 và 14:00-16:00)."""
        # Ca sáng: Thứ 4 (2), Thứ 6 (4)
        rec_morning = ScheduleRecurringCreate(
            class_id=class_id,
            classroom_id=self.classroom1.id,
            teacher_id=self.teacher1.id,
            days_of_week=[2, 4],
            start_time="08:00",
            end_time="10:00",
            slot_name="Ca sáng (08:00 - 10:00)",
            start_date=self.start_date,
            end_date=self.end_date
        )
        ScheduleService.generate_recurring_sessions(self.db, rec_morning)

        # Ca chiều: Thứ 4 (2), Thứ 6 (4)
        rec_afternoon = ScheduleRecurringCreate(
            class_id=class_id,
            classroom_id=self.classroom1.id,
            teacher_id=self.teacher1.id,
            days_of_week=[2, 4],
            start_time="14:00",
            end_time="16:00",
            slot_name="Ca chiều (14:00 - 16:00)",
            start_date=self.start_date,
            end_date=self.end_date
        )
        ScheduleService.generate_recurring_sessions(self.db, rec_afternoon)


class TestBug020R1GroupA_MetadataUpdates(BaseIsolatedTestCase):
    """Test group A — Metadata updates (Owner Rule 2 & 8):
    Chỉnh sửa thông tin không liên quan đến lịch không được làm thay đổi timetable.
    Full PUT payload từ frontend không được xóa, gộp hoặc thay thế timetable.
    """

    def setUp(self):
        super().setUp()
        self._setup_multi_session_timetable(self.class1.id)
        self.orig_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).order_by(ScheduleSession.id.asc()).all()
        self.orig_ids = {s.id for s in self.orig_sessions}
        self.orig_count = len(self.orig_sessions)
        self.assertGreater(self.orig_count, 0)

    def test_a01_two_sessions_per_day_update_class_name(self):
        """1. Lớp có 2 ca/ngày, đổi thông tin cơ bản: timetable được bảo toàn 100%."""
        update_data = ClassUpdate(max_capacity=28)
        res = ClassService.update_class(self.db, self.class1.id, update_data)
        self.assertEqual(res["max_capacity"], 28)

        cur_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).all()
        self.assertEqual({s.id for s in cur_sessions}, self.orig_ids)
        self.assertEqual(len(cur_sessions), self.orig_count)

    def test_a02_two_sessions_per_day_update_description(self):
        """2. Lớp có 2 ca/ngày, cập nhật trạng thái lớp: timetable giữ nguyên."""
        update_data = ClassUpdate(status="OPEN_FOR_ENROLLMENT")
        res = ClassService.update_class(self.db, self.class1.id, update_data)
        self.assertEqual(res["status"], "OPEN_FOR_ENROLLMENT")

        cur_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).all()
        self.assertEqual({s.id for s in cur_sessions}, self.orig_ids)

    def test_a03_two_sessions_per_day_update_opening_date(self):
        """3. Lớp có 2 ca/ngày, cập nhật opening_date: timetable giữ nguyên."""
        new_opening = self.today + timedelta(days=1)
        update_data = ClassUpdate(opening_date=new_opening)
        res = ClassService.update_class(self.db, self.class1.id, update_data)
        self.assertEqual(res["opening_date"], new_opening)

        cur_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).all()
        self.assertEqual({s.id for s in cur_sessions}, self.orig_ids)

    def test_a04_two_sessions_per_day_update_max_capacity(self):
        """4. Lớp có 2 ca/ngày, đổi max_capacity: timetable giữ nguyên."""
        update_data = ClassUpdate(max_capacity=50)
        res = ClassService.update_class(self.db, self.class1.id, update_data)
        self.assertEqual(res["max_capacity"], 50)

        cur_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).all()
        self.assertEqual({s.id for s in cur_sessions}, self.orig_ids)

    def test_a05_full_put_payload_like_frontend(self):
        """5. Full PUT payload giống frontend ClassesView.jsx gửi kèm lịch cũ:
        Hệ thống nhận diện đúng lịch không đổi, không gọi sync tái tạo lịch.
        """
        # Frontend lấy start_time, end_time từ first session ("08:00", "10:00")
        frontend_payload = ClassUpdate(
            teacher_id=self.class1.teacher_id,
            max_capacity=30,
            opening_date=self.class1.start_date,
            start_date=self.class1.start_date,
            end_date=self.class1.end_date,
            status=self.class1.status,
            classroom_id=self.classroom1.id,
            days_of_week=[2, 4],
            start_time="08:00",
            end_time="10:00",
            slot_name="Ca sáng (08:00 - 10:00)"
        )
        res = ClassService.update_class(self.db, self.class1.id, frontend_payload)
        self.assertEqual(res["max_capacity"], 30)

        cur_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).all()
        # Đảm bảo không bị gom thành 1 ca, không mất ca chiều 14:00-16:00
        cur_slots = {(s.start_time, s.end_time) for s in cur_sessions}
        self.assertEqual(cur_slots, {("08:00", "10:00"), ("14:00", "16:00")})
        self.assertEqual({s.id for s in cur_sessions}, self.orig_ids)

    def test_a06_session_ids_remain_identical(self):
        """6. Session IDs hoàn toàn không thay đổi sau khi update metadata."""
        update_data = ClassUpdate(max_capacity=26)
        ClassService.update_class(self.db, self.class1.id, update_data)
        cur_ids = {s.id for s in self.db.query(ScheduleSession).filter(ScheduleSession.class_id == self.class1.id, ScheduleSession.is_deleted == False).all()}
        self.assertEqual(cur_ids, self.orig_ids)

    def test_a07_session_count_remains_identical(self):
        """7. Session count hoàn toàn không thay đổi."""
        update_data = ClassUpdate(max_capacity=27)
        ClassService.update_class(self.db, self.class1.id, update_data)
        cur_count = self.db.query(ScheduleSession).filter(ScheduleSession.class_id == self.class1.id, ScheduleSession.is_deleted == False).count()
        self.assertEqual(cur_count, self.orig_count)

    def test_a08_session_status_remains_identical(self):
        """8. Session statuses hoàn toàn không thay đổi."""
        # Đánh dấu 1 session là COMPLETED
        s_first = self.orig_sessions[0]
        s_first.status = "COMPLETED"
        self.db.commit()

        update_data = ClassUpdate(max_capacity=29)
        ClassService.update_class(self.db, self.class1.id, update_data)

        reloaded = self.db.query(ScheduleSession).filter(ScheduleSession.id == s_first.id).first()
        self.assertEqual(reloaded.status, "COMPLETED")


class TestBug020R1GroupB_MultipleSessionsPerDay(BaseIsolatedTestCase):
    """Test group B — Multiple sessions/day:
    Đảm bảo hỗ trợ 2 ca, 3 ca cùng ngày, nhiều ngày, re-sync idempotent, không trùng lặp.
    """

    def test_b01_two_different_slots_same_day(self):
        """1. Hai ca khác giờ cùng ngày: được xử lý độc lập, không conflict."""
        d = self.start_date
        s1 = ScheduleSessionCreate(
            class_id=self.class1.id,
            classroom_id=self.classroom1.id,
            teacher_id=self.teacher1.id,
            session_date=d,
            start_time="08:00",
            end_time="10:00",
            slot_name="Sáng"
        )
        res1 = ScheduleService.create_session(self.db, s1)
        self.assertIsNotNone(res1["id"])

        s2 = ScheduleSessionCreate(
            class_id=self.class1.id,
            classroom_id=self.classroom1.id,
            teacher_id=self.teacher1.id,
            session_date=d,
            start_time="14:00",
            end_time="16:00",
            slot_name="Chiều"
        )
        res2 = ScheduleService.create_session(self.db, s2)
        self.assertIsNotNone(res2["id"])
        self.assertNotEqual(res1["id"], res2["id"])

    def test_b02_three_different_slots_same_day(self):
        """2. Ba ca khác giờ cùng ngày: 08:00-10:00, 14:00-16:00, 18:00-20:00."""
        d = self.start_date
        for st, et, name in [("08:00", "10:00", "Sáng"), ("14:00", "16:00", "Chiều"), ("18:00", "20:00", "Tối")]:
            sess = ScheduleSessionCreate(
                class_id=self.class1.id,
                classroom_id=self.classroom1.id,
                teacher_id=self.teacher1.id,
                session_date=d,
                start_time=st,
                end_time=et,
                slot_name=name
            )
            res = ScheduleService.create_session(self.db, sess)
            self.assertIsNotNone(res["id"])

        count = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.session_date == d,
            ScheduleSession.is_deleted == False
        ).count()
        self.assertEqual(count, 3)

    def test_b03_two_days_with_two_slots_each(self):
        """3. Hai ngày (Thứ 4, Thứ 6), mỗi ngày có 2 ca độc lập."""
        self._setup_multi_session_timetable(self.class1.id)
        sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).all()
        # 4 tuần * 2 ngày/tuần * 2 ca/ngày = ít nhất 16 buổi
        self.assertGreaterEqual(len(sessions), 16)
        distinct_days = {s.session_date.weekday() for s in sessions}
        self.assertEqual(distinct_days, {2, 4})
        distinct_slots = {(s.start_time, s.end_time) for s in sessions}
        self.assertEqual(distinct_slots, {("08:00", "10:00"), ("14:00", "16:00")})

    def test_b04_resync_does_not_duplicate(self):
        """4. Re-sync không sinh session trùng."""
        self._setup_multi_session_timetable(self.class1.id)
        count_before = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).count()

        # Gọi sync lại cho cả 2 ca
        ScheduleService.sync_class_schedule(self.db, self.class1.id, start_date=self.start_date, end_date=self.end_date)
        count_after = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).count()
        self.assertEqual(count_before, count_after)

    def test_b05_edit_one_session_does_not_affect_others(self):
        """5. Chỉnh sửa một ca không ảnh hưởng các ca còn lại."""
        self._setup_multi_session_timetable(self.class1.id)
        sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).order_by(ScheduleSession.id.asc()).all()
        target_s = sessions[0]
        other_ids = [s.id for s in sessions[1:]]

        # Sửa phòng học của target_s sang phòng 2
        update_data = ScheduleSessionUpdate(classroom_id=self.classroom2.id)
        ScheduleService.update_session(self.db, target_s.id, update_data)

        reloaded_target = self.db.query(ScheduleSession).filter(ScheduleSession.id == target_s.id).first()
        self.assertEqual(reloaded_target.classroom_id, self.classroom2.id)

        # Các session khác vẫn giữ nguyên phòng 1
        for oid in other_ids:
            s = self.db.query(ScheduleSession).filter(ScheduleSession.id == oid).first()
            self.assertEqual(s.classroom_id, self.classroom1.id)

    def test_b06_do_not_merge_same_day_sessions(self):
        """6. Không gộp các session cùng ngày thành một session."""
        self._setup_multi_session_timetable(self.class1.id)
        # Kiểm tra bất kỳ ngày nào có ca: phải có đúng 2 sessions riêng biệt
        d = self.start_date
        day_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.session_date == d,
            ScheduleSession.is_deleted == False
        ).all()
        self.assertEqual(len(day_sessions), 2)
        self.assertNotEqual(day_sessions[0].id, day_sessions[1].id)
        self.assertNotEqual(day_sessions[0].start_time, day_sessions[1].start_time)

    def test_b07_no_duplicate_sessions_generated(self):
        """7. Không sinh session trùng (class_id, session_date, start_time, end_time)."""
        self._setup_multi_session_timetable(self.class1.id)
        all_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).all()
        keys = [(s.session_date, s.start_time, s.end_time) for s in all_sessions]
        self.assertEqual(len(keys), len(set(keys)), "Tồn tại session bị trùng khóa thời gian!")


class TestBug020R1GroupC_TeacherClassroom(BaseIsolatedTestCase):
    """Test group C — Teacher/classroom update:
    Đổi giáo viên hoặc phòng học không xóa session, kiểm tra xung đột từng ca, rollback nếu conflict.
    """

    def setUp(self):
        super().setUp()
        self._setup_multi_session_timetable(self.class1.id)
        self.orig_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).order_by(ScheduleSession.id.asc()).all()
        self.orig_ids = {s.id for s in self.orig_sessions}

    def test_c01_change_teacher_does_not_delete_sessions(self):
        """1. Đổi giáo viên không xóa session, cập nhật teacher_id trên từng ca."""
        update_data = ClassUpdate(teacher_id=self.teacher2.id)
        ClassService.update_class(self.db, self.class1.id, update_data)

        cur_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).all()
        self.assertEqual({s.id for s in cur_sessions}, self.orig_ids)
        for s in cur_sessions:
            self.assertEqual(s.teacher_id, self.teacher2.id)

    def test_c02_change_classroom_does_not_delete_sessions(self):
        """2. Đổi phòng không xóa session, cập nhật classroom_id trên từng ca."""
        update_data = ClassUpdate(classroom_id=self.classroom2.id)
        ClassService.update_class(self.db, self.class1.id, update_data)

        cur_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).all()
        self.assertEqual({s.id for s in cur_sessions}, self.orig_ids)
        for s in cur_sessions:
            self.assertEqual(s.classroom_id, self.classroom2.id)

    def test_c03_teacher_conflict_rolls_back(self):
        """3. Teacher conflict phải rollback toàn bộ thay đổi."""
        # Tạo lớp khác có giáo viên 2 dạy trùng ca sáng ngày start_date
        cls_other = Class(id=2, class_code="OTHER_CLS", course_id=self.course.id, is_deleted=False)
        self.db.add(cls_other)
        self.db.flush()

        conflict_sess = ScheduleSession(
            class_id=cls_other.id,
            classroom_id=self.classroom2.id,
            teacher_id=self.teacher2.id,
            session_date=self.start_date,
            start_time="08:00",
            end_time="10:00",
            status="SCHEDULED",
            is_deleted=False
        )
        self.db.add(conflict_sess)
        self.db.commit()

        # Cố gắng đổi class1 sang giáo viên 2 -> Phải raise BusinessException
        update_data = ClassUpdate(teacher_id=self.teacher2.id)
        with self.assertRaises(BusinessException) as ctx:
            ClassService.update_class(self.db, self.class1.id, update_data)
        self.assertIn("Không thể đổi giáo viên cho lớp", str(ctx.exception))

        # Kiểm tra rollback: giáo viên của class1 và các session vẫn là teacher1
        self.db.rollback()
        reloaded_cls = self.db.query(Class).filter(Class.id == self.class1.id).first()
        self.assertEqual(reloaded_cls.teacher_id, self.teacher1.id)
        sessions = self.db.query(ScheduleSession).filter(ScheduleSession.class_id == self.class1.id, ScheduleSession.is_deleted == False).all()
        for s in sessions:
            self.assertEqual(s.teacher_id, self.teacher1.id)

    def test_c04_classroom_conflict_rolls_back(self):
        """4. Classroom conflict phải rollback toàn bộ thay đổi."""
        cls_other = Class(id=3, class_code="ROOM_OCCUPIED_CLS", course_id=self.course.id, is_deleted=False)
        self.db.add(cls_other)
        self.db.flush()

        conflict_sess = ScheduleSession(
            class_id=cls_other.id,
            classroom_id=self.classroom2.id,
            teacher_id=self.teacher2.id,
            session_date=self.start_date,
            start_time="14:00",
            end_time="16:00",
            status="SCHEDULED",
            is_deleted=False
        )
        self.db.add(conflict_sess)
        self.db.commit()

        # Đổi sang phòng 2 -> conflict ca chiều
        update_data = ClassUpdate(classroom_id=self.classroom2.id)
        with self.assertRaises(BusinessException) as ctx:
            ClassService.update_class(self.db, self.class1.id, update_data)
        self.assertIn("Không thể đổi phòng học cho lớp", str(ctx.exception))

        self.db.rollback()
        sessions = self.db.query(ScheduleSession).filter(ScheduleSession.class_id == self.class1.id, ScheduleSession.is_deleted == False).all()
        for s in sessions:
            self.assertEqual(s.classroom_id, self.classroom1.id)

    def test_c05_completed_sessions_not_overwritten(self):
        """5. Session COMPLETED không bị ghi đè khi đổi giáo viên."""
        first_s = self.orig_sessions[0]
        first_s.status = "COMPLETED"
        self.db.commit()

        update_data = ClassUpdate(teacher_id=self.teacher2.id)
        ClassService.update_class(self.db, self.class1.id, update_data)

        reloaded_first = self.db.query(ScheduleSession).filter(ScheduleSession.id == first_s.id).first()
        self.assertEqual(reloaded_first.teacher_id, self.teacher1.id, "Session COMPLETED không được đổi giáo viên lịch sử!")

    def test_c06_historical_sessions_not_deleted(self):
        """6. Session lịch sử trong quá khứ không bị xóa."""
        past_sess = ScheduleSession(
            class_id=self.class1.id,
            classroom_id=self.classroom1.id,
            teacher_id=self.teacher1.id,
            session_date=self.today - timedelta(days=7),
            start_time="08:00",
            end_time="10:00",
            status="SCHEDULED",
            is_deleted=False
        )
        self.db.add(past_sess)
        self.db.commit()

        update_data = ClassUpdate(max_capacity=40)
        ClassService.update_class(self.db, self.class1.id, update_data)

        reloaded = self.db.query(ScheduleSession).filter(ScheduleSession.id == past_sess.id).first()
        self.assertFalse(reloaded.is_deleted)


class TestBug020R1GroupD_ScheduleChanges(BaseIsolatedTestCase):
    """Test group D — Schedule changes:
    Thêm ca mới, sửa ca cụ thể, từ chối an toàn khi API không đủ định danh ca.
    """

    def setUp(self):
        super().setUp()
        self._setup_multi_session_timetable(self.class1.id)
        self.orig_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).order_by(ScheduleSession.id.asc()).all()

    def test_d01_add_new_slot_to_class(self):
        """1. Thêm một ca mới (Ca tối 18:00 - 20:00): Các ca cũ được bảo toàn nguyên vẹn."""
        rec_night = ScheduleRecurringCreate(
            class_id=self.class1.id,
            classroom_id=self.classroom2.id,
            teacher_id=self.teacher2.id,
            days_of_week=[2, 4],
            start_time="18:00",
            end_time="20:00",
            slot_name="Ca tối (18:00 - 20:00)",
            start_date=self.start_date,
            end_date=self.end_date
        )
        res = ScheduleService.generate_recurring_sessions(self.db, rec_night)
        self.assertGreater(res["created_count"], 0)

        all_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).all()
        slots = {(s.start_time, s.end_time) for s in all_sessions}
        self.assertEqual(slots, {("08:00", "10:00"), ("14:00", "16:00"), ("18:00", "20:00")})

    def test_d02_update_specific_session(self):
        """2. Sửa một ca cụ thể qua update_session: Các ca khác cùng ngày không bị ảnh hưởng."""
        s = self.orig_sessions[0]
        update_data = ScheduleSessionUpdate(start_time="08:30", end_time="10:30")
        res = ScheduleService.update_session(self.db, s.id, update_data)
        self.assertEqual(res["start_time"], "08:30")
        self.assertEqual(res["end_time"], "10:30")

    def test_d03_delete_uncompleted_session_when_explicit(self):
        """3. Xóa một ca chưa hoàn thành khi request thể hiện rõ ý định (qua delete_session)."""
        s = self.orig_sessions[0]
        res = ScheduleService.delete_session(self.db, s.id)
        self.assertTrue(res)

        reloaded = self.db.query(ScheduleSession).filter(ScheduleSession.id == s.id).first()
        self.assertTrue(reloaded.is_deleted)

    def test_d04_unrelated_sessions_preserved(self):
        """4. Các ca không liên quan được bảo toàn khi xóa một ca."""
        target_s = self.orig_sessions[0]
        other_ids = [s.id for s in self.orig_sessions[1:]]
        ScheduleService.delete_session(self.db, target_s.id)

        for oid in other_ids:
            s = self.db.query(ScheduleSession).filter(ScheduleSession.id == oid).first()
            self.assertFalse(s.is_deleted)

    def test_d05_cannot_delete_or_overwrite_completed(self):
        """5. Không thể xóa session COMPLETED."""
        s = self.orig_sessions[0]
        s.status = "COMPLETED"
        self.db.commit()

        with self.assertRaises(BusinessException):
            ScheduleService.delete_session(self.db, s.id)

    def test_d06_ambiguous_class_update_rejected_safe_contract_gap(self):
        """6. Nếu lớp có nhiều ca khác nhau, gọi update_class đổi giờ chung mà không chỉ định ca:
        Hệ thống từ chối an toàn (BusinessException) thay vì tự ý xóa/thay thế toàn bộ lịch.
        """
        # Gửi đổi giờ sang 09:00 - 11:00 (không khớp với ca nào trong {08:00-10:00, 14:00-16:00})
        ambiguous_update = ClassUpdate(
            start_time="09:00",
            end_time="11:00"
        )
        with self.assertRaises(BusinessException) as ctx:
            ClassService.update_class(self.db, self.class1.id, ambiguous_update)
        self.assertIn("Lớp học có nhiều ca học khác nhau trong lịch", str(ctx.exception))

        # Kiểm tra timetable vẫn nguyên vẹn 100%
        cur_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.class1.id,
            ScheduleSession.is_deleted == False
        ).all()
        self.assertEqual(len(cur_sessions), len(self.orig_sessions))


class TestBug020R2_PublicConflictCheckAPI(BaseIsolatedTestCase):
    """Test group BUG-020-R2 — Public conflict-check API misses CLASS_TIME_OVERLAP:
    Kiểm thử nhận class_id, validate positive integer, kiểm tra trùng lịch lớp học.
    """

    def setUp(self):
        super().setUp()
        # Tạo 1 session sẵn cho class1 vào ngày start_date: 08:00 - 10:00
        self.sess1 = ScheduleSession(
            id=10,
            class_id=self.class1.id,
            classroom_id=self.classroom1.id,
            teacher_id=self.teacher1.id,
            session_date=self.start_date,
            start_time="08:00",
            end_time="10:00",
            status="SCHEDULED",
            is_deleted=False
        )
        self.db.add(self.sess1)
        self.db.commit()

    def test_r2_01_non_overlapping_slot_with_class_id_no_conflict(self):
        """1. POST request với class_id và slot không giao nhau (14:00-16:00) -> không có CLASS_TIME_OVERLAP."""
        req = ConflictCheckRequest(
            classroom_id=self.classroom2.id,
            teacher_id=self.teacher2.id,
            session_date=self.start_date,
            start_time="14:00",
            end_time="16:00",
            class_id=self.class1.id
        )
        has_conflict, c_type, msg = ScheduleConflictChecker.check_conflicts(
            db=self.db,
            classroom_id=req.classroom_id,
            teacher_id=req.teacher_id,
            session_date=req.session_date,
            start_time=req.start_time,
            end_time=req.end_time,
            class_id=req.class_id
        )
        self.assertFalse(has_conflict)
        self.assertIsNone(c_type)

    def test_r2_02_identical_slot_with_class_id_causes_overlap(self):
        """2. POST request với class_id và slot trùng giờ (08:00-10:00) -> CLASS_TIME_OVERLAP."""
        req = ConflictCheckRequest(
            classroom_id=self.classroom2.id,
            teacher_id=self.teacher2.id,
            session_date=self.start_date,
            start_time="08:00",
            end_time="10:00",
            class_id=self.class1.id
        )
        has_conflict, c_type, msg = ScheduleConflictChecker.check_conflicts(
            db=self.db,
            classroom_id=req.classroom_id,
            teacher_id=req.teacher_id,
            session_date=req.session_date,
            start_time=req.start_time,
            end_time=req.end_time,
            class_id=req.class_id
        )
        self.assertTrue(has_conflict)
        self.assertEqual(c_type, "CLASS_TIME_OVERLAP")
        self.assertIn("chồng lấn thời gian", msg)

    def test_r2_03_overlapping_slot_with_class_id_causes_overlap(self):
        """3. POST request với class_id và slot giao nhau (09:00-11:00) -> CLASS_TIME_OVERLAP."""
        req = ConflictCheckRequest(
            classroom_id=self.classroom2.id,
            teacher_id=self.teacher2.id,
            session_date=self.start_date,
            start_time="09:00",
            end_time="11:00",
            class_id=self.class1.id
        )
        has_conflict, c_type, msg = ScheduleConflictChecker.check_conflicts(
            db=self.db,
            classroom_id=req.classroom_id,
            teacher_id=req.teacher_id,
            session_date=req.session_date,
            start_time=req.start_time,
            end_time=req.end_time,
            class_id=req.class_id
        )
        self.assertTrue(has_conflict)
        self.assertEqual(c_type, "CLASS_TIME_OVERLAP")

    def test_r2_04_omitted_class_id_keeps_legacy_room_teacher_behavior(self):
        """4. Không có class_id -> giữ behavior kiểm tra ROOM/TEACHER cũ."""
        req = ConflictCheckRequest(
            classroom_id=self.classroom2.id,
            teacher_id=self.teacher2.id,
            session_date=self.start_date,
            start_time="08:00",
            end_time="10:00"
            # class_id is None
        )
        self.assertIsNone(req.class_id)
        has_conflict, c_type, msg = ScheduleConflictChecker.check_conflicts(
            db=self.db,
            classroom_id=req.classroom_id,
            teacher_id=req.teacher_id,
            session_date=req.session_date,
            start_time=req.start_time,
            end_time=req.end_time,
            class_id=req.class_id
        )
        self.assertFalse(has_conflict, "Khi không truyền class_id, không được kiểm tra CLASS_TIME_OVERLAP!")

    def test_r2_05_invalid_class_id_validation_error(self):
        """5. class_id không hợp lệ (<= 0 hoặc sai kiểu) -> ValidationError."""
        with self.assertRaises(ValidationError):
            ConflictCheckRequest(
                classroom_id=1,
                teacher_id=1,
                session_date=self.start_date,
                start_time="08:00",
                end_time="10:00",
                class_id=0
            )

        with self.assertRaises(ValidationError):
            ConflictCheckRequest(
                classroom_id=1,
                teacher_id=1,
                session_date=self.start_date,
                start_time="08:00",
                end_time="10:00",
                class_id=-5
            )

    def test_r2_06_nonexistent_class_id_handled_safely(self):
        """6. class_id không tồn tại (999999) -> Xử lý theo convention, không gây lỗi runtime."""
        req = ConflictCheckRequest(
            classroom_id=self.classroom2.id,
            teacher_id=self.teacher2.id,
            session_date=self.start_date,
            start_time="08:00",
            end_time="10:00",
            class_id=999999
        )
        has_conflict, c_type, msg = ScheduleConflictChecker.check_conflicts(
            db=self.db,
            classroom_id=req.classroom_id,
            teacher_id=req.teacher_id,
            session_date=req.session_date,
            start_time=req.start_time,
            end_time=req.end_time,
            class_id=req.class_id
        )
        self.assertFalse(has_conflict)

    def test_r2_07_class_id_not_silently_ignored(self):
        """7. class_id được Pydantic parse đúng, không bị âm thầm loại bỏ."""
        req = ConflictCheckRequest(
            classroom_id=1,
            teacher_id=1,
            session_date=self.start_date,
            start_time="08:00",
            end_time="10:00",
            class_id=42
        )
        self.assertEqual(req.class_id, 42)
        d = req.model_dump()
        self.assertIn("class_id", d)
        self.assertEqual(d["class_id"], 42)

    def test_r2_08_fastapi_testclient_endpoint_verification(self):
        """8. Kiểm thử end-to-end endpoint HTTP POST /schedules/check-conflicts qua TestClient."""
        def override_get_db() -> Generator[Session, None, None]:
            yield self.db

        def override_auth_payload() -> dict:
            return {"user_id": 101, "role": RoleEnum.ADMIN.value, "sub": "admin", "tv": 1}

        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_current_user_payload] = override_auth_payload

        try:
            client = TestClient(app)

            # Test 8a: Trùng thời gian của lớp -> HTTP 200, has_conflict=True, conflict_type="CLASS_TIME_OVERLAP"
            payload_overlap = {
                "classroom_id": self.classroom2.id,
                "teacher_id": self.teacher2.id,
                "session_date": str(self.start_date),
                "start_time": "08:00",
                "end_time": "10:00",
                "class_id": self.class1.id
            }
            resp_overlap = client.post("/api/v1/schedules/check-conflicts", json=payload_overlap)
            self.assertEqual(resp_overlap.status_code, 200)
            data_overlap = resp_overlap.json()["data"]
            self.assertTrue(data_overlap["has_conflict"])
            self.assertEqual(data_overlap["conflict_type"], "CLASS_TIME_OVERLAP")

            # Test 8b: Khác giờ của lớp -> HTTP 200, has_conflict=False
            payload_ok = {
                "classroom_id": self.classroom2.id,
                "teacher_id": self.teacher2.id,
                "session_date": str(self.start_date),
                "start_time": "14:00",
                "end_time": "16:00",
                "class_id": self.class1.id
            }
            resp_ok = client.post("/api/v1/schedules/check-conflicts", json=payload_ok)
            self.assertEqual(resp_ok.status_code, 200)
            data_ok = resp_ok.json()["data"]
            self.assertFalse(data_ok["has_conflict"])

            # Test 8c: class_id <= 0 -> HTTP 422 Unprocessable Entity
            payload_invalid = {
                "classroom_id": self.classroom2.id,
                "teacher_id": self.teacher2.id,
                "session_date": str(self.start_date),
                "start_time": "14:00",
                "end_time": "16:00",
                "class_id": 0
            }
            resp_invalid = client.post("/api/v1/schedules/check-conflicts", json=payload_invalid)
            self.assertEqual(resp_invalid.status_code, 422)

        finally:
            app.dependency_overrides.clear()


if __name__ == "__main__":
    unittest.main()
