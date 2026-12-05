"""
Kịch bản Reg Acc AliExpress trên Firefox Android (ưu tiên Email trước, giữ Phone SMS222 dự phòng).
Cổng OTP:
- Email: API DongvanFB OAuth2 (core.otp_client.poll_mail_code).
- Phone: Link SMS222 (core.otp_client.poll_phone_code).
"""

from dataclasses import dataclass
import secrets
import string
import time
from typing import Callable, Optional

from config import (
    ALI_ACCOUNT_URL,
    ALI_BIND_EMAIL_URL,
    ALI_UPDATE_PASSWORD_URL,
    REG_CONFIG,
)
from core.account_pool import (
    AccountResultStore,
    FileAccountPool,
    MailAccount,
    PhoneAccount,
)
from core.captcha_handler import handle_captcha_if_needed
from core.otp_client import poll_mail_code, poll_phone_code
from core.session_timer import SessionStopped, check_stopped


@dataclass
class RegSessionState:
    """Trạng thái cục bộ của 1 luồng reg acc (tránh xung đột biến global giữa các máy)."""
    last_phone_code: str = ""
    phone_account: Optional[PhoneAccount] = None


def generate_strong_password(length: int = 12) -> str:
    """Sinh mật khẩu ngẫu nhiên gồm chữ hoa, chữ thường, số và ký tự đặc biệt."""
    length = max(8, int(length))
    symbols = "!@#$%&*"
    alphabet = string.ascii_letters + string.digits + symbols
    chars = [
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.digits),
        secrets.choice(symbols),
    ]
    while len(chars) < length:
        chars.append(secrets.choice(alphabet))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars[:length])


def _acquire_backup_phone(
    state: RegSessionState,
    phone_pool: Optional[FileAccountPool[PhoneAccount]],
    log: Callable[[str], None],
) -> Optional[PhoneAccount]:
    if state.phone_account is not None:
        return state.phone_account
    if phone_pool is None:
        return None
    phone = phone_pool.acquire()
    if phone is not None:
        state.phone_account = phone
        log(f"[Reg] Lấy SĐT dự phòng từ kho: {phone.sdt}")
    else:
        log("[Reg] Cảnh báo: Kho phones.txt đã hết SĐT dự phòng!")
    return phone


def _input_phone_code_step(
    device,
    state: RegSessionState,
    phone: PhoneAccount,
    *,
    timeout: int = 60,
    from_email_flow: bool = True,
    log: Callable[[str], None] = print,
) -> bool:
    """Chờ màn hình nhập mã SMS, đọc code từ link SMS222, điền code và bấm Verify."""
    visible, matched, _ = device.is_any_element_visible(
        ["edit the number", "Verify with an SMS Code", "Verify with an SMS code", "Mobile Number"],
        timeout=timeout,
    )
    if not visible:
        log(f"[{device.device_id}] Không thấy màn hình nhập SMS code.")
        return False

    def _abort_on_challenge() -> bool:
        hit_bad, bad_sel, _ = device.is_any_element_visible(
            [
                "You have exceeded the limit to verify the code",
                "CAPTCHA Verification",
                "Please slide to verify",
            ],
            timeout=0.5,
        )
        if hit_bad:
            log(f"[{device.device_id}] Gặp cảnh báo khi chờ SMS: {bad_sel}")
        return hit_bad

    for attempt in range(1, 4):
        if not handle_captcha_if_needed(device):
            return False

        # Nếu màn hình yêu cầu nhập SĐT và bấm Get Code
        has_mobile, _, _ = device.is_any_element_visible(["Mobile Number"], timeout=1.0)
        has_get_code, _, _ = device.is_any_element_visible(["Get Code"], timeout=1.0)
        if has_mobile and has_get_code:
            device.wait_and_input_text(phone.sdt, selector="EditText[0]", clear=True, timeout=15)
            device.hide_soft_keyboard()
            device.wait_and_tap_selector(["Get Code"], timeout=10)
            time.sleep(2.0)

        code = poll_phone_code(
            phone.sms_url,
            previous_code=state.last_phone_code,
            abort_check=_abort_on_challenge,
            log_fn=lambda msg: log(f"[{device.device_id}] {msg}"),
        )
        if code:
            state.last_phone_code = code
            is_split_box, _, _ = device.is_any_element_visible(["Mobile Number", "SMS code"], timeout=1.0)
            if is_split_box and from_email_flow:
                ok_typed = device.wait_and_input_text(code, selector="EditText[1]", clear=True, timeout=10)
            else:
                ok_typed = device.input_otp_digits(code, target_selector="EditText[0]", clear_count=6, timeout=10)
            if ok_typed:
                wrong, _, _ = device.is_any_element_visible(
                    ["try again", "The code is not correct"],
                    timeout=3.0,
                )
                if not wrong:
                    break

        log(f"[{device.device_id}] Thử Resend SMS code (lần {attempt}/3)...")
        device.wait_and_tap_selector(["Resend code", "Resend Code"], timeout=8)
        time.sleep(3.0)

    if device.wait_and_tap_selector(["Verify"], timeout=10):
        device.wait_for_page_loaded(timeout=15)

    if from_email_flow:
        time.sleep(5.0)
        device.launch_url(ALI_ACCOUNT_URL)
        device.wait_for_page_loaded(timeout=15)

    ok_after, _, brk = device.is_any_element_visible(
        ["Update password", "Account unlocked", "Orders", "My Orders"],
        break_on=["Trouble signing in?", "Page under maintenance", "CAPTCHA Verification", "Sign in with email code"],
        timeout=30,
    )
    if brk and "captcha" in brk.lower():
        if handle_captcha_if_needed(device):
            ok_after = True
    return ok_after


def _input_mail_code_step(
    device,
    mail: MailAccount,
    *,
    is_6digit: bool = False,
    for_signin: bool = True,
    phone_pool: Optional[FileAccountPool[PhoneAccount]] = None,
    state: Optional[RegSessionState] = None,
    timeout: int = 60,
    log: Callable[[str], None] = print,
) -> bool:
    """Lấy mã OTP email qua DongvanFB API, điền vào giao diện và xác thực."""
    visible, matched, _ = device.is_any_element_visible(
        ["Edit email", "Modify email address", "Resend Code", "Resend code", "Email verification code"],
        timeout=timeout,
    )
    if not visible:
        log(f"[{device.device_id}] Không thấy màn hình nhập mã email.")
        return False

    got_code = False
    for attempt in range(1, 5):
        if not handle_captcha_if_needed(device):
            return False
        code = poll_mail_code(
            mail.raw_line,
            is_6digit=is_6digit,
            log_fn=lambda msg: log(f"[{device.device_id}] {msg}"),
        )
        if code:
            ok_typed = device.input_otp_digits(code, target_selector="EditText[0]", clear_count=6, timeout=10)
            if for_signin:
                device.wait_and_tap_selector(["Sign in"], timeout=8)
            if ok_typed:
                wrong, _, _ = device.is_any_element_visible(
                    ["The code is not correct, please try again.", "Sign in with email code"],
                    break_on=["Verify with an SMS code", "Page under maintenance", "Email verification code", "Update password"],
                    timeout=4.0,
                )
                if not wrong:
                    got_code = True
                    break
                time.sleep(10.0)
        if attempt < 4:
            log(f"[{device.device_id}] Chưa xác nhận được mail code, bấm Resend (lần {attempt}/4)...")
            device.wait_and_tap_selector(["Resend code", "Resend Code"], timeout=8)
            time.sleep(3.0)

    if not got_code:
        return False

    device.wait_for_page_loaded(timeout=20)
    if not for_signin:
        for _ in range(3):
            device.wait_and_tap_selector(["Verify", "Register"], timeout=5)
            done, _, _ = device.is_any_element_visible(["Email added", "Update password"], timeout=8)
            if done:
                return True
        bad, _, _ = device.is_any_element_visible(
            ["This account already exists.", "Page under maintenance", "Verify with an SMS code"],
            timeout=3,
        )
        return not bad

    for _ in range(3):
        hit_issue, issue_sel, brk = device.is_any_element_visible(
            ["Verify with an SMS code", "Page under maintenance", "Trouble signing in?"],
            break_on=["Verify", "Update password", (mail.username, "user")],
            timeout=30,
        )
        if hit_issue:
            if "maintenance" in issue_sel.lower():
                device.launch_url(ALI_ACCOUNT_URL)
                device.wait_and_tap_selector(["Sign in with email code"], timeout=10)
                time.sleep(10.0)
                continue
            if "sms" in issue_sel.lower():
                if state is not None:
                    phone = _acquire_backup_phone(state, phone_pool, log)
                    if phone is not None:
                        return _input_phone_code_step(device, state, phone, timeout=timeout, from_email_flow=True, log=log)
                return False
            return True
        if brk and mail.username.lower() in brk.lower():
            return True
        device.wait_and_tap_selector(["Verify"], timeout=5)
        done, _, _ = device.is_any_element_visible(["Email added", "Update password", (mail.username, "user")], timeout=8)
        if done:
            return True
    return True


def _set_account_password(
    device,
    password: str,
    *,
    timeout: int = 45,
    log: Callable[[str], None] = print,
) -> bool:
    """Điền mật khẩu mới (2 ô EditText) và xác nhận Update password."""
    visible, _, _ = device.is_any_element_visible(["Update password"], timeout=timeout)
    if not visible:
        log(f"[{device.device_id}] Không thấy màn hình Update password.")
        return False

    if not device.wait_and_input_text(password, selector="EditText[0]", clear=True, timeout=15):
        log(f"[{device.device_id}] Không nhập được ô mật khẩu 1.")
        return False
    device.wait_and_input_text(password, selector="EditText[1]", clear=True, timeout=10)
    device.hide_soft_keyboard()

    device.wait_and_tap_selector(["Update password"], timeout=10)
    # Tắt hộp thoại gợi ý lưu mật khẩu của Firefox nếu hiện lên
    device.is_any_element_visible(["Never save", "Not now", "Password changed"], timeout=8)
    device.wait_and_tap_selector(["Never save", "Not now"], timeout=3)

    ok_changed, _, _ = device.is_any_element_visible(["Password changed"], timeout=timeout)
    return ok_changed


def register_aliexpress_account(
    device,
    mail_pool: Optional[FileAccountPool[MailAccount]],
    phone_pool: Optional[FileAccountPool[PhoneAccount]],
    result_store: Optional[AccountResultStore],
    *,
    password: str = "",
    timeout: Optional[int] = None,
    log_fn: Optional[Callable[[str], None]] = None,
    record_out: Optional[dict] = None,
) -> bool:
    """
    Reg acc AliExpress bằng kho Mail có sẵn (dongvanfb.net) và giữ SĐT SMS222 dự phòng
    khi AliExpress yêu cầu xác minh SMS.
    """
    log = log_fn or (lambda msg: print(msg, flush=True))
    action_timeout = int(timeout or REG_CONFIG["action_timeout"])
    pwd = (password or REG_CONFIG.get("default_password") or "").strip() or generate_strong_password(12)

    mail_acc = mail_pool.acquire() if mail_pool is not None else None
    if mail_acc is None:
        log(f"[{device.device_id}] Kho mails.txt đang trống -> bỏ qua bước reg acc.")
        return False

    state = RegSessionState()
    is_mail_added = False
    account_created = False
    status = "fail"
    note = ""
    returned_unused_mail = False

    try:
        log(f"[{device.device_id}] [Reg] Bắt đầu reg AliExpress bằng mail: {mail_acc.email}")
        device.launch_url(ALI_ACCOUNT_URL)
        device.wait_for_page_loaded(timeout=20)
        if not handle_captcha_if_needed(device):
            note = "User skipped captcha"
            return False

        # Đảm bảo vào đúng form nhập Email ("Trouble signing in?")
        entered_form = False
        for _ in range(3):
            ok_form, matched, _ = device.is_any_element_visible(
                ["Trouble signing in?", "Sign in with email/phone", "Sign in"],
                timeout=action_timeout,
            )
            if not ok_form:
                device.launch_url(ALI_ACCOUNT_URL)
                device.wait_for_page_loaded(timeout=15)
                continue
            if "trouble signing in" in matched.lower():
                entered_form = True
                break
            device.wait_and_tap_selector(["Sign in with email/phone", "Sign in"], timeout=8)
            time.sleep(2.0)

        if not entered_form:
            note = "Khong vao duoc form dang nhap"
            log(f"[{device.device_id}] [Reg] {note}")
            return False

        # Bước 1: Nhập Email & vượt xác minh Email / SMS nếu có
        logged_in = False
        for attempt in range(1, 9):
            if not handle_captcha_if_needed(device):
                note = "User skipped captcha"
                return False

            disabled_hit, _, _ = device.is_any_element_visible(["Account disabled", "Enable Now"], timeout=1.5)
            if disabled_hit:
                account_created = True
                note = "Account disabled"
                return False

            found_login_field, _, brk = device.is_any_element_visible(
                ["Trouble signing in?"],
                break_on=[
                    "CAPTCHA Verification",
                    "Please slide to verify",
                    "Verify with an SMS code",
                    "Use SMS verification code to verify",
                    "id=fm-login-password",
                    "Modify email address",
                    "Email verification code",
                    "Page under maintenance",
                    (mail_acc.username, "user"),
                    "Account disabled",
                    "Sign in with email code",
                    "Update password",
                ],
                timeout=20,
            )

            if found_login_field:
                if not device.wait_and_input_text(mail_acc.email, selector="EditText[0]", clear=True, timeout=15):
                    device.launch_url(ALI_ACCOUNT_URL)
                    device.wait_for_page_loaded(timeout=15)
                    continue
                device.hide_soft_keyboard()
                device.wait_and_tap_selector(["Continue"], timeout=10)
                time.sleep(1.5)
                device.wait_and_tap_selector(["Continue"], timeout=4)
                device.is_any_element_visible(
                    ["Modify email address", "Email verification code"],
                    break_on=["id=fm-login-password", "Verify with an SMS code"],
                    timeout=12,
                )
                continue

            brk_low = brk.lower()
            if mail_acc.username.lower() in brk_low or "update password" in brk_low:
                logged_in = True
                break
            if "fm-login-password" in brk_low:
                account_created = True
                note = "Tai khoan da ton tai"
                log(f"[{device.device_id}] [Reg] Email {mail_acc.email} đã tồn tại tài khoản.")
                return False
            if "account disabled" in brk_low:
                account_created = True
                note = "Account disabled"
                return False
            if "captcha" in brk_low or "slide" in brk_low:
                if not handle_captcha_if_needed(device):
                    note = "Captcha"
                    return False
                continue
            if "modify email address" in brk_low or "email verification code" in brk_low:
                if _input_mail_code_step(
                    device, mail_acc, is_6digit=False, for_signin=True,
                    phone_pool=phone_pool, state=state, timeout=action_timeout, log=log
                ):
                    logged_in = True
                    break
                note = "Khong lay duoc ma email"
                return False
            if "sign in with email code" in brk_low:
                device.wait_and_tap_selector(["Sign in with email code"], timeout=8)
                time.sleep(5.0)
                continue
            if "maintenance" in brk_low:
                device.launch_url(ALI_ACCOUNT_URL)
                device.wait_and_tap_selector(["Sign in with email code"], timeout=8)
                time.sleep(5.0)
                continue
            if "sms" in brk_low:
                phone = _acquire_backup_phone(state, phone_pool, log)
                if phone is None:
                    note = "Het SDT du phong trong phones.txt"
                    return False
                if _input_phone_code_step(device, state, phone, timeout=action_timeout, from_email_flow=True, log=log):
                    logged_in = True
                    break
                note = "Xac minh SMS du phong that bai"
                return False

            log(f"[{device.device_id}] [Reg] Thử lại bước đăng nhập (lần {attempt}/8)...")
            device.launch_url(ALI_ACCOUNT_URL)
            device.wait_for_page_loaded(timeout=15)

        if not logged_in:
            ok_after, _, _ = device.is_any_element_visible(
                ["Update password", (mail_acc.username, "user")],
                timeout=20,
            )
            if not ok_after:
                note = note or "Dang nhap/tao acc that bai"
                return False

        # Bước 2: Mở trang cập nhật mật khẩu (vòng lặp giới hạn 4 lần, tránh lặp vô hạn)
        ready_for_pwd = False
        for attempt in range(1, 5):
            device.launch_url(ALI_UPDATE_PASSWORD_URL)
            device.wait_for_page_loaded(timeout=20)
            if not handle_captcha_if_needed(device):
                note = "User skipped captcha"
                return False

            is_pwd_page, _, brk = device.is_any_element_visible(
                ["Update password"],
                break_on=[
                    "Trouble signing in?",
                    "Verify with an SMS Code",
                    "Verify with an SMS code",
                    "Email verification code",
                    "Modify email address",
                ],
                timeout=20,
            )
            if is_pwd_page:
                ready_for_pwd = True
                break

            brk_low = brk.lower()
            if "trouble signing in" in brk_low:
                device.wait_and_input_text(mail_acc.email, selector="EditText[0]", clear=True, timeout=12)
                device.hide_soft_keyboard()
                device.wait_and_tap_selector(["Continue"], timeout=8)
                time.sleep(2.0)
                _, _, brk = device.is_any_element_visible(
                    ["Update password"],
                    break_on=["Verify with an SMS Code", "Verify with an SMS code", "Email verification code"],
                    timeout=15,
                )
                brk_low = brk.lower()

            if "sms" in brk_low:
                phone = _acquire_backup_phone(state, phone_pool, log)
                if phone is None:
                    note = "Can SMS nhung het phones.txt"
                    return False
                if not _input_phone_code_step(device, state, phone, timeout=action_timeout, from_email_flow=False, log=log):
                    note = "Xac minh SMS doi mat khau that bai"
                    return False
            elif "email verification" in brk_low or "modify email" in brk_low:
                if not _input_mail_code_step(
                    device, mail_acc, is_6digit=True, for_signin=False,
                    phone_pool=phone_pool, state=state, timeout=action_timeout, log=log
                ):
                    note = "Xac minh mail 6 so doi mat khau that bai"
                    return False
            else:
                ready_for_pwd, _, _ = device.is_any_element_visible(["Update password"], timeout=8)
                if ready_for_pwd:
                    break

        if not ready_for_pwd:
            # Kiểm tra lần cuối trước khi từ bỏ
            device.launch_url(ALI_UPDATE_PASSWORD_URL)
            ready_for_pwd, _, _ = device.is_any_element_visible(["Update password"], timeout=15)

        if not ready_for_pwd or not _set_account_password(device, pwd, timeout=action_timeout, log=log):
            note = note or "Dat mat khau that bai"
            return False

        is_mail_added = True
        account_created = True
        status = "success"
        note = "Reg thanh cong"
        log(f"[{device.device_id}] [Reg] THÀNH CÔNG! Email={mail_acc.email} | Pass={pwd}")
        return True
    except SessionStopped:
        note = "Nguoi dung da bam Dung"
        log(f"[{device.device_id}] [Reg] Đã dừng theo yêu cầu.")
        return False
    except Exception as exc:
        note = f"Loi he thong: {exc}"
        log(f"[{device.device_id}] [Reg] Lỗi ngoại lệ: {exc}")
        return False
    finally:
        rec = {
            "sdt": state.phone_account.sdt if state.phone_account else "",
            "email": mail_acc.email,
            "password": pwd,
            "link": state.phone_account.sms_url if state.phone_account else "",
            "is_mail_added": is_mail_added,
            "account_created": account_created,
            "status": status,
            "device_id": device.device_id,
            "note": note,
        }
        if record_out is not None:
            record_out.update(rec)
        if result_store is not None and not returned_unused_mail:
            result_store.save(**rec)
