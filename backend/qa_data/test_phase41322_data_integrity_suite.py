import os
import sys

# 1. Enforce 100% In-Memory SQLite isolation BEFORE any app module or engine is imported
os.environ["DATABASE_URL"] = "sqlite:///:memory:"

backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

import unittest
from datetime import date, timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base
import app.models  # Register all models for SQLAlchemy relationship mapping
from app.core.config import settings
from app.core.exceptions import BusinessException, NotFoundException
from app.modules.accounts.models import User, RoleEnum
from app.modules.teachers.models import Teacher
from app.modules.courses.models import Course
from app.modules.classes.models import Class
from app.modules.classrooms.models import Classroom
from app.modules.schedules.models import ScheduleSession
from app.modules.grades.models import GradeRecord
from app.modules.classes.schemas import ClassUpdate
from app.modules.classes.service import ClassService
from app.modules.schedules.service import ScheduleService


class BaseDataIntegrityTestCase(unittest.TestCase):
    def setUp(self):
        # Verification of isolation pre-flight
        self.assertIn("sqlite", settings.DATABASE_URL.lower())

        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            echo=False
        )
        self.assertIn(":memory:", str(self.engine.url))

        Base.metadata.create_all(bind=self.engine)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        self.db: Session = self.SessionLocal()

        # Fixed, deterministic test dates (independent of system today)
        self.fixed_opening_date = date(2027, 1, 1)
        self.fixed_start_date = date(2027, 2, 1)
        self.fixed_end_date = date(2027, 4, 30)

        # Minimal test infrastructure
        self.u_teacher1 = User(id=101, username="tc1", email="tc1@test.com", full_name="Teacher One", hashed_password="hash", role=RoleEnum.TEACHER, is_active=True, token_version=1)
        self.u_teacher2 = User(id=102, username="tc2", email="tc2@test.com", full_name="Teacher Two", hashed_password="hash", role=RoleEnum.TEACHER, is_active=True, token_version=1)
        self.db.add_all([self.u_teacher1, self.u_teacher2])
        self.db.flush()

        self.teacher1 = Teacher(id=1, user_id=self.u_teacher1.id, teacher_code="TC01", is_deleted=False)
        self.teacher2 = Teacher(id=2, user_id=self.u_teacher2.id, teacher_code="TC02", is_deleted=False)
        self.classroom1 = Classroom(id=1, room_code="R101", capacity=30, is_deleted=False)
        self.classroom2 = Classroom(id=2, room_code="R102", capacity=35, is_deleted=False)
        self.course = Course(id=1, code="ENG01", title="English Communication", target_level="B2", duration_weeks=12, fee=2000000, is_active=True)
        self.db.add_all([self.teacher1, self.teacher2, self.classroom1, self.classroom2, self.course])
        self.db.flush()

        self.cls = Class(
            id=1,
            class_code="TEST_CLS_01",
            course_id=self.course.id,
            teacher_id=self.teacher1.id,
            max_capacity=25,
            current_enrolled=5,
            opening_date=self.fixed_opening_date,
            start_date=self.fixed_start_date,
            end_date=self.fixed_end_date,
            status="OPEN_FOR_ENROLLMENT",
            is_deleted=False
        )
        self.db.add(self.cls)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()


class TestBug020R3_CancelSessionProtection(BaseDataIntegrityTestCase):
    """BUG-020-R3: Session COMPLETED không bao giờ được hủy hoặc xóa."""

    def test_r3_01_cancel_scheduled_session_success(self):
        """1. Cancel session ở trạng thái SCHEDULED -> Thành công, status chuyển CANCELLED."""
        sess = ScheduleSession(
            class_id=self.cls.id,
            classroom_id=self.classroom1.id,
            teacher_id=self.teacher1.id,
            session_date=self.fixed_start_date,
            start_time="08:00",
            end_time="10:00",
            status="SCHEDULED",
            is_deleted=False
        )
        self.db.add(sess)
        self.db.commit()

        res = ScheduleService.cancel_session(self.db, sess.id)
        self.assertTrue(res)

        reloaded = self.db.query(ScheduleSession).filter(ScheduleSession.id == sess.id).first()
        self.assertEqual(reloaded.status, "CANCELLED")

    def test_r3_02_cancel_in_progress_session_success(self):
        """2. Cancel session ở trạng thái IN_PROGRESS -> Thành công, status chuyển CANCELLED."""
        sess = ScheduleSession(
            class_id=self.cls.id,
            classroom_id=self.classroom1.id,
            teacher_id=self.teacher1.id,
            session_date=self.fixed_start_date,
            start_time="08:00",
            end_time="10:00",
            status="IN_PROGRESS",
            is_deleted=False
        )
        self.db.add(sess)
        self.db.commit()

        res = ScheduleService.cancel_session(self.db, sess.id)
        self.assertTrue(res)

        reloaded = self.db.query(ScheduleSession).filter(ScheduleSession.id == sess.id).first()
        self.assertEqual(reloaded.status, "CANCELLED")

    def test_r3_03_cancel_completed_session_rejected(self):
        """3. Cancel session ở trạng thái COMPLETED -> Bị từ chối bằng BusinessException, status giữ nguyên COMPLETED."""
        sess = ScheduleSession(
            class_id=self.cls.id,
            classroom_id=self.classroom1.id,
            teacher_id=self.teacher1.id,
            session_date=self.fixed_start_date,
            start_time="08:00",
            end_time="10:00",
            status="COMPLETED",
            is_deleted=False
        )
        self.db.add(sess)
        self.db.commit()

        with self.assertRaises(BusinessException) as ctx:
            ScheduleService.cancel_session(self.db, sess.id)
        self.assertIn("Không thể hủy buổi học đã hoàn thành", str(ctx.exception))

        reloaded = self.db.query(ScheduleSession).filter(ScheduleSession.id == sess.id).first()
        self.assertEqual(reloaded.status, "COMPLETED")
        self.assertFalse(reloaded.is_deleted)

    def test_r3_04_cancel_completed_session_with_grade_rejected(self):
        """4. Cancel session COMPLETED có dữ liệu điểm chuyên cần (attendance_score) liên quan:
        Bị từ chối bằng BusinessException, điểm số và session giữ nguyên vẹn.
        """
        sess = ScheduleSession(
            class_id=self.cls.id,
            classroom_id=self.classroom1.id,
            teacher_id=self.teacher1.id,
            session_date=self.fixed_start_date,
            start_time="08:00",
            end_time="10:00",
            status="COMPLETED",
            is_deleted=False
        )
        self.db.add(sess)
        self.db.flush()

        grade = GradeRecord(
            student_id=201,
            class_id=self.cls.id,
            attendance_score=9.5,
            midterm_score=8.0,
            final_score=8.5,
            total_score=8.55,
            is_confirmed=False
        )
        self.db.add(grade)
        self.db.commit()

        with self.assertRaises(BusinessException):
            ScheduleService.cancel_session(self.db, sess.id)

        # Kiểm tra database state
        reloaded_sess = self.db.query(ScheduleSession).filter(ScheduleSession.id == sess.id).first()
        self.assertEqual(reloaded_sess.status, "COMPLETED")

        reloaded_grade = self.db.query(GradeRecord).filter(GradeRecord.id == grade.id).first()
        self.assertEqual(reloaded_grade.attendance_score, 9.5)

    def test_r3_05_cancel_already_cancelled_session(self):
        """5. Cancel session đã CANCELLED -> Idempotent, thành công."""
        sess = ScheduleSession(
            class_id=self.cls.id,
            classroom_id=self.classroom1.id,
            teacher_id=self.teacher1.id,
            session_date=self.fixed_start_date,
            start_time="08:00",
            end_time="10:00",
            status="CANCELLED",
            is_deleted=False
        )
        self.db.add(sess)
        self.db.commit()

        res = ScheduleService.cancel_session(self.db, sess.id)
        self.assertTrue(res)

        reloaded = self.db.query(ScheduleSession).filter(ScheduleSession.id == sess.id).first()
        self.assertEqual(reloaded.status, "CANCELLED")

    def test_r3_06_delete_completed_session_rejected(self):
        """6. Delete session COMPLETED -> Vẫn bị từ chối bằng BusinessException."""
        sess = ScheduleSession(
            class_id=self.cls.id,
            classroom_id=self.classroom1.id,
            teacher_id=self.teacher1.id,
            session_date=self.fixed_start_date,
            start_time="08:00",
            end_time="10:00",
            status="COMPLETED",
            is_deleted=False
        )
        self.db.add(sess)
        self.db.commit()

        with self.assertRaises(BusinessException) as ctx:
            ScheduleService.delete_session(self.db, sess.id)
        self.assertIn("Không thể xóa buổi học đã hoàn thành", str(ctx.exception))

        reloaded = self.db.query(ScheduleSession).filter(ScheduleSession.id == sess.id).first()
        self.assertFalse(reloaded.is_deleted)
        self.assertEqual(reloaded.status, "COMPLETED")

    def test_r3_07_cancel_nonexistent_session_raises_404(self):
        """7. Cancel session không tồn tại -> Raise NotFoundException."""
        with self.assertRaises(NotFoundException):
            ScheduleService.cancel_session(self.db, 999999)


class TestBug020R4_StartDateChangePruning(BaseDataIntegrityTestCase):
    """BUG-020-R4: Thay đổi start_date sang ngày muộn hơn phải dọn dẹp các buổi stale chưa học,
    nhưng bảo toàn tuyệt đối các buổi COMPLETED và dữ liệu lịch sử.
    """

    def setUp(self):
        super().setUp()
        # Tạo 4 sessions:
        # Session 1: 2027-02-01 (Ngày bắt đầu cũ) - SCHEDULED
        # Session 2: 2027-02-08 - COMPLETED (Buổi học đã diễn ra)
        # Session 3: 2027-02-15 - SCHEDULED
        # Session 4: 2027-02-22 (Ngày bắt đầu mới dự kiến) - SCHEDULED
        self.s1 = ScheduleSession(id=1, class_id=self.cls.id, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id, session_date=date(2027, 2, 1), start_time="08:00", end_time="10:00", status="SCHEDULED", is_deleted=False)
        self.s2 = ScheduleSession(id=2, class_id=self.cls.id, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id, session_date=date(2027, 2, 8), start_time="08:00", end_time="10:00", status="COMPLETED", is_deleted=False)
        self.s3 = ScheduleSession(id=3, class_id=self.cls.id, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id, session_date=date(2027, 2, 15), start_time="08:00", end_time="10:00", status="SCHEDULED", is_deleted=False)
        self.s4 = ScheduleSession(id=4, class_id=self.cls.id, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id, session_date=date(2027, 2, 22), start_time="08:00", end_time="10:00", status="SCHEDULED", is_deleted=False)
        self.db.add_all([self.s1, self.s2, self.s3, self.s4])
        self.db.commit()

    # -------------------------------------------------------------------------
    # Group A — Start date update & capture order
    # -------------------------------------------------------------------------
    def test_r4_a01_start_date_later_prunes_stale_scheduled_sessions(self):
        """A1. Đổi start_date từ 2027-02-01 sang 2027-02-22:
        - Các buổi SCHEDULED trước ngày mới (s1, s3) bị soft-deleted (is_deleted=True).
        - Buổi từ ngày mới trở đi (s4) được giữ nguyên (is_deleted=False).
        """
        new_start = date(2027, 2, 22)
        update_data = ClassUpdate(start_date=new_start)
        ClassService.update_class(self.db, self.cls.id, update_data)

        # Reload sessions
        r1 = self.db.query(ScheduleSession).filter(ScheduleSession.id == self.s1.id).first()
        r3 = self.db.query(ScheduleSession).filter(ScheduleSession.id == self.s3.id).first()
        r4 = self.db.query(ScheduleSession).filter(ScheduleSession.id == self.s4.id).first()

        self.assertTrue(r1.is_deleted, "s1 trước start_date mới phải bị soft-deleted")
        self.assertTrue(r3.is_deleted, "s3 trước start_date mới phải bị soft-deleted")
        self.assertFalse(r4.is_deleted, "s4 vào start_date mới phải được giữ nguyên")

    def test_r4_a02_capture_order_verified_old_start_date_before_mutation(self):
        """A2. Xác minh old_start_date được lấy trước khi mutation:
        Nếu không lấy trước mutation, old_start_date == new_start_date và pruning bị skip.
        Test này chứng minh pruning branch thực sự được kích hoạt.
        """
        initial_cls_start = self.cls.start_date
        self.assertEqual(initial_cls_start, date(2027, 2, 1))

        new_start = date(2027, 2, 16)
        update_data = ClassUpdate(start_date=new_start)
        ClassService.update_class(self.db, self.cls.id, update_data)

        # s1 (02-01) và s3 (02-15) đều < 02-16
        r1 = self.db.query(ScheduleSession).filter(ScheduleSession.id == self.s1.id).first()
        r3 = self.db.query(ScheduleSession).filter(ScheduleSession.id == self.s3.id).first()
        self.assertTrue(r1.is_deleted)
        self.assertTrue(r3.is_deleted)

    def test_r4_a03_no_duplicates_generated_after_update(self):
        """A3. Không sinh session trùng sau khi update start_date."""
        new_start = date(2027, 2, 22)
        update_data = ClassUpdate(start_date=new_start)
        ClassService.update_class(self.db, self.cls.id, update_data)

        active_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.cls.id,
            ScheduleSession.is_deleted == False
        ).all()
        keys = [(s.session_date, s.start_time, s.end_time) for s in active_sessions]
        self.assertEqual(len(keys), len(set(keys)))

    # -------------------------------------------------------------------------
    # Group B — COMPLETED session preservation
    # -------------------------------------------------------------------------
    def test_r4_b01_completed_session_before_new_start_preserved(self):
        """B1. Session s2 (COMPLETED vào ngày 2027-02-08) nằm trước start_date mới (2027-02-22)
        phải được bảo toàn 100%, KHÔNG bị soft-delete.
        """
        new_start = date(2027, 2, 22)
        update_data = ClassUpdate(start_date=new_start)
        ClassService.update_class(self.db, self.cls.id, update_data)

        r2 = self.db.query(ScheduleSession).filter(ScheduleSession.id == self.s2.id).first()
        self.assertFalse(r2.is_deleted, "Buổi COMPLETED không được bị xóa dù trước start_date mới!")
        self.assertEqual(r2.status, "COMPLETED")
        self.assertEqual(r2.id, self.s2.id)

    def test_r4_b02_completed_session_retains_teacher_and_room(self):
        """B2. Session COMPLETED giữ nguyên giáo viên và phòng học ban đầu."""
        new_start = date(2027, 2, 22)
        update_data = ClassUpdate(start_date=new_start, teacher_id=self.teacher2.id, classroom_id=self.classroom2.id)
        ClassService.update_class(self.db, self.cls.id, update_data)

        r2 = self.db.query(ScheduleSession).filter(ScheduleSession.id == self.s2.id).first()
        self.assertEqual(r2.teacher_id, self.teacher1.id, "COMPLETED session phải giữ nguyên giáo viên lịch sử!")
        self.assertEqual(r2.classroom_id, self.classroom1.id, "COMPLETED session phải giữ nguyên phòng học lịch sử!")

    # -------------------------------------------------------------------------
    # Group C — Related data protection (Grades / Attendance)
    # -------------------------------------------------------------------------
    def test_r4_c01_grades_and_attendance_preserved_on_start_date_change(self):
        """C1. Bản ghi điểm số và chuyên cần không bị cascade delete hoặc thay đổi khi dọn dẹp lịch."""
        grade = GradeRecord(
            student_id=201,
            class_id=self.cls.id,
            attendance_score=10.0,
            midterm_score=9.0,
            final_score=9.0,
            total_score=9.2,
            is_confirmed=False
        )
        self.db.add(grade)
        self.db.commit()

        new_start = date(2027, 2, 22)
        update_data = ClassUpdate(start_date=new_start)
        ClassService.update_class(self.db, self.cls.id, update_data)

        # GradeRecord vẫn tồn tại nguyên vẹn
        reloaded_grade = self.db.query(GradeRecord).filter(GradeRecord.class_id == self.cls.id).first()
        self.assertIsNotNone(reloaded_grade)
        self.assertEqual(reloaded_grade.attendance_score, 10.0)

    # -------------------------------------------------------------------------
    # Group D — No-op and backward compatibility
    # -------------------------------------------------------------------------
    def test_r4_d01_no_start_date_in_update_does_not_prune(self):
        """D1. Không gửi start_date trong ClassUpdate -> Không thực hiện pruning."""
        update_data = ClassUpdate(max_capacity=30)
        ClassService.update_class(self.db, self.cls.id, update_data)

        # Không session nào bị xóa
        active_count = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.cls.id,
            ScheduleSession.is_deleted == False
        ).count()
        self.assertEqual(active_count, 4)

    def test_r4_d02_same_start_date_in_update_does_not_prune(self):
        """D2. Gửi lại start_date y hệt ngày cũ -> Không pruning."""
        update_data = ClassUpdate(start_date=self.fixed_start_date)
        ClassService.update_class(self.db, self.cls.id, update_data)

        active_count = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == self.cls.id,
            ScheduleSession.is_deleted == False
        ).count()
        self.assertEqual(active_count, 4)

    def test_r4_d03_metadata_update_preserves_all_sessions(self):
        """D3. Chỉ sửa metadata (opening_date, max_capacity, status) -> Giữ nguyên 100% session IDs."""
        orig_ids = {s.id for s in [self.s1, self.s2, self.s3, self.s4]}
        update_data = ClassUpdate(max_capacity=40, status="PLANNING")
        ClassService.update_class(self.db, self.cls.id, update_data)

        cur_ids = {s.id for s in self.db.query(ScheduleSession).filter(ScheduleSession.class_id == self.cls.id, ScheduleSession.is_deleted == False).all()}
        self.assertEqual(cur_ids, orig_ids)

    def test_r4_d04_multi_session_per_day_preserved_on_pruning(self):
        """D4. Lớp có nhiều ca/ngày: Khi dọn dẹp các ngày cũ, cả ca sáng và ca chiều của ngày mới vẫn được bảo toàn."""
        # Thêm ca chiều vào ngày s4 (2027-02-22)
        s4_afternoon = ScheduleSession(
            id=5,
            class_id=self.cls.id,
            classroom_id=self.classroom1.id,
            teacher_id=self.teacher1.id,
            session_date=date(2027, 2, 22),
            start_time="14:00",
            end_time="16:00",
            status="SCHEDULED",
            is_deleted=False
        )
        self.db.add(s4_afternoon)
        self.db.commit()

        new_start = date(2027, 2, 22)
        update_data = ClassUpdate(start_date=new_start)
        ClassService.update_class(self.db, self.cls.id, update_data)

        # Cả s4 (sáng) và s4_afternoon (chiều) của ngày 2027-02-22 đều còn nguyên
        r4_m = self.db.query(ScheduleSession).filter(ScheduleSession.id == self.s4.id).first()
        r4_a = self.db.query(ScheduleSession).filter(ScheduleSession.id == 5).first()
        self.assertFalse(r4_m.is_deleted)
        self.assertFalse(r4_a.is_deleted)
        self.assertEqual(r4_m.start_time, "08:00")
        self.assertEqual(r4_a.start_time, "14:00")


if __name__ == "__main__":
    unittest.main()
