"""
TEST SUITE: PHASE 4.1.3 - TARGETED BUSINESS INTEGRITY FIX
Phạm vi kiểm thử:
1. BUG-005: Transfer Rejection Fix & ImportError Prevention (12 test cases)
2. BUG-020: Multiple Sessions per Day & Sync Integrity:
   - Group A: Multiple sessions per day & conflict validation (8 test cases)
   - Group B: Re-sync idempotency & preservation (7 test cases)
   - Group C: Date boundaries 01/11/2026 - 24/01/2027 (1 test case)
   - Group D: State isolation between same-day sessions (1 test case)
   - Group E: API Schedule listing returns all sessions (1 test case)

Môi trường: Hoàn toàn cô lập (In-Memory SQLite), không kết nối DB thật, không đọc PII.
"""

import sys
import unittest
from datetime import date, timedelta
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Ensure backend modules can be imported
sys.path.insert(0, "backend")

from app.core.database import Base
from app.core.permissions import RoleEnum
from app.core.exceptions import BusinessException, NotFoundException
from app.modules.accounts.models import User
from app.modules.teachers.models import Teacher
from app.modules.students.models import Student
from app.modules.courses.models import Course
from app.modules.classes.models import Class, ClassStudent
from app.modules.classrooms.models import Classroom
from app.modules.schedules.models import ScheduleSession
from app.modules.enrollments.models import EnrollmentRequest
from app.modules.grades.models import GradeRecord
from app.modules.progression_parent.models import ParentStudent, CourseProgression

from app.modules.classes.service import ClassService
from app.modules.classes.schemas import (
    ClassCreate,
    ClassUpdate,
    ClassTransferRejectRequest,
    TransferRejectRequest
)
from app.modules.enrollments.service import EnrollmentService
from app.modules.enrollments.schemas import (
    EnrollmentRejectRequest,
    EnrollmentCreateRequest
)
from app.modules.schedules.service import ScheduleService
from app.modules.schedules.conflict_checker import ScheduleConflictChecker
from app.modules.schedules.schemas import (
    ScheduleSessionCreate,
    ScheduleRecurringCreate,
    ScheduleSessionUpdate
)


def create_isolated_db_session():
    """Tạo isolated SQLite in-memory database với StaticPool cho phép chia sẻ session."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return Session()


class TestPhase413BusinessIntegrity(unittest.TestCase):
    def setUp(self):
        self.db = create_isolated_db_session()

        # Seed baseline entities
        # 1. Admin/Staff User
        self.admin_user = User(
            id=1,
            username="admin_test",
            email="admin_test@example.com",
            hashed_password="hash",
            full_name="Admin QA",
            role=RoleEnum.ADMIN,
            is_active=True
        )
        self.db.add(self.admin_user)

        # 2. Teachers
        self.teacher_user1 = User(
            id=2,
            username="teacher1_test",
            email="teacher1_test@example.com",
            hashed_password="hash",
            full_name="Teacher 1 QA",
            role=RoleEnum.TEACHER,
            is_active=True
        )
        self.teacher_user2 = User(
            id=3,
            username="teacher2_test",
            email="teacher2_test@example.com",
            hashed_password="hash",
            full_name="Teacher 2 QA",
            role=RoleEnum.TEACHER,
            is_active=True
        )
        self.db.add_all([self.teacher_user1, self.teacher_user2])
        self.db.flush()

        self.teacher1 = Teacher(
            id=1,
            user_id=self.teacher_user1.id,
            teacher_code="GV_QA01",
            specialty="IELTS",
            status="ACTIVE"
        )
        self.teacher2 = Teacher(
            id=2,
            user_id=self.teacher_user2.id,
            teacher_code="GV_QA02",
            specialty="TOEIC",
            status="ACTIVE"
        )
        self.db.add_all([self.teacher1, self.teacher2])

        # 3. Students
        self.student_user1 = User(
            id=4,
            username="student1_test",
            email="student1_test@example.com",
            hashed_password="hash",
            full_name="Student 1 QA",
            role=RoleEnum.STUDENT,
            is_active=True
        )
        self.db.add(self.student_user1)
        self.db.flush()

        self.student1 = Student(
            id=1,
            user_id=self.student_user1.id,
            student_code="HV_QA01",
            status="ACTIVE"
        )
        self.db.add(self.student1)

        # 4. Course
        self.course = Course(
            id=1,
            code="ENG_B1",
            title="English Intermediate B1",
            target_level="B1",
            duration_weeks=12,
            is_active=True
        )
        self.db.add(self.course)

        # 5. Classrooms
        self.classroom1 = Classroom(
            id=1,
            room_code="P101",
            building="Tòa A",
            capacity=30,
            status="AVAILABLE"
        )
        self.classroom2 = Classroom(
            id=2,
            room_code="P102",
            building="Tòa B",
            capacity=30,
            status="AVAILABLE"
        )
        self.db.add_all([self.classroom1, self.classroom2])

        # 6. Default Class (id=1)
        self.class1 = Class(
            id=1,
            class_code="CLS_DEFAULT",
            course_id=self.course.id,
            teacher_id=self.teacher1.id,
            max_capacity=25,
            status="OPEN_FOR_ENROLLMENT"
        )
        self.db.add(self.class1)

        self.db.commit()

    def tearDown(self):
        self.db.close()

    # =========================================================================
    # SECTION 4: BUG-005 TRANSFER REJECTION REGRESSION TESTS (12 TESTS)
    # =========================================================================

    def test_bug005_01_reject_transfer_valid(self):
        """1. Reject transfer hợp lệ qua EnrollmentService.reject_request."""
        source_cls = Class(
            id=10, class_code="CLS_SRC_R01", course_id=self.course.id,
            teacher_id=self.teacher1.id, max_capacity=20, current_enrolled=1, status="OPEN_FOR_ENROLLMENT"
        )
        target_cls = Class(
            id=11, class_code="CLS_TGT_R01", course_id=self.course.id,
            teacher_id=self.teacher2.id, max_capacity=20, current_enrolled=0, status="OPEN_FOR_ENROLLMENT"
        )
        self.db.add_all([source_cls, target_cls])
        self.db.flush()

        cs_source = ClassStudent(class_id=source_cls.id, student_id=self.student1.id, status="ENROLLED")
        self.db.add(cs_source)

        req = EnrollmentRequest(
            id=201, student_id=self.student1.id, class_id=target_cls.id, status="PENDING",
            note=f"[TRANSFER_REQUEST:source_id={source_cls.id}] Ly do chuyen lop"
        )
        self.db.add(req)
        self.db.commit()

        reject_data = EnrollmentRejectRequest(rejection_reason="Lớp đích không phù hợp lộ trình")
        res = EnrollmentService.reject_request(self.db, req.id, self.admin_user.id, reject_data)
        self.assertIsNotNone(res)

        self.db.refresh(req)
        self.assertEqual(req.status, "REJECTED")
        self.assertEqual(req.rejection_reason, "Lớp đích không phù hợp lộ trình")
        self.assertEqual(req.reviewed_by, self.admin_user.id)

    def test_bug005_02_reject_transfer_missing_reason(self):
        """2. Reject transfer thiếu reason (hoặc chỉ có khoảng trắng) bị chặn."""
        req = EnrollmentRequest(
            id=202, student_id=self.student1.id, class_id=1, status="PENDING",
            note="[TRANSFER_REQUEST:source_id=10] Ly do chuyen"
        )
        self.db.add(req)
        self.db.commit()

        reject_data = EnrollmentRejectRequest(rejection_reason="   ")
        with self.assertRaises(BusinessException) as ctx:
            EnrollmentService.reject_request(self.db, req.id, self.admin_user.id, reject_data)
        self.assertIn("lý do từ chối", str(ctx.exception))

    def test_bug005_03_reject_request_not_found(self):
        """3. Reject request không tồn tại ném NotFoundException."""
        reject_data = EnrollmentRejectRequest(rejection_reason="Ly do")
        with self.assertRaises(NotFoundException):
            EnrollmentService.reject_request(self.db, 99999, self.admin_user.id, reject_data)

    def test_bug005_04_reject_request_already_approved(self):
        """4. Reject request đã APPROVED bị chặn."""
        req = EnrollmentRequest(
            id=204, student_id=self.student1.id, class_id=1, status="APPROVED",
            note="[TRANSFER_REQUEST:source_id=10] Da duyet"
        )
        self.db.add(req)
        self.db.commit()

        reject_data = EnrollmentRejectRequest(rejection_reason="Muon tu choi lai")
        with self.assertRaises(BusinessException) as ctx:
            EnrollmentService.reject_request(self.db, req.id, self.admin_user.id, reject_data)
        self.assertIn("Không thể từ chối", str(ctx.exception))

    def test_bug005_05_reject_request_already_rejected(self):
        """5. Reject request đã REJECTED bị chặn."""
        req = EnrollmentRequest(
            id=205, student_id=self.student1.id, class_id=1, status="REJECTED",
            note="[TRANSFER_REQUEST:source_id=10] Da tu choi",
            rejection_reason="Ly do cu"
        )
        self.db.add(req)
        self.db.commit()

        reject_data = EnrollmentRejectRequest(rejection_reason="Tu choi lan 2")
        with self.assertRaises(BusinessException) as ctx:
            EnrollmentService.reject_request(self.db, req.id, self.admin_user.id, reject_data)
        self.assertIn("Không thể từ chối", str(ctx.exception))

    def test_bug005_06_reject_twice(self):
        """6. Reject hai lần liên tiếp: lần đầu thành công, lần hai bị chặn."""
        req = EnrollmentRequest(
            id=206, student_id=self.student1.id, class_id=1, status="PENDING",
            note="[TRANSFER_REQUEST:source_id=10] Yeu cau chuyen lop"
        )
        self.db.add(req)
        self.db.commit()

        reject_data = EnrollmentRejectRequest(rejection_reason="Tu choi hop le")
        res1 = EnrollmentService.reject_request(self.db, req.id, self.admin_user.id, reject_data)
        self.assertIsNotNone(res1)

        with self.assertRaises(BusinessException):
            EnrollmentService.reject_request(self.db, req.id, self.admin_user.id, reject_data)

    def test_bug005_07_reject_regular_enrollment(self):
        """7. Reject enrollment thông thường (không có tag TRANSFER_REQUEST) hoạt động chính xác."""
        req = EnrollmentRequest(
            id=207, student_id=self.student1.id, class_id=1, status="PENDING",
            note="Đăng ký học thông thường"
        )
        self.db.add(req)
        self.db.commit()

        reject_data = EnrollmentRejectRequest(rejection_reason="Học viên chưa đóng học phí")
        res = EnrollmentService.reject_request(self.db, req.id, self.admin_user.id, reject_data)
        self.assertIsNotNone(res)

        self.db.refresh(req)
        self.assertEqual(req.status, "REJECTED")
        self.assertEqual(req.rejection_reason, "Học viên chưa đóng học phí")

    def test_bug005_08_import_module_no_importerror(self):
        """8. Import TransferRejectRequest từ app.modules.classes.schemas không phát sinh ImportError."""
        try:
            from app.modules.classes.schemas import TransferRejectRequest, ClassTransferRejectRequest
            self.assertEqual(TransferRejectRequest, ClassTransferRejectRequest)
        except ImportError as e:
            self.fail(f"ImportError raised: {e}")

    def test_bug005_09_exception_during_reject_no_partial_state(self):
        """9. Exception trong quá trình reject không để lại partial state (rollback)."""
        req = EnrollmentRequest(
            id=209, student_id=self.student1.id, class_id=1, status="PENDING",
            note="[TRANSFER_REQUEST:source_id=10] Yeu cau"
        )
        self.db.add(req)
        self.db.commit()

        # Gửi reason rỗng gây lỗi
        with self.assertRaises(BusinessException):
            EnrollmentService.reject_request(self.db, req.id, self.admin_user.id, EnrollmentRejectRequest(rejection_reason=""))

        self.db.refresh(req)
        self.assertEqual(req.status, "PENDING")
        self.assertIsNone(req.rejection_reason)

    def test_bug005_10_roster_integrity_on_rejection(self):
        """10. Khi reject chuyển lớp, học viên vẫn ở lớp nguồn và không có trong lớp đích."""
        src_cls = Class(id=20, class_code="CLS_S_10", course_id=1, max_capacity=20, current_enrolled=1)
        tgt_cls = Class(id=21, class_code="CLS_T_10", course_id=1, max_capacity=20, current_enrolled=0)
        self.db.add_all([src_cls, tgt_cls])
        self.db.flush()

        cs_src = ClassStudent(class_id=src_cls.id, student_id=self.student1.id, status="ENROLLED")
        self.db.add(cs_src)

        req = EnrollmentRequest(
            id=210, student_id=self.student1.id, class_id=tgt_cls.id, status="PENDING",
            note=f"[TRANSFER_REQUEST:source_id={src_cls.id}] Chuyen lop"
        )
        self.db.add(req)
        self.db.commit()

        EnrollmentService.reject_request(self.db, req.id, self.admin_user.id, EnrollmentRejectRequest(rejection_reason="Từ chối"))

        self.db.refresh(cs_src)
        self.assertEqual(cs_src.status, "ENROLLED")

        cs_tgt = self.db.query(ClassStudent).filter(
            ClassStudent.class_id == tgt_cls.id, ClassStudent.student_id == self.student1.id
        ).first()
        self.assertIsNone(cs_tgt)

    def test_bug005_11_capacity_integrity_on_rejection(self):
        """11. Sĩ số lớp nguồn và lớp đích không đổi khi reject chuyển lớp."""
        src_cls = Class(id=22, class_code="CLS_S_11", course_id=1, max_capacity=20, current_enrolled=5)
        tgt_cls = Class(id=23, class_code="CLS_T_11", course_id=1, max_capacity=20, current_enrolled=10)
        self.db.add_all([src_cls, tgt_cls])
        self.db.flush()

        req = EnrollmentRequest(
            id=211, student_id=self.student1.id, class_id=tgt_cls.id, status="PENDING",
            note=f"[TRANSFER_REQUEST:source_id={src_cls.id}] Chuyen lop"
        )
        self.db.add(req)
        self.db.commit()

        EnrollmentService.reject_request(self.db, req.id, self.admin_user.id, EnrollmentRejectRequest(rejection_reason="Tu choi"))

        self.db.refresh(src_cls)
        self.db.refresh(tgt_cls)
        self.assertEqual(src_cls.current_enrolled, 5)
        self.assertEqual(tgt_cls.current_enrolled, 10)

    def test_bug005_12_request_status_after_rejection(self):
        """12. Kiểm tra chi tiết request status, reviewer, reviewer_at sau thao tác reject."""
        req = EnrollmentRequest(
            id=212, student_id=self.student1.id, class_id=1, status="PENDING",
            note="[TRANSFER_REQUEST:source_id=10] Yeu cau"
        )
        self.db.add(req)
        self.db.commit()

        EnrollmentService.reject_request(self.db, req.id, self.admin_user.id, EnrollmentRejectRequest(rejection_reason="Ly do xac thuc"))
        self.db.refresh(req)
        self.assertEqual(req.status, "REJECTED")
        self.assertEqual(req.rejection_reason, "Ly do xac thuc")
        self.assertEqual(req.reviewed_by, self.admin_user.id)
        self.assertIsNotNone(req.reviewed_at)

    # =========================================================================
    # SECTION 5: BUG-020 MULTIPLE SESSIONS PER DAY REGRESSION TESTS
    # =========================================================================

    # -------------------------------------------------------------------------
    # Test group A — Multiple sessions per day & Conflict Validation
    # -------------------------------------------------------------------------

    def test_bug020_a01_single_session_per_day(self):
        """A1. Một ngày có một session hoạt động bình thường."""
        t_date = date.today() + timedelta(days=2)
        sess = ScheduleService.create_session(self.db, ScheduleSessionCreate(
            class_id=1, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="08:00", end_time="10:00"
        ))
        self.assertIsNotNone(sess)
        self.assertEqual(sess["session_date"], t_date)
        self.assertEqual(sess["start_time"], "08:00")

    def test_bug020_a02_two_sessions_per_day(self):
        """A2. Một ngày có hai session khác giờ (08:00-10:00 và 14:00-16:00). Cả 2 cùng tồn tại độc lập."""
        t_date = date.today() + timedelta(days=3)
        # Tạo session 1 buổi sáng
        s1 = ScheduleService.create_session(self.db, ScheduleSessionCreate(
            class_id=1, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="08:00", end_time="10:00", slot_name="Ca Sáng"
        ))
        # Tạo session 2 buổi chiều (cùng lớp, cùng ngày, khác giờ)
        s2 = ScheduleService.create_session(self.db, ScheduleSessionCreate(
            class_id=1, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="14:00", end_time="16:00", slot_name="Ca Chiều"
        ))
        self.assertIsNotNone(s1)
        self.assertIsNotNone(s2)
        self.assertNotEqual(s1["id"], s2["id"])

        sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == 1,
            ScheduleSession.session_date == t_date,
            ScheduleSession.is_deleted == False
        ).all()
        self.assertEqual(len(sessions), 2)
        times = {(s.start_time, s.end_time) for s in sessions}
        self.assertEqual(times, {("08:00", "10:00"), ("14:00", "16:00")})

    def test_bug020_a03_three_sessions_per_day(self):
        """A3. Một ngày có ba session khác giờ (Sáng, Chiều, Tối). Cả 3 tồn tại độc lập."""
        t_date = date.today() + timedelta(days=4)
        for st, et in [("08:00", "10:00"), ("14:00", "16:00"), ("18:00", "20:00")]:
            ScheduleService.create_session(self.db, ScheduleSessionCreate(
                class_id=1, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
                session_date=t_date, start_time=st, end_time=et
            ))

        sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == 1, ScheduleSession.session_date == t_date, ScheduleSession.is_deleted == False
        ).all()
        self.assertEqual(len(sessions), 3)

    def test_bug020_a04_duplicate_same_time_same_day(self):
        """A4. Hai session có cùng giờ và cùng ngày bị chặn do xung đột/trùng lặp."""
        t_date = date.today() + timedelta(days=5)
        ScheduleService.create_session(self.db, ScheduleSessionCreate(
            class_id=1, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="08:00", end_time="10:00"
        ))

        # Cố tình tạo buổi thứ 2 cùng giờ 08:00 - 10:00
        with self.assertRaises(BusinessException) as ctx:
            ScheduleService.create_session(self.db, ScheduleSessionCreate(
                class_id=1, classroom_id=self.classroom2.id, teacher_id=self.teacher2.id,
                session_date=t_date, start_time="08:00", end_time="10:00"
            ))
        self.assertIn("Xung đột", str(ctx.exception))

    def test_bug020_a05_overlapping_sessions_rejected(self):
        """A5. Hai session chồng lấn thời gian (08:00-10:00 và 09:00-11:00) bị chặn."""
        t_date = date.today() + timedelta(days=6)
        ScheduleService.create_session(self.db, ScheduleSessionCreate(
            class_id=1, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="08:00", end_time="10:00"
        ))

        with self.assertRaises(BusinessException) as ctx:
            ScheduleService.create_session(self.db, ScheduleSessionCreate(
                class_id=1, classroom_id=self.classroom2.id, teacher_id=self.teacher2.id,
                session_date=t_date, start_time="09:00", end_time="11:00"
            ))
        self.assertIn("chồng lấn", str(ctx.exception))

    def test_bug020_a06_different_rooms_different_hours(self):
        """A6. Hai session khác phòng, khác giờ trong cùng một ngày được chấp nhận."""
        t_date = date.today() + timedelta(days=7)
        s1 = ScheduleService.create_session(self.db, ScheduleSessionCreate(
            class_id=1, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="08:00", end_time="10:00"
        ))
        s2 = ScheduleService.create_session(self.db, ScheduleSessionCreate(
            class_id=1, classroom_id=self.classroom2.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="10:30", end_time="12:30"
        ))
        self.assertIsNotNone(s1)
        self.assertIsNotNone(s2)

    def test_bug020_a07_same_teacher_different_hours(self):
        """A7. Hai session cùng giáo viên nhưng không chồng lấn giờ được chấp nhận."""
        t_date = date.today() + timedelta(days=8)
        s1 = ScheduleService.create_session(self.db, ScheduleSessionCreate(
            class_id=1, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="08:00", end_time="10:00"
        ))
        s2 = ScheduleService.create_session(self.db, ScheduleSessionCreate(
            class_id=1, classroom_id=self.classroom2.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="14:00", end_time="16:00"
        ))
        self.assertEqual(s1["teacher_id"], s2["teacher_id"])

    def test_bug020_a08_same_teacher_overlapping_hours_rejected(self):
        """A8. Hai session cùng giáo viên và chồng lấn giờ (khác lớp) bị chặn do xung đột giảng viên."""
        # Tạo thêm lớp thứ 2
        cls2 = Class(id=2, class_code="CLS_02", course_id=1, max_capacity=20)
        self.db.add(cls2)
        self.db.commit()

        t_date = date.today() + timedelta(days=9)
        ScheduleService.create_session(self.db, ScheduleSessionCreate(
            class_id=1, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="08:00", end_time="10:00"
        ))

        with self.assertRaises(BusinessException) as ctx:
            ScheduleService.create_session(self.db, ScheduleSessionCreate(
                class_id=2, classroom_id=self.classroom2.id, teacher_id=self.teacher1.id,
                session_date=t_date, start_time="09:00", end_time="11:00"
            ))
        self.assertIn("Xung đột giáo viên", str(ctx.exception))

    # -------------------------------------------------------------------------
    # Test group B — Re-sync Idempotency & Preservation
    # -------------------------------------------------------------------------

    def test_bug020_b01_resync_two_sessions_same_day(self):
        """B1. Re-sync hai session cùng ngày bảo toàn cả hai, không duplicate, không ghi đè."""
        start_d = date.today()
        end_d = start_d + timedelta(days=7)

        cls = Class(id=30, class_code="CLS_RESYNC_2", course_id=1, start_date=start_d, end_date=end_d)
        self.db.add(cls)
        self.db.commit()

        # Tạo ca 1: Thứ 2 (0) sáng 08:00-10:00
        ScheduleService.sync_class_schedule(
            self.db, cls.id, days_of_week=[0], start_time="08:00", end_time="10:00",
            classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            start_date=start_d, end_date=end_d
        )
        # Tạo ca 2: Thứ 2 (0) chiều 14:00-16:00
        ScheduleService.sync_class_schedule(
            self.db, cls.id, days_of_week=[0], start_time="14:00", end_time="16:00",
            classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            start_date=start_d, end_date=end_d
        )

        mondays = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == cls.id, ScheduleSession.is_deleted == False
        ).all()
        # Trong 7 ngày có 1 hoặc 2 thứ 2. Mỗi thứ 2 phải có đúng 2 ca (08:00-10:00 và 14:00-16:00)
        self.assertGreater(len(mondays), 0)
        self.assertTrue(all(s.session_date.weekday() == 0 for s in mondays))
        distinct_times = {(s.session_date, s.start_time, s.end_time) for s in mondays}
        self.assertEqual(len(distinct_times), len(mondays))

        # Re-sync ca 1: Không xóa ca 2!
        ScheduleService.sync_class_schedule(
            self.db, cls.id, days_of_week=[0], start_time="08:00", end_time="10:00",
            classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            start_date=start_d, end_date=end_d
        )
        mondays_after = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == cls.id, ScheduleSession.is_deleted == False
        ).all()
        self.assertEqual(len(mondays), len(mondays_after))

    def test_bug020_b02_resync_three_sessions_same_day(self):
        """B2. Re-sync ba session cùng ngày bảo toàn toàn bộ 3 ca."""
        start_d = date.today()
        end_d = start_d + timedelta(days=7)
        cls = Class(id=31, class_code="CLS_RESYNC_3", course_id=1, start_date=start_d, end_date=end_d)
        self.db.add(cls)
        self.db.commit()

        for st, et in [("08:00", "10:00"), ("14:00", "16:00"), ("18:00", "20:00")]:
            ScheduleService.sync_class_schedule(
                self.db, cls.id, days_of_week=[1], start_time=st, end_time=et,
                classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
                start_date=start_d, end_date=end_d
            )

        tuesdays = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == cls.id, ScheduleSession.is_deleted == False
        ).all()
        t_slots = {s.start_time for s in tuesdays}
        self.assertEqual(t_slots, {"08:00", "14:00", "18:00"})

        # Re-sync toàn bộ lớp mà không truyền start_time/end_time (đồng bộ đa ca)
        res = ScheduleService.sync_class_schedule(self.db, cls.id, start_date=start_d, end_date=end_d)
        self.assertIsNotNone(res)
        tuesdays_after = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == cls.id, ScheduleSession.is_deleted == False
        ).all()
        self.assertEqual(len(tuesdays), len(tuesdays_after))

    def test_bug020_b03_resync_multiple_times_no_duplicate(self):
        """B3. Re-sync nhiều lần liên tiếp không tạo ra bất kỳ duplicate nào."""
        start_d = date.today()
        end_d = start_d + timedelta(days=14)
        cls = Class(id=32, class_code="CLS_IDEMPOTENT_MULTI", course_id=1, start_date=start_d, end_date=end_d)
        self.db.add(cls)
        self.db.commit()

        ScheduleService.sync_class_schedule(
            self.db, cls.id, days_of_week=[2], start_time="08:00", end_time="10:00",
            classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            start_date=start_d, end_date=end_d
        )
        count_1 = self.db.query(ScheduleSession).filter(ScheduleSession.class_id == cls.id, ScheduleSession.is_deleted == False).count()

        for _ in range(3):
            ScheduleService.sync_class_schedule(
                self.db, cls.id, days_of_week=[2], start_time="08:00", end_time="10:00",
                classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
                start_date=start_d, end_date=end_d
            )
        count_final = self.db.query(ScheduleSession).filter(ScheduleSession.class_id == cls.id, ScheduleSession.is_deleted == False).count()
        self.assertEqual(count_1, count_final)

    def test_bug020_b04_update_one_session_does_not_affect_other(self):
        """B4. Cập nhật phòng hoặc giờ của 1 session không làm thay đổi session khác trong ngày."""
        t_date = date.today() + timedelta(days=10)
        s1 = ScheduleService.create_session(self.db, ScheduleSessionCreate(
            class_id=1, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="08:00", end_time="10:00"
        ))
        s2 = ScheduleService.create_session(self.db, ScheduleSessionCreate(
            class_id=1, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="14:00", end_time="16:00"
        ))

        # Cập nhật s2 đổi sang phòng 2
        ScheduleService.update_session(self.db, s2["id"], ScheduleSessionUpdate(classroom_id=self.classroom2.id))

        refreshed_s1 = self.db.query(ScheduleSession).filter(ScheduleSession.id == s1["id"]).first()
        refreshed_s2 = self.db.query(ScheduleSession).filter(ScheduleSession.id == s2["id"]).first()

        self.assertEqual(refreshed_s1.classroom_id, self.classroom1.id)
        self.assertEqual(refreshed_s2.classroom_id, self.classroom2.id)

    def test_bug020_b05_remove_day_from_one_slot_preserves_other(self):
        """B5. Xóa/thay đổi thứ của 1 slot không làm xóa slot còn lại của các ngày chung."""
        start_d = date.today()
        end_d = start_d + timedelta(days=14)
        cls = Class(id=33, class_code="CLS_SLOT_CHANGE", course_id=1, start_date=start_d, end_date=end_d)
        self.db.add(cls)
        self.db.commit()

        # Slot 1: Thứ 2 (0) và Thứ 4 (2) 08:00-10:00
        ScheduleService.sync_class_schedule(
            self.db, cls.id, days_of_week=[0, 2], start_time="08:00", end_time="10:00",
            classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            start_date=start_d, end_date=end_d
        )
        # Slot 2: Thứ 2 (0) 14:00-16:00
        ScheduleService.sync_class_schedule(
            self.db, cls.id, days_of_week=[0], start_time="14:00", end_time="16:00",
            classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            start_date=start_d, end_date=end_d
        )

        # Đổi Slot 1 thành chỉ học Thứ 4 (bỏ Thứ 2)
        ScheduleService.sync_class_schedule(
            self.db, cls.id, days_of_week=[2], start_time="08:00", end_time="10:00",
            classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            start_date=start_d, end_date=end_d
        )

        # Kiểm tra: Slot 2 (Thứ 2 14:00-16:00) VẪN CÒN NGUYÊN!
        mon_after = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == cls.id, ScheduleSession.is_deleted == False
        ).all()
        mon_slots = {(s.session_date.weekday(), s.start_time) for s in mon_after}
        self.assertIn((0, "14:00"), mon_slots)
        self.assertNotIn((0, "08:00"), mon_slots)

    def test_bug020_b06_preserve_completed_sessions(self):
        """B6. Bảo toàn session COMPLETED khi re-sync lớp có nhiều ca trong ngày."""
        t_date = date.today() + timedelta(days=2)
        cls = Class(id=34, class_code="CLS_COMPL_MULTI", course_id=1, start_date=t_date, end_date=t_date + timedelta(days=7))
        self.db.add(cls)
        self.db.commit()

        # Tạo session 1 COMPLETED
        s1 = ScheduleSession(
            class_id=cls.id, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="08:00", end_time="10:00", status="COMPLETED"
        )
        # Tạo session 2 SCHEDULED
        s2 = ScheduleSession(
            class_id=cls.id, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="14:00", end_time="16:00", status="SCHEDULED"
        )
        self.db.add_all([s1, s2])
        self.db.commit()

        # Re-sync ca 1
        ScheduleService.sync_class_schedule(
            self.db, cls.id, days_of_week=[t_date.weekday()], start_time="08:00", end_time="10:00",
            start_date=t_date, end_date=t_date + timedelta(days=7)
        )

        refreshed_s1 = self.db.query(ScheduleSession).filter(ScheduleSession.id == s1.id).first()
        self.assertEqual(refreshed_s1.status, "COMPLETED")
        self.assertFalse(refreshed_s1.is_deleted)

        refreshed_s2 = self.db.query(ScheduleSession).filter(ScheduleSession.id == s2.id).first()
        self.assertEqual(refreshed_s2.status, "SCHEDULED")
        self.assertFalse(refreshed_s2.is_deleted)

    def test_bug020_b07_preserve_sessions_outside_change_scope(self):
        """B7. Bảo toàn các session ngoài phạm vi thay đổi (khác ca/khác slot)."""
        start_d = date.today()
        end_d = start_d + timedelta(days=7)
        cls = Class(id=35, class_code="CLS_OUTSIDE_SCOPE", course_id=1, start_date=start_d, end_date=end_d)
        self.db.add(cls)
        self.db.commit()

        # Tạo slot chiều
        ScheduleService.sync_class_schedule(
            self.db, cls.id, days_of_week=[3], start_time="14:00", end_time="16:00",
            classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            start_date=start_d, end_date=end_d
        )
        # Sync thêm slot sáng
        ScheduleService.sync_class_schedule(
            self.db, cls.id, days_of_week=[3], start_time="08:00", end_time="10:00",
            classroom_id=self.classroom2.id, teacher_id=self.teacher2.id,
            start_date=start_d, end_date=end_d
        )

        all_sess = self.db.query(ScheduleSession).filter(ScheduleSession.class_id == cls.id, ScheduleSession.is_deleted == False).all()
        self.assertEqual(len(all_sess), 2)
        rooms = {s.classroom_id for s in all_sess}
        self.assertEqual(rooms, {self.classroom1.id, self.classroom2.id})

    # -------------------------------------------------------------------------
    # Test group C — Date Boundaries (01/11/2026 - 24/01/2027)
    # -------------------------------------------------------------------------

    def test_bug020_c01_date_boundaries_fixed_range(self):
        """C1. Date boundaries cố định: 01/11/2026 - 24/01/2027.
        Kiểm tra: buổi đầu, buổi cuối, trước today, sau today, không sinh ngoài biên, re-sync no duplicate.
        """
        fixed_start = date(2026, 11, 1)
        fixed_end = date(2027, 1, 24)

        cls = Class(
            id=40, class_code="CLS_FIXED_RANGE", course_id=1,
            start_date=fixed_start, end_date=fixed_end, status="IN_PROGRESS"
        )
        self.db.add(cls)
        self.db.commit()

        # Đồng bộ lịch Thứ 2 (0) và Thứ 6 (4)
        ScheduleService.sync_class_schedule(
            self.db, cls.id, days_of_week=[0, 4], start_time="08:00", end_time="10:00",
            classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            start_date=fixed_start, end_date=fixed_end
        )

        sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == cls.id, ScheduleSession.is_deleted == False
        ).order_by(ScheduleSession.session_date.asc()).all()

        self.assertGreater(len(sessions), 0)
        first_date = sessions[0].session_date
        last_date = sessions[-1].session_date

        # 1. Buổi đầu tiên không được trước start_date
        self.assertGreaterEqual(first_date, fixed_start)
        # 2. Buổi cuối cùng không được sau end_date
        self.assertLessEqual(last_date, fixed_end)
        # 3. Có buổi trước ngày hiện tại (23/11/2026)
        self.assertTrue(any(s.session_date < date.today() for s in sessions))
        # 4. Có buổi sau ngày hiện tại
        self.assertTrue(any(s.session_date > date.today() for s in sessions))

        # 5. Re-sync toàn bộ khoảng ngày không tạo duplicate
        count_before = len(sessions)
        ScheduleService.sync_class_schedule(
            self.db, cls.id, days_of_week=[0, 4], start_time="08:00", end_time="10:00",
            classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            start_date=fixed_start, end_date=fixed_end
        )
        count_after = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == cls.id, ScheduleSession.is_deleted == False
        ).count()
        self.assertEqual(count_before, count_after)

    # -------------------------------------------------------------------------
    # Test group D — State Isolation
    # -------------------------------------------------------------------------

    def test_bug020_d01_state_isolation_same_day_sessions(self):
        """D1. Hai session cùng ngày có trạng thái độc lập (1 COMPLETED, 1 SCHEDULED).
        Cập nhật session này không làm thay đổi trạng thái hoặc ID session kia.
        """
        t_date = date.today() + timedelta(days=5)
        s1 = ScheduleSession(
            id=501, class_id=1, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="08:00", end_time="10:00", status="COMPLETED"
        )
        s2 = ScheduleSession(
            id=502, class_id=1, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="14:00", end_time="16:00", status="SCHEDULED"
        )
        self.db.add_all([s1, s2])
        self.db.commit()

        # Hủy session 2 (cancel_session)
        ScheduleService.cancel_session(self.db, s2.id)

        refreshed_s1 = self.db.query(ScheduleSession).filter(ScheduleSession.id == 501).first()
        refreshed_s2 = self.db.query(ScheduleSession).filter(ScheduleSession.id == 502).first()

        self.assertEqual(refreshed_s1.status, "COMPLETED")
        self.assertEqual(refreshed_s2.status, "CANCELLED")
        self.assertEqual(refreshed_s1.id, 501)
        self.assertEqual(refreshed_s2.id, 502)

    # -------------------------------------------------------------------------
    # Test group E — API Regression & Schedule Listing
    # -------------------------------------------------------------------------

    def test_bug020_e01_api_listing_returns_all_multi_sessions(self):
        """E1. API list_sessions và get_personal_schedule trả về đầy đủ tất cả các buổi học trong ngày."""
        t_date = date.today() + timedelta(days=6)
        # Class 1 đã có student1 enrolled
        cs = ClassStudent(class_id=1, student_id=self.student1.id, status="ENROLLED")
        self.db.add(cs)
        self.db.commit()

        s1 = ScheduleService.create_session(self.db, ScheduleSessionCreate(
            class_id=1, classroom_id=self.classroom1.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="08:00", end_time="10:00"
        ))
        s2 = ScheduleService.create_session(self.db, ScheduleSessionCreate(
            class_id=1, classroom_id=self.classroom2.id, teacher_id=self.teacher1.id,
            session_date=t_date, start_time="14:00", end_time="16:00"
        ))

        # 1. Lịch theo lớp
        class_sessions = ScheduleService.list_sessions(self.db, class_id=1, from_date=t_date, to_date=t_date)
        self.assertEqual(len(class_sessions), 2)

        # 2. Lịch cá nhân giảng viên
        teacher_schedule = ScheduleService.get_personal_schedule(self.db, user_id=self.teacher_user1.id, role="TEACHER", from_date=t_date, to_date=t_date)
        self.assertEqual(len(teacher_schedule), 2)

        # 3. Lịch cá nhân học viên
        student_schedule = ScheduleService.get_personal_schedule(self.db, user_id=self.student_user1.id, role="STUDENT", from_date=t_date, to_date=t_date)
        self.assertEqual(len(student_schedule), 2)


if __name__ == "__main__":
    unittest.main()
