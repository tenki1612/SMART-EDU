import React, { useEffect, useState, useMemo } from 'react';
import { createPortal } from 'react-dom';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';
import { useConfirm } from '../context/ConfirmDialogContext';
import { useHeaderSlot } from '../context/HeaderSlotContext';
import { schedulesApi, classroomsApi, teachersApi, classesApi } from '../services/api';
import {
  CalendarDays, AlertTriangle, CheckCircle, CheckCircle2, Clock, MapPin, UserCheck, Calendar,
  ShieldCheck, Plus, Edit2, Trash2, ChevronLeft, ChevronRight,
  LayoutGrid, List, Ban, X, Filter, Sparkles, Search, BookOpen, GraduationCap,
  ChevronDown, Check, RotateCcw
} from 'lucide-react';

// Helper to safely format Date to YYYY-MM-DD in local timezone (avoids UTC toISOString shift)
const toLocalDateStr = (date) => {
  if (!date) return '';
  const d = date instanceof Date ? date : new Date(date);
  if (isNaN(d.getTime())) return '';
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
};

export const SchedulesView = () => {
  const { user } = useAuth();
  const toast = useToast();
  const confirm = useConfirm();
  const headerSlot = useHeaderSlot();
  const canManage = ['ADMIN', 'ACADEMIC_STAFF'].includes(user?.role || '');
  const isTeacher = user?.role === 'TEACHER';
  const isStudent = user?.role === 'STUDENT';
  const isParent = user?.role === 'PARENT';

  // Data states
  const [schedules, setSchedules] = useState([]);
  const [classrooms, setClassrooms] = useState([]);
  const [teachers, setTeachers] = useState([]);
  const [classes, setClasses] = useState([]);
  const classesList = classes;
  const [loading, setLoading] = useState(false);

  // View & Filter states
  const isAdmin = canManage;
  const [viewMode, setViewMode] = useState(canManage ? 'list' : 'grid'); // Admin & NVHV mặc định list
  const [showPersonalOnly, setShowPersonalOnly] = useState(false);
  const [historyFilter, setHistoryFilter] = useState('all'); // 'all' | 'upcoming' | 'past'
  const [selectedClassId, setSelectedClassId] = useState('');
  const [selectedTeacherId, setSelectedTeacherId] = useState('');
  const [selectedClassroomId, setSelectedClassroomId] = useState('');
  const [searchTerm, setSearchTerm] = useState('');
  const [showTeacherDropdown, setShowTeacherDropdown] = useState(false);
  const [showClassDropdown, setShowClassDropdown] = useState(false);
  const [showClassroomDropdown, setShowClassroomDropdown] = useState(false);

  // Weekly Timetable Navigation (starts from current week's Monday)
  const [currentWeekStart, setCurrentWeekStart] = useState(() => {
    const now = new Date();
    const day = now.getDay();
    const diff = (day === 0 ? -6 : 1) - day; // Monday
    const monday = new Date(now);
    monday.setDate(now.getDate() + diff);
    monday.setHours(0, 0, 0, 0);
    return monday;
  });

  // Modals
  const [showAddModal, setShowAddModal] = useState(false);
  const [addMode, setAddMode] = useState('single'); // 'single' | 'recurring'
  const [showEditModal, setShowEditModal] = useState(false);
  const [editingSession, setEditingSession] = useState(null);

  // Monthly Calendar Navigation
  const [currentMonth, setCurrentMonth] = useState(() => {
    const now = new Date();
    return new Date(now.getFullYear(), now.getMonth(), 1);
  });

  // Form states
  const [addForm, setAddForm] = useState({
    class_id: '',
    classroom_id: '',
    teacher_id: '',
    session_date: toLocalDateStr(new Date()),
    start_time: '18:00',
    end_time: '20:00',
    slot_name: 'Ca tối (18:00 - 20:00)',
  });

  // Recurring Form state for whole semester / class period
  const [recurringForm, setRecurringForm] = useState({
    class_id: '',
    classroom_id: '',
    teacher_id: '',
    days_of_week: [0, 2], // 0=T2, 2=T4 default
    start_time: '18:00',
    end_time: '20:00',
    slot_name: 'Ca tối (18:00 - 20:00)',
    start_date: '',
    end_date: '',
    is_confirmed: true,
  });

  const [editForm, setEditForm] = useState({
    classroom_id: '',
    teacher_id: '',
    session_date: '',
    start_time: '',
    end_time: '',
    slot_name: '',
    status: 'ACTIVE',
  });

  // Modal Conflict check result
  const [modalConflict, setModalConflict] = useState(null);

  // Live Conflict Checker Bar Form
  const [checkForm, setCheckForm] = useState({
    classroom_id: 1,
    teacher_id: 1,
    session_date: toLocalDateStr(new Date()),
    start_time: '18:00',
    end_time: '20:00',
  });
  const [conflictResult, setConflictResult] = useState(null);

  // Preset time slots
  const TIME_SLOTS = [
    { label: 'Ca sáng (08:00 - 10:00)', start: '08:00', end: '10:00' },
    { label: 'Ca chiều (14:00 - 16:00)', start: '14:00', end: '16:00' },
    { label: 'Ca tối (18:00 - 20:00)', start: '18:00', end: '20:00' },
    { label: 'Ca tối 2 (20:00 - 22:00)', start: '20:00', end: '22:00' },
  ];

  const loadData = async () => {
    setLoading(true);
    try {
      // Phụ huynh cũng chỉ xem lịch của con mình (backend đã hỗ trợ scope PARENT).
      const fetchPersonal = isTeacher || isStudent || isParent || showPersonalOnly;
      const [resSchedules, resRooms, resTeachers, resClasses] = await Promise.all([
        fetchPersonal ? schedulesApi.getPersonal() : schedulesApi.list(),
        classroomsApi.list().catch(() => ({ data: [] })),
        teachersApi.list().catch(() => ({ data: [] })),
        classesApi.list(isTeacher ? { my_classes: true } : {}).catch(() => ({ data: [] })),
      ]);
      setSchedules(resSchedules?.data || []);
      setClassrooms(resRooms?.data || []);
      setTeachers(resTeachers?.data || []);
      setClasses(resClasses?.data || []);

      if (resRooms.data?.length > 0 && !addForm.classroom_id) {
        setAddForm(prev => ({
          ...prev,
          classroom_id: resRooms.data[0].id,
          teacher_id: resTeachers.data?.[0]?.id || '',
          class_id: resClasses.data?.[0]?.id || '',
        }));
        setCheckForm(prev => ({
          ...prev,
          classroom_id: resRooms.data[0].id,
          teacher_id: resTeachers.data?.[0]?.id || 1,
        }));
      }
    } catch (e) {
      console.error(e);
      toast.error('Lỗi tải dữ liệu lịch học: ' + e.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadData();
  }, [showPersonalOnly]);

  // Compute 7 days for the current week
  const weekDays = useMemo(() => {
    const days = [];
    for (let i = 0; i < 7; i++) {
      const d = new Date(currentWeekStart);
      d.setDate(currentWeekStart.getDate() + i);
      days.push(d);
    }
    return days;
  }, [currentWeekStart]);

  const todayStr = useMemo(() => toLocalDateStr(new Date()), []);

  // Close filter dropdowns when clicking outside
  useEffect(() => {
    const handleClickOutside = (e) => {
      if (!e.target.closest('.schedule-filter-dropdown')) {
        setShowTeacherDropdown(false);
        setShowClassDropdown(false);
        setShowClassroomDropdown(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  // Distinct list for Teacher filter button (strictly TEACHER role only from teachersApi)
  const availableTeachers = useMemo(() => {
    return (teachers || [])
      .filter(t => t && t.full_name)
      .map(t => ({ id: t.id, name: t.full_name, code: t.teacher_code || '' }))
      .sort((a, b) => a.name.localeCompare(b.name, 'vi'));
  }, [teachers]);

  // Distinct list for Class filter button
  const availableClasses = useMemo(() => {
    return (classes || [])
      .filter(c => c && (c.id || c.class_code))
      .map(c => ({
        id: c.id,
        code: c.class_code || `Lớp ${c.id}`,
        name: c.course_title ? `${c.class_code} - ${c.course_title}` : (c.class_code || `Lớp ${c.id}`)
      }))
      .sort((a, b) => (a.code || '').localeCompare(b.code || '', 'vi'));
  }, [classes]);

  // Distinct list for Classroom filter button
  const availableClassrooms = useMemo(() => {
    return (classrooms || [])
      .filter(r => r && (r.id || r.room_code))
      .map(r => ({
        id: r.id,
        code: r.room_code || `Phòng ${r.id}`,
        name: r.room_code ? `${r.room_code} - ${r.room_name || 'Phòng học'}` : `Phòng ${r.id}`
      }))
      .sort((a, b) => (a.code || '').localeCompare(b.code || '', 'vi'));
  }, [classrooms]);

  // Auto-align weekly grid & month calendar to the selected class schedule
  useEffect(() => {
    if (!selectedClassId) return;
    const targetSessions = schedules.filter(s => String(s.class_id) === String(selectedClassId));
    let targetDateStr = null;
    if (targetSessions.length > 0) {
      const upcoming = targetSessions
        .filter(s => s.session_date >= todayStr)
        .sort((a, b) => a.session_date.localeCompare(b.session_date));
      if (upcoming.length > 0) {
        targetDateStr = upcoming[0].session_date;
      } else {
        const sorted = [...targetSessions].sort((a, b) => a.session_date.localeCompare(b.session_date));
        targetDateStr = sorted[0].session_date;
      }
    } else {
      const cls = classes.find(c => String(c.id) === String(selectedClassId));
      if (cls && cls.start_date) {
        targetDateStr = cls.start_date;
      }
    }

    if (targetDateStr) {
      const targetDate = new Date(targetDateStr + 'T00:00:00');
      if (!isNaN(targetDate.getTime())) {
        const day = targetDate.getDay();
        const diff = (day === 0 ? -6 : 1) - day;
        const monday = new Date(targetDate);
        monday.setDate(targetDate.getDate() + diff);
        monday.setHours(0, 0, 0, 0);
        setCurrentWeekStart(monday);
        setCurrentMonth(new Date(targetDate.getFullYear(), targetDate.getMonth(), 1));
      }
    }
  }, [selectedClassId, schedules, classes, todayStr]);

  // Compute semester bounds and weeks across all sessions
  const semesterInfo = useMemo(() => {
    if (!schedules.length && !classes.length) {
      return { minDate: null, maxDate: null, weeks: [] };
    }
    let minDate = null;
    let maxDate = null;
    (schedules || []).forEach(s => {
      const start = s.class_start_date || s.session_date;
      const end = s.class_end_date || s.session_date;
      if (start && (!minDate || start < minDate)) minDate = start;
      if (end && (!maxDate || end > maxDate)) maxDate = end;
      if (s.session_date && (!minDate || s.session_date < minDate)) minDate = s.session_date;
      if (s.session_date && (!maxDate || s.session_date > maxDate)) maxDate = s.session_date;
    });

    // Mở rộng phạm vi tuần theo thời gian bắt đầu và kết thúc của các lớp học
    (classes || []).forEach(c => {
      if (c && c.start_date && (!minDate || c.start_date < minDate)) minDate = c.start_date;
      if (c && c.end_date && (!maxDate || c.end_date > maxDate)) maxDate = c.end_date;
    });

    if (!minDate || !maxDate) {
      return { minDate: null, maxDate: null, weeks: [] };
    }

    const minD = new Date(minDate + 'T00:00:00');
    const dayMin = minD.getDay();
    const diffMin = (dayMin === 0 ? -6 : 1) - dayMin;
    const firstMonday = new Date(minD);
    firstMonday.setDate(minD.getDate() + diffMin);
    firstMonday.setHours(0, 0, 0, 0);

    const maxD = new Date(maxDate + 'T00:00:00');
    const weeks = [];
    let curMon = new Date(firstMonday);
    let weekIndex = 1;

    while (curMon <= maxD || weeks.length === 0) {
      const sun = new Date(curMon);
      sun.setDate(curMon.getDate() + 6);
      weeks.push({
        index: weekIndex,
        start: new Date(curMon),
        end: sun,
        startStr: toLocalDateStr(curMon),
        endStr: toLocalDateStr(sun),
        label: `Tuần ${weekIndex} (${curMon.toLocaleDateString('vi-VN', { day: '2-digit', month: '2-digit' })} - ${sun.toLocaleDateString('vi-VN', { day: '2-digit', month: '2-digit' })})`,
      });
      curMon.setDate(curMon.getDate() + 7);
      weekIndex++;
      if (weekIndex > 60) break;
    }

    return { minDate, maxDate, weeks };
  }, [schedules, classes]);

  // Base filtered schedules by Search text, Teacher, Classroom, and Class
  const baseFilteredSchedules = useMemo(() => {
    return schedules.filter(s => {
      // 1. Text search
      if (searchTerm.trim()) {
        const term = searchTerm.trim().toLowerCase();
        const matchClass = s.class_code?.toLowerCase().includes(term);
        const matchCourse = s.course_title?.toLowerCase().includes(term);
        const matchTeacher = s.teacher_name?.toLowerCase().includes(term);
        const matchRoom = s.room_code?.toLowerCase().includes(term);
        if (!matchClass && !matchCourse && !matchTeacher && !matchRoom) {
          return false;
        }
      }

      // 2. Filter by Teacher
      if (selectedTeacherId) {
        if (String(s.teacher_id) !== String(selectedTeacherId)) {
          return false;
        }
      }

      // 3. Filter by Class
      if (selectedClassId) {
        if (String(s.class_id) !== String(selectedClassId)) {
          return false;
        }
      }

      // 4. Filter by Classroom
      if (selectedClassroomId) {
        if (String(s.classroom_id) !== String(selectedClassroomId)) {
          return false;
        }
      }

      return true;
    });
  }, [schedules, searchTerm, selectedTeacherId, selectedClassId, selectedClassroomId]);

  // Filtered schedules for list view (applying historyFilter) or grid/month view
  const filteredSchedules = useMemo(() => {
    if (viewMode !== 'list') return baseFilteredSchedules;
    if (historyFilter === 'upcoming') {
      return baseFilteredSchedules.filter(s => s.session_date >= todayStr);
    }
    if (historyFilter === 'past') {
      return baseFilteredSchedules.filter(s => s.session_date < todayStr);
    }
    return baseFilteredSchedules;
  }, [baseFilteredSchedules, historyFilter, viewMode, todayStr]);

  // Counts for tabs (scoped to active search/teacher/class/room filters)
  const upcomingCount = useMemo(() => {
    return baseFilteredSchedules.filter(s => s.session_date >= todayStr).length;
  }, [baseFilteredSchedules, todayStr]);

  const pastCount = useMemo(() => {
    return baseFilteredSchedules.filter(s => s.session_date < todayStr).length;
  }, [baseFilteredSchedules, todayStr]);

  const confirmedCount = useMemo(() => {
    return baseFilteredSchedules.filter(s => s.is_confirmed).length;
  }, [baseFilteredSchedules]);

  const allCount = useMemo(() => {
    return baseFilteredSchedules.length;
  }, [baseFilteredSchedules]);

  // Navigation handlers for week
  const handlePrevWeek = () => {
    const prev = new Date(currentWeekStart);
    prev.setDate(prev.getDate() - 7);
    setCurrentWeekStart(prev);
  };

  const handleNextWeek = () => {
    const next = new Date(currentWeekStart);
    next.setDate(next.getDate() + 7);
    setCurrentWeekStart(next);
  };

  const handleCurrentWeek = () => {
    const now = new Date();
    const day = now.getDay();
    const diff = (day === 0 ? -6 : 1) - day;
    const monday = new Date(now);
    monday.setDate(now.getDate() + diff);
    monday.setHours(0, 0, 0, 0);
    setCurrentWeekStart(monday);
  };

  // Navigation handlers for month
  const handlePrevMonth = () => {
    setCurrentMonth(prev => new Date(prev.getFullYear(), prev.getMonth() - 1, 1));
  };

  const handleNextMonth = () => {
    setCurrentMonth(prev => new Date(prev.getFullYear(), prev.getMonth() + 1, 1));
  };

  const handleCurrentMonth = () => {
    const now = new Date();
    setCurrentMonth(new Date(now.getFullYear(), now.getMonth(), 1));
  };

  // Month title e.g. "Tháng 11/2026"
  const monthTitle = useMemo(() => {
    const m = currentMonth.getMonth() + 1;
    const y = currentMonth.getFullYear();
    return `Tháng ${m < 10 ? '0' + m : m}/${y}`;
  }, [currentMonth]);

  // Compute days matrix for current month (42 cells: 6 weeks x 7 days)
  const monthDays = useMemo(() => {
    const year = currentMonth.getFullYear();
    const month = currentMonth.getMonth();
    const firstDay = new Date(year, month, 1);
    const dayOfWeek = firstDay.getDay(); // 0 is Sun
    const startOffset = dayOfWeek === 0 ? -6 : 1 - dayOfWeek;
    const startDate = new Date(year, month, 1 + startOffset);
    startDate.setHours(0, 0, 0, 0);

    const cells = [];
    for (let i = 0; i < 42; i++) {
      const d = new Date(startDate);
      d.setDate(startDate.getDate() + i);
      const isCurrentMonth = d.getMonth() === month;
      cells.push({
        date: d,
        dateStr: toLocalDateStr(d),
        dayNum: d.getDate(),
        isCurrentMonth,
        isToday: toLocalDateStr(d) === todayStr,
      });
    }
    return cells;
  }, [currentMonth, todayStr]);

  // List of all months spanning the semester
  const semesterMonths = useMemo(() => {
    if (!semesterInfo.minDate || !semesterInfo.maxDate) return [];
    const start = new Date(semesterInfo.minDate + 'T00:00:00');
    const end = new Date(semesterInfo.maxDate + 'T00:00:00');
    const months = [];
    let cur = new Date(start.getFullYear(), start.getMonth(), 1);
    const endLimit = new Date(end.getFullYear(), end.getMonth() + 1, 1);
    while (cur < endLimit) {
      const y = cur.getFullYear();
      const m = cur.getMonth();
      const value = `${y}-${String(m + 1).padStart(2, '0')}`;
      const label = `Tháng ${String(m + 1).padStart(2, '0')}/${y}`;
      months.push({ value, label, year: y, month: m });
      cur.setMonth(cur.getMonth() + 1);
    }
    return months;
  }, [semesterInfo]);

  // Catch-all sessions for weekly grid that don't match any standard TIME_SLOTS
  const unslottedWeekSessions = useMemo(() => {
    const weekDateStrs = new Set(weekDays.map(d => toLocalDateStr(d)));
    return filteredSchedules.filter(s => {
      if (!weekDateStrs.has(s.session_date)) return false;
      const matchesAnySlot = TIME_SLOTS.some(slot => s.start_time < slot.end && s.end_time > slot.start);
      return !matchesAnySlot;
    });
  }, [filteredSchedules, weekDays, TIME_SLOTS]);

  // Create Recurring schedule
  const handleCreateRecurring = async (e) => {
    e.preventDefault();
    if (!recurringForm.class_id) {
      toast.error('Vui lòng chọn lớp học.');
      return;
    }
    if (!recurringForm.days_of_week.length) {
      toast.error('Vui lòng chọn ít nhất một thứ trong tuần.');
      return;
    }
    try {
      const res = await schedulesApi.createRecurring({
        class_id: Number(recurringForm.class_id),
        classroom_id: Number(recurringForm.classroom_id || 1),
        teacher_id: Number(recurringForm.teacher_id || 1),
        days_of_week: recurringForm.days_of_week,
        start_time: recurringForm.start_time,
        end_time: recurringForm.end_time,
        slot_name: recurringForm.slot_name,
        start_date: recurringForm.start_date || undefined,
        end_date: recurringForm.end_date || undefined,
        is_confirmed: recurringForm.is_confirmed,
      });
      const info = res.data;
      toast.success(`Tạo thành công ${info.created_count} buổi học (${info.start_date} đến ${info.end_date})!`);
      if (info.skipped_count > 0) {
        toast.info(`Đã bỏ qua ${info.skipped_count} buổi học đã tồn tại trước đó.`);
      }
      if (info.conflicts_count > 0) {
        toast.warning(`Có ${info.conflicts_count} buổi bị bỏ qua do xung đột phòng/giáo viên.`);
      }
      setShowAddModal(false);
      loadData();
    } catch (err) {
      toast.error(err.message || 'Lỗi khi tạo lịch lặp lại');
    }
  };

  // Conflict check standalone form
  const handleTestConflict = async (e) => {
    e.preventDefault();
    try {
      const res = await schedulesApi.checkConflicts(checkForm);
      setConflictResult(res.data);
      if (res.data.has_conflict) {
        toast.warning(res.data.message);
      } else {
        toast.success('Lịch hoàn toàn hợp lệ, không có xung đột!');
      }
    } catch (e) {
      toast.error(e.message);
    }
  };

  // Check conflict inside Add / Edit Modal
  const checkModalConflict = async (form, excludeId = null) => {
    if (!form.classroom_id || !form.teacher_id || !form.session_date || !form.start_time || !form.end_time) {
      return null;
    }
    try {
      const res = await schedulesApi.checkConflicts({
        classroom_id: Number(form.classroom_id),
        teacher_id: Number(form.teacher_id),
        session_date: form.session_date,
        start_time: form.start_time,
        end_time: form.end_time,
        exclude_session_id: excludeId,
      });
      setModalConflict(res.data);
      return res.data;
    } catch (e) {
      console.error(e);
      return null;
    }
  };

  // Tự động kiểm tra xung đột thời gian thực trong Modal (Yêu cầu 2)
  useEffect(() => {
    if (!showAddModal) return;
    const timer = setTimeout(() => {
      checkModalConflict(addForm);
    }, 350);
    return () => clearTimeout(timer);
  }, [addForm.classroom_id, addForm.teacher_id, addForm.session_date, addForm.start_time, addForm.end_time, showAddModal]);

  useEffect(() => {
    if (!showEditModal || !editingSession) return;
    const timer = setTimeout(() => {
      checkModalConflict(editForm, editingSession.id);
    }, 350);
    return () => clearTimeout(timer);
  }, [editForm.classroom_id, editForm.teacher_id, editForm.session_date, editForm.start_time, editForm.end_time, showEditModal]);

  // Create session
  const handleCreateSession = async (e) => {
    e.preventDefault();
    try {
      const conflict = await checkModalConflict(addForm);
      if (conflict && conflict.has_conflict) {
        toast.error('Không thể tạo do xung đột lịch: ' + conflict.message);
        return;
      }
      await schedulesApi.create({
        class_id: Number(addForm.class_id),
        classroom_id: Number(addForm.classroom_id),
        teacher_id: Number(addForm.teacher_id),
        session_date: addForm.session_date,
        start_time: addForm.start_time,
        end_time: addForm.end_time,
        slot_name: addForm.slot_name,
      });
      toast.success('Thêm buổi học vào thời khóa biểu thành công!');
      setShowAddModal(false);
      setModalConflict(null);
      loadData();
    } catch (e) {
      toast.error(e.message);
    }
  };

  // Open Edit Modal
  const handleOpenEdit = (session) => {
    setEditingSession(session);
    setEditForm({
      classroom_id: session.classroom_id,
      teacher_id: session.teacher_id,
      session_date: session.session_date,
      start_time: session.start_time,
      end_time: session.end_time,
      slot_name: session.slot_name,
      status: session.status || 'ACTIVE',
    });
    setModalConflict(null);
    setShowEditModal(true);
  };

  // Submit Edit
  const handleUpdateSession = async (e) => {
    e.preventDefault();
    try {
      const conflict = await checkModalConflict(editForm, editingSession.id);
      if (conflict && conflict.has_conflict) {
        toast.error('Không thể cập nhật do xung đột lịch: ' + conflict.message);
        return;
      }
      await schedulesApi.update(editingSession.id, {
        classroom_id: Number(editForm.classroom_id),
        teacher_id: Number(editForm.teacher_id),
        session_date: editForm.session_date,
        start_time: editForm.start_time,
        end_time: editForm.end_time,
        slot_name: editForm.slot_name,
        status: editForm.status,
      });
      toast.success('Đã cập nhật buổi học thành công!');
      setShowEditModal(false);
      setEditingSession(null);
      setModalConflict(null);
      loadData();
    } catch (e) {
      toast.error(e.message);
    }
  };

  // Cancel session
  const handleCancelSession = async (id) => {
    const isConfirmed = await confirm({
      title: 'Hủy buổi học',
      message: 'Bạn có chắc chắn muốn hủy buổi học này? Buổi học sẽ chuyển sang trạng thái ĐÃ HỦY trên thời khóa biểu.',
      confirmText: 'Xác nhận hủy',
      cancelText: 'Giữ lại buổi học',
      type: 'warning',
    });
    if (!isConfirmed) return;
    try {
      await schedulesApi.cancel(id);
      toast.success('Đã hủy buổi học!');
      loadData();
    } catch (e) {
      toast.error(e.message);
    }
  };

  // Delete session
  const handleDeleteSession = async (id) => {
    const isConfirmed = await confirm({
      title: 'Xóa buổi học vĩnh viễn',
      message: 'Bạn có chắc chắn muốn XÓA vĩnh viễn buổi học này khỏi thời khóa biểu? Thao tác này không thể hoàn tác.',
      confirmText: 'Xác nhận xóa',
      cancelText: 'Hủy bỏ',
      type: 'danger',
    });
    if (!isConfirmed) return;
    try {
      await schedulesApi.delete(id);
      toast.success('Đã xóa buổi học thành công!');
      loadData();
    } catch (e) {
      toast.error(e.message);
    }
  };

  // Confirm schedule for class
  const handleConfirmSchedule = async (classId) => {
    try {
      await schedulesApi.confirmSchedule(classId);
      toast.success('Đã xác nhận thời khóa biểu chính thức thành công!');
      loadData();
    } catch (e) {
      toast.error(e.message);
    }
  };

  // Quick schedule from empty cell
  const handleQuickAdd = (dateStr, slot) => {
    setAddForm(prev => ({
      ...prev,
      session_date: dateStr,
      start_time: slot.start,
      end_time: slot.end,
      slot_name: slot.label,
    }));
    setModalConflict(null);
    setShowAddModal(true);
  };

  const formatDateVN = (d) => {
    return d.toLocaleDateString('vi-VN', {
      weekday: 'short',
      day: '2-digit',
      month: '2-digit',
    });
  };

  const weekTitle = `${weekDays[0].toLocaleDateString('vi-VN', { day: '2-digit', month: '2-digit', year: 'numeric' })} — ${weekDays[6].toLocaleDateString('vi-VN', { day: '2-digit', month: '2-digit', year: 'numeric' })}`;

  return (
    <div className="space-y-6">
      {/* Top Header Action Buttons & View Mode Toggle */}
      {headerSlot && createPortal(
        <div className="flex items-center gap-2">
          <div className="flex bg-slate-100 p-1 rounded-xl border border-slate-200/80">
            <button
              type="button"
              onClick={() => setViewMode('grid')}
              className={`flex items-center gap-1.5 px-3 py-1 rounded-lg text-xs font-bold transition cursor-pointer ${
                viewMode === 'grid'
                  ? 'bg-white text-indigo-700 shadow-2xs font-extrabold'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              <LayoutGrid className="w-3.5 h-3.5" /> Bảng tuần
            </button>
            <button
              type="button"
              onClick={() => setViewMode('month')}
              className={`flex items-center gap-1.5 px-3 py-1 rounded-lg text-xs font-bold transition cursor-pointer ${
                viewMode === 'month'
                  ? 'bg-white text-indigo-700 shadow-2xs font-extrabold'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              <Calendar className="w-3.5 h-3.5" /> Lịch tháng
            </button>
            <button
              type="button"
              onClick={() => setViewMode('list')}
              className={`flex items-center gap-1.5 px-3 py-1 rounded-lg text-xs font-bold transition cursor-pointer ${
                viewMode === 'list'
                  ? 'bg-white text-indigo-700 shadow-2xs font-extrabold'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              <List className="w-3.5 h-3.5" /> Danh sách
            </button>
          </div>

          {canManage && (
            <button
              type="button"
              onClick={() => {
                setModalConflict(null);
                setShowAddModal(true);
              }}
              className="flex items-center gap-1.5 bg-gradient-to-r from-indigo-600 to-indigo-500 hover:from-indigo-700 hover:to-indigo-600 active:scale-95 text-white px-3.5 py-1.5 rounded-xl text-xs font-bold shadow-xs shadow-indigo-200 transition cursor-pointer shrink-0"
            >
              <Plus className="w-4 h-4" />
              <span>Thêm buổi học</span>
            </button>
          )}
        </div>,
        headerSlot
      )}

      {/* Search and Interactive Filters */}
      {(canManage || isTeacher || isStudent || isParent) && (
        <div className="bg-white p-3.5 sm:p-4 rounded-3xl border border-slate-200/90 shadow-2xs space-y-3">
          <div className="flex flex-col md:flex-row items-stretch md:items-center justify-between gap-3">
            
            {/* Search Input */}
            <div className="flex items-center gap-2.5 flex-1 bg-slate-50/80 border border-slate-200/80 rounded-2xl px-3.5 py-2.5 focus-within:bg-white focus-within:border-indigo-400 focus-within:ring-2 focus-within:ring-indigo-100 transition">
              <Search className="w-4 h-4 text-slate-400 shrink-0" />
              <input
                type="text"
                placeholder="Tìm kiếm theo mã lớp, tên khóa học, giáo viên hoặc phòng học..."
                value={searchTerm}
                onChange={(e) => setSearchTerm(e.target.value)}
                className="w-full text-xs outline-hidden text-slate-800 placeholder:text-slate-400 bg-transparent font-medium"
              />
              {searchTerm && (
                <button
                  type="button"
                  onClick={() => setSearchTerm('')}
                  className="text-slate-400 hover:text-slate-600 cursor-pointer p-0.5 rounded-full hover:bg-slate-200/50"
                  title="Xóa tìm kiếm"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              )}
            </div>

            {/* Hai nút tương tác: Giáo viên & Lớp học */}
            <div className="flex items-center gap-2 flex-wrap shrink-0">
              
              {/* Nút tương tác 1: Giáo viên (hoặc Huy hiệu lịch dạy cá nhân nếu là Giảng viên) */}
              {isTeacher ? (
                <div className="px-3.5 py-2 rounded-2xl text-xs font-bold flex items-center gap-2 border bg-indigo-50 border-indigo-200/90 text-indigo-700 shadow-2xs">
                  <GraduationCap className="w-4 h-4 text-indigo-600 shrink-0" />
                  <span className="max-w-[200px] truncate">Lịch dạy: {user?.full_name || 'Cá nhân'}</span>
                </div>
              ) : (
                <div className="relative schedule-filter-dropdown">
                  <button
                    type="button"
                    onClick={() => {
                      setShowTeacherDropdown(prev => !prev);
                      setShowClassDropdown(false);
                    }}
                    className={`px-3.5 py-2 rounded-2xl text-xs font-bold transition-all cursor-pointer flex items-center gap-2 border shadow-2xs ${
                      selectedTeacherId
                        ? 'bg-indigo-600 text-white border-indigo-600 shadow-indigo-200'
                        : 'bg-white hover:bg-slate-50 border-slate-200/90 text-slate-700'
                    }`}
                    title="Lọc thời khóa biểu theo Giáo viên"
                  >
                    <GraduationCap className={`w-4 h-4 ${selectedTeacherId ? 'text-white' : 'text-indigo-600'}`} />
                    <span className="max-w-[150px] truncate">
                      {selectedTeacherId
                        ? (availableTeachers.find(t => String(t.id) === String(selectedTeacherId))?.name || 'Giáo viên')
                        : 'Giáo viên'}
                    </span>
                    <ChevronDown className={`w-3.5 h-3.5 transition-transform ${showTeacherDropdown ? 'rotate-180' : ''} ${selectedTeacherId ? 'text-white/80' : 'text-slate-400'}`} />
                  </button>

                  {/* Dropdown Menu Giáo viên */}
                  {showTeacherDropdown && (
                    <div className="absolute left-0 sm:right-0 sm:left-auto mt-2 w-64 bg-white rounded-2xl shadow-xl border border-slate-200/90 py-2 z-40 animate-in fade-in zoom-in-95 duration-150">
                      <div className="px-3 py-1.5 text-[10px] font-black uppercase tracking-wider text-slate-400 border-b border-slate-100 flex items-center justify-between">
                        <span>Lọc theo Giáo viên</span>
                        <span className="text-slate-400 font-mono">{availableTeachers.length} GV</span>
                      </div>
                      <div className="max-h-60 overflow-y-auto py-1">
                        <button
                          type="button"
                          onClick={() => {
                            setSelectedTeacherId('');
                            setShowTeacherDropdown(false);
                          }}
                          className={`w-full px-3.5 py-2 text-left text-xs font-medium flex items-center justify-between hover:bg-slate-50 cursor-pointer ${
                            !selectedTeacherId ? 'text-indigo-600 font-bold bg-indigo-50/50' : 'text-slate-700'
                          }`}
                        >
                          <span>Tất cả giáo viên</span>
                          {!selectedTeacherId && <Check className="w-3.5 h-3.5 text-indigo-600" />}
                        </button>
                        {availableTeachers.map((t) => {
                          const isSelected = String(selectedTeacherId) === String(t.id);
                          return (
                            <button
                              key={t.id}
                              type="button"
                              onClick={() => {
                                setSelectedTeacherId(t.id);
                                setShowTeacherDropdown(false);
                              }}
                              className={`w-full px-3.5 py-2 text-left text-xs font-medium flex items-center justify-between hover:bg-slate-50 cursor-pointer ${
                                isSelected ? 'text-indigo-600 font-bold bg-indigo-50/50' : 'text-slate-700'
                              }`}
                            >
                              <span className="truncate pr-2">{t.name}</span>
                              {isSelected && <Check className="w-3.5 h-3.5 text-indigo-600 shrink-0" />}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>
              )}

              {/* Nút tương tác 2: Lớp học */}
              <div className="relative schedule-filter-dropdown">
                <button
                  type="button"
                  onClick={() => {
                    setShowClassDropdown(prev => !prev);
                    setShowTeacherDropdown(false);
                  }}
                  className={`px-3.5 py-2 rounded-2xl text-xs font-bold transition-all cursor-pointer flex items-center gap-2 border shadow-2xs ${
                    selectedClassId
                      ? 'bg-indigo-600 text-white border-indigo-600 shadow-indigo-200'
                      : 'bg-white hover:bg-slate-50 border-slate-200/90 text-slate-700'
                  }`}
                  title="Lọc thời khóa biểu theo Lớp học"
                >
                  <BookOpen className={`w-4 h-4 ${selectedClassId ? 'text-white' : 'text-indigo-600'}`} />
                  <span className="max-w-[150px] truncate">
                    {selectedClassId
                      ? (availableClasses.find(c => String(c.id) === String(selectedClassId))?.code || 'Lớp học')
                      : 'Lớp học'}
                  </span>
                  <ChevronDown className={`w-3.5 h-3.5 transition-transform ${showClassDropdown ? 'rotate-180' : ''} ${selectedClassId ? 'text-white/80' : 'text-slate-400'}`} />
                </button>

                {/* Dropdown Menu Lớp học */}
                {showClassDropdown && (
                  <div className="absolute left-0 sm:right-0 sm:left-auto mt-2 w-72 bg-white rounded-2xl shadow-xl border border-slate-200/90 py-2 z-40 animate-in fade-in zoom-in-95 duration-150">
                    <div className="px-3 py-1.5 text-[10px] font-black uppercase tracking-wider text-slate-400 border-b border-slate-100 flex items-center justify-between">
                      <span>Lọc theo Lớp học</span>
                      <span className="text-slate-400 font-mono">{availableClasses.length} lớp</span>
                    </div>
                    <div className="max-h-60 overflow-y-auto py-1">
                      <button
                        type="button"
                        onClick={() => {
                          setSelectedClassId('');
                          setShowClassDropdown(false);
                        }}
                        className={`w-full px-3.5 py-2 text-left text-xs font-medium flex items-center justify-between hover:bg-slate-50 cursor-pointer ${
                          !selectedClassId ? 'text-indigo-600 font-bold bg-indigo-50/50' : 'text-slate-700'
                        }`}
                      >
                        <span>Tất cả lớp học</span>
                        {!selectedClassId && <Check className="w-3.5 h-3.5 text-indigo-600" />}
                      </button>
                      {availableClasses.map((c) => {
                        const isSelected = String(selectedClassId) === String(c.id);
                        return (
                          <button
                            key={c.id}
                            type="button"
                            onClick={() => {
                              setSelectedClassId(c.id);
                              setShowClassDropdown(false);
                            }}
                            className={`w-full px-3.5 py-2 text-left text-xs font-medium flex items-center justify-between hover:bg-slate-50 cursor-pointer ${
                              isSelected ? 'text-indigo-600 font-bold bg-indigo-50/50' : 'text-slate-700'
                            }`}
                          >
                            <span className="truncate pr-2">{c.name}</span>
                            {isSelected && <Check className="w-3.5 h-3.5 text-indigo-600 shrink-0" />}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>

              {/* Nút tương tác 3: Phòng học */}
              <div className="relative schedule-filter-dropdown">
                <button
                  type="button"
                  onClick={() => {
                    setShowClassroomDropdown(prev => !prev);
                    setShowTeacherDropdown(false);
                    setShowClassDropdown(false);
                  }}
                  className={`px-3.5 py-2 rounded-2xl text-xs font-bold transition-all cursor-pointer flex items-center gap-2 border shadow-2xs ${
                    selectedClassroomId
                      ? 'bg-indigo-600 text-white border-indigo-600 shadow-indigo-200'
                      : 'bg-white hover:bg-slate-50 border-slate-200/90 text-slate-700'
                  }`}
                  title="Lọc thời khóa biểu theo Phòng học"
                >
                  <MapPin className={`w-4 h-4 ${selectedClassroomId ? 'text-white' : 'text-indigo-600'}`} />
                  <span className="max-w-[130px] truncate">
                    {selectedClassroomId
                      ? (availableClassrooms.find(r => String(r.id) === String(selectedClassroomId))?.code || 'Phòng học')
                      : 'Phòng học'}
                  </span>
                  <ChevronDown className={`w-3.5 h-3.5 transition-transform ${showClassroomDropdown ? 'rotate-180' : ''} ${selectedClassroomId ? 'text-white/80' : 'text-slate-400'}`} />
                </button>

                {/* Dropdown Menu Phòng học */}
                {showClassroomDropdown && (
                  <div className="absolute left-0 sm:right-0 sm:left-auto mt-2 w-64 bg-white rounded-2xl shadow-xl border border-slate-200/90 py-2 z-40 animate-in fade-in zoom-in-95 duration-150">
                    <div className="px-3 py-1.5 text-[10px] font-black uppercase tracking-wider text-slate-400 border-b border-slate-100 flex items-center justify-between">
                      <span>Lọc theo Phòng học</span>
                      <span className="text-slate-400 font-mono">{availableClassrooms.length} phòng</span>
                    </div>
                    <div className="max-h-60 overflow-y-auto py-1">
                      <button
                        type="button"
                        onClick={() => {
                          setSelectedClassroomId('');
                          setShowClassroomDropdown(false);
                        }}
                        className={`w-full px-3.5 py-2 text-left text-xs font-medium flex items-center justify-between hover:bg-slate-50 cursor-pointer ${
                          !selectedClassroomId ? 'text-indigo-600 font-bold bg-indigo-50/50' : 'text-slate-700'
                        }`}
                      >
                        <span>Tất cả phòng học</span>
                        {!selectedClassroomId && <Check className="w-3.5 h-3.5 text-indigo-600" />}
                      </button>
                      {availableClassrooms.map((r) => {
                        const isSelected = String(selectedClassroomId) === String(r.id);
                        return (
                          <button
                            key={r.id}
                            type="button"
                            onClick={() => {
                              setSelectedClassroomId(r.id);
                              setShowClassroomDropdown(false);
                            }}
                            className={`w-full px-3.5 py-2 text-left text-xs font-medium flex items-center justify-between hover:bg-slate-50 cursor-pointer ${
                              isSelected ? 'text-indigo-600 font-bold bg-indigo-50/50' : 'text-slate-700'
                            }`}
                          >
                            <span className="truncate pr-2">{r.name}</span>
                            {isSelected && <Check className="w-3.5 h-3.5 text-indigo-600 shrink-0" />}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>

              {/* Nút Đặt lại bộ lọc (Reset) khi có điều kiện lọc đang kích hoạt */}
              {(searchTerm || selectedTeacherId || selectedClassId || selectedClassroomId) && (
                <button
                  type="button"
                  onClick={() => {
                    setSearchTerm('');
                    setSelectedTeacherId('');
                    setSelectedClassId('');
                    setSelectedClassroomId('');
                  }}
                  className="px-3 py-2 text-xs font-bold text-rose-600 hover:bg-rose-50 rounded-2xl border border-rose-200/80 transition cursor-pointer flex items-center gap-1 active:scale-95 shadow-2xs"
                  title="Xóa toàn bộ bộ lọc"
                >
                  <RotateCcw className="w-3.5 h-3.5" />
                  <span>Xóa lọc</span>
                </button>
              )}



            </div>
          </div>
        </div>
      )}

      {/* Timetable Weekly Matrix View (Requirement 2) */}
      {viewMode === 'grid' && (
        <div className="space-y-3">
          {/* Week Navigation bar */}
          <div className="flex flex-wrap items-center justify-between gap-3 bg-white px-4 py-3 rounded-2xl border border-slate-200/90 shadow-2xs">
            <div className="flex items-center gap-2 flex-wrap">
              <button
                onClick={handlePrevWeek}
                className="p-1.5 rounded-xl border border-slate-200 hover:bg-slate-50 text-slate-600 cursor-pointer transition"
                title="Tuần trước"
              >
                <ChevronLeft className="w-4 h-4" />
              </button>
              <button
                onClick={handleCurrentWeek}
                className="px-3 py-1 rounded-xl text-xs font-bold border border-slate-200 hover:bg-slate-50 text-slate-700 cursor-pointer transition"
              >
                Tuần này
              </button>
              <button
                onClick={handleNextWeek}
                className="p-1.5 rounded-xl border border-slate-200 hover:bg-slate-50 text-slate-600 cursor-pointer transition"
                title="Tuần sau"
              >
                <ChevronRight className="w-4 h-4" />
              </button>

              {/* Bộ chọn tuần toàn bộ kỳ học */}
              {semesterInfo.weeks.length > 0 && (
                <div className="flex items-center gap-1.5 ml-1">
                  <select
                    value={toLocalDateStr(currentWeekStart)}
                    onChange={(e) => {
                      const found = semesterInfo.weeks.find(w => w.startStr === e.target.value);
                      if (found) setCurrentWeekStart(new Date(found.start));
                    }}
                    className="text-xs font-semibold bg-slate-50 border border-slate-200 rounded-xl px-2.5 py-1 text-slate-700 outline-none hover:bg-slate-100 cursor-pointer"
                  >
                    {semesterInfo.weeks.map(w => (
                      <option key={w.startStr} value={w.startStr}>
                        {w.label}
                      </option>
                    ))}
                  </select>
                </div>
              )}
            </div>

            <div className="font-extrabold text-sm text-slate-800 tracking-tight flex items-center gap-2">
              <CalendarDays className="w-4 h-4 text-indigo-600" />
              <span>{weekTitle}</span>
            </div>
          </div>

          {/* Timetable Grid Table */}
          <div className="bg-white rounded-2xl border border-slate-200/90 shadow-2xs overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse min-w-[900px]">
                <thead>
                  <tr className="bg-slate-50 border-b border-slate-200 text-xs font-bold text-slate-600">
                    <th className="p-3 w-32 border-r border-slate-200 text-center uppercase tracking-wider text-[11px]">
                      Ca học
                    </th>
                    {weekDays.map((d, i) => {
                      const dStr = toLocalDateStr(d);
                      const isToday = dStr === todayStr;
                      return (
                        <th
                          key={i}
                          className={`p-3 text-center border-r border-slate-200 last:border-r-0 ${
                            isToday ? 'bg-indigo-50/70 text-indigo-900 font-black' : ''
                          }`}
                        >
                          <div className="text-xs uppercase">{formatDateVN(d)}</div>
                          <div className={`text-[11px] font-mono mt-0.5 ${isToday ? 'text-indigo-600 font-extrabold' : 'text-slate-400'}`}>
                            {dStr}
                          </div>
                        </th>
                      );
                    })}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 text-xs">
                  {TIME_SLOTS.map((slot, slotIdx) => (
                    <tr key={slotIdx} className="hover:bg-slate-50/40 transition">
                      {/* Slot Header column */}
                      <td className="p-3 bg-slate-50/60 border-r border-slate-200 text-center font-bold text-slate-700 align-top">
                        <div className="font-mono text-xs text-indigo-700">{slot.start} - {slot.end}</div>
                        <div className="text-[10px] text-slate-400 font-medium mt-0.5">{slot.label.split(' ')[0]}</div>
                      </td>

                      {/* 7 Days columns */}
                      {weekDays.map((d, dayIdx) => {
                        const dateStr = toLocalDateStr(d);
                        const isToday = dateStr === todayStr;

                        // Find sessions matching this date and time range (proper time overlap)
                        const cellSessions = filteredSchedules.filter(s => {
                          if (s.session_date !== dateStr) return false;
                          // Buổi học giao nhau hoặc nằm trong khung giờ của slot
                          return s.start_time < slot.end && s.end_time > slot.start;
                        });

                        return (
                          <td
                            key={dayIdx}
                            className={`p-2 border-r border-slate-100 last:border-r-0 align-top h-32 ${
                              isToday ? 'bg-indigo-50/15' : ''
                            }`}
                          >
                            <div className="space-y-2 h-full flex flex-col">
                              {cellSessions.map(session => {
                                const isPast = session.session_date < todayStr;
                                const isCancelled = session.status === 'CANCELLED';

                                return (
                                  <div
                                    key={session.id}
                                    className={`p-2.5 rounded-xl border text-xs shadow-2xs transition-all relative group ${
                                      isCancelled
                                        ? 'bg-slate-100 border-slate-300 opacity-60 text-slate-500'
                                        : isPast
                                        ? 'bg-slate-50 border-slate-200 text-slate-700'
                                        : 'bg-indigo-50/60 border-indigo-200 text-indigo-950 hover:border-indigo-400 hover:shadow-xs'
                                    }`}
                                  >
                                    <div className="flex items-center justify-between gap-1 mb-1">
                                      <span className="font-mono font-black text-indigo-700 text-xs">
                                        {session.class_code}
                                      </span>
                                      {session.is_confirmed ? (
                                        <span className="text-[9px] font-bold bg-emerald-100 text-emerald-800 px-1.5 py-0.2 rounded">
                                          Đã duyệt
                                        </span>
                                      ) : (
                                        <span className="text-[9px] font-bold bg-amber-100 text-amber-800 px-1.5 py-0.2 rounded">
                                          Nháp
                                        </span>
                                      )}
                                    </div>

                                    <div className="font-semibold text-slate-800 truncate text-[11px]" title={session.course_title}>
                                      {session.course_title}
                                    </div>

                                    <div className="mt-1.5 space-y-0.5 text-[10px] text-slate-500">
                                      <div className="flex items-center gap-1">
                                        <Clock className="w-3 h-3 text-slate-400" />
                                        <span className="font-mono">{session.start_time} - {session.end_time}</span>
                                      </div>
                                      <div className="flex items-center gap-1 font-semibold text-amber-800">
                                        <MapPin className="w-3 h-3 text-amber-600" />
                                        <span>{session.room_code}</span>
                                      </div>
                                      <div className="flex items-center gap-1 text-slate-700">
                                        <UserCheck className="w-3 h-3 text-indigo-500" />
                                        <span className="truncate">{session.teacher_name}</span>
                                      </div>
                                    </div>

                                    {/* Action buttons on card hover for Admin/Staff */}
                                    {canManage && (
                                      <div className="mt-2 pt-1.5 border-t border-slate-200/80 flex items-center justify-end gap-1 opacity-0 group-hover:opacity-100 transition">
                                        <button
                                          onClick={() => handleOpenEdit(session)}
                                          className="p-1 text-slate-600 hover:text-indigo-600 hover:bg-white rounded transition cursor-pointer"
                                          title="Sửa buổi học"
                                        >
                                          <Edit2 className="w-3 h-3" />
                                        </button>
                                        <button
                                          onClick={() => handleCancelSession(session.id)}
                                          className="p-1 text-slate-600 hover:text-amber-600 hover:bg-white rounded transition cursor-pointer"
                                          title="Hủy buổi học"
                                        >
                                          <Ban className="w-3 h-3" />
                                        </button>
                                        <button
                                          onClick={() => handleDeleteSession(session.id)}
                                          className="p-1 text-slate-600 hover:text-rose-600 hover:bg-white rounded transition cursor-pointer"
                                          title="Xóa buổi học"
                                        >
                                          <Trash2 className="w-3 h-3" />
                                        </button>
                                      </div>
                                    )}
                                  </div>
                                );
                              })}

                              {/* Quick add placeholder when empty and can manage */}
                              {cellSessions.length === 0 && canManage && (
                                <button
                                  onClick={() => handleQuickAdd(dateStr, slot)}
                                  className="w-full h-full min-h-[50px] border border-dashed border-slate-200 hover:border-indigo-400 rounded-xl flex items-center justify-center text-slate-300 hover:text-indigo-600 hover:bg-indigo-50/30 transition cursor-pointer group"
                                  title={`Thêm buổi học vào ngày ${dateStr}`}
                                >
                                  <Plus className="w-4 h-4 opacity-0 group-hover:opacity-100 transition" />
                                </button>
                              )}
                            </div>
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                  {/* Additional row for any sessions with non-standard time slot */}
                  {unslottedWeekSessions.length > 0 && (
                    <tr className="hover:bg-amber-50/20 transition bg-amber-50/10">
                      <td className="p-3 bg-amber-50/60 border-r border-slate-200 text-center font-bold text-amber-800 align-top">
                        <div className="font-mono text-xs text-amber-800">Khung giờ khác</div>
                        <div className="text-[10px] text-amber-600 font-medium mt-0.5">Linh hoạt</div>
                      </td>
                      {weekDays.map((d, dayIdx) => {
                        const dateStr = toLocalDateStr(d);
                        const isToday = dateStr === todayStr;
                        const cellSessions = unslottedWeekSessions.filter(s => s.session_date === dateStr);

                        return (
                          <td
                            key={dayIdx}
                            className={`p-2 border-r border-slate-100 last:border-r-0 align-top h-32 ${
                              isToday ? 'bg-indigo-50/15' : ''
                            }`}
                          >
                            <div className="space-y-2 h-full flex flex-col">
                              {cellSessions.map(session => {
                                const isPast = session.session_date < todayStr;
                                const isCancelled = session.status === 'CANCELLED';

                                return (
                                  <div
                                    key={session.id}
                                    className={`p-2.5 rounded-xl border text-xs shadow-2xs transition-all relative group ${
                                      isCancelled
                                        ? 'bg-slate-100 border-slate-300 opacity-60 text-slate-500'
                                        : isPast
                                        ? 'bg-slate-50 border-slate-200 text-slate-700'
                                        : 'bg-amber-50/80 border-amber-200 text-amber-950 hover:border-amber-400 hover:shadow-xs'
                                    }`}
                                  >
                                    <div className="flex items-start justify-between gap-1 mb-1.5">
                                      <span className="font-extrabold text-amber-800 text-[11px] leading-tight font-mono">
                                        {session.class_code}
                                      </span>
                                      <span className="text-[10px] font-mono px-1.5 py-0.2 rounded-full border bg-amber-100 text-amber-800 border-amber-200 font-bold">
                                        {session.slot_name || 'Buổi học'}
                                      </span>
                                    </div>
                                    <div className="space-y-1 text-[11px] text-slate-600">
                                      <div className="flex items-center gap-1">
                                        <Clock className="w-3 h-3 text-amber-600" />
                                        <span className="font-mono">{session.start_time} - {session.end_time}</span>
                                      </div>
                                      <div className="flex items-center gap-1 font-semibold text-amber-800">
                                        <MapPin className="w-3 h-3 text-amber-600" />
                                        <span>{session.room_code}</span>
                                      </div>
                                      <div className="flex items-center gap-1 text-slate-700">
                                        <UserCheck className="w-3 h-3 text-indigo-500" />
                                        <span className="truncate">{session.teacher_name}</span>
                                      </div>
                                    </div>
                                    {canManage && (
                                      <div className="mt-2 pt-1.5 border-t border-slate-200/80 flex items-center justify-end gap-1 opacity-0 group-hover:opacity-100 transition">
                                        <button
                                          onClick={() => handleOpenEdit(session)}
                                          className="p-1 text-slate-600 hover:text-indigo-600 hover:bg-white rounded transition cursor-pointer"
                                          title="Sửa buổi học"
                                        >
                                          <Edit2 className="w-3 h-3" />
                                        </button>
                                        <button
                                          onClick={() => handleCancelSession(session.id)}
                                          className="p-1 text-slate-600 hover:text-amber-600 hover:bg-white rounded transition cursor-pointer"
                                          title="Hủy buổi học"
                                        >
                                          <Ban className="w-3 h-3" />
                                        </button>
                                        <button
                                          onClick={() => handleDeleteSession(session.id)}
                                          className="p-1 text-slate-600 hover:text-rose-600 hover:bg-white rounded transition cursor-pointer"
                                          title="Xóa buổi học"
                                        >
                                          <Trash2 className="w-3 h-3" />
                                        </button>
                                      </div>
                                    )}
                                  </div>
                                );
                              })}
                            </div>
                          </td>
                        );
                      })}
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* Timetable Monthly Calendar View */}
      {viewMode === 'month' && (
        <div className="space-y-3">
          {/* Month Navigation bar */}
          <div className="flex flex-wrap items-center justify-between gap-3 bg-white px-4 py-3 rounded-2xl border border-slate-200/90 shadow-2xs">
            <div className="flex items-center gap-2 flex-wrap">
              <button
                onClick={handlePrevMonth}
                className="p-1.5 rounded-xl border border-slate-200 hover:bg-slate-50 text-slate-600 cursor-pointer transition"
                title="Tháng trước"
              >
                <ChevronLeft className="w-4 h-4" />
              </button>
              <button
                onClick={handleCurrentMonth}
                className="px-3 py-1 rounded-xl text-xs font-bold border border-slate-200 hover:bg-slate-50 text-slate-700 cursor-pointer transition"
              >
                Tháng này
              </button>
              <button
                onClick={handleNextMonth}
                className="p-1.5 rounded-xl border border-slate-200 hover:bg-slate-50 text-slate-600 cursor-pointer transition"
                title="Tháng sau"
              >
                <ChevronRight className="w-4 h-4" />
              </button>

              {/* Month Quick Select */}
              {semesterMonths.length > 0 && (
                <div className="flex items-center gap-1.5 ml-1">
                  <select
                    value={`${currentMonth.getFullYear()}-${String(currentMonth.getMonth() + 1).padStart(2, '0')}`}
                    onChange={(e) => {
                      const [y, m] = e.target.value.split('-').map(Number);
                      setCurrentMonth(new Date(y, m - 1, 1));
                    }}
                    className="text-xs font-semibold bg-slate-50 border border-slate-200 rounded-xl px-2.5 py-1 text-slate-700 outline-none hover:bg-slate-100 cursor-pointer"
                  >
                    {semesterMonths.map(m => (
                      <option key={m.value} value={m.value}>
                        {m.label}
                      </option>
                    ))}
                  </select>
                </div>
              )}
            </div>

            <div className="font-extrabold text-sm text-slate-800 tracking-tight flex items-center gap-2">
              <Calendar className="w-4 h-4 text-indigo-600" />
              <span>{monthTitle}</span>
            </div>
          </div>

          {/* Month Calendar Grid */}
          <div className="bg-white rounded-2xl border border-slate-200/90 shadow-2xs overflow-hidden">
            <div className="grid grid-cols-7 border-b border-slate-200 bg-slate-50 text-center text-xs font-bold text-slate-600">
              {['Thứ 2', 'Thứ 3', 'Thứ 4', 'Thứ 5', 'Thứ 6', 'Thứ 7', 'Chủ Nhật'].map((dayName, idx) => (
                <div key={idx} className="py-2.5 border-r border-slate-200 last:border-r-0 uppercase text-[11px] tracking-wider">
                  {dayName}
                </div>
              ))}
            </div>

            <div className="grid grid-cols-7 auto-rows-fr divide-x divide-y divide-slate-100 text-xs">
              {monthDays.map((cell, idx) => {
                const cellSessions = filteredSchedules.filter(s => s.session_date === cell.dateStr);

                return (
                  <div
                    key={idx}
                    className={`min-h-[110px] p-1.5 flex flex-col transition ${
                      !cell.isCurrentMonth
                        ? 'bg-slate-50/50 text-slate-300'
                        : cell.isToday
                        ? 'bg-indigo-50/20 text-slate-800'
                        : 'bg-white text-slate-800 hover:bg-slate-50/30'
                    }`}
                  >
                    <div className="flex items-center justify-between mb-1">
                      <span
                        className={`text-xs font-bold inline-flex items-center justify-center w-6 h-6 rounded-full ${
                          cell.isToday
                            ? 'bg-indigo-600 text-white font-extrabold shadow-xs'
                            : !cell.isCurrentMonth
                            ? 'text-slate-400 font-medium'
                            : 'text-slate-700'
                        }`}
                      >
                        {cell.dayNum}
                      </span>
                      {cellSessions.length > 0 && cell.isCurrentMonth && (
                        <span className="text-[10px] font-mono px-1.5 py-0.2 rounded-full bg-indigo-50 text-indigo-700 font-bold border border-indigo-100">
                          {cellSessions.length} buổi
                        </span>
                      )}
                    </div>

                    <div className="space-y-1 overflow-y-auto max-h-[120px] flex-1">
                      {cellSessions.map(session => {
                        const isPast = session.session_date < todayStr;
                        const isCancelled = session.status === 'CANCELLED';

                        return (
                          <div
                            key={session.id}
                            onClick={() => canManage && handleOpenEdit(session)}
                            className={`p-1.5 rounded-lg border text-[11px] transition-all cursor-pointer ${
                              isCancelled
                                ? 'bg-slate-100 border-slate-200 text-slate-400 opacity-60 line-through'
                                : isPast
                                ? 'bg-slate-50 border-slate-200 text-slate-600 hover:border-slate-300'
                                : 'bg-indigo-50/70 border-indigo-200/80 text-indigo-950 hover:bg-indigo-100 hover:border-indigo-400'
                            }`}
                            title={`${session.class_code} - ${session.course_title} | ${session.start_time}-${session.end_time} | ${session.room_code} | GV: ${session.teacher_name}`}
                          >
                            <div className="flex items-center justify-between gap-1 font-bold">
                              <span className="truncate text-indigo-800 font-mono text-[10px]">{session.class_code}</span>
                              <span className="shrink-0 text-[10px] font-mono font-semibold">{session.start_time}</span>
                            </div>
                            <div className="text-[10px] text-slate-500 truncate flex items-center gap-1 mt-0.5">
                              <MapPin className="w-2.5 h-2.5 shrink-0 text-slate-400" />
                              <span>{session.room_code}</span>
                              <span className="text-slate-300">•</span>
                              <span className="truncate">{session.teacher_name}</span>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      )}

      {/* List View Mode */}
      {viewMode === 'list' && (
        <div className="space-y-3">
          {/* List View Filter Tabs */}
          <div className="flex flex-wrap items-center justify-between gap-3 bg-white px-4 py-3 rounded-2xl border border-slate-200/90 shadow-2xs">
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setHistoryFilter('all')}
                className={`px-3 py-1.5 rounded-xl text-xs font-bold transition cursor-pointer ${
                  historyFilter === 'all'
                    ? 'bg-indigo-600 text-white shadow-2xs'
                    : 'bg-slate-50 text-slate-600 hover:bg-slate-100 border border-slate-200'
                }`}
              >
                Tất cả ({allCount})
              </button>
              <button
                type="button"
                onClick={() => setHistoryFilter('upcoming')}
                className={`px-3 py-1.5 rounded-xl text-xs font-bold transition cursor-pointer ${
                  historyFilter === 'upcoming'
                    ? 'bg-indigo-600 text-white shadow-2xs'
                    : 'bg-slate-50 text-slate-600 hover:bg-slate-100 border border-slate-200'
                }`}
              >
                Sắp tới ({upcomingCount})
              </button>
              <button
                type="button"
                onClick={() => setHistoryFilter('past')}
                className={`px-3 py-1.5 rounded-xl text-xs font-bold transition cursor-pointer ${
                  historyFilter === 'past'
                    ? 'bg-indigo-600 text-white shadow-2xs'
                    : 'bg-slate-50 text-slate-600 hover:bg-slate-100 border border-slate-200'
                }`}
              >
                Đã qua ({pastCount})
              </button>
            </div>
          </div>

          <div className="bg-white rounded-2xl border border-slate-200/90 shadow-2xs overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50/80 border-b border-slate-200/80 font-bold text-slate-600 uppercase text-[11px]">
                <tr>
                  <th className="p-4">Ngày học</th>
                  <th className="p-4">Khung giờ buổi học</th>
                  <th className="p-4">Lớp học</th>
                  <th className="p-4">Phòng học</th>
                  <th className="p-4">Giáo viên phụ trách</th>
                  <th className="p-4">Trạng thái phê duyệt</th>
                  {canManage && <th className="p-4 text-right">Thao tác</th>}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {loading ? (
                  <tr>
                    <td colSpan={canManage ? 7 : 6} className="p-8 text-center text-slate-400 font-medium">
                      <div className="flex items-center justify-center gap-2">
                        <div className="w-4 h-4 border-2 border-indigo-600 border-t-transparent rounded-full animate-spin" />
                        <span>Đang tải dữ liệu thời khóa biểu...</span>
                      </div>
                    </td>
                  </tr>
                ) : filteredSchedules.length === 0 ? (
                  <tr>
                    <td colSpan={canManage ? 7 : 6} className="p-8 text-center text-slate-400 font-medium">
                      Không có buổi học nào phù hợp với bộ lọc hiện tại.
                    </td>
                  </tr>
                ) : (
                  filteredSchedules.map((s) => {
                    const isPast = s.session_date < todayStr;
                    return (
                      <tr key={s.id} className="hover:bg-slate-50/80 transition-colors">
                        <td className="p-4 font-bold text-slate-900">
                          <div className="flex items-center gap-1.5">
                            <span>
                              {new Date(s.session_date.includes('T') ? s.session_date : s.session_date + 'T00:00:00').toLocaleDateString('vi-VN', {
                                weekday: 'short',
                                year: 'numeric',
                                month: 'numeric',
                                day: 'numeric',
                              })}
                            </span>
                            {isPast ? (
                              <span className="text-[10px] font-semibold text-slate-500 bg-slate-100 px-2 py-0.5 rounded-full">
                                Đã qua
                              </span>
                            ) : (
                              <span className="text-[10px] font-semibold text-indigo-700 bg-indigo-50 px-2 py-0.5 rounded-full border border-indigo-100">
                                Sắp tới
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="p-4">
                          <div className="font-mono font-bold text-slate-800 flex items-center gap-1.5 tabular-nums">
                            <Clock className="w-3.5 h-3.5 text-indigo-500" /> {s.start_time} - {s.end_time}
                          </div>
                          <span className="text-[10px] text-slate-400 font-medium">{s.slot_name}</span>
                        </td>
                        <td className="p-4">
                          <div className="font-mono font-bold text-indigo-700">{s.class_code}</div>
                          <div className="text-[11px] text-slate-500 truncate max-w-xs">{s.course_title}</div>
                        </td>
                        <td className="p-4">
                          <span className="inline-flex items-center gap-1.5 font-bold bg-amber-50 text-amber-800 px-2.5 py-1 rounded-lg border border-amber-200/80">
                            <MapPin className="w-3 h-3 text-amber-600" /> {s.room_code}
                          </span>
                        </td>
                        <td className="p-4 font-semibold text-slate-800">
                          <div className="flex items-center gap-1.5">
                            <UserCheck className="w-3.5 h-3.5 text-indigo-500" /> {s.teacher_name}
                          </div>
                        </td>
                        <td className="p-4">
                          {s.is_confirmed ? (
                            <span className="inline-flex items-center gap-1.5 text-[11px] font-bold text-emerald-700 bg-emerald-50 px-2.5 py-1 rounded-full border border-emerald-200">
                              <CheckCircle className="w-3.5 h-3.5" /> Đã xác nhận chính thức
                            </span>
                          ) : (
                            <div className="flex items-center gap-2">
                              <span className="text-[11px] font-semibold text-amber-700 bg-amber-50 px-2 py-0.5 rounded-full border border-amber-200/60">
                                Bản nháp
                              </span>
                              {canManage && (
                                <button
                                  onClick={() => handleConfirmSchedule(s.class_id)}
                                  className="text-[10px] bg-indigo-50 hover:bg-indigo-100 text-indigo-700 font-bold px-2.5 py-1 rounded-lg border border-indigo-200 cursor-pointer transition"
                                >
                                  Xác nhận áp dụng
                                </button>
                              )}
                            </div>
                          )}
                        </td>
                        {canManage && (
                          <td className="p-4 text-right">
                            <div className="flex items-center justify-end gap-1.5">
                              <button
                                onClick={() => handleOpenEdit(s)}
                                className="p-1.5 text-slate-500 hover:text-indigo-600 hover:bg-indigo-50 rounded-lg transition cursor-pointer"
                                title="Sửa thông tin buổi học"
                              >
                                <Edit2 className="w-4 h-4" />
                              </button>
                              <button
                                onClick={() => handleCancelSession(s.id)}
                                className="p-1.5 text-slate-500 hover:text-amber-600 hover:bg-amber-50 rounded-lg transition cursor-pointer"
                                title="Hủy buổi học"
                              >
                                <Ban className="w-4 h-4" />
                              </button>
                              <button
                                onClick={() => handleDeleteSession(s.id)}
                                className="p-1.5 text-slate-500 hover:text-rose-600 hover:bg-rose-50 rounded-lg transition cursor-pointer"
                                title="Xóa buổi học"
                              >
                                <Trash2 className="w-4 h-4" />
                              </button>
                            </div>
                          </td>
                        )}
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>
        </div>
      )}

      {/* Modal: Thêm buổi học mới */}
      {showAddModal && createPortal(
        <div className="fixed inset-0 bg-slate-950/60 backdrop-blur-xs flex items-center justify-center p-4 z-50 animate-in fade-in duration-200">
          <div className="bg-white rounded-3xl max-w-lg w-full p-6 sm:p-7 shadow-2xl border border-slate-200">
            <div className="flex items-center justify-between pb-3 border-b border-slate-100 mb-4">
              <h3 className="text-lg font-black text-slate-900">
                Thêm Buổi học vào Thời khóa biểu
              </h3>
              <button
                onClick={() => setShowAddModal(false)}
                className="w-8 h-8 rounded-full hover:bg-slate-100 text-slate-400 hover:text-slate-600 flex items-center justify-center font-bold text-sm cursor-pointer"
              >
                ✕
              </button>
            </div>

            {/* Chế độ thêm: Đơn lẻ vs Lặp lại cả khóa */}
            <div className="flex bg-slate-100 p-1 rounded-2xl mb-4 border border-slate-200">
              <button
                type="button"
                onClick={() => setAddMode('single')}
                className={`flex-1 py-2 text-xs font-bold rounded-xl transition cursor-pointer ${
                  addMode === 'single'
                    ? 'bg-white text-indigo-700 shadow-2xs font-black'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                Buổi học đơn lẻ
              </button>
              <button
                type="button"
                onClick={() => setAddMode('recurring')}
                className={`flex-1 py-2 text-xs font-bold rounded-xl transition cursor-pointer flex items-center justify-center gap-1.5 ${
                  addMode === 'recurring'
                    ? 'bg-white text-indigo-700 shadow-2xs font-black'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                <Sparkles className="w-3.5 h-3.5 text-indigo-600" />
                <span>Lịch lặp lại cả khóa</span>
              </button>
            </div>

            {/* FORM 1: BUỔI ĐƠN LẺ */}
            {addMode === 'single' && (
              <form onSubmit={handleCreateSession} className="space-y-3.5 text-xs">
                <div>
                  <label className="font-bold text-slate-700 block mb-1">Chọn Lớp học:</label>
                  <select
                    required
                    value={addForm.class_id}
                    onChange={(e) => setAddForm({ ...addForm, class_id: e.target.value })}
                    className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-medium outline-hidden focus:border-indigo-600"
                  >
                    <option value="">-- Chọn lớp học --</option>
                    {classesList.map(c => (
                      <option key={c.id} value={c.id}>
                        {c.class_code} - {c.course_title} ({c.current_enrolled}/{c.max_capacity} HV)
                      </option>
                    ))}
                  </select>
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="font-bold text-slate-700 block mb-1">Phòng học:</label>
                    <select
                      required
                      value={addForm.classroom_id}
                      onChange={(e) => setAddForm({ ...addForm, classroom_id: e.target.value })}
                      className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-medium outline-hidden focus:border-indigo-600"
                    >
                      {classrooms.map(r => (
                        <option key={r.id} value={r.id}>
                          {r.room_code} ({r.building}) - {r.capacity} chỗ
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="font-bold text-slate-700 block mb-1">Giảng viên giảng dạy:</label>
                    <select
                      required
                      value={addForm.teacher_id}
                      onChange={(e) => setAddForm({ ...addForm, teacher_id: e.target.value })}
                      className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-medium outline-hidden focus:border-indigo-600"
                    >
                      {teachers.map(t => (
                        <option key={t.id} value={t.id}>{t.full_name}</option>
                      ))}
                    </select>
                  </div>
                </div>

                <div>
                  <label className="font-bold text-slate-700 block mb-1">Ngày diễn ra buổi học:</label>
                  <input
                    type="date"
                    required
                    value={addForm.session_date}
                    onChange={(e) => setAddForm({ ...addForm, session_date: e.target.value })}
                    className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-medium outline-hidden focus:border-indigo-600"
                  />
                </div>

                {/* Preset Slots */}
                <div>
                  <label className="font-bold text-slate-700 block mb-1">Chọn khung ca học chuẩn:</label>
                  <div className="grid grid-cols-2 gap-2">
                    {TIME_SLOTS.map((slot, i) => (
                      <button
                        type="button"
                        key={i}
                        onClick={() => setAddForm({
                          ...addForm,
                          start_time: slot.start,
                          end_time: slot.end,
                          slot_name: slot.label,
                        })}
                        className={`p-2 rounded-xl border text-[11px] font-semibold text-left transition cursor-pointer ${
                          addForm.start_time === slot.start && addForm.end_time === slot.end
                            ? 'border-indigo-600 bg-indigo-50/70 text-indigo-700 font-bold'
                            : 'border-slate-200 hover:bg-slate-50 text-slate-700'
                        }`}
                      >
                        {slot.label}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="font-bold text-slate-700 block mb-1">Giờ bắt đầu:</label>
                    <input
                      type="text"
                      required
                      value={addForm.start_time}
                      onChange={(e) => setAddForm({ ...addForm, start_time: e.target.value })}
                      className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-mono font-medium outline-hidden focus:border-indigo-600 text-center"
                    />
                  </div>
                  <div>
                    <label className="font-bold text-slate-700 block mb-1">Giờ kết thúc:</label>
                    <input
                      type="text"
                      required
                      value={addForm.end_time}
                      onChange={(e) => setAddForm({ ...addForm, end_time: e.target.value })}
                      className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-mono font-medium outline-hidden focus:border-indigo-600 text-center"
                    />
                  </div>
                </div>

                {/* Conflict Status check feedback */}
                {modalConflict && modalConflict.has_conflict && (
                  <div className="p-3 rounded-xl bg-rose-50 border border-rose-200 text-rose-900 text-xs flex items-center gap-2">
                    <AlertTriangle className="w-4 h-4 text-rose-600 shrink-0" />
                    <span>{modalConflict.message}</span>
                  </div>
                )}

                <div className="flex justify-end gap-2.5 pt-3 border-t border-slate-100">
                  <button
                    type="button"
                    onClick={() => setShowAddModal(false)}
                    className="px-4 py-2.5 border border-slate-300 rounded-xl font-bold text-slate-600 hover:bg-slate-50 cursor-pointer"
                  >
                    Hủy
                  </button>
                  <button
                    type="submit"
                    className="px-5 py-2.5 bg-indigo-600 text-white rounded-xl font-bold hover:bg-indigo-700 shadow-sm shadow-indigo-200 cursor-pointer"
                  >
                    Lưu buổi học
                  </button>
                </div>
              </form>
            )}

            {/* FORM 2: LỊCH HỌC LẶP LẠI CẢ KHÓA */}
            {addMode === 'recurring' && (
              <form onSubmit={handleCreateRecurring} className="space-y-3.5 text-xs">
                <div>
                  <label className="font-bold text-slate-700 block mb-1">
                    Chọn Lớp học cần sinh lịch <span className="text-rose-500">*</span>:
                  </label>
                  <select
                    required
                    value={recurringForm.class_id}
                    onChange={(e) => {
                      const cid = e.target.value;
                      const found = classesList.find(c => String(c.id) === String(cid));
                      setRecurringForm(prev => ({
                        ...prev,
                        class_id: cid,
                        start_date: found?.start_date || prev.start_date,
                        end_date: found?.end_date || prev.end_date,
                        teacher_id: found?.teacher_id || prev.teacher_id || (teachers[0]?.id || ''),
                        classroom_id: prev.classroom_id || (classrooms[0]?.id || ''),
                      }));
                    }}
                    className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-medium outline-hidden focus:border-indigo-600"
                  >
                    <option value="">-- Chọn lớp học --</option>
                    {classesList.map(c => (
                      <option key={c.id} value={c.id}>
                        {c.class_code} - {c.course_title} ({c.start_date || 'Chưa rõ'} → {c.end_date || 'Chưa rõ'})
                      </option>
                    ))}
                  </select>
                </div>

                {/* Thứ trong tuần */}
                <div>
                  <label className="font-bold text-slate-700 block mb-1.5">
                    Các thứ học trong tuần <span className="text-rose-500">*</span>:
                  </label>
                  <div className="grid grid-cols-7 gap-1.5">
                    {[
                      { label: 'T2', val: 0, title: 'Thứ Hai' },
                      { label: 'T3', val: 1, title: 'Thứ Ba' },
                      { label: 'T4', val: 2, title: 'Thứ Tư' },
                      { label: 'T5', val: 3, title: 'Thứ Năm' },
                      { label: 'T6', val: 4, title: 'Thứ Sáu' },
                      { label: 'T7', val: 5, title: 'Thứ Bảy' },
                      { label: 'CN', val: 6, title: 'Chủ Nhật' },
                    ].map(day => {
                      const isSelected = recurringForm.days_of_week.includes(day.val);
                      return (
                        <button
                          key={day.val}
                          type="button"
                          title={day.title}
                          onClick={() => {
                            setRecurringForm(prev => {
                              const nextDays = isSelected
                                ? prev.days_of_week.filter(d => d !== day.val)
                                : [...prev.days_of_week, day.val].sort();
                              return { ...prev, days_of_week: nextDays };
                            });
                          }}
                          className={`py-2 rounded-xl text-xs font-bold border transition cursor-pointer text-center ${
                            isSelected
                              ? 'bg-indigo-600 text-white border-indigo-600 shadow-xs'
                              : 'bg-white text-slate-700 border-slate-200 hover:bg-slate-50'
                          }`}
                        >
                          {day.label}
                        </button>
                      );
                    })}
                  </div>
                </div>

                {/* Khoảng thời gian lớp */}
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="font-bold text-slate-700 block mb-1">Ngày bắt đầu:</label>
                    <input
                      type="date"
                      required
                      value={recurringForm.start_date}
                      onChange={(e) => setRecurringForm({ ...recurringForm, start_date: e.target.value })}
                      className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-medium outline-hidden focus:border-indigo-600"
                    />
                  </div>
                  <div>
                    <label className="font-bold text-slate-700 block mb-1">Ngày kết thúc:</label>
                    <input
                      type="date"
                      required
                      value={recurringForm.end_date}
                      onChange={(e) => setRecurringForm({ ...recurringForm, end_date: e.target.value })}
                      className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-medium outline-hidden focus:border-indigo-600"
                    />
                  </div>
                </div>

                {/* Phòng học & Giảng viên */}
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="font-bold text-slate-700 block mb-1">Phòng học:</label>
                    <select
                      required
                      value={recurringForm.classroom_id}
                      onChange={(e) => setRecurringForm({ ...recurringForm, classroom_id: e.target.value })}
                      className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-medium outline-hidden focus:border-indigo-600"
                    >
                      <option value="">-- Chọn phòng --</option>
                      {classrooms.map(r => (
                        <option key={r.id} value={r.id}>
                          {r.room_code} ({r.building}) - {r.capacity} chỗ
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="font-bold text-slate-700 block mb-1">Giảng viên giảng dạy:</label>
                    <select
                      required
                      value={recurringForm.teacher_id}
                      onChange={(e) => setRecurringForm({ ...recurringForm, teacher_id: e.target.value })}
                      className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-medium outline-hidden focus:border-indigo-600"
                    >
                      <option value="">-- Chọn giảng viên --</option>
                      {teachers.map(t => (
                        <option key={t.id} value={t.id}>{t.full_name}</option>
                      ))}
                    </select>
                  </div>
                </div>

                {/* Preset Slots */}
                <div>
                  <label className="font-bold text-slate-700 block mb-1">Chọn khung ca học chuẩn:</label>
                  <div className="grid grid-cols-2 gap-2">
                    {TIME_SLOTS.map((slot, i) => (
                      <button
                        type="button"
                        key={i}
                        onClick={() => setRecurringForm({
                          ...recurringForm,
                          start_time: slot.start,
                          end_time: slot.end,
                          slot_name: slot.label,
                        })}
                        className={`p-2 rounded-xl border text-[11px] font-semibold text-left transition cursor-pointer ${
                          recurringForm.start_time === slot.start && recurringForm.end_time === slot.end
                            ? 'border-indigo-600 bg-indigo-50/70 text-indigo-700 font-bold'
                            : 'border-slate-200 hover:bg-slate-50 text-slate-700'
                        }`}
                      >
                        {slot.label}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="font-bold text-slate-700 block mb-1">Giờ bắt đầu:</label>
                    <input
                      type="text"
                      required
                      value={recurringForm.start_time}
                      onChange={(e) => setRecurringForm({ ...recurringForm, start_time: e.target.value })}
                      className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-mono font-medium outline-hidden focus:border-indigo-600 text-center"
                    />
                  </div>
                  <div>
                    <label className="font-bold text-slate-700 block mb-1">Giờ kết thúc:</label>
                    <input
                      type="text"
                      required
                      value={recurringForm.end_time}
                      onChange={(e) => setRecurringForm({ ...recurringForm, end_time: e.target.value })}
                      className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-mono font-medium outline-hidden focus:border-indigo-600 text-center"
                    />
                  </div>
                </div>

                {/* Confirm immediately checkbox */}
                <div className="flex items-center gap-2 pt-1">
                  <input
                    type="checkbox"
                    id="is_confirmed_recurring"
                    checked={recurringForm.is_confirmed}
                    onChange={(e) => setRecurringForm({ ...recurringForm, is_confirmed: e.target.checked })}
                    className="w-4 h-4 rounded text-indigo-600 focus:ring-indigo-500 border-slate-300 cursor-pointer"
                  />
                  <label htmlFor="is_confirmed_recurring" className="text-slate-700 font-medium cursor-pointer">
                    Xác nhận lịch học chính thức ngay khi sinh (không để ở dạng nháp)
                  </label>
                </div>

                <div className="flex justify-end gap-2.5 pt-3 border-t border-slate-100">
                  <button
                    type="button"
                    onClick={() => setShowAddModal(false)}
                    className="px-4 py-2.5 border border-slate-300 rounded-xl font-bold text-slate-600 hover:bg-slate-50 cursor-pointer"
                  >
                    Hủy
                  </button>
                  <button
                    type="submit"
                    className="px-5 py-2.5 bg-gradient-to-r from-indigo-600 to-indigo-500 text-white rounded-xl font-bold hover:from-indigo-700 hover:to-indigo-600 shadow-sm shadow-indigo-200 cursor-pointer flex items-center gap-1.5"
                  >
                    <Sparkles className="w-4 h-4" />
                    <span>Tự động sinh toàn bộ lịch học</span>
                  </button>
                </div>
              </form>
            )}
          </div>
        </div>,
        document.body
      )}

      {/* Modal: Sửa buổi học */}
      {showEditModal && editingSession && createPortal(
        <div className="fixed inset-0 bg-slate-950/60 backdrop-blur-xs flex items-center justify-center p-4 z-50 animate-in fade-in duration-200">
          <div className="bg-white rounded-3xl max-w-lg w-full p-6 sm:p-7 shadow-2xl border border-slate-200">
            <div className="flex items-center justify-between pb-3 border-b border-slate-100 mb-4">
              <div>
                <h3 className="text-lg font-black text-slate-900">
                  Điều chỉnh Buổi học: {editingSession.class_code}
                </h3>
                <span className="text-xs text-slate-400 font-medium">{editingSession.course_title}</span>
              </div>
              <button
                onClick={() => {
                  setShowEditModal(false);
                  setEditingSession(null);
                }}
                className="w-8 h-8 rounded-full hover:bg-slate-100 text-slate-400 hover:text-slate-600 flex items-center justify-center font-bold text-sm cursor-pointer"
              >
                ✕
              </button>
            </div>

            <form onSubmit={handleUpdateSession} className="space-y-3.5 text-xs">
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="font-bold text-slate-700 block mb-1">Phòng học:</label>
                  <select
                    value={editForm.classroom_id}
                    onChange={(e) => setEditForm({ ...editForm, classroom_id: Number(e.target.value) })}
                    className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-medium outline-hidden focus:border-indigo-600"
                  >
                    {classrooms.map(r => (
                      <option key={r.id} value={r.id}>
                        {r.room_code} ({r.building})
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="font-bold text-slate-700 block mb-1">Giảng viên giảng dạy:</label>
                  <select
                    value={editForm.teacher_id}
                    onChange={(e) => setEditForm({ ...editForm, teacher_id: Number(e.target.value) })}
                    className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-medium outline-hidden focus:border-indigo-600"
                  >
                    {teachers.map(t => (
                      <option key={t.id} value={t.id}>{t.full_name}</option>
                    ))}
                  </select>
                </div>
              </div>

              <div>
                <label className="font-bold text-slate-700 block mb-1">Ngày học:</label>
                <input
                  type="date"
                  value={editForm.session_date}
                  onChange={(e) => setEditForm({ ...editForm, session_date: e.target.value })}
                  className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-medium outline-hidden focus:border-indigo-600"
                />
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="font-bold text-slate-700 block mb-1">Giờ bắt đầu:</label>
                  <input
                    type="text"
                    value={editForm.start_time}
                    onChange={(e) => setEditForm({ ...editForm, start_time: e.target.value })}
                    className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-mono font-medium outline-hidden focus:border-indigo-600 text-center"
                  />
                </div>
                <div>
                  <label className="font-bold text-slate-700 block mb-1">Giờ kết thúc:</label>
                  <input
                    type="text"
                    value={editForm.end_time}
                    onChange={(e) => setEditForm({ ...editForm, end_time: e.target.value })}
                    className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-mono font-medium outline-hidden focus:border-indigo-600 text-center"
                  />
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="font-bold text-slate-700 block mb-1">Tên ca học:</label>
                  <input
                    type="text"
                    value={editForm.slot_name}
                    onChange={(e) => setEditForm({ ...editForm, slot_name: e.target.value })}
                    className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-medium outline-hidden focus:border-indigo-600"
                  />
                </div>
                <div>
                  <label className="font-bold text-slate-700 block mb-1">Trạng thái buổi học:</label>
                  <select
                    value={editForm.status}
                    onChange={(e) => setEditForm({ ...editForm, status: e.target.value })}
                    className="w-full border border-slate-300 p-2.5 rounded-xl bg-white font-semibold outline-hidden focus:border-indigo-600"
                  >
                    <option value="ACTIVE">Hoạt động (ACTIVE)</option>
                    <option value="CANCELLED">Đã hủy (CANCELLED)</option>
                  </select>
                </div>
              </div>

              {/* Conflict Status feedback */}
              {modalConflict && modalConflict.has_conflict && (
                <div className="p-3 rounded-xl bg-rose-50 border border-rose-200 text-rose-900 text-xs flex items-center gap-2">
                  <AlertTriangle className="w-4 h-4 text-rose-600 shrink-0" />
                  <span>{modalConflict.message}</span>
                </div>
              )}

              <div className="flex justify-end gap-2.5 pt-3 border-t border-slate-100">
                <button
                  type="button"
                  onClick={() => {
                    setShowEditModal(false);
                    setEditingSession(null);
                  }}
                  className="px-4 py-2.5 border border-slate-300 rounded-xl font-bold text-slate-600 hover:bg-slate-50 cursor-pointer"
                >
                  Hủy
                </button>
                <button
                  type="submit"
                  className="px-5 py-2.5 bg-indigo-600 text-white rounded-xl font-bold hover:bg-indigo-700 shadow-sm shadow-indigo-200 cursor-pointer"
                >
                  Cập nhật thay đổi
                </button>
              </div>
            </form>
          </div>
        </div>,
        document.body
      )}
    </div>
  );
};
