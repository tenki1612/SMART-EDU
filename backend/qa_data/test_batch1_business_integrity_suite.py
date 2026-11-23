"""
TEST SUITE: BATCH 1 - CRITICAL BUSINESS INTEGRITY REGRESSION TESTS
Phạm vi kiểm thử:
- BUG-005: Enrollment approve bypass transfer
- BUG-018: Class-sync transaction atomicity
- BUG-019: Edit class rewrites timetable
- BUG-020: Schedule sync ignores past range
- BUG-022: Schedule validation gaps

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
from app.modules.classes.schemas import ClassCreate, ClassUpdate
from app.modules.enrollments.service import EnrollmentService
from app.modules.schedules.service import ScheduleService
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


class TestBatch1BusinessIntegrity(unittest.TestCase):
    def setUp(self):
        self.db = create_isolated_db_session()

        # Seed minimal baseline entities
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

        # 2. Teacher User & Teacher
        self.teacher_user = User(
            id=2,
            username="teacher_test",
            email="teacher_test@example.com",
            hashed_password="hash",
            full_name="Teacher QA",
            role=RoleEnum.TEACHER,
            is_active=True
        )
        self.db.add(self.teacher_user)
        self.db.flush()

        self.teacher = Teacher(
            id=1,
            user_id=self.teacher_user.id,
            teacher_code="GV_QA01",
            specialty="IELTS",
            status="ACTIVE"
        )
        self.db.add(self.teacher)

        # 2b. Teacher User 2 & Teacher 2 (Cho kiểm thử chuyển lớp khác giảng viên)
        self.teacher_user2 = User(
            id=4,
            username="teacher2_test",
            email="teacher2_test@example.com",
            hashed_password="hash",
            full_name="Teacher 2 QA",
            role=RoleEnum.TEACHER,
            is_active=True
        )
        self.db.add(self.teacher_user2)
        self.db.flush()

        self.teacher2 = Teacher(
            id=2,
            user_id=self.teacher_user2.id,
            teacher_code="GV_QA02",
            specialty="TOEIC",
            status="ACTIVE"
        )
        self.db.add(self.teacher2)

        # 3. Student User & Student
        self.student_user = User(
            id=3,
            username="student_test",
            email="student_test@example.com",
            hashed_password="hash",
            full_name="Student QA",
            role=RoleEnum.STUDENT,
            is_active=True
        )
        self.db.add(self.student_user)
        self.db.flush()

        self.student = Student(
            id=1,
            user_id=self.student_user.id,
            student_code="HV_QA01",
            status="ACTIVE"
        )
        self.db.add(self.student)

        # 4. Course
        self.course = Course(
            id=1,
            code="ENG_B1",
            title="English Intermediate B1",
            target_level="B1",
            is_active=True
        )
        self.db.add(self.course)

        # 5. Classroom
        self.classroom = Classroom(
            id=1,
            room_code="P101",
            building="Tòa A",
            capacity=30,
            status="AVAILABLE"
        )
        self.db.add(self.classroom)

        self.db.commit()

    def tearDown(self):
        self.db.close()

    # -------------------------------------------------------------------------
    # BUG-005: Enrollment approve bypass transfer
    # -------------------------------------------------------------------------
    def test_bug005_transfer_request_via_enrollment_approve_executes_transfer_logic(self):
        """BUG-005: Duyệt enrollment có tag chuyển lớp phải kích hoạt đúng logic transfer,
        cập nhật sĩ số cả 2 lớp và đổi trạng thái lớp nguồn thành TRANSFERRED.
        """
        # Lớp nguồn
        source_cls = Class(
            id=10,
            class_code="CLS_SRC_01",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            max_capacity=20,
            current_enrolled=1,
            status="OPEN_FOR_ENROLLMENT"
        )
        # Lớp đích (khác giảng viên theo điều kiện chuyển lớp)
        target_cls = Class(
            id=11,
            class_code="CLS_TGT_01",
            course_id=self.course.id,
            teacher_id=self.teacher2.id,
            max_capacity=20,
            current_enrolled=0,
            status="OPEN_FOR_ENROLLMENT"
        )
        self.db.add_all([source_cls, target_cls])
        self.db.flush()

        # Học viên đang ở lớp nguồn
        cs_source = ClassStudent(
            class_id=source_cls.id,
            student_id=self.student.id,
            status="ENROLLED"
        )
        self.db.add(cs_source)

        # Tạo yêu cầu chuyển lớp (được lưu dưới dạng EnrollmentRequest với note chuẩn)
        transfer_req = EnrollmentRequest(
            id=100,
            student_id=self.student.id,
            class_id=target_cls.id,
            status="PENDING",
            note=f"[TRANSFER_REQUEST:source_id={source_cls.id}] Ly do chuyen lop"
        )
        self.db.add(transfer_req)
        self.db.commit()

        # Gọi duyệt qua EnrollmentService.approve_request (điểm phát sinh BUG-005)
        result = EnrollmentService.approve_request(
            db=self.db,
            request_id=transfer_req.id,
            staff_user_id=self.admin_user.id
        )

        self.assertIsNotNone(result)
        # Kiểm tra lớp nguồn: sĩ số giảm về 0, record học viên lớp nguồn đổi thành TRANSFERRED
        self.db.refresh(source_cls)
        self.db.refresh(target_cls)
        self.db.refresh(cs_source)

        self.assertEqual(source_cls.current_enrolled, 0)
        self.assertEqual(cs_source.status, "TRANSFERRED")

        # Kiểm tra lớp đích: sĩ số tăng lên 1, có record học viên mới với trạng thái ENROLLED
        self.assertEqual(target_cls.current_enrolled, 1)
        cs_target = self.db.query(ClassStudent).filter(
            ClassStudent.class_id == target_cls.id,
            ClassStudent.student_id == self.student.id
        ).first()
        self.assertIsNotNone(cs_target)
        self.assertEqual(cs_target.status, "ENROLLED")

        # Kiểm tra trạng thái yêu cầu chuyển lớp đổi thành APPROVED
        self.db.refresh(transfer_req)
        self.assertEqual(transfer_req.status, "APPROVED")

    def test_bug005_transfer_request_fails_when_target_class_full(self):
        """BUG-005: Duyệt yêu cầu chuyển lớp qua EnrollmentService bị từ chối nếu lớp đích đã đầy."""
        source_cls = Class(
            id=12,
            class_code="CLS_SRC_02",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            max_capacity=20,
            current_enrolled=1,
            status="OPEN_FOR_ENROLLMENT"
        )
        target_cls = Class(
            id=13,
            class_code="CLS_TGT_FULL",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            max_capacity=5,
            current_enrolled=5,  # Lớp đích đã đầy!
            status="OPEN_FOR_ENROLLMENT"
        )
        self.db.add_all([source_cls, target_cls])
        self.db.flush()

        cs_source = ClassStudent(
            class_id=source_cls.id,
            student_id=self.student.id,
            status="ENROLLED"
        )
        self.db.add(cs_source)

        transfer_req = EnrollmentRequest(
            id=101,
            student_id=self.student.id,
            class_id=target_cls.id,
            status="PENDING",
            note=f"[TRANSFER_REQUEST:source_id={source_cls.id}] Chuyen lop day"
        )
        self.db.add(transfer_req)
        self.db.commit()

        # Approval phải ném BusinessException và không được enroll bừa
        with self.assertRaises(BusinessException) as ctx:
            EnrollmentService.approve_request(
                db=self.db,
                request_id=transfer_req.id,
                staff_user_id=self.admin_user.id
            )
        self.assertIn("đủ sĩ số", str(ctx.exception))

        # Đảm bảo không có record học viên ở lớp đích
        cs_target = self.db.query(ClassStudent).filter(
            ClassStudent.class_id == target_cls.id,
            ClassStudent.student_id == self.student.id
        ).first()
        self.assertIsNone(cs_target)

    def test_bug005_transfer_request_fails_when_metadata_missing(self):
        """BUG-005: Tag transfer request thiếu metadata source_id phải bị chặn."""
        target_cls = Class(
            id=14,
            class_code="CLS_TGT_CORRUPT",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            max_capacity=20,
            current_enrolled=0,
            status="OPEN_FOR_ENROLLMENT"
        )
        self.db.add(target_cls)
        self.db.flush()

        corrupt_req = EnrollmentRequest(
            id=102,
            student_id=self.student.id,
            class_id=target_cls.id,
            status="PENDING",
            note="[TRANSFER_REQUEST:corrupted_metadata_no_source]"
        )
        self.db.add(corrupt_req)
        self.db.commit()

        with self.assertRaises(BusinessException) as ctx:
            EnrollmentService.approve_request(
                db=self.db,
                request_id=corrupt_req.id,
                staff_user_id=self.admin_user.id
            )
        self.assertIn("lớp học nguồn", str(ctx.exception))

    def test_bug005_regular_enrollment_works_normally(self):
        """BUG-005: Đăng ký thông thường (không có tag TRANSFER_REQUEST) vẫn hoạt động chính xác."""
        normal_cls = Class(
            id=15,
            class_code="CLS_NORMAL",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            max_capacity=20,
            current_enrolled=0,
            status="OPEN_FOR_ENROLLMENT"
        )
        self.db.add(normal_cls)
        self.db.flush()

        normal_req = EnrollmentRequest(
            id=103,
            student_id=self.student.id,
            class_id=normal_cls.id,
            status="PENDING",
            note="Đăng ký học viên mới"
        )
        self.db.add(normal_req)
        self.db.commit()

        result = EnrollmentService.approve_request(
            db=self.db,
            request_id=normal_req.id,
            staff_user_id=self.admin_user.id
        )
        self.assertIsNotNone(result)

        self.db.refresh(normal_cls)
        self.assertEqual(normal_cls.current_enrolled, 1)
        cs = self.db.query(ClassStudent).filter(
            ClassStudent.class_id == normal_cls.id,
            ClassStudent.student_id == self.student.id
        ).first()
        self.assertIsNotNone(cs)
        self.assertEqual(cs.status, "ENROLLED")

    def test_bug005_re_approval_rejected(self):
        """BUG-005: Không thể duyệt lại một yêu cầu đã được xử lý (APPROVED hoặc REJECTED)."""
        normal_cls = Class(
            id=16,
            class_code="CLS_RE_APPROVE",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            max_capacity=20,
            current_enrolled=1,
            status="OPEN_FOR_ENROLLMENT"
        )
        self.db.add(normal_cls)
        self.db.flush()

        already_approved_req = EnrollmentRequest(
            id=104,
            student_id=self.student.id,
            class_id=normal_cls.id,
            status="APPROVED",
            note="Da duyet truoc do"
        )
        self.db.add(already_approved_req)
        self.db.commit()

        with self.assertRaises(BusinessException) as ctx:
            EnrollmentService.approve_request(
                db=self.db,
                request_id=already_approved_req.id,
                staff_user_id=self.admin_user.id
            )
        self.assertIn("Không thể duyệt", str(ctx.exception))

    # -------------------------------------------------------------------------
    # BUG-018: Class-sync transaction atomicity
    # -------------------------------------------------------------------------
    def test_bug018_create_class_with_schedule_commits_atomically(self):
        """BUG-018: Tạo lớp kèm cấu hình lịch học thành công sẽ commit nguyên tử cả lớp và lịch."""
        create_data = ClassCreate(
            class_code="CLS_AUTO_01",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            classroom_id=self.classroom.id,
            max_capacity=25,
            start_date=date.today(),
            end_date=date.today() + timedelta(days=14),
            days_of_week=[0, 2],  # Thứ 2, Thứ 4
            start_time="08:00",
            end_time="10:00",
            slot_name="Ca Sáng"
        )

        res = ClassService.create_class(db=self.db, data=create_data)
        self.assertIsNotNone(res)
        class_id = res["id"]

        # Kiểm tra lớp tồn tại trong DB
        cls = self.db.query(Class).filter(Class.id == class_id).first()
        self.assertIsNotNone(cls)

        # Kiểm tra các buổi học được sinh ra đầy đủ
        sessions = self.db.query(ScheduleSession).filter(ScheduleSession.class_id == class_id).all()
        self.assertGreater(len(sessions), 0)
        for s in sessions:
            self.assertEqual(s.start_time, "08:00")
            self.assertEqual(s.end_time, "10:00")
            self.assertEqual(s.classroom_id, self.classroom.id)
            self.assertEqual(s.teacher_id, self.teacher.id)

    def test_bug018_create_class_rollback_on_conflict(self):
        """BUG-018: Nếu sinh lịch học gặp xung đột (hoặc lỗi), toàn bộ transaction tạo lớp
        phải được rollback; lớp học không được phép tồn tại mồ côi trong DB.
        """
        # Bước 1: Tạo trước một buổi học chiếm phòng self.classroom vào Thứ 2 08:00 - 10:00
        first_monday = date.today()
        while first_monday.weekday() != 0:
            first_monday += timedelta(days=1)

        conflict_class = Class(
            id=99,
            class_code="CLS_EXISTING",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            max_capacity=20,
            status="IN_PROGRESS"
        )
        self.db.add(conflict_class)
        self.db.flush()

        existing_session = ScheduleSession(
            class_id=conflict_class.id,
            classroom_id=self.classroom.id,
            teacher_id=self.teacher.id,
            session_date=first_monday,
            start_time="08:00",
            end_time="10:00",
            status="SCHEDULED",
            is_deleted=False
        )
        self.db.add(existing_session)
        self.db.commit()

        # Bước 2: Thử tạo lớp mới dùng cùng phòng self.classroom vào cùng khung giờ
        create_data = ClassCreate(
            class_code="CLS_CONFLICT_FAIL",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            classroom_id=self.classroom.id,
            max_capacity=25,
            start_date=first_monday,
            end_date=first_monday + timedelta(days=7),
            days_of_week=[0],  # Thứ 2 trùng lịch
            start_time="08:00",
            end_time="10:00",
            slot_name="Ca Sáng Trùng"
        )

        with self.assertRaises(BusinessException) as ctx:
            ClassService.create_class(db=self.db, data=create_data)

        self.assertIn("Xung đột", str(ctx.exception))

        # Kiểm tra rollback: Lớp CLS_CONFLICT_FAIL tuyệt đối KHÔNG tồn tại trong DB!
        orphaned_class = self.db.query(Class).filter(Class.class_code == "CLS_CONFLICT_FAIL").first()
        self.assertIsNone(orphaned_class)

    def test_bug018_create_class_without_schedule_succeeds(self):
        """BUG-018: Tạo lớp không kèm cấu hình lịch học thành công bình thường và không sinh session."""
        create_data = ClassCreate(
            class_code="CLS_NO_SCHED",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            max_capacity=30
        )
        res = ClassService.create_class(db=self.db, data=create_data)
        self.assertIsNotNone(res)
        class_id = res["id"]

        cls = self.db.query(Class).filter(Class.id == class_id).first()
        self.assertIsNotNone(cls)
        sessions = self.db.query(ScheduleSession).filter(ScheduleSession.class_id == class_id).all()
        self.assertEqual(len(sessions), 0)

    # -------------------------------------------------------------------------
    # BUG-019: Edit class rewrites timetable
    # -------------------------------------------------------------------------
    def test_bug019_update_class_metadata_preserves_custom_timetable(self):
        """BUG-019: Sửa thông tin lớp (sĩ số, giáo viên, tên) KHÔNG được xóa hoặc
        ghi đè thời khóa biểu hiện có của lớp (ví dụ lớp học Thứ 3, Thứ 5).
        """
        start_d = date.today()
        end_d = start_d + timedelta(days=14)

        # Tạo lớp học Thứ 3 (1) và Thứ 5 (3)
        create_data = ClassCreate(
            class_code="CLS_TUE_THU",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            classroom_id=self.classroom.id,
            max_capacity=20,
            start_date=start_d,
            end_date=end_d,
            days_of_week=[1, 3],  # Thứ 3, Thứ 5
            start_time="14:00",
            end_time="16:00"
        )
        cls_res = ClassService.create_class(db=self.db, data=create_data)
        class_id = cls_res["id"]

        # Ghi nhận danh sách ID các buổi học ban đầu
        original_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == class_id,
            ScheduleSession.is_deleted == False
        ).all()
        self.assertGreater(len(original_sessions), 0)
        orig_session_ids = {s.id for s in original_sessions}
        orig_weekdays = {s.session_date.weekday() for s in original_sessions}
        self.assertEqual(orig_weekdays, {1, 3})

        # Cập nhật lớp học: Chỉ tăng sĩ số max_capacity từ 20 -> 30 (KHÔNG gửi days_of_week hay start_time)
        update_data = ClassUpdate(max_capacity=30)
        update_res = ClassService.update_class(db=self.db, class_id=class_id, data=update_data)
        self.assertEqual(update_res["max_capacity"], 30)

        # Kiểm tra sau khi update: Lịch học ban đầu KHÔNG bị xóa, KHÔNG bị reset về [0, 2] (T2, T4)
        current_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == class_id,
            ScheduleSession.is_deleted == False
        ).all()
        current_session_ids = {s.id for s in current_sessions}
        current_weekdays = {s.session_date.weekday() for s in current_sessions}

        self.assertEqual(orig_session_ids, current_session_ids)
        self.assertEqual(current_weekdays, {1, 3})

    def test_bug019_update_class_with_explicit_schedule_updates_timetable(self):
        """BUG-019: Khi client gửi rõ ràng days_of_week và giờ học mới, thời khóa biểu mới được đồng bộ lại."""
        start_d = date.today()
        end_d = start_d + timedelta(days=14)

        create_data = ClassCreate(
            class_code="CLS_EXPLICIT_UPDATE",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            classroom_id=self.classroom.id,
            max_capacity=20,
            start_date=start_d,
            end_date=end_d,
            days_of_week=[1],  # Thứ 3
            start_time="14:00",
            end_time="16:00"
        )
        cls_res = ClassService.create_class(db=self.db, data=create_data)
        class_id = cls_res["id"]

        # Cập nhật lịch học sang Thứ 5 (3) và Thứ 6 (4)
        update_data = ClassUpdate(
            days_of_week=[3, 4],
            start_time="18:00",
            end_time="20:00"
        )
        ClassService.update_class(db=self.db, class_id=class_id, data=update_data)

        updated_sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == class_id,
            ScheduleSession.is_deleted == False
        ).all()
        updated_weekdays = {s.session_date.weekday() for s in updated_sessions}
        self.assertEqual(updated_weekdays, {3, 4})
        for s in updated_sessions:
            self.assertEqual(s.start_time, "18:00")
            self.assertEqual(s.end_time, "20:00")

    # -------------------------------------------------------------------------
    # BUG-020: Schedule sync ignores past range
    # -------------------------------------------------------------------------
    def test_bug020_schedule_sync_ongoing_class_generates_past_sessions(self):
        """BUG-020: Đồng bộ lịch lớp đang diễn ra (start_date trong quá khứ) phải sinh
        đủ các buổi từ start_date, không được cắt bỏ các buổi quá khứ.
        """
        # Lớp học đã bắt đầu từ 14 ngày trước và kết thúc 14 ngày tới
        past_start = date.today() - timedelta(days=14)
        future_end = date.today() + timedelta(days=14)

        cls = Class(
            id=50,
            class_code="CLS_ONGOING_PAST",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            max_capacity=20,
            start_date=past_start,
            end_date=future_end,
            status="IN_PROGRESS"
        )
        self.db.add(cls)
        self.db.commit()

        # Đồng bộ lịch Thứ 2, Thứ 4 (0, 2)
        ScheduleService.sync_class_schedule(
            db=self.db,
            class_id=cls.id,
            teacher_id=self.teacher.id,
            classroom_id=self.classroom.id,
            days_of_week=[0, 2],
            start_time="08:00",
            end_time="10:00",
            start_date=past_start,
            end_date=future_end
        )

        sessions = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == cls.id,
            ScheduleSession.is_deleted == False
        ).order_by(ScheduleSession.session_date.asc()).all()

        self.assertGreater(len(sessions), 0)
        # Buổi đầu tiên phải nằm trong khoảng [past_start, past_start + 7 ngày],
        # chứng minh lịch được sinh từ start_date trong quá khứ chứ không phải từ today!
        first_session_date = sessions[0].session_date
        self.assertLess(first_session_date, date.today())
        self.assertGreaterEqual(first_session_date, past_start)

    def test_bug020_schedule_sync_preserves_completed_sessions(self):
        """BUG-020: Khi re-sync lịch học, các buổi học trong quá khứ đã COMPLETED
        phải được giữ nguyên, không bị xóa hoặc ghi đè trạng thái.
        """
        past_date = date.today() - timedelta(days=7)
        future_date = date.today() + timedelta(days=7)

        cls = Class(
            id=51,
            class_code="CLS_COMPLETED_PRESERVE",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            max_capacity=20,
            start_date=past_date,
            end_date=future_date,
            status="IN_PROGRESS"
        )
        self.db.add(cls)
        self.db.flush()

        # Tạo sẵn một buổi học đã COMPLETED ở quá khứ
        completed_session = ScheduleSession(
            class_id=cls.id,
            classroom_id=self.classroom.id,
            teacher_id=self.teacher.id,
            session_date=past_date,
            start_time="08:00",
            end_time="10:00",
            status="COMPLETED",
            is_deleted=False
        )
        self.db.add(completed_session)
        self.db.commit()

        # Re-sync lịch học
        ScheduleService.sync_class_schedule(
            db=self.db,
            class_id=cls.id,
            teacher_id=self.teacher.id,
            classroom_id=self.classroom.id,
            days_of_week=[past_date.weekday()],
            start_time="08:00",
            end_time="10:00",
            start_date=past_date,
            end_date=future_date
        )

        # Buổi học COMPLETED ban đầu vẫn phải tồn tại và giữ nguyên status COMPLETED
        refreshed_session = self.db.query(ScheduleSession).filter(
            ScheduleSession.id == completed_session.id
        ).first()
        self.assertIsNotNone(refreshed_session)
        self.assertFalse(refreshed_session.is_deleted)
        self.assertEqual(refreshed_session.status, "COMPLETED")

    def test_bug020_resync_idempotency_no_duplicate_sessions(self):
        """BUG-020: Gọi re-sync nhiều lần không tạo ra các buổi học trùng lặp cùng ngày và khung giờ."""
        start_d = date.today()
        end_d = start_d + timedelta(days=7)

        cls = Class(
            id=52,
            class_code="CLS_IDEMPOTENT_TEST",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            max_capacity=20,
            start_date=start_d,
            end_date=end_d,
            status="IN_PROGRESS"
        )
        self.db.add(cls)
        self.db.commit()

        # Lần sync 1
        ScheduleService.sync_class_schedule(
            db=self.db,
            class_id=cls.id,
            teacher_id=self.teacher.id,
            classroom_id=self.classroom.id,
            days_of_week=[start_d.weekday()],
            start_time="08:00",
            end_time="10:00",
            start_date=start_d,
            end_date=end_d
        )
        count_first_sync = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == cls.id,
            ScheduleSession.is_deleted == False
        ).count()
        self.assertGreater(count_first_sync, 0)

        # Lần sync 2 với cùng cấu hình
        ScheduleService.sync_class_schedule(
            db=self.db,
            class_id=cls.id,
            teacher_id=self.teacher.id,
            classroom_id=self.classroom.id,
            days_of_week=[start_d.weekday()],
            start_time="08:00",
            end_time="10:00",
            start_date=start_d,
            end_date=end_d
        )
        count_second_sync = self.db.query(ScheduleSession).filter(
            ScheduleSession.class_id == cls.id,
            ScheduleSession.is_deleted == False
        ).count()
        self.assertEqual(count_first_sync, count_second_sync)

    # -------------------------------------------------------------------------
    # BUG-022: Schedule validation gaps
    # -------------------------------------------------------------------------
    def test_bug022_pydantic_schema_validations(self):
        """BUG-022: Pydantic schema validation cho giờ học (định dạng HH:MM, start_time < end_time,
        days_of_week hợp lệ [0..6], class_id > 0).
        """
        # 1. Sai định dạng giờ (start_time="99:99")
        with self.assertRaises(ValidationError):
            ScheduleSessionCreate(
                class_id=1,
                classroom_id=1,
                teacher_id=1,
                session_date=date.today(),
                start_time="99:99",
                end_time="10:00"
            )

        # 2. Sai logic thứ tự giờ (start_time >= end_time)
        with self.assertRaises(ValidationError):
            ScheduleSessionCreate(
                class_id=1,
                classroom_id=1,
                teacher_id=1,
                session_date=date.today(),
                start_time="10:00",
                end_time="08:00"
            )

        # 3. Giờ bắt đầu bằng giờ kết thúc
        with self.assertRaises(ValidationError):
            ScheduleSessionCreate(
                class_id=1,
                classroom_id=1,
                teacher_id=1,
                session_date=date.today(),
                start_time="10:00",
                end_time="10:00"
            )

        # 4. ScheduleRecurringCreate với days_of_week rỗng
        with self.assertRaises(ValidationError):
            ScheduleRecurringCreate(
                class_id=1,
                classroom_id=1,
                teacher_id=1,
                days_of_week=[],
                start_time="08:00",
                end_time="10:00",
                start_date=date.today(),
                end_date=date.today() + timedelta(days=7)
            )

        # 5. ScheduleRecurringCreate với day ngoài phạm vi 0..6 (ví dụ: 7)
        with self.assertRaises(ValidationError):
            ScheduleRecurringCreate(
                class_id=1,
                classroom_id=1,
                teacher_id=1,
                days_of_week=[7],
                start_time="08:00",
                end_time="10:00",
                start_date=date.today(),
                end_date=date.today() + timedelta(days=7)
            )

        # 6. ScheduleRecurringCreate với start_date > end_date
        with self.assertRaises(ValidationError):
            ScheduleRecurringCreate(
                class_id=1,
                classroom_id=1,
                teacher_id=1,
                days_of_week=[0],
                start_time="08:00",
                end_time="10:00",
                start_date=date.today() + timedelta(days=10),
                end_date=date.today()
            )

        # 7. ScheduleSessionUpdate với end_time <= start_time
        with self.assertRaises(ValidationError):
            ScheduleSessionUpdate(
                start_time="15:00",
                end_time="14:00"
            )

    def test_bug022_schedule_service_foreign_key_checks(self):
        """BUG-022: Service phải kiểm tra sự tồn tại của Class, Classroom, Teacher
        và ném NotFoundException nếu khóa ngoại không tồn tại.
        """
        valid_date = date.today()

        # 1. Non-existent class_id
        data_invalid_class = ScheduleSessionCreate(
            class_id=99999,
            classroom_id=self.classroom.id,
            teacher_id=self.teacher.id,
            session_date=valid_date,
            start_time="08:00",
            end_time="10:00"
        )
        with self.assertRaises(NotFoundException) as ctx:
            ScheduleService.create_session(db=self.db, data=data_invalid_class)
        self.assertIn("Lớp học", str(ctx.exception))

        # 2. Non-existent classroom_id
        valid_cls = Class(
            id=77,
            class_code="CLS_FK_TEST",
            course_id=self.course.id,
            teacher_id=self.teacher.id,
            max_capacity=20,
            status="OPEN_FOR_ENROLLMENT"
        )
        self.db.add(valid_cls)
        self.db.commit()

        data_invalid_classroom = ScheduleSessionCreate(
            class_id=valid_cls.id,
            classroom_id=99999,
            teacher_id=self.teacher.id,
            session_date=valid_date,
            start_time="08:00",
            end_time="10:00"
        )
        with self.assertRaises(NotFoundException) as ctx:
            ScheduleService.create_session(db=self.db, data=data_invalid_classroom)
        self.assertIn("Phòng học", str(ctx.exception))

        # 3. Non-existent teacher_id
        data_invalid_teacher = ScheduleSessionCreate(
            class_id=valid_cls.id,
            classroom_id=self.classroom.id,
            teacher_id=99999,
            session_date=valid_date,
            start_time="08:00",
            end_time="10:00"
        )
        with self.assertRaises(NotFoundException) as ctx:
            ScheduleService.create_session(db=self.db, data=data_invalid_teacher)
        self.assertIn("Giáo viên", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
