"""
Module quản lý và giao tiếp phần cứng qua ADB (Android Debug Bridge).
Cung cấp các phương thức điều khiển thiết bị: chạm, vuốt, gõ phím, mở web/app, lấy kích thước màn hình.
"""

import subprocess
import time
import random
import re
import os
import shutil
import shlex
import urllib.parse
from pathlib import Path
import xml.etree.ElementTree as ET
from core.session_timer import remaining, SessionExpired, sleep
from collections.abc import Sequence
from core.human_motion import random_delay
from config import DELAYS, SUPPORTED_BROWSERS, EBAY_WEB_HOME, EBAY_SEARCH_URL, EBAY_CATEGORIES


def adb_path():
    candidates = [
        os.environ.get("ADB_PATH"),
        shutil.which("adb"),
        str(Path.home() / "Downloads/platform-tools-latest-windows/platform-tools/adb.exe"),
        str(Path.home() / "AppData/Local/Android/Sdk/platform-tools/adb.exe"),
        "C:/platform-tools/adb.exe",
        "C:/adb/adb.exe"
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise FileNotFoundError("Không tìm thấy ADB. Đặt ADB_PATH thành đường dẫn adb.exe.")


class ADBDevice:
    def __init__(self, device_id, browser=None):
        self.device_id = device_id
        self.width, self.height = self.get_screen_size()
        if browser:
            if not self.is_package_installed(browser):
                raise RuntimeError(f"Chưa cài trình duyệt {browser} trên máy {device_id}")
            self.detected_browser = browser
        else:
            self.detected_browser = self.detect_browser()
        
    def execute_cmd(self, command: Sequence[str], timeout=15):
        """Gửi 1 lệnh ADB tới thiết bị."""
        timeout = min(timeout, remaining())
        cmd = [adb_path(), "-s", self.device_id, *command]
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                encoding="utf-8",
                errors="ignore",
                timeout=timeout
            )
            if result.returncode:
                raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "ADB thất bại")
            return result.stdout.strip()
        except subprocess.TimeoutExpired:
            remaining()
            raise RuntimeError(f"ADB timeout: {command}")

    def get_screen_size(self):
        """Lấy độ phân giải màn hình thực tế của điện thoại."""
        try:
            output = self.execute_cmd(["shell", "wm", "size"])
            match = re.search(r"(\d+)x(\d+)", output)
            if match:
                return int(match.group(1)), int(match.group(2))
        except Exception:
            pass
        return 1080, 2400

    def tap(self, x, y):
        """Thực hiện chạm vào tọa độ (x, y)."""
        self.execute_cmd(["shell", "input", "tap", str(int(x)), str(int(y))])

    def swipe(self, start_x, start_y, end_x, end_y, duration=400):
        """Thực hiện thao tác vuốt từ (start_x, start_y) tới (end_x, end_y)."""
        self.execute_cmd(
            [
                "shell", "input", "swipe",
                str(int(start_x)), str(int(start_y)),
                str(int(end_x)), str(int(end_y)), str(int(duration)),
            ]
        )

    def press_back(self):
        """Bấm nút Back trên Android."""
        self.execute_cmd(["shell", "input", "keyevent", "4"])

    def press_home(self):
        """Bấm nút Home."""
        self.execute_cmd(["shell", "input", "keyevent", "3"])

    def wake_screen(self):
        """Bật sáng màn hình nếu đang tắt (không làm gì nếu đã sáng; không mở khóa PIN)."""
        self.execute_cmd(["shell", "input", "keyevent", "224"])

    def press_enter(self):
        """Bấm phím Enter (Gửi/Tìm kiếm)."""
        self.execute_cmd(["shell", "input", "keyevent", "66"])

    def is_package_installed(self, package_name):
        """Kiểm tra package đã tồn tại trên thiết bị hay chưa."""
        try:
            output = self.execute_cmd(["shell", "pm", "path", package_name])
            return "package:" in output
        except SessionExpired:
            raise
        except Exception:
            return False

    def detect_browser(self):
        """Tự động tìm kiếm trình duyệt web khả dụng trên thiết bị."""
        for pkg in SUPPORTED_BROWSERS:
            if self.is_package_installed(pkg):
                return pkg
        return None

    def launch_app(self, package_name):
        """Khởi chạy ứng dụng theo tên package."""
        if not self.is_package_installed(package_name):
            print(f"[{self.device_id}] Chưa cài ứng dụng: {package_name}")
            return False

        self.execute_cmd([
            "shell", "monkey", "-p", package_name,
            "-c", "android.intent.category.LAUNCHER", "1",
        ])
        return True

    def force_stop_app(self, package_name):
        """Buộc dừng ứng dụng."""
        self.execute_cmd(["shell", "am", "force-stop", package_name])

    def launch_url(self, url, browser_package=None):
        """Mở URL bằng trình duyệt được chỉ định hoặc tự động phát hiện trên thiết bị."""
        browser = browser_package or getattr(self, "detected_browser", None)
        if browser is None:
            browser = self.detect_browser()
        if browser:
            # application_id giúp trình duyệt dùng lại cùng một tab thay vì mở tab mới mỗi lần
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
        return True

    def open_ebay_home(self, browser_package=None):
        """Mở trang chủ eBay Web trên trình duyệt."""
        return self.launch_url(EBAY_WEB_HOME, browser_package)

    def open_home_feed(self, browser_package=None):
        """Mở trang chủ eBay (Web/App)."""
        return self.open_ebay_home(browser_package)

    def open_category(self, category_name="Fashion", browser_package=None):
        """Mở trang danh mục Category Tag trên eBay Web."""
        url = EBAY_CATEGORIES.get(category_name, EBAY_CATEGORIES.get("Fashion"))
        return self.launch_url(url, browser_package)

    def search_keyword_web(self, keyword, browser_package=None):
        """Mở trực tiếp trang tìm kiếm eBay Web theo từ khóa."""
        encoded = urllib.parse.quote_plus(keyword)
        url = EBAY_SEARCH_URL.format(keyword=encoded)
        return self.launch_url(url, browser_package)

    def search_keyword(self, keyword, browser_package=None):
        """Tìm kiếm từ khóa qua UI Accessibility nếu có hoặc mở qua Web search URL."""
        try:
            xml = self.execute_cmd(["shell", "uiautomator", "dump", "/sdcard/ebay_ui.xml"])
            if not xml or "hierarchy" not in xml:
                xml = self.execute_cmd(["shell", "cat", "/sdcard/ebay_ui.xml"])
            nodes = list(ET.fromstring(xml).iter("node"))
            candidates = [n for n in nodes if n.get("enabled") == "true"
                          and ((n.get("class") == "android.widget.EditText"
                                and "search" in (n.get("resource-id", "") + " " + n.get("text", "") + " " + n.get("content-desc", "")).lower())
                               or n.get("text", "").lower() in ("search", "search on ebay")
                               or n.get("content-desc", "").lower() in ("search", "search on ebay"))]
            candidates.sort(key=lambda n: (n.get("class") != "android.widget.EditText",
                                          "search on ebay" not in n.get("text", "").lower()))
            if candidates:
                node = candidates[0]
                bounds = list(map(int, re.findall(r"\d+", node.get("bounds", ""))))
                if len(bounds) == 4:
                    self.tap((bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2)
                    sleep(1)
                    if node.get("class") == "android.widget.EditText":
                        self.type_text(keyword)
                        self.press_enter()
                        return True
        except Exception:
            pass
        return self.search_keyword_web(keyword, browser_package)

    def type_text(self, text):
        """
        Nhập chuỗi văn bản mô phỏng tốc độ gõ phím của con người.
        Xử lý ký tự khoảng trắng thành '%s' cho lệnh ADB.
        """
        for char in text:
            if char == " ":
                value = "%s"
            else:
                value = shlex.quote(char)

            self.execute_cmd(["shell", "input", "text", value])
            random_delay(DELAYS["typing_keystroke"])

    def ui_nodes(self):
        """Lấy danh sách UI node, an toàn tuyệt đối không làm gián đoạn luồng Web."""
        try:
            res = subprocess.run(
                [adb_path(), "-s", self.device_id, "shell", "uiautomator", "dump", "/sdcard/dump.xml"],
                capture_output=True, timeout=5
            )
            if res.returncode == 0:
                cat_res = subprocess.run(
                    [adb_path(), "-s", self.device_id, "shell", "cat", "/sdcard/dump.xml"],
                    capture_output=True, timeout=5
                )
                if cat_res.stdout and b"<hierarchy" in cat_res.stdout:
                    return [n for n in ET.fromstring(cat_res.stdout).iter("node") if n.get("enabled") == "true"]
        except Exception:
            pass
        return []

    def get_browser_url(self):
        """Lấy URL hiện tại từ thanh địa chỉ trình duyệt."""
        nodes = self.ui_nodes()
        for n in nodes:
            res_id = n.get("resource-id") or ""
            if any(k in res_id for k in ("url_field", "url_bar", "location_bar", "toolbar_url_view")):
                return (n.get("text") or "").strip()
        return ""

    def is_on_product_page(self):
        """Nhận diện chính xác 100% thiết bị đã mở trang chi tiết sản phẩm PDP (ebay.com/itm/...)."""
        url = self.get_browser_url().lower()
        if "/itm/" in url or "ebay.com/itm" in url:
            return True
        nodes = self.ui_nodes()
        all_text = " ".join((n.get("text") or "") + " " + (n.get("content-desc") or "") for n in nodes).lower()
        if any(k in all_text for k in ["picture 1 of", "item description", "about this item", "feedback left by buyer"]):
            return True
        return False

    def is_on_subcategory_page(self):
        """Kiểm tra xem đã vào trang danh mục con (chứa templateId, /b/, shop top brands, trending...)."""
        url = self.get_browser_url().lower()
        if "templateid=" in url or "/b/" in url:
            return True
        nodes = self.ui_nodes()
        all_text = " ".join((n.get("text") or "") + " " + (n.get("content-desc") or "") for n in nodes).lower()
        if any(k in all_text for k in ["shop top brands", "shop trending", "15% off", "20% off select"]):
            return True
        return False

    def is_on_search_results(self):
        """Kiểm tra xem đang ở trang danh sách kết quả tìm kiếm (ebay.com/sch/...)."""
        url = self.get_browser_url().lower()
        if "/sch/" in url or "ebay.com/sch" in url:
            return True
        nodes = self.ui_nodes()
        all_text = " ".join((n.get("text") or "") + " " + (n.get("content-desc") or "") for n in nodes).lower()
        return "results" in all_text and ("filter" in all_text or "sort" in all_text)

    def is_on_category_page(self):
        """Kiểm tra xem đang ở trang danh mục (ebay.com/d/...)."""
        url = self.get_browser_url().lower()
        if "/d/" in url or "ebay.com/d" in url:
            return True
        nodes = self.ui_nodes()
        all_text = " ".join((n.get("text") or "") + " " + (n.get("content-desc") or "") for n in nodes).lower()
        return "shop top categories" in all_text or "shop by category" in all_text

    def tap_node(self, node):
        bounds = list(map(int, re.findall(r"\d+", node.get("bounds", ""))))
        if len(bounds) != 4 or bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
            raise RuntimeError("Invalid UI bounds")
        self.tap((bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2)

    def add_to_watchlist(self):
        """Tìm và bấm nút Add to watchlist nếu tìm thấy trên UI."""
        def labels(node):
            return {node.get("text", "").strip().casefold(),
                    node.get("content-desc", "").strip().casefold()}
        added = {"watching", "remove from watchlist", "added to watchlist", "in watchlist"}
        add = {"add to watchlist", "watch this item", "watch"}
        try:
            nodes = self.ui_nodes()
            if any(labels(n) & added for n in nodes):
                return "already_saved"
            for node in nodes:
                if labels(node) & add:
                    if node.get("checked") == "true" or node.get("selected") == "true":
                        return "already_saved"
                    self.tap_node(node)
                    for _ in range(2):
                        sleep(1)
                        if any(labels(n) & added for n in self.ui_nodes()):
                            return "added"
                    return "unconfirmed"
        except Exception:
            pass
        return "not_found"


def list_connected_devices():
    """
    Quét và trả về danh sách Device ID của tất cả các thiết bị đang kết nối ADB.
    """
    try:
        result = subprocess.run(
            [adb_path(), "devices"], capture_output=True, text=True, timeout=15, check=True
        )
        lines = result.stdout.strip().split("\n")[1:]
        devices = []
        for line in lines:
            parts = line.strip().split()
            if len(parts) >= 2 and parts[1] == "device":
                devices.append(parts[0])
        return devices
    except Exception as e:
        print(f"Lỗi khi quét thiết bị ADB: {e}")
        return []
