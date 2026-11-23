import secrets
from datetime import datetime, timezone, timedelta
from sqlalchemy.orm import Session
from app.modules.accounts.models import User
from app.core.security import verify_password, create_access_token, get_password_hash
from app.core.exceptions import BusinessException, NotFoundException
from app.modules.auth.schemas import (
    LoginRequest, RegisterRequest, TokenResponse,
    ForgotPasswordRequest, ForgotPasswordResponse,
    ResetPasswordRequest, ResetPasswordResponse
)
from app.common.notifier import mask_email, mask_phone, send_otp_email, send_otp_sms

MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 15
RESET_CODE_EXPIRY_MINUTES = 15

class AuthService:
    @staticmethod
    def _check_account_lockout(user: User) -> tuple[bool, int]:
        """Kiểm tra tài khoản có đang bị khóa tạm thời do nhập sai quá 5 lần không"""
        if not user.locked_until:
            return False, 0
        
        now = datetime.now(timezone.utc)
        locked_time = user.locked_until
        if locked_time.tzinfo is None:
            locked_time = locked_time.replace(tzinfo=timezone.utc)
            
        if locked_time > now:
            remaining_seconds = int((locked_time - now).total_seconds())
            remaining_minutes = max(1, (remaining_seconds + 59) // 60)
            return True, remaining_minutes
            
        return False, 0

    @staticmethod
    def authenticate_user(db: Session, creds: LoginRequest) -> TokenResponse:
        login_input = creds.username.strip()
        # Truy vấn tìm tài khoản bất kể trạng thái is_deleted để phản hồi chính xác lý do lỗi
        matched_users = db.query(User).filter(
            (User.username == login_input) | (User.email == login_input)
        ).all()
        
        # 1. Trường hợp tài khoản không tồn tại
        if not matched_users:
            raise BusinessException("Tài khoản không tồn tại trong hệ thống. Vui lòng kiểm tra lại thông tin hoặc đăng ký tài khoản mới.")

        if len(matched_users) == 1:
            user = matched_users[0]
        else:
            # Nếu người dùng nhập chính xác username -> ưu tiên khớp username
            exact_username = [u for u in matched_users if u.username.lower() == login_input.lower()]
            if exact_username:
                user = exact_username[0]
            else:
                # Đăng nhập bằng email dùng chung cho nhiều tài khoản (vd: Admin và Phụ huynh)
                # Thử tìm tài khoản khớp mật khẩu nhập vào
                valid_users = [u for u in matched_users if not u.is_deleted and verify_password(creds.password, u.hashed_password)]
                if len(valid_users) == 1:
                    user = valid_users[0]
                elif len(valid_users) > 1:
                    roles_str = " và ".join([u.role.value for u in valid_users])
                    raise BusinessException(
                        f"Địa chỉ email này dùng chung cho nhiều tài khoản ({roles_str}). "
                        f"Vui lòng nhập Tên đăng nhập (Username) để chọn vai trò bạn muốn truy cập."
                    )
                else:
                    user = matched_users[0]

        # 2. Trường hợp tài khoản đã bị xóa (Soft-deleted)
        if user.is_deleted:
            raise BusinessException("Tài khoản này đã bị xóa khỏi hệ thống. Vui lòng liên hệ ban quản trị để được hỗ trợ.")

        # 3. Kiểm tra trạng thái hoạt động do Quản trị viên quản trị (Khóa tài khoản)
        if not user.is_active:
            raise BusinessException("Tài khoản của bạn đã bị Quản trị viên khóa hoặc vô hiệu hóa. Vui lòng liên hệ ban quản trị để được hỗ trợ.")

        # 4. Kiểm tra tài khoản có đang bị khóa tạm thời do nhập sai quá 5 lần không
        is_locked, remaining_minutes = AuthService._check_account_lockout(user)
        if is_locked:
            raise BusinessException(
                f"Tài khoản của bạn đã bị khóa tạm thời do nhập sai mật khẩu quá 5 lần. "
                f"Vui lòng thử lại sau {remaining_minutes} phút hoặc liên hệ Quản trị viên để mở khóa ngay."
            )
        
        # Nếu thời gian khóa đã hết thì reset trạng thái
        if user.locked_until is not None:
            user.locked_until = None
            user.failed_login_attempts = 0
            db.commit()

        # 5. Xác thực mật khẩu
        if not verify_password(creds.password, user.hashed_password):
            user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
            
            if user.failed_login_attempts >= MAX_FAILED_ATTEMPTS:
                user.locked_until = datetime.now(timezone.utc) + timedelta(minutes=LOCKOUT_MINUTES)
                # D-03 & BUG-075: Atomic increment to prevent lost updates during concurrent lockout/revocation
                from app.modules.accounts.service import AccountService
                AccountService.increment_token_version(db, user.id)
                db.commit()
                raise BusinessException(
                    f"Bạn đã nhập sai mật khẩu 5 lần. Tài khoản đã bị khóa tạm thời trong {LOCKOUT_MINUTES} phút để bảo mật. Vui lòng thử lại sau."
                )
            else:
                remaining = MAX_FAILED_ATTEMPTS - user.failed_login_attempts
                db.commit()
                raise BusinessException(
                    f"Mật khẩu không chính xác. Bạn còn {remaining} lần thử trước khi tài khoản bị khóa tạm thời."
                )
        
        # Đăng nhập thành công: reset số lần sai và thời gian khóa
        user.failed_login_attempts = 0
        user.locked_until = None
        db.commit()

        # BUG-076: Validate token_version before issuance; no fallback to 0
        if user.token_version is None or not isinstance(user.token_version, int):
            raise BusinessException("Tài khoản chưa có token version hợp lệ. Vui lòng liên hệ quản trị viên.")

        token = create_access_token(subject=user.id, role=user.role.value, token_version=user.token_version)
        return TokenResponse(
            access_token=token,
            user_id=user.id,
            username=user.username,
            full_name=user.full_name,
            role=user.role,
            avatar_url=user.avatar_url
        )

    @staticmethod
    def register_user(db: Session, req: RegisterRequest) -> TokenResponse:
        """Đăng ký tài khoản mới cho học viên hoặc phụ huynh"""
        from app.core.permissions import RoleEnum
        username = req.username.strip().lower()
        email = req.email.strip().lower()
        full_name = req.full_name.strip()

        if len(username) < 3:
            raise BusinessException("Tên đăng nhập phải có ít nhất 3 ký tự.")

        if len(req.password) < 6:
            raise BusinessException("Mật khẩu phải có tối thiểu 6 ký tự.")

        # Vai trò cho phép tự đăng ký: STUDENT hoặc PARENT
        chosen_role = req.role if req.role in [RoleEnum.STUDENT, RoleEnum.PARENT] else RoleEnum.STUDENT

        # Kiểm tra trùng lặp username
        existing_username = db.query(User).filter(User.username == username).first()
        if existing_username:
            raise BusinessException("Tên đăng nhập này đã được sử dụng. Vui lòng chọn tên đăng nhập khác.")

        # Kiểm tra trùng lặp email
        existing_email = db.query(User).filter(User.email == email, User.is_deleted == False).first()
        if existing_email:
            # Cho phép Phụ huynh dùng chung email với tài khoản Admin/Staff/Teacher đã có
            allowed_shared = {
                RoleEnum.PARENT: {RoleEnum.ADMIN, RoleEnum.ACADEMIC_STAFF, RoleEnum.TEACHER},
                RoleEnum.ADMIN: {RoleEnum.PARENT},
                RoleEnum.ACADEMIC_STAFF: {RoleEnum.PARENT},
                RoleEnum.TEACHER: {RoleEnum.PARENT},
            }
            same_role = db.query(User).filter(User.email == email, User.role == chosen_role, User.is_deleted == False).first()
            if same_role:
                raise BusinessException(f"Địa chỉ email này đã được sử dụng cho một tài khoản {chosen_role.value}.")
            if existing_email.role not in allowed_shared.get(chosen_role, set()):
                raise BusinessException("Địa chỉ email này đã được sử dụng. Vui lòng chọn email khác.")

        user = User(
            username=username,
            email=email,
            full_name=full_name,
            hashed_password=get_password_hash(req.password),
            role=chosen_role,
            phone=req.phone.strip() if req.phone else None,
            is_active=True,
            token_version=0
        )
        db.add(user)
        db.flush()

        # Nếu là học viên thì tự động tạo Student profile
        if chosen_role == RoleEnum.STUDENT:
            from app.modules.students.models import Student
            student = Student(
                user_id=user.id,
                student_code=f"HV{user.id:04d}",
                status="ACTIVE"
            )
            db.add(student)

        db.commit()
        db.refresh(user)

        # BUG-076: Validate token_version before issuance
        if user.token_version is None or not isinstance(user.token_version, int):
            raise BusinessException("Không thể cấp token: token_version không hợp lệ.")

        token = create_access_token(subject=user.id, role=user.role.value, token_version=user.token_version)
        return TokenResponse(
            access_token=token,
            user_id=user.id,
            username=user.username,
            full_name=user.full_name,
            role=user.role,
            avatar_url=user.avatar_url
        )

    @staticmethod
    def forgot_password(db: Session, req: ForgotPasswordRequest) -> ForgotPasswordResponse:
        """
        Tạo mã OTP xác thực khôi phục mật khẩu và gửi trực tiếp về địa chỉ Email đăng ký.
        """
        user = None
        email_input = req.email.strip().lower() if req.email else None
        id_input = req.identifier.strip().lower() if req.identifier else None

        # 1. Tra cứu theo Email đăng ký
        if email_input:
            users = db.query(User).filter(
                User.email == email_input,
                User.is_deleted == False
            ).all()
            if not users:
                raise BusinessException(f"Địa chỉ Email '{email_input}' không tồn tại trong hệ thống. Vui lòng kiểm tra lại.")
            if id_input:
                matched = [u for u in users if u.username.lower() == id_input]
                user = matched[0] if matched else users[0]
            else:
                user = users[0]

            # Gán mã OTP chung cho các tài khoản dùng chung email này để tiện khôi phục
            otp_code = f"{secrets.randbelow(900000) + 100000}"
            expires_at = datetime.now(timezone.utc) + timedelta(minutes=RESET_CODE_EXPIRY_MINUTES)
            for u in users:
                if u.is_active:
                    u.reset_token = otp_code
                    u.reset_token_expires_at = expires_at
            db.commit()

            masked_email = mask_email(user.email)
            resp_message = (
                f"Mã OTP gồm 6 chữ số đã được gửi trực tiếp tới hòm thư Email {masked_email}. "
                f"Vui lòng kiểm tra hộp thư (hoặc thư rác / spam) để lấy mã xác thực. (Hiệu lực {RESET_CODE_EXPIRY_MINUTES} phút)"
            )

            send_otp_email(
                to_email=user.email.strip(),
                recipient_name=user.full_name,
                otp_code=otp_code,
                expires_in_minutes=RESET_CODE_EXPIRY_MINUTES
            )

            return ForgotPasswordResponse(
                identifier=user.username,
                email=user.email,
                phone=user.phone or "",
                channel="EMAIL",
                target_masked=masked_email,
                    expires_in_minutes=RESET_CODE_EXPIRY_MINUTES,
                message=resp_message
            )

        # 2. Fallback định danh username / email (tương thích backward & test suites)
        elif id_input:
            user = db.query(User).filter(
                (User.username == id_input) | (User.email == id_input),
                User.is_deleted == False
            ).first()
            if not user:
                raise NotFoundException("Tài khoản người dùng", id_input)
        elif req.phone:
            phone_val = req.phone.strip()
            user = db.query(User).filter(User.phone == phone_val, User.is_deleted == False).first()
            if not user:
                raise NotFoundException("Tài khoản người dùng với số điện thoại", phone_val)
        else:
            raise BusinessException("Vui lòng nhập địa chỉ Email đăng ký của tài khoản.")

        if not user.is_active:
            raise BusinessException("Tài khoản này đã bị vô hiệu hóa, vui lòng liên hệ bộ phận Học vụ.")

        if not user.email:
            raise BusinessException("Tài khoản này chưa được cập nhật địa chỉ Email trong hồ sơ.")

        # Sinh mã OTP 6 chữ số ngẫu nhiên an toàn
        otp_code = f"{secrets.randbelow(900000) + 100000}"
        user.reset_token = otp_code
        user.reset_token_expires_at = datetime.now(timezone.utc) + timedelta(minutes=RESET_CODE_EXPIRY_MINUTES)
        db.commit()

        # Gửi Email thật qua Gmail SMTP
        send_otp_email(
            to_email=user.email.strip(),
            recipient_name=user.full_name,
            otp_code=otp_code,
            expires_in_minutes=RESET_CODE_EXPIRY_MINUTES
        )

        masked_email = mask_email(user.email)
        resp_message = (
            f"Mã xác thực OTP đã được gửi thành công tới email {masked_email}. "
            f"Vui lòng kiểm tra hộp thư (hoặc thư rác / spam) để lấy mã xác thực. (Hiệu lực {RESET_CODE_EXPIRY_MINUTES} phút)"
        )

        return ForgotPasswordResponse(
            identifier=user.username,
            email=user.email,
            phone=user.phone or "",
            channel="EMAIL",
            target_masked=masked_email,
            expires_in_minutes=RESET_CODE_EXPIRY_MINUTES,
            message=resp_message
        )

    @staticmethod
    def reset_password(db: Session, req: ResetPasswordRequest) -> ResetPasswordResponse:
        """Xác thực mã OTP và đặt mật khẩu mới, đồng thời giải phóng khóa tài khoản"""
        id_val = req.identifier.strip() if req.identifier else (req.email.strip() if req.email else (req.phone.strip() if req.phone else ""))
        if not id_val:
            raise BusinessException("Vui lòng cung cấp định danh tài khoản để đặt lại mật khẩu.")

        users = db.query(User).filter(
            (User.username == id_val) | (User.email == id_val) | (User.phone == id_val),
            User.is_deleted == False
        ).all()

        if not users:
            raise NotFoundException("Tài khoản người dùng", id_val)

        exact_match = [u for u in users if u.username.lower() == id_val.lower()]
        if exact_match:
            user = exact_match[0]
        else:
            otp_match = [u for u in users if u.reset_token and u.reset_token.strip() == req.reset_code.strip()]
            user = otp_match[0] if otp_match else users[0]

        if len(req.new_password) < 6:
            raise BusinessException("Mật khẩu mới phải có độ dài tối thiểu 6 ký tự.")

        if not user.reset_token or user.reset_token.strip() != req.reset_code.strip():
            raise BusinessException("Mã xác thực OTP không chính xác. Vui lòng kiểm tra lại tin nhắn SMS hoặc email.")

        # Kiểm tra hạn sử dụng của mã OTP
        if user.reset_token_expires_at:
            expires_at = user.reset_token_expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at < datetime.now(timezone.utc):
                raise BusinessException("Mã xác thực OTP đã hết hạn (quá 15 phút). Vui lòng yêu cầu mã mới.")

        # Cập nhật mật khẩu mới và mở khóa tài khoản
        user.hashed_password = get_password_hash(req.new_password)
        user.failed_login_attempts = 0
        user.locked_until = None
        user.reset_token = None
        user.reset_token_expires_at = None
        # D-02 & BUG-075: Atomic increment to revoke all existing sessions
        from app.modules.accounts.service import AccountService
        AccountService.increment_token_version(db, user.id)
        db.commit()

        return ResetPasswordResponse(
            success=True,
            message="Đặt lại mật khẩu thành công! Tài khoản đã được mở khóa, bạn có thể đăng nhập ngay bằng mật khẩu mới."
        )
