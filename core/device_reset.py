"""
Reset thiết bị trước phiên làm việc mới:
1. Gọi API OneChanger / MiChanger (http://localhost:60000/change + /configSock hoặc /setsocks).
2. Gọi link đổi IP (nếu có cấu hình trong data/devices.txt).
3. Đảm bảo bật Wi-Fi và kết nối mạng.
4. Clear dữ liệu trình duyệt Firefox (pm clear org.mozilla.firefox) + cấp quyền tránh First-Run.
"""

import time
from typing import Callable, Optional

import requests

from config import DEFAULT_BROWSER, RESET_CONFIG
from core.account_pool import DeviceResetSpec


def _build_changer_endpoints(
    serial: str,
    spec: Optional[DeviceResetSpec],
    *,
    changer_tool: str,
    base_url: str,
):
    endpoints = []
    change_ip_link = (spec.change_ip_link if spec else "").strip()
    if change_ip_link:
        endpoints.append((change_ip_link, None))

    mode = (spec.changer_tool if spec and spec.changer_tool else changer_tool or "OneChanger").strip()
    sock = (spec.sock if spec else "").strip()
    base = base_url.rstrip("/")

    if mode.lower() == "none":
        return endpoints

    endpoints.append((f"{base}/change", {"serial": serial}))
    if sock:
        if mode.lower() == "onechanger":
            endpoints.append((f"{base}/configSock", {"serial": serial, "sock": sock}))
        else:
            endpoints.append((f"{base}/setsocks", {"serial": serial, "socks": sock}))
    return endpoints


def ensure_wifi_connected(adb_device, *, max_attempts: int = 15, log_fn: Optional[Callable[[str], None]] = None) -> bool:
    """Bật Wi-Fi qua ADB và chờ có kết nối mạng."""
    log = log_fn or (lambda _msg: None)
    for attempt in range(1, max_attempts + 1):
        try:
            adb_device.execute_cmd(["shell", "svc", "wifi", "enable"], timeout=8)
            out = adb_device.execute_cmd(["shell", "dumpsys", "connectivity"], timeout=10)
            if "CONNECTED" in out or "VALIDATED" in out:
                log(f"[{adb_device.device_id}] Wi-Fi đã sẵn sàng (lần {attempt}).")
                return True
        except Exception as exc:
            log(f"[{adb_device.device_id}] Kiểm tra Wi-Fi lần {attempt} lỗi: {exc}")
        if attempt < max_attempts:
            time.sleep(5.0)
    return False


def reset_device(
    adb_device,
    *,
    reset_spec: Optional[DeviceResetSpec] = None,
    changer_tool: Optional[str] = None,
    changer_base_url: Optional[str] = None,
    clear_firefox: Optional[bool] = None,
    enable_wifi: Optional[bool] = None,
    session: Optional[requests.Session] = None,
    log_fn: Optional[Callable[[str], None]] = None,
) -> None:
    """
    Thực hiện reset info máy qua OneChanger/MiChanger, bật Wi-Fi và xóa dữ liệu Firefox.
    Khắc phục lỗi của ali_acc cũ: bọc try/except bên trong vòng retry để lỗi mạng được thử lại đủ 3 lần,
    và bỏ qua endpoint rỗng nếu chưa cấu hình change_ip_link/sock.
    """
    log = log_fn or (lambda msg: print(msg, flush=True))
    if not RESET_CONFIG.get("enabled", True):
        return

    tool_mode = changer_tool if changer_tool is not None else RESET_CONFIG["changer_tool"]
    do_clear_ff = RESET_CONFIG["clear_firefox_data"] if clear_firefox is None else clear_firefox
    do_wifi = RESET_CONFIG["enable_wifi"] if enable_wifi is None else enable_wifi
    base_url = (changer_base_url or RESET_CONFIG.get("changer_base_url") or "http://localhost:60000").strip()

    endpoints = _build_changer_endpoints(
        adb_device.device_id,
        reset_spec,
        changer_tool=tool_mode,
        base_url=base_url,
    )

    if endpoints:
        own_session = session is None
        sess = session or requests.Session()
        if own_session:
            sess.headers.update({"Connection": "close"})
        try:
            for url, params in endpoints:
                for attempt in range(1, 4):
                    try:
                        log(f"[{adb_device.device_id}] [Reset] Gọi {url} (lần {attempt}/3)...")
                        with sess.get(url, params=params, timeout=(5, 180)) as resp:
                            resp.raise_for_status()
                            if "sock" in url.lower():
                                body = resp.json()
                                if body.get("Success") is False:
                                    log(f"[{adb_device.device_id}] [Reset] Sock trả Success=False, thử lại...")
                                    time.sleep(2.0)
                                    continue
                        break
                    except Exception as exc:
                        log(f"[{adb_device.device_id}] [Reset] Lỗi {url} lần {attempt}/3: {exc}")
                        if attempt < 3:
                            time.sleep(2.0)
                if url.endswith("/change"):
                    time.sleep(5.0)
        finally:
            if own_session:
                sess.close()

    if do_wifi:
        ensure_wifi_connected(adb_device, log_fn=log)

    if do_clear_ff:
        pkg = getattr(adb_device, "detected_browser", None) or DEFAULT_BROWSER
        log(f"[{adb_device.device_id}] [Reset] Clear dữ liệu trình duyệt {pkg}...")
        adb_device.clear_browser_data(pkg)
