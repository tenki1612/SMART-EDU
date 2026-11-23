"""
================================================================================
SMART-EDU LMS - FULL TIMETABLE AUDIT & REGRESSION TEST SUITE (17 SCENARIOS)
================================================================================
Runs against an isolated SQLite database clone to guarantee 100% data safety.
Verifies all 17 requirements from the specification.
"""

import os
import sys
import shutil
import tempfile
from datetime import date, timedelta

# Step 1: Set up isolated test database BEFORE importing app
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ORIGINAL_DB = os.path.join(BASE_DIR, "language_center.db")
ISOLATED_DB = os.path.join(BASE_DIR, "qa_data", "_timetable_audit_isolated.db")

# Ensure clean clone of database
if os.path.exists(ISOLATED_DB):
    try:
        os.remove(ISOLATED_DB)
    except Exception:
        pass

shutil.copyfile(ORIGINAL_DB, ISOLATED_DB)
os.environ["DATABASE_URL"] = f"sqlite:///{ISOLATED_DB.replace(os.sep, '/')}"
os.environ["SMART_EDU_TEST_DB"] = "1"
os.environ["TESTING"] = "1"

sys.path.insert(0, BASE_DIR)
from qa_data.safety_guard import validate_test_database_target
validate_test_database_target(is_destructive=True)

from fastapi.testclient import TestClient
from app.main import app
from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.modules.classes.models import Class, ClassStudent
from app.modules.courses.models import Course
from app.modules.teachers.models import Teacher
from app.modules.students.models import Student
from app.modules.accounts.models import User
from app.modules.schedules.models import ScheduleSession
from app.modules.classrooms.models import Classroom
from app.modules.grades.models import GradeRecord
from app.modules.schedules.service import ScheduleService
from app.modules.classes.service import ClassService
from app.modules.classes.schemas import ClassCreate, ClassUpdate

client = TestClient(app)

def run_17_scenarios():
    passed = 0
    failed = 0
    results = []

    def assert_test(num, title, condition, detail=""):
        nonlocal passed, failed
        if condition:
            passed += 1
            msg = f"[PASS] Scenario {num}: {title} | {detail}"
            print(f"  ✓ {msg}")
            results.append((num, title, "PASS", detail))
        else:
            failed += 1
            msg = f"[FAIL] Scenario {num}: {title} | {detail}"
            print(f"  ✗ {msg}")
            results.append((num, title, "FAIL", detail))

    print("\n" + "=" * 80)
    print("STARTING 17-SCENARIO TIMETABLE AUDIT ON ISOLATED DATABASE")
    print(f"Database: {ISOLATED_DB}")
    print("=" * 80 + "\n")

    db = SessionLocal()

    # Pre-fetch existing tokens for roles
    admin_user = db.query(User).filter(User.role == "ADMIN", User.is_deleted == False).first()
    
    # Create conflict-free dedicated rooms and teachers for audit
    room_1 = Classroom(room_code="P.AUDIT_01", building="Tòa nhà Audit", capacity=30, status="AVAILABLE")
    room_2 = Classroom(room_code="P.AUDIT_02", building="Tòa nhà Audit", capacity=30, status="AVAILABLE")
    db.add_all([room_1, room_2])

    u_t1 = User(username="teacher_audit_1", email="teacher_audit_1@test.edu.vn", full_name="Giáo Viên Audit 1", hashed_password="hashed_pw_test", role="TEACHER", is_active=True)
    u_t2 = User(username="teacher_audit_2", email="teacher_audit_2@test.edu.vn", full_name="Giáo Viên Audit 2", hashed_password="hashed_pw_test", role="TEACHER", is_active=True)
    db.add_all([u_t1, u_t2])
    db.commit()
    db.refresh(room_1)
    db.refresh(room_2)
    db.refresh(u_t1)
    db.refresh(u_t2)

    teacher_1 = Teacher(user_id=u_t1.id, teacher_code="GV_AUDIT_1", specialty="IELTS", is_deleted=False)
    teacher_2 = Teacher(user_id=u_t2.id, teacher_code="GV_AUDIT_2", specialty="TOEIC", is_deleted=False)
    db.add_all([teacher_1, teacher_2])
    db.commit()
    db.refresh(teacher_1)
    db.refresh(teacher_2)

    student_1 = db.query(Student).filter(Student.is_deleted == False).first()
    student_1_user = db.query(User).filter(User.id == student_1.user_id).first() if student_1 else None

    admin_tv = getattr(admin_user, "token_version", 0) or 0
    t1_tv = getattr(u_t1, "token_version", 0) or 0
    t2_tv = getattr(u_t2, "token_version", 0) or 0
    s1_tv = getattr(student_1_user, "token_version", 0) or 0 if student_1_user else 0

    admin_token = create_access_token(str(admin_user.id), "ADMIN", token_version=admin_tv)
    t1_token = create_access_token(str(u_t1.id), "TEACHER", token_version=t1_tv)
    t2_token = create_access_token(str(u_t2.id), "TEACHER", token_version=t2_tv)
    s1_token = create_access_token(str(student_1_user.id), "STUDENT", token_version=s1_tv)

    # Pick course
    course = db.query(Course).filter(Course.is_active == True, Course.is_deleted == False).first()

    # --------------------------------------------------------------------------
    # Scenario 1: Tạo lớp mới với lịch học 2 buổi/tuần (Thứ 2 & Thứ 4)
    # --------------------------------------------------------------------------
    start_d = date.today() + timedelta(days=7)
    # align start_d to next Monday (weekday 0)
    start_d = start_d + timedelta(days=(0 - start_d.weekday()) % 7)
    end_d = start_d + timedelta(weeks=4) # 4 weeks = 8-9 sessions

    new_class_data = ClassCreate(
        class_code="TEST-TT-S01",
        course_id=course.id,
        teacher_id=teacher_1.id,
        classroom_id=room_1.id,
        days_of_week=[0, 2], # T2, T4
        start_time="18:00",
        end_time="20:00",
        slot_name="Ca tối (18:00 - 20:00)",
        max_capacity=20,
        opening_date=date.today(),
        start_date=start_d,
        end_date=end_d
    )
    c1_resp = ClassService.create_class(db, new_class_data)
    c1_id = c1_resp["id"]

    c1_sessions = db.query(ScheduleSession).filter(
        ScheduleSession.class_id == c1_id,
        ScheduleSession.is_deleted == False
    ).all()

    s1_valid_dows = all(s.session_date.weekday() in [0, 2] for s in c1_sessions)
    assert_test(1, "Tạo lớp mới với lịch học 2 buổi/tuần", 
                len(c1_sessions) in [8, 9] and s1_valid_dows, 
                f"Tạo được {len(c1_sessions)} sessions, các thứ: {[s.session_date.weekday() for s in c1_sessions[:4]]}")

    # --------------------------------------------------------------------------
    # Scenario 2: Tạo lớp có thời gian kéo dài qua nhiều tháng
    # --------------------------------------------------------------------------
    start_m = date(2026, 12, 1)
    end_m = date(2027, 2, 28) # Dec, Jan, Feb (3 months)
    new_class_long = ClassCreate(
        class_code="TEST-TT-LONG",
        course_id=course.id,
        teacher_id=teacher_1.id,
        classroom_id=room_1.id,
        days_of_week=[1, 3], # T3, T5
        start_time="08:00",
        end_time="10:00",
        slot_name="Ca sáng (08:00 - 10:00)",
        max_capacity=20,
        opening_date=date.today(),
        start_date=start_m,
        end_date=end_m
    )
    clong_resp = ClassService.create_class(db, new_class_long)
    clong_id = clong_resp["id"]
    clong_sessions = db.query(ScheduleSession).filter(
        ScheduleSession.class_id == clong_id,
        ScheduleSession.is_deleted == False
    ).all()

    months_covered = {s.session_date.strftime("%Y-%m") for s in clong_sessions}
    assert_test(2, "Tạo lớp kéo dài qua nhiều tháng (Dec, Jan, Feb)", 
                len(months_covered) == 3 and "2026-12" in months_covered and "2027-01" in months_covered and "2027-02" in months_covered, 
                f"Tháng bao phủ: {sorted(list(months_covered))}, tổng buổi: {len(clong_sessions)}")

    # --------------------------------------------------------------------------
    # Scenario 3: Hiển thị đầy đủ sessions trong toàn bộ khoảng thời gian lớp
    # --------------------------------------------------------------------------
    min_date = min(s.session_date for s in clong_sessions)
    max_date = max(s.session_date for s in clong_sessions)
    assert_test(3, "Hiển thị đầy đủ sessions trong toàn bộ khoảng thời gian lớp", 
                min_date >= start_m and max_date <= end_m and len(clong_sessions) >= 24, 
                f"Từ {min_date} đến {max_date}, tổng {len(clong_sessions)} buổi")

    # --------------------------------------------------------------------------
    # Scenario 4: Đổi tuần và tháng trên giao diện / API date range
    # --------------------------------------------------------------------------
    # Test query for January 2027 only
    headers_admin = {"Authorization": f"Bearer {admin_token}"}
    res_jan = client.get(
        f"/api/v1/schedules/?class_id={clong_id}&from_date=2027-01-01&to_date=2027-01-31",
        headers=headers_admin
    )
    jan_sessions = res_jan.json().get("data", [])
    all_in_jan = all("2027-01" in s["session_date"] for s in jan_sessions)
    assert_test(4, "Lọc thời khóa biểu theo tháng (Tháng 1/2027)", 
                res_jan.status_code == 200 and len(jan_sessions) > 0 and all_in_jan, 
                f"Trả về {len(jan_sessions)} buổi tháng 1/2027")

    # --------------------------------------------------------------------------
    # Scenario 5: Chuyển từ lớp A sang lớp B (kiểm tra phân tách độc lập)
    # --------------------------------------------------------------------------
    res_c1 = client.get(f"/api/v1/schedules/?class_id={c1_id}", headers=headers_admin)
    res_clong = client.get(f"/api/v1/schedules/?class_id={clong_id}", headers=headers_admin)
    c1_list = res_c1.json().get("data", [])
    clong_list = res_clong.json().get("data", [])

    c1_only = all(s["class_id"] == c1_id for s in c1_list)
    clong_only = all(s["class_id"] == clong_id for s in clong_list)
    no_overlap = len(set(s["id"] for s in c1_list).intersection(set(s["id"] for s in clong_list))) == 0
    assert_test(5, "Chuyển từ lớp A sang lớp B không bị nhầm lẫn lịch", 
                c1_only and clong_only and no_overlap, 
                f"Lớp A có {len(c1_list)} buổi, Lớp B có {len(clong_list)} buổi, trùng lặp ID: 0")

    # --------------------------------------------------------------------------
    # Scenario 6: Cập nhật weekday của lớp (buổi tương lai cập nhật sang weekday mới)
    # --------------------------------------------------------------------------
    # Lớp c1 đang học T2, T4 (0, 2). Cập nhật sang T3, T5 (1, 3).
    ClassService.update_class(db, c1_id, ClassUpdate(days_of_week=[1, 3]))
    c1_updated_sessions = db.query(ScheduleSession).filter(
        ScheduleSession.class_id == c1_id,
        ScheduleSession.is_deleted == False
    ).all()
    all_new_dows = all(s.session_date.weekday() in [1, 3] for s in c1_updated_sessions)
    assert_test(6, "Cập nhật weekday của lớp (tương lai chuyển sang T3, T5)", 
                all_new_dows and len(c1_updated_sessions) in [8, 9], 
                f"Các thứ mới: {[s.session_date.weekday() for s in c1_updated_sessions[:4]]}")

    # --------------------------------------------------------------------------
    # Scenario 7: Cập nhật giờ học
    # --------------------------------------------------------------------------
    ClassService.update_class(db, c1_id, ClassUpdate(start_time="14:00", end_time="16:00", slot_name="Ca chiều (14:00 - 16:00)"))
    c1_time_sessions = db.query(ScheduleSession).filter(
        ScheduleSession.class_id == c1_id,
        ScheduleSession.is_deleted == False
    ).all()
    all_new_time = all(s.start_time == "14:00" and s.end_time == "16:00" for s in c1_time_sessions)
    assert_test(7, "Cập nhật giờ học lớp (14:00 - 16:00)", 
                all_new_time, 
                f"Giờ mới: {c1_time_sessions[0].start_time} - {c1_time_sessions[0].end_time}")

    # --------------------------------------------------------------------------
    # Scenario 8: Cập nhật phòng học
    # --------------------------------------------------------------------------
    ClassService.update_class(db, c1_id, ClassUpdate(classroom_id=room_2.id))
    c1_room_sessions = db.query(ScheduleSession).filter(
        ScheduleSession.class_id == c1_id,
        ScheduleSession.is_deleted == False
    ).all()
    all_new_room = all(s.classroom_id == room_2.id for s in c1_room_sessions)
    assert_test(8, "Cập nhật phòng học lớp (Chuyển sang Room 2)", 
                all_new_room, 
                f"Phòng học mới: {room_2.room_code}")

    # --------------------------------------------------------------------------
    # Scenario 9: Cập nhật giáo viên (buổi tương lai cập nhật sang giáo viên mới)
    # --------------------------------------------------------------------------
    ClassService.assign_teacher(db, c1_id, teacher_2.id)
    c1_t2_sessions = db.query(ScheduleSession).filter(
        ScheduleSession.class_id == c1_id,
        ScheduleSession.is_deleted == False
    ).all()
    all_new_teacher = all(s.teacher_id == teacher_2.id for s in c1_t2_sessions)

    # Check Teacher 2 timetable via API
    headers_t2 = {"Authorization": f"Bearer {t2_token}"}
    res_t2 = client.get("/api/v1/schedules/personal", headers=headers_t2)
    t2_schedules = res_t2.json().get("data", [])
    has_c1_in_t2 = any(s["class_id"] == c1_id for s in t2_schedules)

    assert_test(9, "Cập nhật giáo viên (Teacher 2 phụ trách & thời khóa biểu GV cập nhật)", 
                all_new_teacher and has_c1_in_t2, 
                f"Tất cả buổi gán Teacher 2: {all_new_teacher}, Lịch GV2 hiển thị: {has_c1_in_t2}")

    # --------------------------------------------------------------------------
    # Scenario 10: Cập nhật ngày kết thúc lớp (rút ngắn & kéo dài)
    # --------------------------------------------------------------------------
    # Rút ngắn 2 tuần
    short_end = start_d + timedelta(weeks=2)
    ClassService.update_class(db, c1_id, ClassUpdate(end_date=short_end))
    c1_short_sessions = db.query(ScheduleSession).filter(
        ScheduleSession.class_id == c1_id,
        ScheduleSession.is_deleted == False
    ).all()
    short_ok = len(c1_short_sessions) == 4 and max(s.session_date for s in c1_short_sessions) <= short_end

    # Kéo dài thêm 3 tuần nữa (tổng 5 tuần)
    long_end = start_d + timedelta(weeks=5)
    ClassService.update_class(db, c1_id, ClassUpdate(end_date=long_end))
    c1_extended_sessions = db.query(ScheduleSession).filter(
        ScheduleSession.class_id == c1_id,
        ScheduleSession.is_deleted == False
    ).all()
    extended_ok = len(c1_extended_sessions) == 10 and max(s.session_date for s in c1_extended_sessions) <= long_end

    assert_test(10, "Cập nhật ngày kết thúc lớp (Rút ngắn dọn dẹp, kéo dài sinh mới)", 
                short_ok and extended_ok, 
                f"Rút ngắn: {len(c1_short_sessions)} buổi, Kéo dài: {len(c1_extended_sessions)} buổi")

    # --------------------------------------------------------------------------
    # Scenario 11: Không tạo session ngoài khoảng thời gian lớp
    # --------------------------------------------------------------------------
    c1_obj = db.query(Class).filter(Class.id == c1_id).first()
    all_within_bounds = all(c1_obj.start_date <= s.session_date <= c1_obj.end_date for s in c1_extended_sessions)
    assert_test(11, "Không có buổi học nào ngoài thời gian lớp", 
                all_within_bounds, 
                f"Lớp: {c1_obj.start_date} -> {c1_obj.end_date}")

    # --------------------------------------------------------------------------
    # Scenario 12: Không tạo session trùng (cùng lớp, cùng ngày, cùng khung giờ)
    # --------------------------------------------------------------------------
    unique_slots = {(s.class_id, s.session_date, s.start_time) for s in c1_extended_sessions}
    no_dupes = len(unique_slots) == len(c1_extended_sessions)
    assert_test(12, "Không có buổi học trùng lặp", 
                no_dupes, 
                f"Tổng buổi: {len(c1_extended_sessions)}, Duy nhất: {len(unique_slots)}")

    # --------------------------------------------------------------------------
    # Scenario 13: Bảo toàn điểm danh và buổi đã hoàn thành trong quá khứ
    # --------------------------------------------------------------------------
    # Đánh dấu 1 buổi là COMPLETED và tạo điểm danh trong quá khứ
    past_session = c1_extended_sessions[0]
    past_session.session_date = date.today() - timedelta(days=5)
    past_session.status = "COMPLETED"
    gr = GradeRecord(
        class_id=c1_id,
        student_id=student_1.id,
        attendance_score=10.0,
        result_status="PENDING",
        note="Chuyên cần đầy đủ"
    )
    db.add(gr)
    db.commit()

    # Thực hiện sync_class_schedule lần nữa (giữ teacher_2 cho lớp c1)
    ScheduleService.sync_class_schedule(
        db=db,
        class_id=c1_id,
        teacher_id=teacher_2.id,
        days_of_week=[1, 3],
        start_time="14:00",
        end_time="16:00",
        auto_commit=True
    )

    db.refresh(past_session)
    gr_check = db.query(GradeRecord).filter(GradeRecord.class_id == c1_id, GradeRecord.student_id == student_1.id).first()
    assert_test(13, "Bảo toàn điểm danh và lịch sử buổi đã diễn ra", 
                past_session.status == "COMPLETED" and past_session.teacher_id == teacher_2.id and gr_check is not None and gr_check.attendance_score == 10.0, 
                f"Buổi quá khứ giữ nguyên GV={past_session.teacher_id}, Trạng thái={past_session.status}, Điểm chuyên cần={gr_check.attendance_score if gr_check else 'None'}")

    # --------------------------------------------------------------------------
    # Scenario 14: Học viên chỉ nhìn thấy lịch các lớp mình đã đăng ký hợp lệ
    # --------------------------------------------------------------------------
    # Đăng ký student_1 vào lớp c1, KHÔNG đăng ký vào clong
    cs = ClassStudent(class_id=c1_id, student_id=student_1.id, status="ENROLLED", enrolled_at=date.today())
    db.add(cs)
    db.commit()

    headers_s1 = {"Authorization": f"Bearer {s1_token}"}
    res_s1 = client.get("/api/v1/schedules/personal", headers=headers_s1)
    s1_sessions = res_s1.json().get("data", [])
    has_c1 = any(s["class_id"] == c1_id for s in s1_sessions)
    has_clong = any(s["class_id"] == clong_id for s in s1_sessions)

    # Test filtering by specific class_id
    res_s1_filtered = client.get(f"/api/v1/schedules/personal?class_id={c1_id}", headers=headers_s1)
    s1_c1_only = all(s["class_id"] == c1_id for s in res_s1_filtered.json().get("data", []))

    assert_test(14, "Học viên chỉ nhìn thấy lịch các lớp đã đăng ký", 
                has_c1 and not has_clong and s1_c1_only, 
                f"Thấy lớp đã enroll: {has_c1}, Không thấy lớp chưa enroll: {not has_clong}")

    # --------------------------------------------------------------------------
    # Scenario 15: Giáo viên chỉ nhìn thấy lịch các lớp mình phụ trách
    # --------------------------------------------------------------------------
    res_t1 = client.get("/api/v1/schedules/personal", headers={"Authorization": f"Bearer {t1_token}"})
    t1_schedules = res_t1.json().get("data", [])
    # teacher_1 phụ trách clong, teacher_2 phụ trách c1
    t1_has_clong = any(s["class_id"] == clong_id for s in t1_schedules)
    t1_has_c1 = any(s["class_id"] == c1_id for s in t1_schedules)
    assert_test(15, "Giáo viên chỉ nhìn thấy lịch các lớp mình phụ trách", 
                t1_has_clong and not t1_has_c1, 
                f"GV1 thấy lớp phụ trách: {t1_has_clong}, Không thấy lớp của GV2: {not t1_has_c1}")

    # --------------------------------------------------------------------------
    # Scenario 16: ADMIN và ACADEMIC_STAFF xem được toàn bộ dữ liệu theo quyền
    # --------------------------------------------------------------------------
    res_admin_all = client.get("/api/v1/schedules/", headers=headers_admin)
    admin_data = res_admin_all.json().get("data", [])
    admin_sees_both = any(s["class_id"] == c1_id for s in admin_data) and any(s["class_id"] == clong_id for s in admin_data)
    assert_test(16, "ADMIN / NVHV xem được toàn bộ lịch các lớp", 
                res_admin_all.status_code == 200 and admin_sees_both, 
                f"Tổng số buổi Admin xem: {len(admin_data)}")

    # --------------------------------------------------------------------------
    # Scenario 17: Cập nhật lớp phản ánh ngay trên thời khóa biểu không cần reload app
    # --------------------------------------------------------------------------
    # Cập nhật slot thời gian qua API update_class
    res_update_api = client.put(
        f"/api/v1/classes/{c1_id}",
        json={"start_time": "18:00", "end_time": "20:00", "slot_name": "Ca tối (18:00 - 20:00)"},
        headers=headers_admin
    )
    res_sched_check = client.get(f"/api/v1/schedules/?class_id={c1_id}", headers=headers_admin)
    future_sessions = [s for s in res_sched_check.json().get("data", []) if s["status"] != "COMPLETED"]
    updated_instantly = all(s["start_time"] == "18:00" and s["end_time"] == "20:00" for s in future_sessions)
    assert_test(17, "Cập nhật phản ánh ngay tức thì trên API thời khóa biểu", 
                res_update_api.status_code == 200 and updated_instantly, 
                f"Tất cả buổi tương lai cập nhật ngay lập tức: {updated_instantly}")

    db.close()
    engine.dispose()

    print("\n" + "=" * 80)
    print(f"AUDIT SUMMARY: {passed} PASSED, {failed} FAILED out of 17 SCENARIOS")
    print("=" * 80)

    # Cleanup isolated test database
    if os.path.exists(ISOLATED_DB):
        try:
            os.remove(ISOLATED_DB)
            print(f"✓ Cleaned up isolated test database: {ISOLATED_DB}")
        except Exception as e:
            print(f"Notice: isolated db cleanup: {e}")

    return passed == 17 and failed == 0

if __name__ == "__main__":
    success = run_17_scenarios()
    sys.exit(0 if success else 1)
