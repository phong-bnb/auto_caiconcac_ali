"""
Module quản lý và giao tiếp thiết bị Android qua ADB & uiautomator2.
Ưu tiên trình duyệt Firefox (org.mozilla.firefox) cho AliExpress Web Mobile,
hỗ trợ đọc URL Firefox Compose Toolbar, tự bỏ qua First-Run, nhập liệu & OTP chính xác.
"""

from collections.abc import Sequence
import os
from pathlib import Path
import random
import re
import shlex
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse
import xml.etree.ElementTree as ET

from config import (
    ALI_CATEGORIES,
    ALI_HOME_URL,
    ALI_SEARCH_URL,
    BASE_DIR,
    DEFAULT_BROWSER,
    DELAYS,
    SUPPORTED_BROWSERS,
    get_bundle_dir,
)
from core.human_motion import random_delay


def _no_window_flags() -> int:
    """Ẩn cửa sổ console khi gọi adb.exe trên Windows."""
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)) if os.name == "nt" else 0
from core.session_timer import SessionExpired, remaining, sleep

try:
    import uiautomator2 as u2  # type: ignore
except Exception:
    u2 = None


URL_BAR_RESOURCE_KEYS = (
    "ADDRESSBAR_URL_BOX",
    "ADDRESSBAR_URL",
    "mozac_browser_toolbar_url_view",
    "mozac_browser_toolbar_edit_url_view",
    "url_field",
    "url_bar",
    "location_bar",
    "toolbar_url_view",
)


def _materialize_bundled_adb() -> Optional[str]:
    """Sao chép adb.exe & DLL từ gói PyInstaller (_MEIPASS) ra thư mục bền vững để tránh khóa _MEI."""
    bundle_res = get_bundle_dir() / "Resources"
    src_adb = bundle_res / "adb.exe"
    if not src_adb.is_file():
        return None
    local_app = os.environ.get("LOCALAPPDATA")
    target_dir = (Path(local_app) / "AliExpressPhoneAuto" / "Resources") if local_app else (BASE_DIR / "Resources")
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        for fname in ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll"):
            src = bundle_res / fname
            dst = target_dir / fname
            if src.is_file() and (not dst.is_file() or dst.stat().st_size != src.stat().st_size):
                shutil.copy2(src, dst)
        dst_adb = target_dir / "adb.exe"
        if dst_adb.is_file():
            return str(dst_adb)
    except Exception:
        return str(src_adb)
    return None


def adb_path() -> str:
    candidates = [
        os.environ.get("ADB_PATH"),
        str(BASE_DIR / "Resources" / "adb.exe"),
        str(BASE_DIR / "platform-tools" / "adb.exe"),
        str(BASE_DIR / "adb.exe"),
        shutil.which("adb"),
        str(Path.home() / "Downloads/platform-tools-latest-windows/platform-tools/adb.exe"),
        str(Path.home() / "AppData/Local/Android/Sdk/platform-tools/adb.exe"),
        "C:/platform-tools/adb.exe",
        "C:/adb/adb.exe",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    bundled = _materialize_bundled_adb()
    if bundled:
        return bundled
    raise FileNotFoundError("Không tìm thấy ADB. Đặt ADB_PATH hoặc đặt adb.exe vào thư mục Resources\\ cạnh ứng dụng.")


def _parse_bounds_str(bounds_str: str) -> Optional[List[int]]:
    vals = list(map(int, re.findall(r"\d+", bounds_str or "")))
    if len(vals) == 4 and vals[2] > vals[0] and vals[3] > vals[1]:
        return vals
    return None


class ADBDevice:
    def __init__(self, device_id: str, browser: Optional[str] = DEFAULT_BROWSER):
        self.device_id = device_id
        self._u2_device: Any = None
        self._u2_init_attempted = False
        self.width, self.height = self.get_screen_size()
        if browser:
            if not self.is_package_installed(browser):
                # Thử các biến thể Firefox cùng họ nếu chọn mặc định Firefox
                fallback_pkg = None
                if "firefox" in browser or "mozilla" in browser:
                    for alt in ("org.mozilla.firefox", "org.mozilla.fenix", "org.mozilla.firefox_beta", "org.mozilla.focus"):
                        if self.is_package_installed(alt):
                            fallback_pkg = alt
                            break
                if fallback_pkg:
                    self.detected_browser = fallback_pkg
                else:
                    raise RuntimeError(f"Chưa cài trình duyệt {browser} trên máy {device_id}")
            else:
                self.detected_browser = browser
        else:
            self.detected_browser = self.detect_browser()

    def get_u2(self) -> Any:
        """Kết nối lười uiautomator2 (trả về None nếu không khả dụng hoặc đang chạy test mock)."""
        if getattr(self, "_u2_init_attempted", False):
            return getattr(self, "_u2_device", None)
        self._u2_init_attempted = True
        if u2 is None:
            return None
        try:
            self._u2_device = u2.connect(self.device_id)
        except Exception:
            self._u2_device = None
        return self._u2_device

    def execute_cmd(self, command: Sequence[str], timeout: float = 15) -> str:
        """Gửi 1 lệnh ADB tới thiết bị."""
        timeout = min(timeout, remaining())
        cmd = [adb_path(), "-s", self.device_id, *command]
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                encoding="utf-8",
                errors="ignore",
                timeout=timeout,
                creationflags=_no_window_flags(),
            )
            if result.returncode:
                raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "ADB thất bại")
            return result.stdout.strip()
        except subprocess.TimeoutExpired:
            remaining()
            raise RuntimeError(f"ADB timeout: {command}")

    def get_screen_size(self) -> Tuple[int, int]:
        """Lấy độ phân giải màn hình thực tế của điện thoại."""
        try:
            output = self.execute_cmd(["shell", "wm", "size"])
            match = re.search(r"(\d+)x(\d+)", output)
            if match:
                return int(match.group(1)), int(match.group(2))
        except Exception:
            pass
        return 1080, 2400

    def tap(self, x: int, y: int) -> None:
        """Thực hiện chạm vào tọa độ (x, y)."""
        self.execute_cmd(["shell", "input", "tap", str(int(x)), str(int(y))])

    def swipe(self, start_x: int, start_y: int, end_x: int, end_y: int, duration: int = 400) -> None:
        """Thực hiện thao tác vuốt từ (start_x, start_y) tới (end_x, end_y)."""
        self.execute_cmd(
            [
                "shell", "input", "swipe",
                str(int(start_x)), str(int(start_y)),
                str(int(end_x)), str(int(end_y)), str(int(duration)),
            ]
        )

    def press_back(self) -> None:
        self.execute_cmd(["shell", "input", "keyevent", "4"])

    def press_home(self) -> None:
        self.execute_cmd(["shell", "input", "keyevent", "3"])

    def wake_screen(self) -> None:
        self.execute_cmd(["shell", "input", "keyevent", "224"])

    def press_enter(self) -> None:
        self.execute_cmd(["shell", "input", "keyevent", "66"])

    def is_keyboard_shown(self) -> bool:
        try:
            out = self.execute_cmd(["shell", "dumpsys", "input_method"], timeout=5)
            return "mInputShown=true" in out
        except SessionExpired:
            raise
        except Exception:
            return False

    def hide_soft_keyboard(self) -> None:
        u2_dev = self.get_u2()
        if u2_dev is not None:
            try:
                if self.is_keyboard_shown():
                    u2_dev.press("back")
                    time.sleep(0.25)
                return
            except Exception:
                pass
        if self.is_keyboard_shown():
            self.press_back()
            time.sleep(0.25)

    def is_package_installed(self, package_name: str) -> bool:
        try:
            output = self.execute_cmd(["shell", "pm", "path", package_name])
            return "package:" in output
        except SessionExpired:
            raise
        except Exception:
            return False

    def detect_browser(self) -> Optional[str]:
        """Tìm kiếm trình duyệt khả dụng trên máy (ưu tiên Firefox)."""
        for pkg in SUPPORTED_BROWSERS:
            if self.is_package_installed(pkg):
                return pkg
        return None

    def launch_app(self, package_name: str) -> bool:
        if not self.is_package_installed(package_name):
            print(f"[{self.device_id}] Chưa cài ứng dụng: {package_name}", flush=True)
            return False
        self.execute_cmd([
            "shell", "monkey", "-p", package_name,
            "-c", "android.intent.category.LAUNCHER", "1",
        ])
        return True

    def force_stop_app(self, package_name: str) -> None:
        self.execute_cmd(["shell", "am", "force-stop", package_name])

    def prepare_browser_first_run(self, package_name: Optional[str] = None) -> None:
        """Thiết lập quyền thông báo và vai trò trình duyệt mặc định để giảm hộp thoại First-Run."""
        pkg = (package_name or getattr(self, "detected_browser", None) or DEFAULT_BROWSER).strip()
        if not pkg:
            return
        q_pkg = shlex.quote(pkg)
        shell_script = (
            "(am clear-debug-app >/dev/null 2>&1 || true); "
            f"(pm enable {q_pkg} >/dev/null 2>&1 || true); "
            f"(cmd role add-role-holder --user 0 android.app.role.BROWSER {q_pkg} >/dev/null 2>&1 "
            f"|| cmd role add-role-holder android.app.role.BROWSER {q_pkg} >/dev/null 2>&1 || true); "
            f"(pm grant {q_pkg} android.permission.POST_NOTIFICATIONS >/dev/null 2>&1 || true)"
        )
        try:
            self.execute_cmd(["shell", shell_script], timeout=8)
        except SessionExpired:
            raise
        except Exception:
            pass

    def clear_browser_data(self, package_name: Optional[str] = None) -> None:
        """Đóng và xóa sạch dữ liệu phiên của trình duyệt (mặc định Firefox)."""
        pkg = (package_name or getattr(self, "detected_browser", None) or DEFAULT_BROWSER).strip()
        if not pkg:
            return
        try:
            self.execute_cmd(["shell", "am", "force-stop", pkg], timeout=8)
        except SessionExpired:
            raise
        except Exception:
            pass
        try:
            self.execute_cmd(["shell", "pm", "clear", pkg], timeout=12)
        except SessionExpired:
            raise
        except Exception:
            pass
        self.prepare_browser_first_run(pkg)

    def dismiss_browser_first_run(self, max_steps: int = 5) -> None:
        """
        Tự động bấm qua các màn hình Welcome / Set as default / Sync / Notification của Firefox Android.
        Chỉ thao tác trên native UI bên ngoài GeckoView/WebView để không bấm nhầm nội dung web.
        """
        skip_labels = {
            "not now", "skip", "maybe later", "later", "no thanks", "no, thanks",
            "dismiss", "use without an account", "continue without an account",
            "bỏ qua", "lúc khác", "để sau", "không, cảm ơn",
        }
        advance_labels = {
            "start browsing", "continue", "next", "got it", "get started",
            "accept", "allow", "tiếp tục", "bắt đầu duyệt", "cho phép",
        }
        for _ in range(max_steps):
            nodes = self.dump_native_nodes()
            if not nodes:
                break
            clicked = False
            for priority_labels in (skip_labels, advance_labels):
                for n in nodes:
                    txt = (n.get("text") or "").strip().lower()
                    desc = (n.get("content-desc") or "").strip().lower()
                    if txt in priority_labels or desc in priority_labels:
                        b = _parse_bounds_str(n.get("bounds") or "")
                        if b:
                            self.tap((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
                            sleep(1.0)
                            clicked = True
                            break
                if clicked:
                    break
            if not clicked:
                break

    def launch_url(self, url: str, browser_package: Optional[str] = None) -> bool:
        """Mở URL bằng Firefox (hoặc trình duyệt đã chọn) và bỏ qua màn Welcome nếu mới reset."""
        browser = browser_package or getattr(self, "detected_browser", None) or self.detect_browser() or DEFAULT_BROWSER
        if browser:
            self.execute_cmd([
                "shell", "am", "start",
                "-a", "android.intent.action.VIEW",
                "-d", url,
                "-e", "com.android.browser.application_id", browser,
                browser,
            ])
        else:
            self.execute_cmd([
                "shell", "am", "start",
                "-a", "android.intent.action.VIEW",
                "-d", url,
            ])
        sleep(1.5)
        self.dismiss_browser_first_run(max_steps=3)
        try:
            on_trending = any(
                "trending on google" in (n.get("text") or "").lower()
                for n in self.ui_nodes()
            )
        except Exception:
            on_trending = False
        if on_trending or self.is_keyboard_shown():
            self.press_enter()
            sleep(1.0)
            try:
                if any("trending on google" in (n.get("text") or "").lower() for n in self.ui_nodes()):
                    self.press_back()
                    sleep(0.8)
            except Exception:
                pass
        return True

    def open_home_feed(self, browser_package: Optional[str] = None) -> bool:
        """Mở trang chủ AliExpress Web Mobile trên trình duyệt."""
        return self.launch_url(ALI_HOME_URL, browser_package)

    def open_category(self, category_name: str = "Women's Clothing", browser_package: Optional[str] = None) -> bool:
        """Mở trang danh mục AliExpress."""
        url = ALI_CATEGORIES.get(category_name) or next(iter(ALI_CATEGORIES.values()))
        return self.launch_url(url, browser_package)

    def search_keyword_web(self, keyword: str, browser_package: Optional[str] = None) -> bool:
        """Mở trang tìm kiếm AliExpress Web theo từ khóa."""
        clean = (keyword or "").strip()
        slug = re.sub(r"[^a-z0-9]+", "-", clean.lower()).strip("-") or "deals"
        encoded = urllib.parse.quote_plus(clean)
        url = ALI_SEARCH_URL.format(slug=slug, keyword=encoded)
        return self.launch_url(url, browser_package)

    def search_keyword(self, keyword: str, browser_package: Optional[str] = None) -> bool:
        """Tìm kiếm từ khóa qua ô Search trên UI nếu thấy, dự phòng mở qua Search URL."""
        try:
            nodes = self.ui_nodes()
            candidates = [
                n for n in nodes
                if n.get("enabled") == "true"
                and (
                    (
                        n.get("class") == "android.widget.EditText"
                        and "search" in (
                            (n.get("resource-id") or "") + " " + (n.get("text") or "") + " " + (n.get("content-desc") or "")
                        ).lower()
                    )
                    or (n.get("text") or "").strip().lower() in ("search", "search on aliexpress", "i'm shopping for...")
                    or (n.get("content-desc") or "").strip().lower() in ("search", "search on aliexpress")
                )
            ]
            candidates.sort(key=lambda n: (n.get("class") != "android.widget.EditText",))
            if candidates:
                node = candidates[0]
                b = _parse_bounds_str(node.get("bounds") or "")
                if b:
                    self.tap((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
                    sleep(1.0)
                    if node.get("class") == "android.widget.EditText":
                        self.type_text(keyword)
                        self.press_enter()
                        return True
        except SessionExpired:
            raise
        except Exception:
            pass
        return self.search_keyword_web(keyword, browser_package)

    def type_text(self, text: str) -> None:
        """
        Nhập chuỗi văn bản.
        Nếu uiautomator2 khả dụng, gõ qua send_keys() từng nhịp tự nhiên để an toàn với ký tự đặc biệt (@, !, $...).
        Nếu chỉ dùng ADB thuần, escape ký tự qua shlex.quote.
        """
        u2_dev = self.get_u2()
        if u2_dev is not None:
            try:
                for ch in text:
                    u2_dev.send_keys(ch, clear=False)
                    random_delay(DELAYS["typing_keystroke"])
                return
            except SessionExpired:
                raise
            except Exception:
                pass

        for char in text:
            value = "%s" if char == " " else shlex.quote(char)
            self.execute_cmd(["shell", "input", "text", value])
            random_delay(DELAYS["typing_keystroke"])

    def _dump_xml_root(self) -> Optional[ET.Element]:
        """Lấy XML hierarchy qua uiautomator2 (ưu tiên) hoặc adb shell uiautomator dump."""
        u2_dev = self.get_u2()
        if u2_dev is not None:
            try:
                xml_str = u2_dev.dump_hierarchy(compressed=False)
                if isinstance(xml_str, str) and "<hierarchy" in xml_str:
                    return ET.fromstring(xml_str)
            except Exception:
                pass

        try:
            res = subprocess.run(
                [adb_path(), "-s", self.device_id, "shell", "uiautomator", "dump", "/sdcard/dump.xml"],
                capture_output=True,
                timeout=6,
                creationflags=_no_window_flags(),
            )
            if res.returncode == 0:
                cat_res = subprocess.run(
                    [adb_path(), "-s", self.device_id, "shell", "cat", "/sdcard/dump.xml"],
                    capture_output=True,
                    timeout=6,
                    creationflags=_no_window_flags(),
                )
                if cat_res.stdout and b"<hierarchy" in cat_res.stdout:
                    return ET.fromstring(cat_res.stdout)
        except Exception:
            pass
        return None

    def ui_nodes(self) -> List[Any]:
        """Lấy danh sách các node UI đang bật hoặc bấm được trên màn hình."""
        root = self._dump_xml_root()
        if root is None:
            return []
        return [
            n for n in root.iter("node")
            if n.get("enabled") == "true" or n.get("clickable") == "true"
        ]

    def dump_native_nodes(self) -> List[Any]:
        """Chỉ lấy node native của trình duyệt/hệ thống, dừng trước WebView/GeckoView."""
        root = self._dump_xml_root()
        if root is None:
            return []
        native: List[Any] = []

        def _walk(el: ET.Element) -> None:
            cls_low = (el.get("class") or "").lower()
            if "webview" in cls_low or "geckoview" in cls_low:
                return
            if el.tag == "node" and el.get("enabled") == "true":
                native.append(el)
            for child in el:
                _walk(child)

        _walk(root)
        return native

    def get_browser_url(self) -> str:
        """Lấy URL hiện tại từ thanh địa chỉ trình duyệt (hỗ trợ Firefox Compose, GeckoView & Chrome)."""
        nodes = self.ui_nodes()
        for n in nodes:
            res_id = n.get("resource-id") or ""
            if any(k in res_id for k in URL_BAR_RESOURCE_KEYS):
                val = (n.get("text") or n.get("content-desc") or "").strip()
                if val:
                    return val
        return ""

    def wait_for_page_loaded(self, timeout: float = 15.0, poll_interval: float = 0.8) -> bool:
        """Chờ trình duyệt Firefox/Chrome tải xong (không còn loading progress và có node nội dung)."""
        end = time.monotonic() + max(1.0, float(timeout))
        last_count = -1
        stable_hits = 0
        while time.monotonic() < end:
            remaining()
            root = self._dump_xml_root()
            if root is not None:
                loading = False
                web_nodes = 0
                for n in root.iter("node"):
                    rid = (n.get("resource-id") or "").strip()
                    desc = (n.get("content-desc") or "").strip().lower()
                    if rid == "ADDRESSBAR_PROGRESSBAR" or rid.endswith((":id/progress", ":id/progress_bar", ":id/mozac_browser_toolbar_progress")):
                        rc = (n.get("range-current") or n.get("state-desc") or "").strip()
                        m = re.search(r"(\d+(?:\.\d+)?)", rc)
                        if m and 0.0 < float(m.group(1)) < 100.0:
                            loading = True
                    if desc in ("stop page loading", "stop loading", "dừng tải trang"):
                        loading = True
                    if n.get("text") or n.get("content-desc"):
                        web_nodes += 1

                if not loading and web_nodes >= 8:
                    if web_nodes == last_count:
                        stable_hits += 1
                        if stable_hits >= 1:
                            return True
                    else:
                        stable_hits = 0
                    last_count = web_nodes
            sleep(min(poll_interval, max(0.2, end - time.monotonic())))
        return False

    def is_on_product_page(self) -> bool:
        """Nhận diện đang ở trang chi tiết sản phẩm AliExpress (PDP)."""
        url = self.get_browser_url().lower()
        if "/item/" in url or "aliexpress.com/item" in url or "/i/" in url:
            return True
        nodes = self.ui_nodes()
        all_text = " ".join(
            (n.get("text") or "") + " " + (n.get("content-desc") or "")
            for n in nodes
        ).lower()
        if any(
            k in all_text
            for k in (
                "add to cart",
                "buy now",
                "thêm vào giỏ",
                "item description",
                "specifications",
                "customer reviews",
                "free shipping",
            )
        ):
            return True
        return False

    def is_on_search_results(self) -> bool:
        url = self.get_browser_url().lower()
        if "/wholesale" in url or "searchtext=" in url or "/w/" in url:
            return True
        nodes = self.ui_nodes()
        all_text = " ".join((n.get("text") or "") + " " + (n.get("content-desc") or "") for n in nodes).lower()
        return ("sold" in all_text and ("filter" in all_text or "sort" in all_text or "orders" in all_text))

    def tap_node(self, node: Any) -> None:
        bounds = _parse_bounds_str(node.get("bounds") or "")
        if not bounds:
            raise RuntimeError("Invalid UI bounds")
        self.tap((bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2)

    @staticmethod
    def _node_matches_selector(node: Any, selector: Any) -> bool:
        if isinstance(selector, (tuple, list)) and len(selector) >= 2 and str(selector[1]).lower() == "user":
            token = str(selector[0] or "").strip().lower()
            if not token:
                return False
            txt = (node.get("text") or "").strip().lower()
            desc = (node.get("content-desc") or "").strip().lower()
            return txt.startswith(token) or desc.startswith(token) or token in txt or token in desc

        sel = str(selector or "").strip()
        if not sel:
            return False
        if sel.startswith("id="):
            rid_target = sel[3:].strip().lower()
            rid = (node.get("resource-id") or "").strip().lower()
            return rid == rid_target or rid.endswith(f":id/{rid_target}")

        sel_low = sel.lower()
        txt = (node.get("text") or "").strip().lower()
        desc = (node.get("content-desc") or "").strip().lower()
        return sel_low in txt or sel_low in desc

    def find_matching_node(self, selector: Any) -> Optional[Any]:
        nodes = self.ui_nodes()
        for n in nodes:
            if self._node_matches_selector(n, selector) and _parse_bounds_str(n.get("bounds") or ""):
                return n
        return None

    def is_any_element_visible(
        self,
        selectors: Sequence[Any],
        *,
        break_on: Optional[Sequence[Any]] = None,
        timeout: float = 15.0,
        poll_interval: float = 0.7,
    ) -> Tuple[bool, str, str]:
        """
        Chờ một trong các `selectors` xuất hiện hoặc gặp `break_on`.
        Trả về `(matched, matched_selector_str, break_selector_str)`.
        """
        end = time.monotonic() + max(0.5, float(timeout))
        while True:
            remaining()
            nodes = self.ui_nodes()
            for sel in selectors:
                if any(self._node_matches_selector(n, sel) for n in nodes):
                    return (True, str(sel), "")
            if break_on:
                for b_sel in break_on:
                    if any(self._node_matches_selector(n, b_sel) for n in nodes):
                        return (False, "", str(b_sel))
            if time.monotonic() >= end:
                return (False, "", "")
            sleep(min(poll_interval, max(0.1, end - time.monotonic())))

    def wait_and_tap_selector(
        self,
        selectors: Any,
        *,
        timeout: float = 10.0,
        poll_interval: float = 0.6,
    ) -> bool:
        """Tìm phần tử khớp một trong các selector (ưu tiên exact match) và chạm."""
        sel_list = list(selectors) if isinstance(selectors, (list, tuple)) else [selectors]
        end = time.monotonic() + max(0.5, float(timeout))
        while True:
            remaining()
            nodes = self.ui_nodes()
            for sel in sel_list:
                # Ưu tiên exact match & node bấm được (clickable/Button) trước để không bấm nhầm tiêu đề trang
                for exact in (True, False):
                    for prefer_clk in (True, False):
                        for n in nodes:
                            rid = n.get("resource-id") or ""
                            if not (isinstance(sel, str) and sel.startswith("id=")):
                                if any(k in rid for k in URL_BAR_RESOURCE_KEYS):
                                    continue
                            b = _parse_bounds_str(n.get("bounds") or "")
                            if not b:
                                continue
                            is_clk = n.get("clickable") == "true" or (n.get("class") or "").endswith("Button")
                            if prefer_clk and not is_clk:
                                continue
                            if isinstance(sel, str) and not sel.startswith("id=") and exact:
                                s_low = sel.strip().lower()
                                if (n.get("text") or "").strip().lower() != s_low and (n.get("content-desc") or "").strip().lower() != s_low:
                                    continue
                            elif not self._node_matches_selector(n, sel):
                                continue
                            self.tap((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
                            sleep(0.5)
                            return True
            if time.monotonic() >= end:
                return False
            sleep(min(poll_interval, max(0.1, end - time.monotonic())))

    def _find_edit_text_node(self, selector: str = "", instance: int = 0) -> Optional[Any]:
        nodes = self.ui_nodes()
        if selector.startswith("id="):
            rid_target = selector[3:].strip().lower()
            for n in nodes:
                rid = (n.get("resource-id") or "").strip().lower()
                if (rid == rid_target or rid.endswith(f":id/{rid_target}")) and _parse_bounds_str(n.get("bounds") or ""):
                    return n
        m_inst = re.fullmatch(r"EditText\[(\d+)\]", selector.strip(), re.IGNORECASE)
        idx = int(m_inst.group(1)) if m_inst else instance
        edits = [
            n for n in nodes
            if (n.get("class") or "").endswith("EditText") and _parse_bounds_str(n.get("bounds") or "")
        ]
        # Loại bỏ thanh URL trình duyệt để không gõ nhầm email/password vào thanh địa chỉ Firefox
        web_edits = []
        for n in edits:
            rid = n.get("resource-id") or ""
            if any(k in rid for k in URL_BAR_RESOURCE_KEYS):
                continue
            b = _parse_bounds_str(n.get("bounds") or "")
            if b and b[3] <= 320:
                continue
            web_edits.append(n)
        target_list = web_edits
        if 0 <= idx < len(target_list):
            return target_list[idx]
        return None

    def wait_and_input_text(
        self,
        value: str,
        selector: str = "EditText[0]",
        *,
        instance: int = 0,
        clear: bool = True,
        timeout: float = 15.0,
    ) -> bool:
        """Tìm ô nhập trên web, chạm focus và nhập chuỗi `value`."""
        end = time.monotonic() + max(1.0, float(timeout))
        node = None
        while time.monotonic() < end:
            remaining()
            node = self._find_edit_text_node(selector=selector, instance=instance)
            if node is not None:
                break
            sleep(min(0.6, max(0.1, end - time.monotonic())))
        if node is None:
            return False

        self.tap_node(node)
        sleep(0.4)

        u2_dev = self.get_u2()
        if u2_dev is not None:
            try:
                if clear:
                    # Xóa sạch nội dung cũ nếu có
                    self.execute_cmd(["shell", "input", "keyevent", "KEYCODE_MOVE_END"], timeout=5)
                    for _ in range(max(len((node.get("text") or "").strip()), 4)):
                        u2_dev.press("del")
                u2_dev.send_keys(value, clear=False)
                sleep(0.3)
                return True
            except SessionExpired:
                raise
            except Exception:
                pass

        if clear:
            self.execute_cmd(["shell", "input", "keyevent", "123"], timeout=5)  # MOVE_END
            for _ in range(12):
                self.execute_cmd(["shell", "input", "keyevent", "67"], timeout=5)  # DEL
        self.type_text(value)
        return True

    def input_otp_digits(
        self,
        digits: str,
        *,
        target_selector: str = "EditText[0]",
        clear_count: int = 6,
        key_delay: float = 0.35,
        timeout: float = 10.0,
    ) -> bool:
        """
        Nhập dãy mã OTP số vào ô nhập liệu (hỗ trợ cả ô 4/6 chữ số tách rời trên AliExpress):
        Focus ô đầu tiên, gửi KEYCODE_0..9 qua ADB và kiểm tra lại từng ô nếu bị rớt số.
        """
        seq = "".join(ch for ch in str(digits or "") if ch.isdigit())
        if not seq:
            return False

        node = None
        end = time.monotonic() + max(1.0, float(timeout))
        while time.monotonic() < end:
            remaining()
            node = self._find_edit_text_node(selector=target_selector, instance=0)
            if node is not None:
                break
            sleep(0.5)

        if node is not None:
            self.tap_node(node)
            sleep(0.8)

        u2_dev = self.get_u2()
        for _ in range(max(0, int(clear_count))):
            try:
                if u2_dev is not None:
                    u2_dev.press("del")
                else:
                    self.execute_cmd(["shell", "input", "keyevent", "67"], timeout=8)
            except SessionExpired:
                raise
            except Exception:
                break

        # Thử gõ phím số qua keyevent Android (7='0' .. 16='9') — hoạt động ổn định trên cả Gboard & WebView OTP boxes
        for ch in seq:
            keycode = str(7 + int(ch))
            try:
                self.execute_cmd(["shell", "input", "keyevent", keycode], timeout=10)
            except SessionExpired:
                raise
            except Exception:
                self.execute_cmd(["shell", "input", "keyevent", keycode], timeout=10)
            sleep(random.uniform(key_delay, key_delay + 0.15))

        # Nếu là các ô OTP tách rời mà ô cuối vẫn trống -> điền bù trực tiếp vào từng ô còn thiếu
        if len(seq) in (4, 6):
            last_box = self._find_edit_text_node(selector="", instance=len(seq) - 1)
            if last_box is not None and not (last_box.get("text") or "").strip():
                for idx, ch in enumerate(seq):
                    box = self._find_edit_text_node(selector="", instance=idx)
                    if box is not None and not (box.get("text") or "").strip():
                        self.tap_node(box)
                        sleep(0.25)
                        self.execute_cmd(["shell", "input", "keyevent", str(7 + int(ch))], timeout=5)
                        sleep(0.25)
        return True

    def like_or_add_to_cart(self) -> str:
        """
        Trên trang chi tiết sản phẩm AliExpress, thực hiện bấm Thích (Wishlist) hoặc Thêm vào giỏ hàng (Add to Cart).
        Trả về: 'added_to_cart' | 'liked' | 'login_prompted' | 'not_found'
        """
        cart_labels = ("add to cart", "add to basket", "thêm vào giỏ")
        like_labels = ("wish list", "wishlist", "add to wish list", "favorite", "yêu thích", "thích")

        def match_action(nodes_list: List[Any], label_set: Tuple[str, ...]) -> Optional[Any]:
            for n in nodes_list:
                txt = (n.get("text") or "").strip().lower()
                desc = (n.get("content-desc") or "").strip().lower()
                if any(lbl in txt or lbl in desc for lbl in label_set) and _parse_bounds_str(n.get("bounds") or ""):
                    return n
            return None

        nodes = self.ui_nodes()
        cart_node = match_action(nodes, cart_labels)
        like_node = match_action(nodes, like_labels)

        # Ngẫu nhiên ưu tiên Add to Cart hoặc Thích nếu có cả hai
        actions = []
        if cart_node is not None and like_node is not None:
            actions = [("cart", cart_node), ("like", like_node)] if random.random() < 0.65 else [("like", like_node), ("cart", cart_node)]
        elif cart_node is not None:
            actions = [("cart", cart_node)]
        elif like_node is not None:
            actions = [("like", like_node)]

        if not actions:
            return "not_found"

        kind, target = actions[0]
        self.tap_node(target)
        sleep(2.0)

        after_nodes = self.ui_nodes()
        all_text = " ".join((n.get("text") or "") + " " + (n.get("content-desc") or "") for n in after_nodes).lower()

        # Nếu bấm Thích/Add to Cart lúc chưa đăng nhập mà Ali bật popup Sign in / Register -> đóng popup để tiếp tục xem
        if "sign in" in all_text and ("register" in all_text or "trouble signing in" in all_text):
            self.press_back()
            sleep(1.2)
            return "login_prompted"

            if kind == "cart":
                # Nếu hiện bảng chọn phân loại (SKU drawer), bấm Confirm / Continue / Add to Cart trong drawer
                confirm_node = match_action(after_nodes, ("confirm", "continue", "add to cart", "xác nhận"))
                if confirm_node is not None:
                    self.tap_node(confirm_node)
                    sleep(1.5)
                return "added_to_cart"

            return "liked"

    def add_to_cart(self, button_labels: Optional[List[str]] = None) -> str:
        labels = tuple(lbl.strip().lower() for lbl in (button_labels or ["add to cart", "add to basket", "thêm vào giỏ"]) if lbl.strip())
        for n in self.ui_nodes():
            txt = (n.get("text") or "").strip().lower()
            desc = (n.get("content-desc") or "").strip().lower()
            if any(lbl in txt or lbl in desc for lbl in labels) and _parse_bounds_str(n.get("bounds") or ""):
                self.tap_node(n)
                sleep(1.5)
                return "added"
        return "not_found"

    def add_to_watchlist(self) -> str:
        res = self.like_or_add_to_cart()
        return "added" if res in ("liked", "added_to_cart") else res


def list_connected_devices() -> List[str]:
    """Quét và trả về danh sách Device ID của tất cả các thiết bị đang kết nối ADB."""
    try:
        result = subprocess.run(
            [adb_path(), "devices"],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
            creationflags=_no_window_flags(),
        )
        lines = result.stdout.strip().split("\n")[1:]
        devices = []
        for line in lines:
            parts = line.strip().split()
            if len(parts) >= 2 and parts[1] == "device":
                devices.append(parts[0])
        return devices
    except Exception as exc:
        print(f"Lỗi khi quét thiết bị ADB: {exc}", flush=True)
        return []
