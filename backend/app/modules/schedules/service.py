from typing import List, Optional
from datetime import date, timedelta
from sqlalchemy.orm import Session
from app.modules.schedules.models import ScheduleSession
from app.modules.classes.models import Class, ClassStudent
from app.modules.classrooms.models import Classroom
from app.modules.teachers.models import Teacher
from app.modules.students.models import Student
from app.core.exceptions import BusinessException, NotFoundException
from app.modules.schedules.schemas import ScheduleSessionCreate, ScheduleSessionUpdate, ScheduleRecurringCreate
from app.modules.schedules.conflict_checker import ScheduleConflictChecker

class ScheduleService:
    @staticmethod
    def _format_session(s: ScheduleSession) -> dict:
        teacher_name = s.teacher.user.full_name if (s.teacher and s.teacher.user) else ""
        class_code = s.session_class.class_code if s.session_class else ""
        course_title = s.session_class.course.title if (s.session_class and s.session_class.course) else ""
        room_code = s.classroom.room_code if s.classroom else ""
        class_start_date = s.session_class.start_date if s.session_class else None
        class_end_date = s.session_class.end_date if s.session_class else None
        return {
            "id": s.id,
            "class_id": s.class_id,
            "class_code": class_code,
            "course_title": course_title,
            "classroom_id": s.classroom_id,
            "room_code": room_code,
            "teacher_id": s.teacher_id,
            "teacher_name": teacher_name,
            "session_date": s.session_date,
            "start_time": s.start_time,
            "end_time": s.end_time,
            "slot_name": s.slot_name,
            "is_confirmed": s.is_confirmed,
            "status": s.status,
            "class_start_date": class_start_date,
            "class_end_date": class_end_date
        }

    @staticmethod
    def create_session(db: Session, data: ScheduleSessionCreate) -> dict:
        # BUG-022: Kiểm tra tồn tại của các foreign keys
        cls = db.query(Class).filter(Class.id == data.class_id, Class.is_deleted == False).first()
        if not cls:
            raise NotFoundException("Lớp học", data.class_id)

        classroom = db.query(Classroom).filter(Classroom.id == data.classroom_id, Classroom.is_deleted == False).first()
        if not classroom:
            raise NotFoundException("Phòng học", data.classroom_id)

        teacher = db.query(Teacher).filter(Teacher.id == data.teacher_id, Teacher.is_deleted == False).first()
        if not teacher:
            raise NotFoundException("Giáo viên", data.teacher_id)

        # Check conflicts first (FR-65)
        has_conflict, c_type, msg = ScheduleConflictChecker.check_conflicts(
            db=db,
            classroom_id=data.classroom_id,
            teacher_id=data.teacher_id,
            session_date=data.session_date,
            start_time=data.start_time,
            end_time=data.end_time,
            class_id=data.class_id
        )
        if has_conflict:
            raise BusinessException(msg)

        session = ScheduleSession(
            class_id=data.class_id,
            classroom_id=data.classroom_id,
            teacher_id=data.teacher_id,
            session_date=data.session_date,
            start_time=data.start_time,
            end_time=data.end_time,
            slot_name=data.slot_name,
            is_confirmed=False,
            status="SCHEDULED"
        )
        db.add(session)
        db.commit()
        db.refresh(session)
        return ScheduleService._format_session(session)

    @staticmethod
    def generate_recurring_sessions(db: Session, data: ScheduleRecurringCreate) -> dict:
        """
        N-05: Tự động sinh danh sách buổi học lặp lại theo tuần cho lớp học từ ngày bắt đầu đến ngày kết thúc
        """
        cls = db.query(Class).filter(Class.id == data.class_id, Class.is_deleted == False).first()
        if not cls:
            raise NotFoundException("Lớp học", data.class_id)

        classroom = db.query(Classroom).filter(Classroom.id == data.classroom_id, Classroom.is_deleted == False).first()
        if not classroom:
            raise NotFoundException("Phòng học", data.classroom_id)

        teacher = db.query(Teacher).filter(Teacher.id == data.teacher_id, Teacher.is_deleted == False).first()
        if not teacher:
            raise NotFoundException("Giáo viên", data.teacher_id)

        effective_start = data.start_date or cls.start_date
        effective_end = data.end_date or cls.end_date

        if not effective_start:
            raise BusinessException("Lớp học chưa xác định ngày bắt đầu.")

        if not effective_end:
            duration = cls.course.duration_weeks if (cls.course and cls.course.duration_weeks) else 12
            effective_end = effective_start + timedelta(weeks=duration)

        if effective_end < effective_start:
            raise BusinessException("Ngày kết thúc không được trước ngày bắt đầu.")

        if not data.days_of_week:
            raise BusinessException("Vui lòng chọn ít nhất một thứ trong tuần để tạo lịch học lặp lại.")

        created_sessions = []
        conflicts = []
        skipped_count = 0

        cur_date = effective_start
        while cur_date <= effective_end:
            if cur_date.weekday() in data.days_of_week:
                # Kiểm tra trùng lặp buổi học đã tồn tại cho lớp vào ngày này và khung giờ này (hỗ trợ nhiều ca/ngày)
                existing = db.query(ScheduleSession).filter(
                    ScheduleSession.class_id == data.class_id,
                    ScheduleSession.session_date == cur_date,
                    ScheduleSession.start_time == data.start_time,
                    ScheduleSession.end_time == data.end_time,
                    ScheduleSession.is_deleted == False
                ).first()
                if existing:
                    skipped_count += 1
                else:
                    # Kiểm tra xung đột phòng học / giáo viên / lớp học
                    has_conflict, c_type, msg = ScheduleConflictChecker.check_conflicts(
                        db=db,
                        classroom_id=data.classroom_id,
                        teacher_id=data.teacher_id,
                        session_date=cur_date,
                        start_time=data.start_time,
                        end_time=data.end_time,
                        class_id=data.class_id
                    )
                    if has_conflict:
                        conflicts.append({
                            "date": str(cur_date),
                            "conflict_type": c_type,
                            "message": msg
                        })
                    else:
                        sess = ScheduleSession(
                            class_id=data.class_id,
                            classroom_id=data.classroom_id,
                            teacher_id=data.teacher_id,
                            session_date=cur_date,
                            start_time=data.start_time,
                            end_time=data.end_time,
                            slot_name=data.slot_name or f"Ca học ({data.start_time} - {data.end_time})",
                            is_confirmed=data.is_confirmed if data.is_confirmed is not None else False,
                            status="SCHEDULED"
                        )
                        db.add(sess)
                        created_sessions.append(sess)
            cur_date += timedelta(days=1)

        db.commit()
        for s in created_sessions:
            db.refresh(s)

        return {
            "class_id": cls.id,
            "class_code": cls.class_code,
            "start_date": str(effective_start),
            "end_date": str(effective_end),
            "created_count": len(created_sessions),
            "skipped_count": skipped_count,
            "conflicts_count": len(conflicts),
            "conflicts": conflicts,
            "sessions": [ScheduleService._format_session(s) for s in created_sessions]
        }

    @staticmethod
    def update_session(db: Session, session_id: int, data: ScheduleSessionUpdate) -> dict:
        session = db.query(ScheduleSession).filter(ScheduleSession.id == session_id, ScheduleSession.is_deleted == False).first()
        if not session:
            raise NotFoundException("Buổi học", session_id)

        if data.classroom_id is not None:
            classroom = db.query(Classroom).filter(Classroom.id == data.classroom_id, Classroom.is_deleted == False).first()
            if not classroom:
                raise NotFoundException("Phòng học", data.classroom_id)

        if data.teacher_id is not None:
            teacher = db.query(Teacher).filter(Teacher.id == data.teacher_id, Teacher.is_deleted == False).first()
            if not teacher:
                raise NotFoundException("Giáo viên", data.teacher_id)

        classroom_id = data.classroom_id or session.classroom_id
        teacher_id = data.teacher_id or session.teacher_id
        session_date = data.session_date or session.session_date
        start_time = data.start_time or session.start_time
        end_time = data.end_time or session.end_time

        # FR-62: Kiểm tra lại xung đột trước khi lưu điều chỉnh
        has_conflict, c_type, msg = ScheduleConflictChecker.check_conflicts(
            db=db,
            classroom_id=classroom_id,
            teacher_id=teacher_id,
            session_date=session_date,
            start_time=start_time,
            end_time=end_time,
            exclude_session_id=session_id,
            class_id=session.class_id
        )
        if has_conflict:
            raise BusinessException(msg)

        for field, value in data.model_dump(exclude_unset=True).items():
            setattr(session, field, value)

        db.commit()
        db.refresh(session)
        return ScheduleService._format_session(session)

    @staticmethod
    def sync_class_schedule(
        db: Session,
        class_id: int,
        teacher_id: Optional[int] = None,
        classroom_id: Optional[int] = None,
        days_of_week: Optional[List[int]] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        slot_name: Optional[str] = None,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        is_confirmed: Optional[bool] = None,
        auto_commit: bool = True,
        replace_existing_uncompleted: bool = False
    ) -> dict:
        """
        Đồng bộ thông minh và an toàn lịch học của lớp:
        1. BẢO TOÀN LỊCH SỬ: Các buổi học trong quá khứ (< today) hoặc đã hoàn thành (status == 'COMPLETED')
           được giữ nguyên 100%, không xóa, không sửa.
        2. ĐỒNG BỘ BUỔI HỌC TƯƠNG LAI (session_date >= today, status != 'COMPLETED', is_deleted == False):
           - Nếu thay đổi giáo viên: Cập nhật teacher_id cho các buổi tương lai (kiểm tra xung đột giáo viên).
           - Nếu thay đổi phòng học: Cập nhật classroom_id cho các buổi tương lai (kiểm tra xung đột phòng).
           - Nếu thay đổi giờ học: Cập nhật start_time / end_time cho các buổi tương lai (kiểm tra xung đột).
           - Nếu thay đổi ngày bắt đầu / kết thúc:
             + Buổi học tương lai vượt quá end_date mới hoặc trước start_date mới sẽ được hủy/xóa mềm.
             + Nếu end_date mới kéo dài hơn: Sinh bổ sung các buổi học lặp lại tới end_date mới.
           - Nếu thay đổi thứ học (days_of_week):
             + Các buổi tương lai không thuộc thứ học mới sẽ được xóa mềm.
             + Sinh bổ sung các buổi học tương lai cho thứ học mới.
        3. TRANSACTION AN TOÀN: Nếu phát hiện bất kỳ xung đột nào, raise BusinessException và rollback!
        """
        cls = db.query(Class).filter(Class.id == class_id, Class.is_deleted == False).first()
        if not cls:
            raise NotFoundException("Lớp học", class_id)

        today = date.today()
        eff_start = start_date or cls.start_date
        eff_end = end_date or cls.end_date
        eff_teacher_id = teacher_id if teacher_id is not None else cls.teacher_id

        if not eff_start:
            eff_start = cls.opening_date or today
        if not eff_end:
            weeks = cls.course.duration_weeks if (cls.course and cls.course.duration_weeks) else 12
            eff_end = eff_start + timedelta(weeks=weeks)

        if eff_end < eff_start:
            raise BusinessException("Ngày kết thúc không được trước ngày bắt đầu.")

        # Lấy tất cả buổi học hiện có chưa bị xóa của lớp
        existing_sessions = db.query(ScheduleSession).filter(
            ScheduleSession.class_id == class_id,
            ScheduleSession.is_deleted == False
        ).order_by(ScheduleSession.session_date.asc(), ScheduleSession.start_time.asc()).all()

        eff_classroom_id = classroom_id
        if eff_classroom_id is None and existing_sessions:
            eff_classroom_id = existing_sessions[0].classroom_id
        if eff_classroom_id is None:
            first_room = db.query(Classroom).filter(Classroom.is_deleted == False).first()
            eff_classroom_id = first_room.id if first_room else 1

        if not eff_teacher_id and existing_sessions:
            for s in existing_sessions:
                if s.teacher_id:
                    eff_teacher_id = s.teacher_id
                    break
        if not eff_teacher_id:
            first_teacher = db.query(Teacher).filter(Teacher.is_deleted == False).first()
            eff_teacher_id = first_teacher.id if first_teacher else 1

        # Xác định target slots cần đồng bộ:
        # BUG-020: Hỗ trợ một lớp có nhiều ca/buổi trong cùng một ngày.
        # - Nếu caller truyền tường minh start_time và end_time:
        #   Chỉ đồng bộ khung giờ đó (các khung giờ khác của lớp trong ngày được bảo toàn nguyên vẹn).
        # - Nếu caller không truyền start_time và end_time:
        #   Đồng bộ tất cả các khung giờ độc lập hiện có của lớp (hoặc mặc định nếu chưa có buổi nào).
        existing_slot_pairs = {(s.start_time, s.end_time) for s in existing_sessions}
        is_explicit_slot = (start_time is not None and end_time is not None)

        if is_explicit_slot:
            eff_start_time = start_time
            eff_end_time = end_time
            eff_slot_name = slot_name or f"Ca học ({eff_start_time} - {eff_end_time})"
            target_slots = [(eff_start_time, eff_end_time, eff_slot_name)]
            eff_days = days_of_week if days_of_week is not None else [0, 2]
        else:
            if existing_sessions:
                # Lấy danh sách các khung giờ độc lập hiện có của lớp
                distinct_slots_dict = {}
                for s in existing_sessions:
                    k = (s.start_time, s.end_time)
                    if k not in distinct_slots_dict:
                        distinct_slots_dict[k] = s.slot_name or f"Ca học ({s.start_time} - {s.end_time})"
                target_slots = [(k[0], k[1], distinct_slots_dict[k]) for k in sorted(distinct_slots_dict.keys())]
                eff_start_time = target_slots[0][0]
                eff_end_time = target_slots[0][1]
                eff_slot_name = target_slots[0][2]
                eff_days = days_of_week if days_of_week is not None else sorted(list({s.session_date.weekday() for s in existing_sessions}))
            else:
                eff_start_time = "18:00"
                eff_end_time = "20:00"
                eff_slot_name = slot_name or "Ca tối (18:00 - 20:00)"
                target_slots = [(eff_start_time, eff_end_time, eff_slot_name)]
                eff_days = days_of_week if days_of_week is not None else [0, 2]

        target_slot_pairs = {(st, et) for (st, et, _) in target_slots}

        # Phân loại và bảo toàn lịch sử:
        # - Buổi COMPLETED: Giữ nguyên 100%, không xóa, không sửa.
        # - Buổi UNCOMPLETED:
        #   + Nằm ngoài [eff_start, eff_end]: Xóa mềm (is_deleted = True).
        #   + Nếu replace_existing_uncompleted=True (từ ClassService.update_class khi sửa lịch toàn diện):
        #       * Nếu session_date.weekday() không thuộc eff_days: Xóa mềm.
        #       * Ngược lại: Chuyển sang ca mới.
        #   + Nếu thuộc target_slots:
        #       * Nếu session_date.weekday() không thuộc eff_days: Xóa mềm.
        #       * Ngược lại: Lưu vào map theo (session_date, start_time, end_time) để tái sử dụng/cập nhật.
        #   + Nếu KHÔNG thuộc target_slots: Giữ nguyên hoàn toàn (không bị xóa bởi ca học khác).
        completed_sessions = [s for s in existing_sessions if s.status == "COMPLETED"]
        completed_keys = {(s.session_date, s.start_time, s.end_time) for s in completed_sessions}

        uncompleted_sessions = [s for s in existing_sessions if s.status != "COMPLETED"]
        slot_sessions_to_update = {}

        for s in uncompleted_sessions:
            if s.session_date < eff_start or s.session_date > eff_end:
                s.is_deleted = True
            elif replace_existing_uncompleted and len(existing_slot_pairs) <= 1:
                if s.session_date.weekday() not in eff_days:
                    s.is_deleted = True
                else:
                    slot_sessions_to_update[(s.session_date, eff_start_time, eff_end_time)] = s
            elif (s.start_time, s.end_time) in target_slot_pairs:
                if s.session_date.weekday() not in eff_days:
                    s.is_deleted = True
                else:
                    slot_sessions_to_update[(s.session_date, s.start_time, s.end_time)] = s
            # else: thuộc slot khác nằm trong khoảng [eff_start, eff_end] -> giữ nguyên!

        updated_count = 0
        created_count = 0

        # Lặp từng slot trong target_slots và từng ngày trong khoảng [eff_start, eff_end]
        for (slot_st, slot_et, slot_nm) in target_slots:
            cur_date = eff_start
            while cur_date <= eff_end:
                if cur_date.weekday() in eff_days:
                    session_key = (cur_date, slot_st, slot_et)
                    if session_key in slot_sessions_to_update:
                        sess = slot_sessions_to_update[session_key]
                        # Kiểm tra xung đột trước khi cập nhật
                        has_conflict, c_type, msg = ScheduleConflictChecker.check_conflicts(
                            db=db,
                            classroom_id=eff_classroom_id,
                            teacher_id=eff_teacher_id,
                            session_date=cur_date,
                            start_time=slot_st,
                            end_time=slot_et,
                            exclude_session_id=sess.id,
                            class_id=class_id
                        )
                        if has_conflict:
                            raise BusinessException(f"Không thể đồng bộ lịch vào ngày {cur_date} ({slot_st}-{slot_et}): {msg}")

                        sess.classroom_id = eff_classroom_id
                        sess.teacher_id = eff_teacher_id
                        sess.start_time = slot_st
                        sess.end_time = slot_et
                        sess.slot_name = slot_nm
                        if is_confirmed is not None:
                            sess.is_confirmed = is_confirmed
                        updated_count += 1

                    elif session_key in completed_keys:
                        # Buổi học đã hoàn thành -> bảo toàn không tạo lại
                        pass
                    else:
                        # Kiểm tra xem có buổi học nào khác chưa xóa của lớp bị trùng chính xác hay không
                        existing_exact = db.query(ScheduleSession).filter(
                            ScheduleSession.class_id == class_id,
                            ScheduleSession.session_date == cur_date,
                            ScheduleSession.start_time == slot_st,
                            ScheduleSession.end_time == slot_et,
                            ScheduleSession.is_deleted == False
                        ).first()
                        if not existing_exact:
                            has_conflict, c_type, msg = ScheduleConflictChecker.check_conflicts(
                                db=db,
                                classroom_id=eff_classroom_id,
                                teacher_id=eff_teacher_id,
                                session_date=cur_date,
                                start_time=slot_st,
                                end_time=slot_et,
                                class_id=class_id
                            )
                            if has_conflict:
                                raise BusinessException(f"Không thể thêm buổi học mới vào ngày {cur_date} ({slot_st}-{slot_et}): {msg}")

                            new_sess = ScheduleSession(
                                class_id=class_id,
                                classroom_id=eff_classroom_id,
                                teacher_id=eff_teacher_id,
                                session_date=cur_date,
                                start_time=slot_st,
                                end_time=slot_et,
                                slot_name=slot_nm,
                                is_confirmed=is_confirmed if is_confirmed is not None else False,
                                status="SCHEDULED"
                            )
                            db.add(new_sess)
                            created_count += 1
                cur_date += timedelta(days=1)

        if auto_commit:
            db.commit()

        return {
            "class_id": class_id,
            "updated_count": updated_count,
            "created_count": created_count,
            "classroom_id": eff_classroom_id,
            "teacher_id": eff_teacher_id,
            "days_of_week": eff_days,
            "start_time": eff_start_time,
            "end_time": eff_end_time,
            "start_date": str(eff_start),
            "end_date": str(eff_end)
        }

    @staticmethod
    def list_sessions(
        db: Session, 
        class_id: Optional[int] = None, 
        teacher_id: Optional[int] = None,
        classroom_id: Optional[int] = None,
        from_date: Optional[date] = None,
        to_date: Optional[date] = None
    ) -> List[dict]:
        q = db.query(ScheduleSession).join(Class, ScheduleSession.class_id == Class.id).filter(
            ScheduleSession.is_deleted == False,
            Class.is_deleted == False,
            (Class.start_date == None) | (ScheduleSession.session_date >= Class.start_date),
            (Class.end_date == None) | (ScheduleSession.session_date <= Class.end_date)
        )
        if class_id:
            q = q.filter(ScheduleSession.class_id == class_id)
        if teacher_id:
            q = q.filter(ScheduleSession.teacher_id == teacher_id)
        if classroom_id:
            q = q.filter(ScheduleSession.classroom_id == classroom_id)
        if from_date:
            q = q.filter(ScheduleSession.session_date >= from_date)
        if to_date:
            q = q.filter(ScheduleSession.session_date <= to_date)
        q = q.order_by(ScheduleSession.session_date.asc(), ScheduleSession.start_time.asc())
        return [ScheduleService._format_session(s) for s in q.all()]

    @staticmethod
    def confirm_schedule(db: Session, class_id: int) -> bool:
        """FR-66: Xác nhận thời khóa biểu của lớp để đưa vào áp dụng chính thức"""
        sessions = db.query(ScheduleSession).filter(
            ScheduleSession.class_id == class_id,
            ScheduleSession.is_deleted == False
        ).all()
        if not sessions:
            raise BusinessException("Lớp học này chưa có buổi học nào trong thời khóa biểu.")
        
        for s in sessions:
            s.is_confirmed = True
        db.commit()
        return True

    @staticmethod
    def cancel_session(db: Session, session_id: int) -> bool:
        """FR-67: Hủy buổi học / thời khóa biểu"""
        session = db.query(ScheduleSession).filter(ScheduleSession.id == session_id, ScheduleSession.is_deleted == False).first()
        if not session:
            raise NotFoundException("Buổi học", session_id)
        if session.status == "COMPLETED":
            raise BusinessException("Không thể hủy buổi học đã hoàn thành.")
        session.status = "CANCELLED"
        db.commit()
        return True

    @staticmethod
    def delete_session(db: Session, session_id: int) -> bool:
        """Xóa buổi học khỏi thời khóa biểu"""
        session = db.query(ScheduleSession).filter(ScheduleSession.id == session_id).first()
        if not session:
            raise NotFoundException("Buổi học", session_id)
        if session.status == "COMPLETED":
            raise BusinessException("Không thể xóa buổi học đã hoàn thành.")
        session.is_deleted = True
        db.commit()
        return True

    @staticmethod
    def get_personal_schedule(
        db: Session, 
        user_id: int, 
        role: str,
        class_id: Optional[int] = None,
        from_date: Optional[date] = None,
        to_date: Optional[date] = None
    ) -> List[dict]:
        """FR-68: Xem thời khóa biểu cá nhân theo vai trò (Teacher / Student / Parent)
        Hiển thị toàn bộ lịch học/dạy trong phạm vi start_date -> end_date của lớp học, không giới hạn số tuần.
        """
        if role == "TEACHER":
            teacher = db.query(Teacher).filter(Teacher.user_id == user_id, Teacher.is_deleted == False).first()
            if not teacher:
                return []
            q = db.query(ScheduleSession).join(Class, ScheduleSession.class_id == Class.id).filter(
                ScheduleSession.teacher_id == teacher.id,
                ScheduleSession.status != "CANCELLED",
                ScheduleSession.is_deleted == False,
                Class.is_deleted == False,
                (Class.start_date == None) | (ScheduleSession.session_date >= Class.start_date),
                (Class.end_date == None) | (ScheduleSession.session_date <= Class.end_date)
            )
            if class_id:
                q = q.filter(ScheduleSession.class_id == class_id)
            if from_date:
                q = q.filter(ScheduleSession.session_date >= from_date)
            if to_date:
                q = q.filter(ScheduleSession.session_date <= to_date)
            sessions = q.order_by(ScheduleSession.session_date.asc(), ScheduleSession.start_time.asc()).all()
            return [ScheduleService._format_session(s) for s in sessions]

        elif role == "STUDENT":
            student = db.query(Student).filter(Student.user_id == user_id, Student.is_deleted == False).first()
            if not student:
                return []
            # Tìm các lớp học viên đang tham gia
            enrolled_classes = db.query(ClassStudent.class_id).filter(
                ClassStudent.student_id == student.id,
                ClassStudent.status == "ENROLLED",
                ClassStudent.is_deleted == False
            ).all()
            class_ids = [c[0] for c in enrolled_classes]
            if not class_ids:
                return []
            if class_id is not None:
                if class_id not in class_ids:
                    return []
                class_ids = [class_id]

            q = db.query(ScheduleSession).join(Class, ScheduleSession.class_id == Class.id).filter(
                ScheduleSession.class_id.in_(class_ids),
                ScheduleSession.status != "CANCELLED",
                ScheduleSession.is_deleted == False,
                Class.is_deleted == False,
                (Class.start_date == None) | (ScheduleSession.session_date >= Class.start_date),
                (Class.end_date == None) | (ScheduleSession.session_date <= Class.end_date)
            )
            if from_date:
                q = q.filter(ScheduleSession.session_date >= from_date)
            if to_date:
                q = q.filter(ScheduleSession.session_date <= to_date)
            sessions = q.order_by(ScheduleSession.session_date.asc(), ScheduleSession.start_time.asc()).all()
            return [ScheduleService._format_session(s) for s in sessions]

        elif role == "PARENT":
            from app.modules.progression_parent.models import ParentStudent
            wards = db.query(ParentStudent.student_id).filter(
                ParentStudent.parent_user_id == user_id,
                ParentStudent.is_deleted == False
            ).all()
            ward_ids = [w[0] for w in wards]
            if not ward_ids:
                return []
            enrolled_classes = db.query(ClassStudent.class_id).filter(
                ClassStudent.student_id.in_(ward_ids),
                ClassStudent.status == "ENROLLED",
                ClassStudent.is_deleted == False
            ).all()
            class_ids = [c[0] for c in enrolled_classes]
            if not class_ids:
                return []
            if class_id is not None:
                if class_id not in class_ids:
                    return []
                class_ids = [class_id]

            q = db.query(ScheduleSession).join(Class, ScheduleSession.class_id == Class.id).filter(
                ScheduleSession.class_id.in_(class_ids),
                ScheduleSession.status != "CANCELLED",
                ScheduleSession.is_deleted == False,
                Class.is_deleted == False,
                (Class.start_date == None) | (ScheduleSession.session_date >= Class.start_date),
                (Class.end_date == None) | (ScheduleSession.session_date <= Class.end_date)
            )
            if from_date:
                q = q.filter(ScheduleSession.session_date >= from_date)
            if to_date:
                q = q.filter(ScheduleSession.session_date <= to_date)
            sessions = q.order_by(ScheduleSession.session_date.asc(), ScheduleSession.start_time.asc()).all()
            return [ScheduleService._format_session(s) for s in sessions]
        
        return []

