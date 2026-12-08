"""
Driver nâng cấp sử dụng `uiautomator2` + `adbutils` + `lxml` + `Pillow`,
đồng thời giữ đầy đủ fallback sang ADB shell truyền thống (`ADBDevice`).

Cung cấp:
- Kết nối nhanh qua `uiautomator2`, đọc cây UI (`lxml`) nhanh gấp nhiều lần `adb uiautomator dump`.
- Vuốt cong tự nhiên theo đường Bezier (`swipe_points`) hoặc fallback `adb swipe`.
- Kiểm tra trình duyệt tải xong trang (`wait_for_browser_loaded` kết hợp XML + thanh Progress Bar).
- Hỗ trợ tự vượt màn hình Welcome/First-Run của Chrome & Firefox.
- Điều khiển trình duyệt (`open_url`, `reload_browser`, `browser_back`, `browser_forward`, `close_browser`).
- Telemetry & công cụ scrcpy: Pin, IP LAN/Public, Quốc gia (GeoIP), Mở khóa màn hình, Giữ sáng màn hình,
  Xoay màn hình, Chụp ảnh, Paste từ clipboard, Cài APK, Soi UI XML.
- Hỗ trợ Add to Cart & Change IP Link.
"""

from __future__ import annotations

import base64
import json
import os
import random
import re
import shlex
import subprocess
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import uiautomator2 as u2
except ImportError:
    u2 = None

try:
    from lxml import etree as lxml_etree
except ImportError:
    lxml_etree = None

try:
    from PIL import Image
except ImportError:
    Image = None

from config import (
    CAPTCHA_KEYWORDS,
    DELAYS,
    EBAY_CATEGORIES,
    EBAY_SEARCH_URL,
    EBAY_WEB_HOME,
    SUPPORTED_BROWSERS,
)
from core.adb_manager import ADBDevice, adb_path
from core.human_motion import generate_bezier_points, random_delay
from core.runtime_paths import get_app_dir, setup_bundled_environment
from core.session_timer import SessionExpired, remaining, sleep


BROWSER_ALIASES: Dict[str, str] = {
    "chrome": "com.android.chrome",
    "com.android.chrome": "com.android.chrome",
    "firefox": "org.mozilla.firefox",
    "org.mozilla.firefox": "org.mozilla.firefox",
    "opera": "com.opera.browser",
    "com.opera.browser": "com.opera.browser",
    "brave": "com.brave.browser",
    "com.brave.browser": "com.brave.browser",
    "samsung": "com.sec.android.app.sbrowser",
    "com.sec.android.app.sbrowser": "com.sec.android.app.sbrowser",
}

BROWSER_UI_LABELS: Dict[str, str] = {
    "com.android.chrome": "Chrome",
    "org.mozilla.firefox": "Firefox",
    "com.opera.browser": "Opera",
    "com.brave.browser": "Brave",
    "com.sec.android.app.sbrowser": "Samsung",
}

ANDROID_NAV_KEYCODES: Dict[str, int] = {
    "home": 3,
    "back": 4,
    "vol_up": 24,
    "vol_down": 25,
    "power": 26,
    "vol_mute": 164,
    "task": 187,
    "recents": 187,
}

_COUNTRY_NAMES_BY_CODE: Dict[str, str] = {
    "US": "United States",
    "GB": "United Kingdom",
    "UK": "United Kingdom",
    "CA": "Canada",
    "AU": "Australia",
    "DE": "Germany",
    "FR": "France",
    "JP": "Japan",
    "KR": "South Korea",
    "SG": "Singapore",
    "VN": "Vietnam",
    "NL": "Netherlands",
    "IT": "Italy",
    "ES": "Spain",
    "PL": "Poland",
    "BR": "Brazil",
    "MX": "Mexico",
    "IN": "India",
    "ID": "Indonesia",
    "TH": "Thailand",
    "MY": "Malaysia",
    "PH": "Philippines",
    "HK": "Hong Kong",
    "TW": "Taiwan",
}


def normalize_browser_package(raw_val: Any) -> str:
    s = str(raw_val or "").strip().lower()
    if not s:
        return "org.mozilla.firefox"
    if s in BROWSER_ALIASES:
        return BROWSER_ALIASES[s]
    for k, pkg in BROWSER_ALIASES.items():
        if k in s:
            return pkg
    if "." in s:
        return s
    return "org.mozilla.firefox"


def format_browser_for_ui(raw_val: Any) -> str:
    pkg = normalize_browser_package(raw_val)
    return BROWSER_UI_LABELS.get(pkg, pkg)


def _get_adb_exe(adb_exe: str = "") -> str:
    if adb_exe and Path(adb_exe).is_file():
        return adb_exe
    setup_bundled_environment()
    try:
        return adb_path()
    except Exception:
        return adb_exe or "adb"


def _win_creation_flags() -> int:
    if os.name == "nt":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    return 0


def run_adb_host_cmd(serial: str, args: List[str], timeout: float = 10.0, adb_exe: str = "") -> Tuple[int, str]:
    exe = _get_adb_exe(adb_exe)
    cmd = [exe, "-s", serial, *args]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(2.0, float(timeout)),
            check=False,
            creationflags=_win_creation_flags(),
        )
        out = (res.stdout or "") + ("\n" + res.stderr if res.stderr else "")
        return int(res.returncode), out.strip()
    except subprocess.TimeoutExpired:
        return -1, "timeout"
    except Exception as exc:
        return -1, str(exc)


def run_adb_shell(serial: str, shell_cmd: str, timeout: float = 6.0, adb_exe: str = "") -> str:
    rc, out = run_adb_host_cmd(serial, ["shell", shell_cmd], timeout=timeout, adb_exe=adb_exe)
    return out if rc == 0 or out else ""


def list_adb_devices_fast(adb_exe: str = "") -> List[str]:
    exe = _get_adb_exe(adb_exe)
    try:
        res = subprocess.run(
            [exe, "devices"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
            creationflags=_win_creation_flags(),
        )
        devices: List[str] = []
        for line in (res.stdout or "").splitlines()[1:]:
            parts = line.strip().split()
            if len(parts) >= 2 and parts[1] == "device":
                devices.append(parts[0])
        return devices
    except Exception:
        return []


def _is_usable_ip(ip_str: str) -> bool:
    ip = (ip_str or "").strip()
    if not ip or ip in ("0.0.0.0", "127.0.0.1", "::1"):
        return False
    return bool(re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", ip) or ":" in ip)


def get_device_ip(serial: str, adb_exe: str = "") -> str:
    """Lấy IP LAN/interface hiện tại trên điện thoại qua ADB."""
    out = run_adb_shell(
        serial,
        "ip -4 addr show wlan0 2>/dev/null | grep -oE 'inet [0-9.]+' | awk '{print $2}' | head -n 1",
        timeout=4.0,
        adb_exe=adb_exe,
    )
    if _is_usable_ip(out):
        return out.strip()
    out2 = run_adb_shell(
        serial,
        "ip route get 1.1.1.1 2>/dev/null | grep -oE 'src [0-9.]+' | awk '{print $2}' | head -n 1",
        timeout=4.0,
        adb_exe=adb_exe,
    )
    if _is_usable_ip(out2):
        return out2.strip()
    return ""


def get_device_battery_info(serial: str, adb_exe: str = "") -> Dict[str, Any]:
    out = run_adb_shell(serial, "dumpsys battery", timeout=5.0, adb_exe=adb_exe)
    info: Dict[str, Any] = {
        "level": -1,
        "percent": -1,
        "is_charging": False,
        "is_plugged": False,
        "temperature_c": None,
    }
    if not out:
        cap = run_adb_shell(serial, "cat /sys/class/power_supply/battery/capacity 2>/dev/null", timeout=3.0, adb_exe=adb_exe)
        if cap.strip().isdigit():
            lvl = int(cap.strip())
            info["level"] = lvl
            info["percent"] = lvl
        return info

    scale = 100
    level = -1
    for line in out.splitlines():
        s = line.strip()
        low = s.lower()
        if low.startswith("level:"):
            try:
                level = int(s.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif low.startswith("scale:"):
            try:
                scale = max(1, int(s.split(":", 1)[1].strip()))
            except ValueError:
                pass
        elif low.startswith("status:"):
            # BatteryManager.BATTERY_STATUS_CHARGING = 2, FULL = 5
            val = s.split(":", 1)[1].strip()
            if val in ("2", "5"):
                info["is_charging"] = True
        elif any(low.startswith(k) for k in ("ac powered:", "usb powered:", "wireless powered:")):
            if "true" in low:
                info["is_plugged"] = True
        elif low.startswith("temperature:"):
            try:
                raw_t = int(s.split(":", 1)[1].strip())
                info["temperature_c"] = round(raw_t / 10.0, 1)
            except ValueError:
                pass

    if level >= 0:
        pct = int(round(level * 100 / scale))
        info["level"] = pct
        info["percent"] = pct
    return info


def _parse_geoip_payload(raw_text: str, fallback_ip: str = "") -> Dict[str, str]:
    res = {
        "public_ip": fallback_ip if _is_usable_ip(fallback_ip) else "",
        "country": "",
        "country_code": "",
        "isp": "",
        "location": "",
        "location_short": "",
    }
    text = (raw_text or "").strip()
    if not text:
        return res

    if "ip=" in text and "loc=" in text:
        kv = {}
        for line in text.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                kv[k.strip()] = v.strip()
        ip_val = kv.get("ip", "")
        cc = kv.get("loc", "").upper()
        if _is_usable_ip(ip_val):
            res["public_ip"] = ip_val
        if cc and cc not in ("XX", "T1", "A1", "A2", "O1", "--"):
            res["country_code"] = cc
            res["country"] = _COUNTRY_NAMES_BY_CODE.get(cc, cc)
    elif "{" in text:
        try:
            start = text.find("{")
            end = text.rfind("}")
            data = json.loads(text[start : end + 1])
            if isinstance(data, dict):
                ip_val = str(data.get("ip") or data.get("query") or data.get("ipAddress") or "")
                if _is_usable_ip(ip_val):
                    res["public_ip"] = ip_val
                cc = str(data.get("country_code") or data.get("countryCode") or data.get("country") or "").strip().upper()
                if len(cc) == 2 and cc.isalpha():
                    res["country_code"] = cc
                country = str(data.get("countryName") or data.get("country_name") or "").strip()
                if not country and len(str(data.get("country", ""))) > 2:
                    country = str(data.get("country", "")).strip()
                if not country and res["country_code"]:
                    country = _COUNTRY_NAMES_BY_CODE.get(res["country_code"], res["country_code"])
                res["country"] = country
                res["isp"] = str(data.get("isp") or data.get("org") or "").strip()
        except Exception:
            pass

    if res["country"] and res["country_code"]:
        res["location"] = f"{res['country']} ({res['country_code']})"
        res["location_short"] = res["country_code"]
    elif res["country"]:
        res["location"] = res["country"]
        res["location_short"] = res["country"]
    return res


def get_device_public_ip_location(serial: str, adb_exe: str = "", timeout: float = 6.0) -> Dict[str, str]:
    """
    Truy vấn IP Public và Quốc gia trực tiếp từ đường truyền mạng trên điện thoại qua ADB shell
    (phản ánh đúng IP Proxy/MiChanger của thiết bị).
    """
    cmd = (
        "if command -v curl >/dev/null 2>&1; then "
        "curl -fsSL --max-time 4 'https://1.1.1.1/cdn-cgi/trace' 2>/dev/null || "
        "curl -fsSL --max-time 4 'http://ip-api.com/json/?fields=status,country,countryCode,isp,query' 2>/dev/null; "
        "elif command -v toybox >/dev/null 2>&1; then "
        "toybox wget -qO- 'http://ip-api.com/json/?fields=status,country,countryCode,isp,query' 2>/dev/null; "
        "fi"
    )
    out = run_adb_shell(serial, cmd, timeout=timeout, adb_exe=adb_exe)
    parsed = _parse_geoip_payload(out)
    if parsed.get("public_ip") and not parsed.get("location"):
        # Nếu chỉ lấy được IP từ 1.1.1.1, tra cứu country từ PC cho chính IP đó
        try:
            req = urllib.request.Request(
                f"https://api.country.is/{parsed['public_ip']}",
                headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                pc_payload = resp.read().decode("utf-8", errors="replace")
                parsed2 = _parse_geoip_payload(pc_payload, fallback_ip=parsed["public_ip"])
                if parsed2.get("location"):
                    return parsed2
        except Exception:
            pass
    return parsed


def is_device_screen_locked(serial: str, adb_exe: str = "") -> Tuple[bool, bool]:
    out = run_adb_shell(
        serial,
        "dumpsys power 2>/dev/null | grep -E 'mWakefulness=|Display Power:'; "
        "dumpsys window 2>/dev/null | grep -E 'mShowingLockscreen|isStatusBarKeyguard|mDreamingLockscreen|mKeyguardShowing'",
        timeout=4.0,
        adb_exe=adb_exe,
    ).lower()
    awake = ("mwakefulness=awake" in out) or ("display power: state=on" in out)
    if ("mwakefulness=asleep" in out) or ("mwakefulness=dozing" in out) or ("display power: state=off" in out):
        awake = False
    locked = any(
        k in out
        for k in (
            "mshowinglockscreen=true",
            "isstatusbarkeyguard=true",
            "mdreaminglockscreen=true",
            "mkeyguardshowing=true",
        )
    )
    return awake, locked


def unlock_device_screen(serial: str, pin: str = "", adb_exe: str = "") -> bool:
    awake, locked = is_device_screen_locked(serial, adb_exe=adb_exe)
    if not awake:
        run_adb_shell(serial, "input keyevent 224; wm dismiss-keyguard >/dev/null 2>&1", timeout=4.0, adb_exe=adb_exe)
        time.sleep(0.35)
    out = run_adb_shell(serial, "wm size 2>/dev/null", timeout=3.0, adb_exe=adb_exe)
    m = re.search(r"(\d{3,5})x(\d{3,5})", out)
    w, h = (int(m.group(1)), int(m.group(2))) if m else (1080, 1920)
    _, locked2 = is_device_screen_locked(serial, adb_exe=adb_exe)
    if locked2 or not awake:
        cx = w // 2
        run_adb_shell(
            serial,
            f"input keyevent 224; input swipe {cx} {int(h * 0.82)} {cx} {int(h * 0.20)} 240; "
            f"input keyevent 82; wm dismiss-keyguard >/dev/null 2>&1",
            timeout=5.0,
            adb_exe=adb_exe,
        )
        if pin and pin.strip():
            time.sleep(0.4)
            run_adb_shell(serial, f"input text {shlex.quote(pin.strip())}; input keyevent 66", timeout=4.0, adb_exe=adb_exe)
    _, locked_after = is_device_screen_locked(serial, adb_exe=adb_exe)
    return not locked_after


def keep_device_awake(serial: str, enable: bool = True, prev_stay_on: str = "", adb_exe: str = "") -> str:
    if enable:
        prev = run_adb_shell(serial, "settings get global stay_on_while_plugged_in 2>/dev/null", timeout=3.0, adb_exe=adb_exe).strip()
        run_adb_shell(
            serial,
            "svc power stayon true >/dev/null 2>&1; input keyevent 224 >/dev/null 2>&1; wm dismiss-keyguard >/dev/null 2>&1",
            timeout=4.0,
            adb_exe=adb_exe,
        )
        return prev if prev.isdigit() else "0"
    restore_val = prev_stay_on if (prev_stay_on or "").isdigit() else "0"
    run_adb_shell(
        serial,
        f"settings put global stay_on_while_plugged_in {restore_val} >/dev/null 2>&1; svc power stayon false >/dev/null 2>&1",
        timeout=4.0,
        adb_exe=adb_exe,
    )
    return restore_val


def pulse_device_stay_awake(serial: str, adb_exe: str = "") -> bool:
    run_adb_shell(serial, "svc power stayon true >/dev/null 2>&1; input keyevent 224 >/dev/null 2>&1", timeout=3.0, adb_exe=adb_exe)
    return True


def expand_device_notifications(serial: str, adb_exe: str = "") -> Tuple[bool, str]:
    if not serial:
        return False, "Thiếu serial thiết bị"
    run_adb_shell(serial, "cmd statusbar expand-notifications >/dev/null 2>&1 || service call statusbar 1 >/dev/null 2>&1", timeout=4.0, adb_exe=adb_exe)
    return True, "Đã mở thanh thông báo"


def send_android_nav_key(serial: str, key_action: str, adb_exe: str = "") -> bool:
    act = (key_action or "").strip().lower()
    if act == "unlock":
        return unlock_device_screen(serial, adb_exe=adb_exe)
    if act in ("notif", "notifications", "statusbar"):
        ok, _ = expand_device_notifications(serial, adb_exe=adb_exe)
        return ok
    if act == "power":
        run_adb_shell(serial, "input keyevent 26", timeout=3.0, adb_exe=adb_exe)
        return True
    code = ANDROID_NAV_KEYCODES.get(act)
    if code is not None:
        run_adb_shell(serial, f"input keyevent {code}", timeout=3.0, adb_exe=adb_exe)
        return True
    return False


def rotate_device_screen(serial: str, adb_exe: str = "") -> Tuple[bool, str]:
    if not serial:
        return False, "Thiếu serial thiết bị"
    cur = run_adb_shell(serial, "settings get system user_rotation", timeout=4.0, adb_exe=adb_exe).strip()
    try:
        cur_val = int(cur.splitlines()[0].strip()) if cur else 0
    except Exception:
        cur_val = 0
    new_val = 1 if cur_val in (0, 2) else 0
    run_adb_shell(
        serial,
        f"settings put system accelerometer_rotation 0; settings put system user_rotation {new_val}",
        timeout=4.0,
        adb_exe=adb_exe,
    )
    label = "Ngang (Landscape)" if new_val == 1 else "Dọc (Portrait)"
    return True, label


def capture_device_screenshot(serial: str, save_dir: Optional[Path] = None, adb_exe: str = "") -> Tuple[bool, str]:
    if not serial:
        return False, "Thiếu serial thiết bị"
    out_dir = Path(save_dir) if save_dir else (get_app_dir() / "screenshots")
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_serial = re.sub(r"[^A-Za-z0-9_.-]+", "_", serial)
    fname = f"shot_{safe_serial}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"
    target = out_dir / fname
    exe = _get_adb_exe(adb_exe)
    try:
        res = subprocess.run(
            [exe, "-s", serial, "exec-out", "screencap", "-p"],
            capture_output=True,
            timeout=10.0,
            check=False,
            creationflags=_win_creation_flags(),
        )
        data = res.stdout or b""
        idx = data.find(b"\x89PNG\r\n\x1a\n")
        if idx >= 0:
            target.write_bytes(data[idx:])
            return True, str(target.resolve())
        return False, "Không nhận được ảnh PNG từ screencap"
    except Exception as exc:
        return False, str(exc)


def _escape_adb_text(text: str) -> str:
    special = set(r'\"`$&|;<>()*?!~#[]{}^')
    parts: List[str] = []
    for ch in text:
        if ch == " ":
            parts.append("%s")
        elif ch == "'":
            parts.append(r"\'")
        elif ch in special:
            parts.append("\\" + ch)
        else:
            parts.append(ch)
    return "".join(parts)


def paste_text_to_device(serial: str, text: str, adb_exe: str = "") -> Tuple[bool, str]:
    if not serial:
        return False, "Thiếu serial thiết bị"
    val = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not val:
        return False, "Clipboard đang trống"
    b64 = base64.b64encode(val.encode("utf-8")).decode("ascii")
    out = run_adb_shell(serial, f"am broadcast -a ADB_INPUT_B64 --es msg {shlex.quote(b64)}", timeout=4.0, adb_exe=adb_exe)
    if "result=-1" in out or "Broadcast completed" in out:
        return True, f"Đã dán {len(val)} ký tự (ADB Keyboard)"
    if all(c.isascii() and (c.isprintable() or c == "\n") for c in val):
        lines = val.split("\n")
        for idx, line in enumerate(lines):
            if line:
                run_adb_shell(serial, f"input text {_escape_adb_text(line)}", timeout=5.0, adb_exe=adb_exe)
            if idx < len(lines) - 1:
                run_adb_shell(serial, "input keyevent 66", timeout=3.0, adb_exe=adb_exe)
        return True, f"Đã nhập {len(val)} ký tự vào điện thoại"
    run_adb_shell(serial, f"cmd clipboard set-text {shlex.quote(val)} >/dev/null 2>&1; input keyevent 279", timeout=4.0, adb_exe=adb_exe)
    return True, f"Đã gửi lệnh Paste ({len(val)} ký tự)"


def install_apk_to_device(serial: str, apk_path: str, adb_exe: str = "", timeout: float = 120.0) -> Tuple[bool, str]:
    p = Path(apk_path)
    if not p.is_file():
        return False, f"Không tìm thấy file APK: {apk_path}"
    rc, out = run_adb_host_cmd(serial, ["install", "-r", "-g", str(p)], timeout=timeout, adb_exe=adb_exe)
    if rc == 0 and "success" in out.lower():
        return True, p.name
    return False, out or "adb install thất bại"


def inspect_device_ui(serial: str) -> Tuple[Path, List[str]]:
    """Soi toàn bộ EditText & Clickable/Button trên màn hình hiện tại, lưu file XML."""
    setup_bundled_environment()
    xml_text = ""
    if u2 is not None:
        try:
            d = u2.connect(serial)
            xml_text = d.dump_hierarchy(compressed=False)
        except Exception:
            xml_text = ""
    if not xml_text or "<hierarchy" not in xml_text:
        run_adb_shell(serial, "uiautomator dump /sdcard/ui_inspect.xml", timeout=8.0)
        xml_text = run_adb_shell(serial, "cat /sdcard/ui_inspect.xml", timeout=8.0)

    out_dir = get_app_dir() / "logs"
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", serial)
    xml_path = out_dir / f"ui_dump_{safe}.xml"
    xml_path.write_text(xml_text or "<hierarchy />", encoding="utf-8")

    summary: List[str] = []
    if xml_text and "<hierarchy" in xml_text:
        try:
            root = ET.fromstring(xml_text)
            edit_idx = 0
            for node in root.iter("node"):
                cls = node.get("class", "")
                txt = (node.get("text") or "").strip()
                desc = (node.get("content-desc") or "").strip()
                rid = (node.get("resource-id") or "").strip()
                clickable = node.get("clickable", "false")
                bounds = node.get("bounds", "")
                if "EditText" in cls:
                    summary.append(f"[EditText#{edit_idx}] id={rid} text='{txt}' desc='{desc}' bounds={bounds}")
                    edit_idx += 1
                elif ("Button" in cls or clickable == "true") and (txt or desc):
                    summary.append(f"[Clickable] class={cls.split('.')[-1]} id={rid} text='{txt}' desc='{desc}' bounds={bounds}")
        except Exception:
            pass
    return xml_path.resolve(), summary


def trigger_change_ip_link(change_ip_link: str, timeout: float = 15.0) -> Tuple[bool, str]:
    """Gọi link đổi IP (nếu người dùng cấu hình Change IP Link cho máy/proxy)."""
    url = (change_ip_link or "").strip()
    if not url:
        return True, ""
    if "://" not in url:
        url = "http://" + url
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")[:180].strip()
            return 200 <= resp.status < 400, f"HTTP {resp.status}: {body}"
    except Exception as exc:
        return False, str(exc)


class U2DeviceWrapper(ADBDevice):
    """
    Lớp điều khiển thiết bị nâng cao kế thừa toàn bộ interface `ADBDevice`
    nhưng ưu tiên dùng `uiautomator2` + `lxml` cho thao tác cực nhanh & ổn định,
    hỗ trợ vuốt cong Bezier, kiểm tra Progress Bar trình duyệt và vượt Onboarding.
    """

    def __init__(
        self,
        device_id: str,
        browser: Optional[str] = None,
        prefer_u2: bool = True,
        on_log: Optional[Callable[[str], None]] = None,
        typing_delay_min_ms: int = 80,
        typing_delay_max_ms: int = 240,
    ):
        setup_bundled_environment()
        self._on_log = on_log
        self._prefer_u2 = bool(prefer_u2 and u2 is not None)
        self._u2 = None
        self.typing_delay_min_ms = max(0, int(typing_delay_min_ms))
        self.typing_delay_max_ms = max(self.typing_delay_min_ms, int(typing_delay_max_ms))
        self._prepared_browsers: set[str] = set()

        if self._prefer_u2:
            try:
                self._u2 = u2.connect(device_id)
                _ = self._u2.info
            except Exception as exc:
                self._u2 = None
                self._log(f"Không kết nối được uiautomator2 ({exc}), dùng ADB dự phòng.")

        super().__init__(device_id, browser=browser)

    def _log(self, msg: str) -> None:
        line = f"[{self.device_id}] {msg}"
        if self._on_log is not None:
            try:
                self._on_log(line)
                return
            except Exception:
                pass
        print(line, flush=True)

    def get_screen_size(self) -> Tuple[int, int]:
        if self._u2 is not None:
            try:
                info = self._u2.info
                w = int(info.get("displayWidth") or 0)
                h = int(info.get("displayHeight") or 0)
                if w > 0 and h > 0:
                    return w, h
            except Exception:
                pass
        return super().get_screen_size()

    def tap(self, x: int, y: int) -> None:
        remaining()
        if self._u2 is not None:
            try:
                self._u2.click(int(x), int(y))
                return
            except Exception:
                pass
        super().tap(x, y)

    def swipe(self, start_x: int, start_y: int, end_x: int, end_y: int, duration: int = 400) -> None:
        remaining()
        if self._u2 is not None:
            try:
                # Vuốt theo đường cong Bezier nhiều điểm để giống chuyển động ngón tay thật
                pts = generate_bezier_points((int(start_x), int(start_y)), (int(end_x), int(end_y)), num_points=10)
                dur_sec = max(0.18, float(duration) / 1000.0)
                if hasattr(self._u2, "swipe_points"):
                    self._u2.swipe_points(pts, dur_sec / max(1, len(pts) - 1))
                    return
                self._u2.swipe(int(start_x), int(start_y), int(end_x), int(end_y), duration=dur_sec)
                return
            except Exception:
                pass
        super().swipe(start_x, start_y, end_x, end_y, duration=duration)

    def press_back(self) -> None:
        remaining()
        if self._u2 is not None:
            try:
                self._u2.press("back")
                return
            except Exception:
                pass
        super().press_back()

    def press_home(self) -> None:
        remaining()
        if self._u2 is not None:
            try:
                self._u2.press("home")
                return
            except Exception:
                pass
        super().press_home()

    def press_enter(self) -> None:
        remaining()
        if self._u2 is not None:
            try:
                self._u2.press("enter")
                return
            except Exception:
                pass
        super().press_enter()

    def wake_screen(self) -> None:
        remaining()
        if self._u2 is not None:
            try:
                self._u2.screen_on()
                return
            except Exception:
                pass
        super().wake_screen()

    def ui_nodes(self) -> List[Any]:
        """Đọc cây XML cực nhanh bằng `uiautomator2.dump_hierarchy`, fallback sang ADB nếu lỗi."""
        if self._u2 is not None:
            try:
                xml_str = self._u2.dump_hierarchy(compressed=False)
                if xml_str and "<hierarchy" in xml_str:
                    root = ET.fromstring(xml_str)
                    return [
                        n for n in root.iter("node")
                        if n.get("enabled") == "true" or n.get("clickable") == "true"
                    ]
            except Exception:
                pass
        return super().ui_nodes()

    def _dismiss_browser_onboarding_if_present(self, pkg: str) -> None:
        """Tự động bấm qua các nút Welcome/Accept/No thanks khi trình duyệt mới được mở hoặc reset."""
        if self._u2 is None:
            return
        candidates = (
            "Accept & continue",
            "Use without an account",
            "No thanks",
            "Not now",
            "Skip",
            "Continue",
            "Got it",
            "Turn on",
            "Chấp nhận và tiếp tục",
            "Tiếp tục không cần tài khoản",
            "Không, cảm ơn",
            "Để sau",
            "Bỏ qua",
        )
        try:
            for _ in range(3):
                nodes = self.ui_nodes()
                clicked = False
                for n in nodes:
                    n_pkg = (n.get("package") or "").lower()
                    if pkg and n_pkg and pkg.lower() not in n_pkg and "permission" not in n_pkg:
                        continue
                    txt = (n.get("text") or "").strip()
                    desc = (n.get("content-desc") or "").strip()
                    label = txt or desc
                    if not label:
                        continue
                    if any(label.casefold() == c.casefold() for c in candidates):
                        if n.get("clickable") == "true" or "Button" in (n.get("class") or ""):
                            self.tap_node(n)
                            sleep(1.0)
                            clicked = True
                            break
                if not clicked:
                    break
        except Exception:
            pass

    def _measure_progress_bar_active(self) -> bool:
        """Phát hiện thanh tiến trình tải trang (Progress Bar) ở phần trên trình duyệt qua ảnh chụp."""
        if self._u2 is None or Image is None:
            return False
        try:
            img = self._u2.screenshot()
            if img is None:
                return False
            rgb = img.convert("RGB")
            w, h = rgb.size
            # Quét vùng thanh địa chỉ trên cùng (5%..16% chiều cao) tìm dải màu xanh/accent nổi bật liên tục
            y_start = max(0, int(h * 0.05))
            y_end = min(h, int(h * 0.16))
            px = rgb.load()
            for y in range(y_start, y_end, 2):
                accent_run = 0
                for x in range(0, w, 4):
                    r, g, b = px[x, y]
                    # Thanh progress thường có độ bão hòa màu cao (xanh dương Chrome / tím-cam Firefox)
                    if max(r, g, b) - min(r, g, b) > 85 and (b > 150 or r > 180):
                        accent_run += 1
                    else:
                        accent_run = 0
                    if accent_run >= max(10, w // 40):
                        return True
        except Exception:
            pass
        return False

    def wait_for_browser_loaded(self, timeout: float = 20.0, settle_delay: float = 1.2) -> bool:
        """Chờ trình duyệt tải trang ổn định (kết hợp kiểm tra XML progress + web nodes)."""
        end = time.monotonic() + max(2.0, float(timeout))
        stable_hits = 0
        while time.monotonic() < end:
            remaining()
            nodes = self.ui_nodes()
            loading = False
            web_nodes = 0
            for n in nodes:
                rid = (n.get("resource-id") or "").lower()
                if any(k in rid for k in ("progress", "loadprogressbar", "url_bar_progress", "toolbar_progress")):
                    loading = True
                    break
                cls = (n.get("class") or "").lower()
                if "webview" in cls or "geckoview" in cls or "webkit" in cls:
                    web_nodes += 1
            if not loading and self._measure_progress_bar_active():
                loading = True

            if not loading and (web_nodes > 0 or len(nodes) > 8):
                stable_hits += 1
                if stable_hits >= 2:
                    if settle_delay > 0:
                        sleep(settle_delay)
                    return True
            else:
                stable_hits = 0
            sleep(0.6)
        return False

    def wait_for_page_loaded(self, timeout: float = 15.0, poll_interval: float = 0.8) -> bool:
        return self.wait_for_browser_loaded(timeout=timeout, settle_delay=0.8)

    def launch_url(self, url: str, browser_package: Optional[str] = None) -> bool:
        ok = super().launch_url(url, browser_package=browser_package)
        pkg = browser_package or getattr(self, "detected_browser", "") or ""
        if pkg and pkg not in self._prepared_browsers:
            sleep(1.2)
            self._dismiss_browser_onboarding_if_present(pkg)
            self._prepared_browsers.add(pkg)
        self.wait_for_browser_loaded(timeout=18.0, settle_delay=0.8)
        return ok

    def close_browser(self, clear_data: bool = False) -> None:
        pkg = getattr(self, "detected_browser", None)
        if not pkg:
            return
        if clear_data:
            run_adb_shell(self.device_id, f"am force-stop {pkg}; pm clear {pkg}", timeout=10.0)
            self.prepare_browser_first_run(pkg)
            self._prepared_browsers.discard(pkg)
        else:
            self.force_stop_app(pkg)

    def clear_browser_data(self, package_name: Optional[str] = None) -> None:
        pkg = (package_name or getattr(self, "detected_browser", None) or "org.mozilla.firefox").strip()
        if not pkg:
            return
        run_adb_shell(self.device_id, f"am force-stop {pkg}; pm clear {pkg}", timeout=10.0)
        self.prepare_browser_first_run(pkg)
        self._prepared_browsers.discard(pkg)

    def type_text(self, text: str) -> None:
        low = max(0.01, self.typing_delay_min_ms / 1000.0)
        high = max(low, self.typing_delay_max_ms / 1000.0)
        if self._u2 is not None:
            for ch in text:
                remaining()
                try:
                    self._u2.send_keys(ch, clear=False)
                except Exception:
                    val = "%s" if ch == " " else shlex.quote(ch)
                    self.execute_cmd(["shell", "input", "text", val])
                sleep(random.uniform(low, high))
            return
        for ch in text:
            val = "%s" if ch == " " else shlex.quote(ch)
            self.execute_cmd(["shell", "input", "text", val])
            sleep(random.uniform(low, high))

    def add_to_watchlist(self) -> str:
        """Tìm và bấm nút Thích / Wishlist trên AliExpress hoặc Watchlist."""
        labels = ("wish list", "wishlist", "add to wish list", "favorite", "yêu thích", "thích", "add to watchlist", "watch this item")
        try:
            for n in self.ui_nodes():
                txt = (n.get("text") or "").strip().casefold()
                desc = (n.get("content-desc") or "").strip().casefold()
                if any(lbl in txt or lbl in desc for lbl in labels):
                    if n.get("bounds"):
                        self.tap_node(n)
                        sleep(1.5)
                        return "added"
        except SessionExpired:
            raise
        except Exception:
            pass
        return "not_found"

    def add_to_cart(self, button_labels: Optional[List[str]] = None) -> str:
        """Tìm và bấm nút Add to Cart trên trang sản phẩm AliExpress (xử lý chọn SKU nếu có)."""
        labels = [
            lbl.strip().casefold()
            for lbl in (button_labels or ["Add to cart", "Add to basket", "Thêm vào giỏ"])
            if lbl.strip()
        ]
        if not labels:
            return "not_found"
        try:
            nodes = self.ui_nodes()
            for n in nodes:
                txt = (n.get("text") or "").strip().casefold()
                desc = (n.get("content-desc") or "").strip().casefold()
                if any(lbl == txt or lbl == desc or lbl in txt or lbl in desc for lbl in labels):
                    if n.get("clickable") == "true" or "button" in (n.get("class") or "").lower() or n.get("bounds"):
                        self.tap_node(n)
                        sleep(2.0)
                        for after_n in self.ui_nodes():
                            at = (after_n.get("text") or "").strip().casefold()
                            ad = (after_n.get("content-desc") or "").strip().casefold()
                            if any(k in at or k in ad for k in ("confirm", "continue", "add to cart", "xác nhận")) and after_n.get("bounds"):
                                self.tap_node(after_n)
                                sleep(1.2)
                                break
                        return "added"
        except SessionExpired:
            raise
        except Exception:
            pass
        return "not_found"
