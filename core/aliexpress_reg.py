"""
Kịch bản Reg Acc AliExpress trên Firefox Android (ưu tiên Email trước, giữ Phone SMS222 dự phòng).
Cổng OTP:
- Email: API DongvanFB OAuth2 (core.otp_client.poll_mail_code).
- Phone: Link SMS222 (core.otp_client.poll_phone_code).
"""

from dataclasses import dataclass
import re
import secrets
import string
import time
from typing import Callable, List, Optional, Tuple
import xml.etree.ElementTree as ET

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


def _read_screen_text(device) -> str:
    """Đọc toàn bộ text/content-desc đang hiển thị trong trang web (bỏ qua thanh URL trình duyệt)."""
    u2_dev = device.get_u2() if hasattr(device, "get_u2") else None
    if u2_dev is None:
        return ""
    try:
        xml = u2_dev.dump_hierarchy()
    except Exception:
        return ""
    if not isinstance(xml, str) or not xml.strip():
        return ""
    parts = []
    try:
        root = ET.fromstring(xml)
        for node in root.iter("node"):
            rid = (node.get("resource-id") or "").strip()
            if rid == "mozac_browser_toolbar_edit_url_view":
                parts.append("mozac_browser_toolbar_edit_url_view")
                continue
            if rid in ("ADDRESSBAR_URL_BOX", "mozac_browser_toolbar_url_view"):
                continue
            txt = (node.get("text") or "").strip()
            desc = (node.get("content-desc") or "").strip()
            if txt:
                parts.append(txt)
            if desc and desc != txt:
                parts.append(desc)
            if rid:
                parts.append(rid)
    except Exception:
        parts.append(xml)
    return " ".join(parts).lower()


def _classify_screen_text(screen_text: str, mail_username: str = "") -> str:
    """Nhận diện trạng thái màn hình AliExpress hiện tại từ text UI."""
    t = (screen_text or "").lower()
    if not t.strip():
        return "unknown"
    if "stay in firefox" in t or ("open this link" in t and "open in app" in t):
        return "stay_in_firefox"
    if "trending on google" in t or "mozac_browser_toolbar_edit_url_view" in t:
        return "browser_url_overlay"
    if "password changed" in t:
        return "password_changed"
    if "account disabled" in t:
        return "account_disabled"
    if "captcha verification" in t or "please slide to verify" in t:
        return "captcha"
    if "page under maintenance" in t:
        return "maintenance"
    if "account unlocked" in t or ("got it" in t and "unlocked" in t):
        return "account_unlocked"
    if "update password" in t or ("new password" in t and "confirm" in t):
        return "update_password"
    if (
        "verify with an sms code" in t
        or "use sms verification code" in t
        or "mobile number" in t
        or "edit the number" in t
    ):
        return "sms_verify"
    if "email verification code" in t:
        return "mail_otp_6"
    if (
        "please enter the 4-digit code" in t
        or "modify email address" in t
        or "resend code" in t
    ):
        return "mail_otp_4"
    if "sign in with email code" in t:
        return "sign_in_with_email_code"
    if "fm-login-password" in t or "enter your password" in t:
        return "password_login"
    if (
        "trouble signing in" in t
        or "email or phone number" in t
        or ("continue" in t and ("welcome to aliexpress" in t or "passkey" in t))
    ):
        return "email_input_form"
    if "sign in with email/phone" in t or ("sign in" in t and "register" in t):
        return "account_landing"
    if mail_username and mail_username.lower() in t:
        return "logged_in_account"
    if "ship to" in t or "welcome deals" in t or "categories" in t:
        return "home"
    return "unknown"


@dataclass
class RegSessionState:
    """Trạng thái cục bộ của 1 luồng reg acc (tránh xung đột biến global giữa các máy)."""
    last_phone_code: str = ""
    last_mail_code: str = ""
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


def _tap_maintenance_keep_shopping(device, log: Callable[[str], None]) -> bool:
    """Bấm nút 'Keep shopping' trên màn hình ấm trà (Page under maintenance)."""
    log(f"[{device.device_id}] [Reg] Gặp màn hình ấm trà (Page under maintenance) -> bấm 'Keep shopping'...")
    tapped = device.wait_and_tap_selector(
        ["Keep shopping", "Keep Shopping", "Try again", "Refresh"],
        timeout=8,
    )
    time.sleep(2.0)
    return bool(tapped)


def _submit_email_continue(device, log: Callable[[str], None]) -> bool:
    """Bấm nút Continue sau khi nhập Email (chờ bàn phím ẩn hẳn, bấm và fallback Enter)."""
    time.sleep(0.8)
    log(f"[{device.device_id}] [Reg] Đang bấm nút Continue...")
    tapped = device.wait_and_tap_selector(["Continue", "Next", "Submit", "Sign in"], timeout=10)
    if not tapped:
        log(f"[{device.device_id}] [Reg] Không thấy nút Continue bằng text -> thử gửi phím Enter...")
        if hasattr(device, "execute_cmd"):
            try:
                device.execute_cmd(["shell", "input", "keyevent", "66"], timeout=5)
                tapped = True
            except Exception:
                pass
    return bool(tapped)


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


def _detect_red_got_it_xy(device) -> Optional[Tuple[int, int]]:
    """Dò nút đỏ 'Got it' ở bottom-sheet (phòng trường hợp GeckoView không xuất node XML)."""
    try:
        u2_getter = getattr(device, "get_u2", None)
        u2 = u2_getter() if callable(u2_getter) else None
        if u2 is None:
            return None
        img = u2.screenshot()
        if img is None:
            return None
        rgb = img.convert("RGB")
        w, h = rgb.size
        px = rgb.load()
        cx = w // 2
        red_ys: List[int] = []
        for y in range(int(h * 0.78), int(h * 0.94), 3):
            r, g, b = px[cx, y]
            if r > 180 and g < 75 and b < 75:
                red_ys.append(y)
        if len(red_ys) >= 4:
            return (cx, (red_ys[0] + red_ys[-1]) // 2)
    except Exception:
        pass
    return None


def _tap_got_it_button(device, log: Callable[[str], None], *, force_fallback: bool = True) -> bool:
    """Bấm nút 'Got it' bằng selector, fallback sang nhận diện nút đỏ nếu XML bị miss."""
    if device.wait_and_tap_selector(["Got it", "Got It", "GOT IT"], timeout=4):
        return True
    xy = _detect_red_got_it_xy(device)
    if xy is not None:
        log(f"[{device.device_id}] [OTP-Phone] Không thấy text 'Got it' trong XML -> bấm nút đỏ tại ({xy[0]}, {xy[1]})...")
        device.tap(xy[0], xy[1])
        time.sleep(0.8)
        return True
    if force_fallback:
        w, h = device.get_screen_size()
        log(f"[{device.device_id}] [OTP-Phone] Fallback bấm vị trí 'Got it' ({w // 2}, {int(h * 0.87)})...")
        device.tap(w // 2, int(h * 0.87))
        time.sleep(0.8)
        return True
    return False


def _input_phone_code_step(
    device,
    state: RegSessionState,
    phone: PhoneAccount,
    *,
    phone_pool: Optional[FileAccountPool[PhoneAccount]] = None,
    max_phone_swaps: int = 2,
    timeout: int = 60,
    from_email_flow: bool = True,
    log: Callable[[str], None] = print,
) -> bool:
    """Chờ màn hình nhập mã SMS, đọc code từ link SMS222, điền code và bấm Verify."""
    visible, matched, _ = device.is_any_element_visible(
        [
            "edit the number",
            "Verify with an SMS Code",
            "Verify with an SMS code",
            "Use SMS verification code",
            "Add mobile number",
            "Mobile Number",
            "Phone number",
            "Get Code",
        ],
        timeout=timeout,
    )
    if not visible:
        log(f"[{device.device_id}] Không thấy màn hình nhập SMS code.")
        return False
    if "use sms verification code" in matched.lower():
        log(f"[{device.device_id}] [OTP-Phone] Thấy 'Use SMS verification code' -> bấm chuyển sang màn nhập SĐT...")
        device.wait_and_tap_selector(["Use SMS verification code"], timeout=8)
        time.sleep(2.0)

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

    got_sms_code = False
    for swap_idx in range(max_phone_swaps + 1):
        just_swapped = False
        if swap_idx > 0:
            if phone_pool is None:
                break
            can_edit, edit_sel, _ = device.is_any_element_visible(["Mobile Number", "edit the number"], timeout=2.0)
            if not can_edit:
                log(f"[{device.device_id}] [OTP-Phone] Màn hình hiện tại không có ô đổi SĐT -> không đổi số.")
                break
            next_phone = phone_pool.acquire()
            if next_phone is None:
                log(f"[{device.device_id}] [OTP-Phone] Kho phones.txt đã hết SĐT khác để đổi.")
                break
            phone = next_phone
            state.phone_account = next_phone
            state.last_phone_code = ""
            just_swapped = True
            log(
                f"[{device.device_id}] [OTP-Phone] Sau 3 lần thử không có SMS -> "
                f"đổi sang SĐT khác ({swap_idx}/{max_phone_swaps}): {phone.sdt}"
            )
            if "edit the number" in edit_sel.lower():
                device.wait_and_tap_selector(["edit the number"], timeout=5)
                time.sleep(1.5)
            device.wait_and_input_text(phone.sdt, selector="EditText[0]", clear=True, timeout=15)
            device.hide_soft_keyboard()
            device.wait_and_tap_selector(["Get Code", "Resend code", "Resend Code"], timeout=10)
            time.sleep(2.0)

        for attempt in range(1, 4):
            if not handle_captcha_if_needed(device):
                return False

            # Nếu màn hình yêu cầu nhập SĐT và bấm Get Code
            if not (just_swapped and attempt == 1):
                has_mobile, _, _ = device.is_any_element_visible(
                    ["Mobile Number", "Add mobile number", "Phone number"],
                    timeout=1.0,
                )
                has_get_code, code_btn_sel, _ = device.is_any_element_visible(
                    ["Get Code", "Get code", "Send code", "Send"],
                    timeout=1.0,
                )
                if has_mobile and has_get_code:
                    device.wait_and_input_text(phone.sdt, selector="EditText[0]", clear=True, timeout=15)
                    device.hide_soft_keyboard()
                    device.wait_and_tap_selector([code_btn_sel or "Get Code", "Get Code", "Send code"], timeout=10)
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
                if is_split_box:
                    ok_typed = device.wait_and_input_text(code, selector="EditText[1]", clear=True, timeout=10)
                else:
                    ok_typed = device.input_otp_digits(code, target_selector="EditText[0]", clear_count=6, timeout=10)
                if ok_typed:
                    wrong, _, _ = device.is_any_element_visible(
                        ["try again", "The code is not correct"],
                        timeout=3.0,
                    )
                    if not wrong:
                        got_sms_code = True
                        break

            if attempt < 3:
                log(f"[{device.device_id}] Thử Resend SMS code (lần {attempt}/3)...")
                device.wait_and_tap_selector(["Resend code", "Resend Code"], timeout=8)
                time.sleep(3.0)

        if got_sms_code:
            break

    if not got_sms_code:
        log(f"[{device.device_id}] [OTP-Phone] Không nhận được mã SMS sau khi đã thử đổi SĐT.")
        return False

    device.hide_soft_keyboard()
    time.sleep(0.8)
    log(f"[{device.device_id}] [OTP-Phone] Đang bấm nút Verify...")
    tapped_verify = device.wait_and_tap_selector(["Verify", "Confirm", "Submit", "Continue"], timeout=10)
    if not tapped_verify and hasattr(device, "execute_cmd"):
        try:
            device.execute_cmd(["shell", "input", "keyevent", "66"], timeout=5)
            tapped_verify = True
        except Exception:
            pass
    if tapped_verify:
        device.wait_for_page_loaded(timeout=15)
        time.sleep(2.0)

    # Nếu sau khi bấm vẫn đang kẹt trên trang SMS -> thử bấm Verify thêm 1 lần nữa
    still_sms, _, _ = device.is_any_element_visible(["Verify with an SMS code", "Verify with an SMS Code"], timeout=1.5)
    if still_sms:
        device.wait_and_tap_selector(["Verify", "Confirm", "Submit", "Continue"], timeout=5)
        device.wait_for_page_loaded(timeout=12)

    if from_email_flow:
        already_done, done_sel, _ = device.is_any_element_visible(
            ["Update password", "Account unlocked", "Sign in with email code", "Orders", "My Orders"],
            timeout=2.0,
        )
        if already_done and "account unlocked" in done_sel.lower():
            log(f"[{device.device_id}] [OTP-Phone] Thấy 'Account unlocked' -> bấm 'Got it' và chờ load xong...")
            _tap_got_it_button(device, log, force_fallback=True)
            device.wait_for_page_loaded(timeout=15)
            time.sleep(2.0)
        elif already_done and "sign in with email code" in done_sel.lower():
            log(f"[{device.device_id}] [OTP-Phone] Thấy 'Sign in with email code' -> bấm trực tiếp...")
            device.wait_and_tap_selector(["Sign in with email code"], timeout=8)
            device.wait_for_page_loaded(timeout=15)
            time.sleep(2.0)
            return True

    ok_after = False
    after_sel = ""
    brk = ""
    for _wait_slice in range(8):
        ok_after, after_sel, brk = device.is_any_element_visible(
            ["Update password", "Account unlocked", "Got it", "Orders", "My Orders"],
            break_on=["Trouble signing in?", "Page under maintenance", "CAPTCHA Verification", "Sign in with email code"],
            timeout=3.5,
        )
        if ok_after or brk:
            break
        red_xy = _detect_red_got_it_xy(device)
        if red_xy is not None:
            log(f"[{device.device_id}] [OTP-Phone] Phát hiện nút đỏ 'Got it' tại ({red_xy[0]}, {red_xy[1]}) -> bấm ngay...")
            device.tap(red_xy[0], red_xy[1])
            device.wait_for_page_loaded(timeout=12)
            time.sleep(1.5)
            ok_after = True
            break
    if ok_after and ("account unlocked" in after_sel.lower() or "got it" in after_sel.lower()):
        log(f"[{device.device_id}] [OTP-Phone] Thấy 'Account unlocked' -> bấm 'Got it' và chờ load xong...")
        _tap_got_it_button(device, log, force_fallback=True)
        device.wait_for_page_loaded(timeout=15)
        time.sleep(2.0)
    if brk and "maintenance" in brk.lower():
        _tap_maintenance_keep_shopping(device, log)
        device.launch_url(ALI_ACCOUNT_URL)
        device.wait_for_page_loaded(timeout=15)
        ok_after, _, brk = device.is_any_element_visible(
            ["Update password", "Account unlocked", "Orders", "My Orders"],
            timeout=15,
        )
    if brk and "captcha" in brk.lower():
        if handle_captcha_if_needed(device):
            ok_after = True
    if not ok_after:
        _tap_got_it_button(device, log, force_fallback=False)
        still_on_sms, _, _ = device.is_any_element_visible(
            ["Verify with an SMS code", "Verify with an SMS Code"],
            timeout=1.5,
        )
        if not still_on_sms:
            return True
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
        [
            "Edit email",
            "Modify email address",
            "Please enter the 4-digit code",
            "Resend Code",
            "Resend code",
            "Email verification code",
        ],
        timeout=timeout,
    )
    if not visible:
        log(f"[{device.device_id}] Không thấy màn hình nhập mã email.")
        return False

    def _screen_moved_away() -> bool:
        cur_text = _read_screen_text(device)
        if not cur_text:
            return False
        cur_screen = _classify_screen_text(cur_text, mail.username)
        return cur_screen not in ("mail_otp_4", "mail_otp_6", "unknown")

    got_code = False
    for attempt in range(1, 5):
        if _screen_moved_away():
            log(f"[{device.device_id}] [OTP-Mail] Màn hình đã chuyển sang trạng thái mới -> thoát chờ mail OTP.")
            return "ok"
        if not handle_captcha_if_needed(device):
            return False
        code = poll_mail_code(
            mail.raw_line,
            is_6digit=is_6digit,
            previous_code=(state.last_mail_code if state is not None else ""),
            stop_check=_screen_moved_away,
            log_fn=lambda msg: log(f"[{device.device_id}] {msg}"),
        )
        if _screen_moved_away():
            log(f"[{device.device_id}] [OTP-Mail] Màn hình đã chuyển trong lúc chờ OTP -> tiếp tục State Machine.")
            return "ok"
        if code:
            if state is not None:
                state.last_mail_code = code
            ok_typed = device.input_otp_digits(code, target_selector="EditText[0]", clear_count=6, timeout=10)
            if for_signin:
                device.hide_soft_keyboard()
                time.sleep(0.5)
                device.wait_and_tap_selector(
                    ["Register", "Login", "Log in", "Verify", "Continue", "Submit", "Sign in"],
                    timeout=8,
                )
            if ok_typed:
                time.sleep(1.5)
                device.wait_for_page_loaded(timeout=20)
                wrong, wrong_sel, _ = device.is_any_element_visible(
                    ["The code is not correct, please try again.", "Sign in with email code"],
                    break_on=["Verify with an SMS code", "Page under maintenance", "Email verification code", "Update password"],
                    timeout=4.0,
                )
                if not wrong:
                    got_code = True
                    break
                if "sign in with email code" in wrong_sel.lower():
                    log(f"[{device.device_id}] [Reg] Thấy nút 'Sign in with email code' -> bấm vào...")
                    device.wait_and_tap_selector(["Sign in with email code"], timeout=8)
                    time.sleep(3.0)
                    continue
                time.sleep(10.0)
        if attempt < 4:
            # Nếu nút Resend đang đếm ngược (ví dụ "(51s) Resend code"), chờ hết đếm ngược rồi mới bấm
            u2_dev = device.get_u2() if hasattr(device, "get_u2") else None
            if u2_dev is not None:
                try:
                    xml = u2_dev.dump_hierarchy()
                    if isinstance(xml, str):
                        m_cd = re.search(r"\((\d+)\s*s\)\s*resend", xml, re.I)
                        if m_cd:
                            wait_s = min(int(m_cd.group(1)) + 2, 65)
                            log(f"[{device.device_id}] Nút Resend đang đếm ngược {m_cd.group(1)}s -> chờ {wait_s}s...")
                            time.sleep(wait_s)
                except Exception:
                    pass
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

    return "ok"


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

    # Click vào ô New password đầu tiên -> nếu Firefox gợi ý mật khẩu thì bấm 'Not now' trước
    def _dismiss_pwd_popup() -> None:
        device.wait_and_tap_selector(["Not now", "Never save"], timeout=2.0)

    first_box = device._find_edit_text_node(selector="EditText[0]", instance=0) if hasattr(device, "_find_edit_text_node") else None
    if first_box is not None and hasattr(device, "tap_node"):
        device.tap_node(first_box)
        time.sleep(0.6)
        _dismiss_pwd_popup()
        time.sleep(0.3)

    if not device.wait_and_input_text(password, selector="EditText[0]", clear=True, timeout=15):
        _dismiss_pwd_popup()
        device.wait_and_tap_selector(["Dismiss", "Cancel"], timeout=1.5)
        device.hide_soft_keyboard()
        time.sleep(1.5)
        if not device.wait_and_input_text(password, selector="EditText[0]", clear=True, timeout=15):
            log(f"[{device.device_id}] Không nhập được ô mật khẩu 1.")
            return False
    _dismiss_pwd_popup()

    # Kiểm tra lại ô New password (EditText[0]) nếu bị popup che làm chưa nhập được chữ -> nhập bù
    if hasattr(device, "_find_edit_text_node"):
        box0 = device._find_edit_text_node(selector="EditText[0]", instance=0)
        raw_b0 = box0.get("text") if (box0 is not None and hasattr(box0, "get")) else None
        if isinstance(raw_b0, str):
            b0_txt = raw_b0.strip().lower()
            if not b0_txt or "new password" in b0_txt or "password" in b0_txt:
                log(f"[{device.device_id}] [Reg] Ô New password vẫn trống -> tắt gợi ý và nhập lại...")
                device.tap_node(box0)
                time.sleep(0.5)
                _dismiss_pwd_popup()
                u2_dev = device.get_u2() if hasattr(device, "get_u2") else None
                if u2_dev is not None:
                    try:
                        u2_dev.send_keys(password, clear=False)
                    except Exception:
                        device.type_text(password)
                else:
                    device.type_text(password)
                time.sleep(0.4)

    device.wait_and_input_text(password, selector="EditText[1]", clear=True, timeout=10)
    _dismiss_pwd_popup()
    device.hide_soft_keyboard()
    time.sleep(0.5)

    device.wait_and_tap_selector(["Update password"], timeout=10)
    log(f"[{device.device_id}] [Reg-Pwd] Đã điền mật khẩu và bấm nút Update password, chờ xác nhận...")
    # Chờ xác nhận đổi mật khẩu; nếu hộp thoại 'Save password?' / 'Never save' của Firefox che mất WebView thì bấm 'Never save' trước
    ok_changed = False
    deadline = time.monotonic() + max(timeout, 60)
    retried_submit = False
    while time.monotonic() < deadline:
        hit, hit_sel, _ = device.is_any_element_visible(
            [
                "Password changed",
                "Your password has been updated",
                "Successfully",
                "Never save",
                "Not now",
                "Save password?",
            ],
            timeout=5.0,
        )
        if hit:
            low_hit = hit_sel.lower()
            if "never save" in low_hit or "not now" in low_hit or "save password" in low_hit:
                device.wait_and_tap_selector(["Never save", "Not now"], timeout=3.0)
                time.sleep(0.8)
                continue
            ok_changed = True
            device.wait_and_tap_selector(["Never save", "Not now"], timeout=1.5)
            break

        if not retried_submit and (deadline - time.monotonic()) < 15:
            retried_submit = True
            still_pwd, _, _ = device.is_any_element_visible(["Update password"], timeout=1.5)
            if still_pwd:
                _dismiss_pwd_popup()
                device.wait_and_tap_selector(["Update password"], timeout=6)

    if not ok_changed:
        log(f"[{device.device_id}] [Reg-Pwd] Không thấy thông báo 'Password changed' sau khi bấm Update password.")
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

        otp_verified = False
        update_pwd_launches = 0
        unknown_streak = 0
        maintenance_streak = 0
        email_form_streak = 0
        pwd_retry_count = 0
        start_ts = time.time()

        for step in range(1, 61):
            if time.time() - start_ts > 720:
                note = note or "Het thoi gian reg tai khoan"
                return False

            screen_text = _read_screen_text(device)
            screen = _classify_screen_text(screen_text, mail_acc.username)
            if screen == "unknown":
                log(f"[{device.device_id}] [Reg-SM] Bước {step}: màn hình = unknown | text={screen_text[:140]!r}")
            else:
                log(f"[{device.device_id}] [Reg-SM] Bước {step}: màn hình = {screen}")

            if screen != "unknown":
                unknown_streak = 0
            if screen != "maintenance":
                maintenance_streak = 0
            if screen != "email_input_form":
                email_form_streak = 0

            if screen == "stay_in_firefox":
                device.wait_and_tap_selector(["Stay in Firefox", "Stay in browser", "Cancel"], timeout=6)
                time.sleep(2.0)
                continue

            if screen == "browser_url_overlay":
                device.hide_soft_keyboard()
                device.press_back()
                time.sleep(1.5)
                continue

            if screen == "password_changed":
                device.wait_and_tap_selector(["Never save", "Not now"], timeout=2.0)
                is_mail_added = True
                account_created = True
                status = "success"
                note = "Reg thanh cong"
                log(f"[{device.device_id}] [Reg] THÀNH CÔNG! Email={mail_acc.email} | Pass={pwd}")
                return True

            if screen == "account_disabled":
                account_created = True
                note = "Account disabled"
                return False

            if screen == "password_login":
                account_created = True
                note = "Tai khoan da ton tai"
                log(f"[{device.device_id}] [Reg] Email {mail_acc.email} đã tồn tại tài khoản.")
                return False

            if screen == "captcha":
                cap_t0 = time.time()
                if not handle_captcha_if_needed(device):
                    note = "User skipped captcha"
                    return False
                start_ts += (time.time() - cap_t0)
                time.sleep(1.5)
                continue

            if screen == "maintenance":
                maintenance_streak += 1
                if maintenance_streak <= 2:
                    _tap_maintenance_keep_shopping(device, log)
                    device.wait_for_page_loaded(timeout=10)
                else:
                    maintenance_streak = 0
                    log(f"[{device.device_id}] [Reg] Kẹt màn hình ấm trà -> chuyển hướng lại...")
                    device.launch_url(ALI_UPDATE_PASSWORD_URL if otp_verified else ALI_ACCOUNT_URL)
                    device.wait_for_page_loaded(timeout=15)
                continue

            if screen == "account_unlocked":
                _tap_got_it_button(device, log, force_fallback=True)
                time.sleep(2.0)
                continue

            if screen == "update_password":
                if _set_account_password(device, pwd, timeout=action_timeout, log=log):
                    is_mail_added = True
                    account_created = True
                    status = "success"
                    note = "Reg thanh cong"
                    log(f"[{device.device_id}] [Reg] THÀNH CÔNG! Email={mail_acc.email} | Pass={pwd}")
                    return True
                pwd_retry_count += 1
                if pwd_retry_count <= 1:
                    log(f"[{device.device_id}] [Reg-Pwd] Thử lại bước đặt mật khẩu (lần {pwd_retry_count}/1)...")
                    device.wait_for_page_loaded(timeout=10)
                    time.sleep(2.0)
                    continue
                note = "Dat mat khau that bai"
                return False

            if screen == "sms_verify":
                phone = _acquire_backup_phone(state, phone_pool, log)
                if phone is None:
                    note = "Het SDT du phong trong phones.txt"
                    return False
                if not _input_phone_code_step(
                    device, state, phone, phone_pool=phone_pool, timeout=action_timeout,
                    from_email_flow=(not otp_verified), log=log,
                ):
                    note = "Xac minh SMS that bai"
                    return False
                otp_verified = True
                continue

            if screen == "mail_otp_6":
                mail_res = _input_mail_code_step(
                    device, mail_acc, is_6digit=True, for_signin=False,
                    phone_pool=phone_pool, state=state, timeout=action_timeout, log=log,
                )
                if not mail_res:
                    note = "Xac minh mail 6 so that bai"
                    return False
                otp_verified = True
                continue

            if screen == "mail_otp_4":
                mail_res = _input_mail_code_step(
                    device, mail_acc, is_6digit=False, for_signin=True,
                    phone_pool=phone_pool, state=state, timeout=action_timeout, log=log,
                )
                if not mail_res:
                    note = "Khong lay duoc ma email"
                    return False
                if mail_res != "relogin":
                    otp_verified = True
                continue

            if screen == "sign_in_with_email_code":
                device.wait_and_tap_selector(["Sign in with email code"], timeout=8)
                time.sleep(2.5)
                continue

            if screen == "email_input_form":
                email_form_streak += 1
                if email_form_streak >= 10:
                    note = "Gui email Continue khong phan hoi"
                    return False
                if email_form_streak == 6:
                    log(f"[{device.device_id}] [Reg] Form email kẹt khi bấm Continue -> tải lại trang...")
                    device.launch_url(ALI_ACCOUNT_URL)
                    device.wait_for_page_loaded(timeout=15)
                    continue
                if mail_acc.email.lower() not in screen_text:
                    if not device.wait_and_input_text(mail_acc.email, selector="EditText[0]", clear=True, timeout=15):
                        time.sleep(2.0)
                        continue
                    device.hide_soft_keyboard()
                    _submit_email_continue(device, log)
                elif email_form_streak % 2 == 1:
                    _submit_email_continue(device, log)
                device.wait_for_page_loaded(timeout=12)
                time.sleep(5.0)
                continue

            if screen == "account_landing":
                device.wait_and_tap_selector(["Sign in with email/phone", "Sign In", "Sign in", "Register"], timeout=8)
                time.sleep(3.5)
                continue

            if screen in ("logged_in_account", "home"):
                if otp_verified or screen == "logged_in_account":
                    update_pwd_launches += 1
                    if update_pwd_launches > 4:
                        note = "Dat mat khau that bai"
                        return False
                    device.launch_url(ALI_UPDATE_PASSWORD_URL)
                else:
                    device.launch_url(ALI_ACCOUNT_URL)
                device.wait_for_page_loaded(timeout=20)
                time.sleep(2.5)
                continue

            # unknown / đang tải trang
            unknown_streak += 1
            device.wait_for_page_loaded(timeout=10)
            time.sleep(2.5)
            if unknown_streak >= 5:
                unknown_streak = 0
                if otp_verified:
                    update_pwd_launches += 1
                    if update_pwd_launches > 4:
                        note = "Dat mat khau that bai"
                        return False
                    device.launch_url(ALI_UPDATE_PASSWORD_URL)
                else:
                    device.launch_url(ALI_ACCOUNT_URL)
                device.wait_for_page_loaded(timeout=15)

        note = note or "Dat mat khau that bai"
        return False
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
            "sdt": state.phone_account.raw_line if state.phone_account else "",
            "email": mail_acc.raw_line,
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
