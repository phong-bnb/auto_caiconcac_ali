"""
Client lấy mã OTP từ API DongvanFB (Hotmail/Outlook OAuth2) và đường dẫn SMS222.
Được thiết kế an toàn đa luồng (không dùng biến toàn cục chia sẻ giữa các thiết bị).
"""

from datetime import datetime, timedelta, timezone
import re
import time
from typing import Callable, Optional

import requests

from config import OTP_CONFIG
from core.session_timer import check_stopped

MESSAGE_TIME_FMT = "%H:%M - %d/%m/%Y"
MESSAGE_TZ = timezone(timedelta(hours=7))  # UTC+7, Việt Nam
SUBJECT_4DIGIT_RE = re.compile(r"(?<!\d)\d{4}(?!\d)")
BODY_SPAN_CODE_RE = re.compile(r">(\d{4,8})</span>")
DIGITS_6_RE = re.compile(r"(?<!\d)\d{6}(?!\d)")


def parse_message_time(value: Optional[str]) -> Optional[datetime]:
    """Parse thời gian email dạng '20:05 - 07/11/2026' (UTC+7) thành datetime có timezone."""
    if not value:
        return None
    raw = str(value).strip()
    try:
        dt = datetime.strptime(raw, MESSAGE_TIME_FMT)
        return dt.replace(tzinfo=MESSAGE_TZ)
    except (ValueError, TypeError):
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M"):
        try:
            dt = datetime.strptime(raw, fmt)
            return dt.replace(tzinfo=MESSAGE_TZ)
        except (ValueError, TypeError):
            continue
    return None


def _mask_mail(mail_str: str) -> str:
    return mail_str.split("|", 1)[0].strip() if "|" in mail_str else mail_str.strip()


def get_code_from_dongvan_email(
    mail_str: str,
    *,
    is_6digit: bool = False,
    max_age_seconds: Optional[int] = None,
    dongvan_url: Optional[str] = None,
    sender_filter: Optional[str] = None,
    log_fn: Optional[Callable[[str], None]] = None,
    now_utc: Optional[datetime] = None,
    session: Optional[requests.Session] = None,
) -> Optional[str]:
    """
    Gọi API DongvanFB OAuth2 đọc hộp thư và trích xuất mã OTP từ AliExpress.
    Trả về chuỗi mã OTP (4 hoặc 6 chữ số) hoặc None nếu chưa có/lỗi.
    """
    log = log_fn or (lambda _msg: None)
    parts = [p.strip() for p in (mail_str or "").split("|")]
    if len(parts) != 4 or not all(parts[:4]):
        log(f"[OTP-Mail] Sai định dạng mail (cần email|pass|refresh_token|client_id): {_mask_mail(mail_str)}")
        return None

    email, password, refresh_token, client_id = parts
    url = dongvan_url or OTP_CONFIG["dongvan_url"]
    expected_sender = (sender_filter or OTP_CONFIG["aliexpress_sender"]).lower()
    age_limit = timedelta(
        seconds=int(max_age_seconds if max_age_seconds is not None else OTP_CONFIG["max_mail_age_seconds"])
    )

    headers = {
        "sec-ch-ua-platform": '"Windows"',
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36"
        ),
        "Content-Type": "application/json",
        "Accept": "*/*",
        "Origin": "https://dongvanfb.net",
        "Referer": "https://dongvanfb.net/",
    }
    payload = {
        "email": email,
        "pass": password,
        "refresh_token": refresh_token,
        "client_id": client_id,
    }

    poster = session.post if session is not None else requests.post
    try:
        resp = poster(url, json=payload, headers=headers, timeout=30)
        data = resp.json()
        if not data.get("status"):
            log(f"[OTP-Mail] DongvanFB trả status=False cho {email}: {data.get('messages', 'Unknown error')}")
            return None

        now = now_utc or datetime.now(timezone.utc)
        messages = data.get("messages") or []
        for idx, msg in enumerate(messages):
            sender = str(msg.get("from", "") or "")
            if expected_sender not in sender.lower():
                continue

            raw_date = msg.get("date")
            msg_time = parse_message_time(raw_date)
            if msg_time is not None:
                age = now - msg_time
                if age > age_limit or age < timedelta(minutes=-5):
                    log(f"[OTP-Mail] Bỏ qua msg#{idx} ({email}) vì lệch/quá hạn ({age})")
                    continue
            elif raw_date:
                log(f"[OTP-Mail] Không parse được date msg#{idx}: {raw_date!r}, vẫn thử đọc nội dung.")

            if is_6digit:
                body = str(msg.get("message", "") or "")
                match = BODY_SPAN_CODE_RE.search(body)
                if match and len(match.group(1)) == 6:
                    return match.group(1)
                clean_body = re.sub(r"<[^>]+>", " ", body)
                match_alt = DIGITS_6_RE.search(clean_body)
                if match_alt:
                    return match_alt.group(0)
            else:
                subject = str(msg.get("subject", "") or "")
                match = SUBJECT_4DIGIT_RE.search(subject)
                if match:
                    return match.group(0)
                body = str(msg.get("message", "") or "")
                match_span = BODY_SPAN_CODE_RE.search(body)
                if match_span and len(match_span.group(1)) == 4:
                    return match_span.group(1)
        return None
    except Exception as exc:
        log(f"[OTP-Mail] Lỗi khi gọi API DongvanFB cho {email}: {type(exc).__name__}: {exc}")
        return None


def get_code_from_sms222_url(
    url: str,
    *,
    timeout: tuple[float, float] | float = (5.0, 15.0),
    session: Optional[requests.Session] = None,
    log_fn: Optional[Callable[[str], None]] = None,
) -> Optional[str]:
    """Tải nội dung từ link SMS222 và trích xuất chuỗi 6 chữ số OTP đầu tiên."""
    clean_url = (url or "").strip()
    if not clean_url:
        return None
    getter = session.get if session is not None else requests.get
    try:
        with getter(clean_url, timeout=timeout) as resp:
            resp.raise_for_status()
            match = DIGITS_6_RE.search(resp.text or "")
            return match.group(0) if match else None
    except Exception as exc:
        if log_fn:
            log_fn(f"[OTP-Phone] Lỗi đọc link SMS ({clean_url}): {type(exc).__name__}: {exc}")
        return None


def poll_mail_code(
    mail_str: str,
    *,
    is_6digit: bool = False,
    previous_code: str = "",
    attempts: Optional[int] = None,
    interval: Optional[float] = None,
    stop_check: Optional[Callable[[], bool]] = None,
    log_fn: Optional[Callable[[str], None]] = None,
) -> Optional[str]:
    """Lặp polling lấy mã OTP từ email qua API DongvanFB (bỏ qua nếu trùng `previous_code`)."""
    log = log_fn or (lambda _msg: None)
    max_tries = max(1, int(attempts if attempts is not None else OTP_CONFIG["otp_retry_attempts"]))
    wait_sec = max(0.5, float(interval if interval is not None else OTP_CONFIG["otp_retry_interval"]))

    for idx in range(1, max_tries + 1):
        check_stopped()
        if stop_check and stop_check():
            return None
        log(f"[OTP-Mail] Đang lấy code mail lần {idx}/{max_tries} ({_mask_mail(mail_str)})...")
        code = get_code_from_dongvan_email(mail_str, is_6digit=is_6digit, log_fn=log)
        if code:
            if previous_code and code == previous_code:
                log(f"[OTP-Mail] Code {code} trùng code cũ, tiếp tục chờ mail mới...")
            else:
                log(f"[OTP-Mail] Lấy được code={code}")
                return code
        if idx < max_tries:
            end_w = time.monotonic() + wait_sec
            while time.monotonic() < end_w:
                check_stopped()
                if stop_check and stop_check():
                    return None
                time.sleep(min(0.25, max(0.01, end_w - time.monotonic())))
    return None


def poll_phone_code(
    sms_url: str,
    *,
    previous_code: str = "",
    abort_check: Optional[Callable[[], bool]] = None,
    attempts: Optional[int] = None,
    interval: Optional[float] = None,
    stop_check: Optional[Callable[[], bool]] = None,
    log_fn: Optional[Callable[[str], None]] = None,
) -> Optional[str]:
    """
    Lặp polling lấy mã OTP 6 số từ link SMS222.
    Tránh trùng mã cũ bằng tham số `previous_code` cục bộ theo từng luồng thiết bị.
    """
    log = log_fn or (lambda _msg: None)
    max_tries = max(1, int(attempts if attempts is not None else OTP_CONFIG["otp_retry_attempts"]))
    wait_sec = max(0.5, float(interval if interval is not None else OTP_CONFIG["otp_retry_interval"]))

    for idx in range(1, max_tries + 1):
        check_stopped()
        if stop_check and stop_check():
            return None
        if abort_check and abort_check():
            return None
        log(f"[OTP-Phone] Đang đọc link SMS lần {idx}/{max_tries}...")
        code = get_code_from_sms222_url(sms_url, log_fn=log)
        if code:
            if previous_code and code == previous_code:
                log(f"[OTP-Phone] Code {code} trùng code cũ, tiếp tục chờ SMS mới...")
            else:
                log(f"[OTP-Phone] Lấy được SMS code={code}")
                return code
        if idx < max_tries:
            end_w = time.monotonic() + wait_sec
            while time.monotonic() < end_w:
                check_stopped()
                if stop_check and stop_check():
                    return None
                time.sleep(min(0.25, max(0.01, end_w - time.monotonic())))
    return None
