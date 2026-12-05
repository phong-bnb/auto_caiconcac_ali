"""
Cửa sổ giám sát màn hình điện thoại nhúng `scrcpy` cố định (PersistentScrcpyWindow):
- Nhúng trực tiếp cửa sổ SDL2 của `scrcpy.exe` vào Tkinter Frame bằng Win32 API (`SetParent`, `MoveWindow`).
- Tự động kết nối lại nếu điện thoại ngắt kết nối hoặc reboot.
- Giữ màn hình điện thoại luôn sáng trong khi giám sát.
- Hiển thị telemetry: IP Public/LAN (click để copy), Quốc gia (GeoIP), Pin & Nhiệt độ.
- Tích hợp thanh nút điều hướng Android (Back, Home, Task) & công cụ tiện ích (Vol+, Vol-, Mute, Xoay màn,
  Chụp ảnh màn hình, Paste từ PC, Cài APK, Mở thông báo, Nguồn, Làm mới kết nối).
"""

from __future__ import annotations

import os
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.runtime_paths import find_adb_executable, find_scrcpy_executable
from core.u2_driver import (
    capture_device_screenshot,
    get_device_battery_info,
    get_device_ip,
    get_device_public_ip_location,
    install_apk_to_device,
    keep_device_awake,
    paste_text_to_device,
    pulse_device_stay_awake,
    rotate_device_screen,
    send_android_nav_key,
    unlock_device_screen,
)

TELEMETRY_POLL_SECONDS = 5.0
GEOIP_REFRESH_SECONDS = 60.0
STAY_AWAKE_PULSE_SECONDS = 15.0


class _ScrcpyTooltip:
    """Tooltip gọn nhẹ hiển thị chú thích khi rê chuột lên nút công cụ."""

    def __init__(self, widget: tk.Widget, text: str):
        self.widget = widget
        self.text = text
        self._tip_win: Optional[tk.Toplevel] = None
        self._after_id: Optional[str] = None
        widget.bind("<Enter>", self._on_enter, add="+")
        widget.bind("<Leave>", self._on_leave, add="+")
        widget.bind("<ButtonPress>", self._on_leave, add="+")
        widget.bind("<Destroy>", self._on_leave, add="+")

    def set_text(self, new_text: str) -> None:
        self.text = new_text

    def _on_enter(self, _event: Optional[tk.Event] = None) -> None:
        self._cancel()
        try:
            self._after_id = self.widget.after(320, self._show)
        except tk.TclError:
            pass

    def _on_leave(self, _event: Optional[tk.Event] = None) -> None:
        self._cancel()
        self._hide()

    def _cancel(self) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def _show(self) -> None:
        self._after_id = None
        if self._tip_win is not None or not self.text:
            return
        try:
            if not self.widget.winfo_exists():
                return
            x = self.widget.winfo_rootx() + 10
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
            win = tk.Toplevel(self.widget)
            win.wm_overrideredirect(True)
            win.wm_attributes("-topmost", True)
            lbl = tk.Label(
                win,
                text=self.text,
                bg="#0f172a",
                fg="#f8fafc",
                font=("Segoe UI", 8),
                padx=6,
                pady=3,
                bd=1,
                relief=tk.SOLID,
            )
            lbl.pack()
            win.update_idletasks()
            win.wm_geometry(f"+{x}+{y}")
            self._tip_win = win
        except tk.TclError:
            pass

    def _hide(self) -> None:
        if self._tip_win is not None:
            try:
                self._tip_win.destroy()
            except tk.TclError:
                pass
            self._tip_win = None


def format_battery_telemetry(bat_info: Dict[str, Any]) -> Tuple[str, str]:
    try:
        level = int(bat_info.get("level", -1))
    except (TypeError, ValueError):
        level = -1
    if level < 0:
        return "🔋 --%", "#9ca3af"
    temp = bat_info.get("temperature_c")
    temp_str = f" ({float(temp):.1f}°C)" if isinstance(temp, (int, float)) else ""
    if bat_info.get("is_charging"):
        return f"🔋 {level}% ⚡{temp_str}", "#34d399"
    if bat_info.get("is_plugged"):
        return f"🔋 {level}% 🔌{temp_str}", "#60a5fa"
    if level <= 20:
        return f"🪫 {level}%{temp_str}", "#f87171"
    if level <= 50:
        return f"🔋 {level}%{temp_str}", "#fbbf24"
    return f"🔋 {level}%{temp_str}", "#86efac"


def format_ip_and_location_telemetry(geo_info: Dict[str, str], local_ip: str) -> Tuple[str, str, str, str]:
    pub_ip = (geo_info.get("public_ip") or "").strip()
    loc = (geo_info.get("location") or geo_info.get("country") or "").strip()
    if pub_ip:
        ip_text = f"🌐 IP: {pub_ip}"
        ip_color = "#93c5fd"
        if loc:
            loc_text = f"📍 {loc}"
            loc_color = "#fcd34d"
        else:
            loc_text = "📍 Quốc gia: Chưa rõ"
            loc_color = "#9ca3af"
    elif local_ip:
        ip_text = f"🌐 LAN: {local_ip}"
        ip_color = "#93c5fd"
        loc_text = "📍 Chưa ra Internet (LAN)"
        loc_color = "#9ca3af"
    else:
        ip_text = "🌐 IP: Chưa có IP"
        ip_color = "#9ca3af"
        loc_text = "📍 Quốc gia: --"
        loc_color = "#6b7280"
    return ip_text, ip_color, loc_text, loc_color


def _find_scrcpy_hwnd_win32(proc_pid: int, expected_title: str) -> int:
    if os.name != "nt":
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found_hwnd = 0

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _enum_cb(hwnd, _lparam):
            nonlocal found_hwnd
            if not user32.IsWindowVisible(hwnd):
                return True
            cls_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls_buf, 256)
            if cls_buf.value != "SDL_app":
                return True
            title_buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, title_buf, 256)
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if (proc_pid and int(pid.value) == int(proc_pid)) or (
                expected_title and expected_title in title_buf.value
            ):
                found_hwnd = int(hwnd)
                return False
            return True

        cb = WNDENUMPROC(_enum_cb)
        user32.EnumWindows(cb, 0)
        return found_hwnd
    except Exception:
        return 0


def _attach_hwnd_to_parent_win32(child_hwnd: int, parent_hwnd: int, width: int, height: int) -> bool:
    if os.name != "nt" or not child_hwnd or not parent_hwnd:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        GWL_STYLE = -16
        GWL_EXSTYLE = -20
        WS_CHILD = 0x40000000
        WS_VISIBLE = 0x10000000
        WS_CLIPSIBLINGS = 0x04000000
        WS_POPUP = 0x80000000
        WS_CAPTION = 0x00C00000
        WS_THICKFRAME = 0x00040000
        WS_EX_APPWINDOW = 0x00040000

        get_wl = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_wl = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            get_wl.restype = ctypes.c_ssize_t
            set_wl.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            set_wl.restype = ctypes.c_ssize_t

        style = get_wl(wintypes.HWND(child_hwnd), GWL_STYLE)
        style = (style & ~(WS_POPUP | WS_CAPTION | WS_THICKFRAME)) | WS_CHILD | WS_VISIBLE | WS_CLIPSIBLINGS
        set_wl(wintypes.HWND(child_hwnd), GWL_STYLE, style)

        ex_style = get_wl(wintypes.HWND(child_hwnd), GWL_EXSTYLE)
        set_wl(wintypes.HWND(child_hwnd), GWL_EXSTYLE, ex_style & ~WS_EX_APPWINDOW)

        user32.SetParent(wintypes.HWND(child_hwnd), wintypes.HWND(parent_hwnd))
        user32.SetWindowPos(
            wintypes.HWND(child_hwnd),
            0,
            0,
            0,
            max(1, int(width)),
            max(1, int(height)),
            0x0004 | 0x0020 | 0x0040,  # SWP_NOZORDER | SWP_FRAMECHANGED | SWP_SHOWWINDOW
        )
        return True
    except Exception:
        return False


def _resize_embedded_hwnd_win32(child_hwnd: int, width: int, height: int) -> None:
    if os.name != "nt" or not child_hwnd:
        return
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        if user32.IsWindow(wintypes.HWND(child_hwnd)):
            user32.MoveWindow(wintypes.HWND(child_hwnd), 0, 0, max(1, int(width)), max(1, int(height)), True)
    except Exception:
        pass


def check_device_ready_for_scrcpy(adb_exe: str, serial: str) -> Tuple[str, str]:
    exe = adb_exe or find_adb_executable() or "adb"
    flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)) if os.name == "nt" else 0
    try:
        res = subprocess.run(
            [exe, "-s", serial, "get-state"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3.5,
            check=False,
            creationflags=flags,
        )
        state = (res.stdout or "").strip().lower()
        if res.returncode != 0 or state != "device":
            return "offline", state or "offline"
        boot = subprocess.run(
            [exe, "-s", serial, "shell", "getprop", "sys.boot_completed"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3.5,
            check=False,
            creationflags=flags,
        )
        if (boot.stdout or "").strip() != "1":
            return "booting", "Đang khởi động Android..."
        return "ready", "Sẵn sàng"
    except Exception as exc:
        return "offline", str(exc)


class PersistentScrcpyWindow:
    """
    Cửa sổ giám sát màn hình scrcpy cố định cho 1 điện thoại.
    """

    def __init__(
        self,
        master: tk.Misc,
        serial: str,
        slot_index: int = 0,
        scrcpy_path_getter: Optional[Callable[[], str]] = None,
        scrcpy_settings_getter: Optional[Callable[[], Tuple[int, int, bool]]] = None,
        on_log: Optional[Callable[[str], None]] = None,
        on_closed: Optional[Callable[[str], None]] = None,
        device_name: str = "",
    ):
        self.master = master
        self.serial = serial
        self._device_name = (device_name or "").strip()
        self.slot_index = slot_index
        self._get_scrcpy_path = scrcpy_path_getter or (lambda: find_scrcpy_executable() or "")
        self._get_scrcpy_settings = scrcpy_settings_getter or (lambda: (800, 30, False))
        self._on_log = on_log or (lambda m: print(m, flush=True))
        self._on_closed = on_closed

        self._closed = False
        self._stop_event = threading.Event()
        self._reconnect_interrupt = threading.Event()
        self._telemetry_wake = threading.Event()
        self._force_geo_refresh = threading.Event()
        self._device_ready = False
        self._current_adb_exe = find_adb_executable() or "adb"
        self._proc_lock = threading.Lock()
        self._current_proc: Optional[subprocess.Popen] = None
        self._embedded_hwnd = 0
        self._vp_hwnd = 0
        self._vp_width = 320
        self._vp_height = 580
        self._controls_visible = True
        self._stay_awake_applied = False
        self._prev_stay_on = "0"
        self._last_stay_awake_pulse_ts = 0.0
        self._last_ip_value = ""
        self._last_location_value = ""
        self._cached_local_ip = ""
        self._cached_geo_info: Dict[str, str] = {}
        self._last_geo_ts = 0.0
        self._sys_key_queue: "queue.Queue[str]" = queue.Queue(maxsize=32)
        self._ld_lock = threading.Lock()
        self._ld_busy_actions: set[str] = set()
        self._expected_title = f"SCRCPY_VIEW_{re.sub(r'[^A-Za-z0-9_]', '_', serial)}"

        self._build_window()
        threading.Thread(target=self._scrcpy_loop, daemon=True, name=f"Scrcpy-{serial}").start()
        threading.Thread(target=self._telemetry_loop, daemon=True, name=f"Telemetry-{serial}").start()
        threading.Thread(target=self._sys_key_worker_loop, daemon=True, name=f"NavKey-{serial}").start()

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def display_name(self) -> str:
        return self._device_name or self.serial

    def set_device_name(self, new_name: str) -> None:
        self._device_name = (new_name or "").strip()
        if self._closed:
            return
        try:
            self.win.title(f"📱 [{self.slot_index + 1}] {self.display_name}")
            self._header_var.set(f"Tên: {self.display_name}  |  Serial: {self.serial}")
        except tk.TclError:
            pass

    def focus_window(self) -> None:
        if self._closed:
            return
        try:
            self.win.deiconify()
            self.win.lift()
        except tk.TclError:
            pass

    def _build_window(self) -> None:
        self.win = tk.Toplevel(self.master)
        self.win.title(f"📱 [{self.slot_index + 1}] {self.display_name}")
        x_pos = 40 + (self.slot_index % 5) * 380
        y_pos = 30 + (self.slot_index // 5) * 60
        self.win.geometry(f"372x740+{x_pos}+{y_pos}")
        self.win.minsize(300, 520)
        self.win.configure(bg="#0d0f14")
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        # Header
        hdr = tk.Frame(self.win, bg="#181c24", padx=6, pady=4)
        hdr.pack(side=tk.TOP, fill=tk.X)
        self._status_dot = tk.Label(hdr, text="●", fg="#f59e0b", bg="#181c24", font=("Segoe UI", 10))
        self._status_dot.pack(side=tk.LEFT, padx=(0, 4))
        self._header_var = tk.StringVar(value=f"Tên: {self.display_name}  |  Serial: {self.serial}")
        lbl_hdr = tk.Label(
            hdr,
            textvariable=self._header_var,
            fg="#e5e7eb",
            bg="#181c24",
            font=("Segoe UI", 9, "bold"),
            anchor=tk.W,
        )
        lbl_hdr.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self._btn_toggle_controls = tk.Button(
            hdr,
            text="⊟ Ẩn nút",
            bg="#1f2636",
            fg="#93c5fd",
            bd=0,
            padx=5,
            pady=1,
            font=("Segoe UI", 8),
            cursor="hand2",
            command=self.toggle_control_bars,
        )
        self._btn_toggle_controls.pack(side=tk.RIGHT, padx=(4, 0))
        self._toggle_tooltip = _ScrcpyTooltip(self._btn_toggle_controls, "Ẩn/Hiện thanh công cụ & nút điều hướng")

        btn_reconn = tk.Button(
            hdr,
            text="🔄",
            bg="#1f2636",
            fg="#e2e8f0",
            bd=0,
            padx=5,
            pady=1,
            font=("Segoe UI", 8),
            cursor="hand2",
            command=self.trigger_manual_reconnect,
        )
        btn_reconn.pack(side=tk.RIGHT)
        _ScrcpyTooltip(btn_reconn, "Kết nối lại scrcpy & làm mới IP/Quốc gia")

        # Telemetry bar (IP, Quốc gia, Pin)
        tele = tk.Frame(self.win, bg="#111827", padx=6, pady=3)
        tele.pack(side=tk.TOP, fill=tk.X)
        self._ip_var = tk.StringVar(value="🌐 IP: --")
        self._lbl_ip = tk.Label(tele, textvariable=self._ip_var, fg="#93c5fd", bg="#111827", font=("Segoe UI", 8), cursor="hand2")
        self._lbl_ip.pack(side=tk.LEFT)
        self._lbl_ip.bind("<Button-1>", self._on_copy_ip_click)
        _ScrcpyTooltip(self._lbl_ip, "Click để copy địa chỉ IP")

        self._bat_var = tk.StringVar(value="🔋 --%")
        self._lbl_bat = tk.Label(tele, textvariable=self._bat_var, fg="#86efac", bg="#111827", font=("Segoe UI", 8))
        self._lbl_bat.pack(side=tk.RIGHT)

        tele2 = tk.Frame(self.win, bg="#111827", padx=6, pady=(0, 3))
        tele2.pack(side=tk.TOP, fill=tk.X)
        self._loc_var = tk.StringVar(value="📍 Quốc gia: --")
        self._lbl_loc = tk.Label(tele2, textvariable=self._loc_var, fg="#fcd34d", bg="#111827", font=("Segoe UI", 8), cursor="hand2")
        self._lbl_loc.pack(side=tk.LEFT)
        self._lbl_loc.bind("<Button-1>", self._on_copy_location_click)
        _ScrcpyTooltip(self._lbl_loc, "Click để copy Quốc gia + IP")

        # Body: Video viewport + right LDPlayer-style sidebar
        body = tk.Frame(self.win, bg="#0d0f14")
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        self._ld_sidebar = tk.Frame(body, bg="#161b26", width=36)
        self._ld_sidebar.pack(side=tk.RIGHT, fill=tk.Y)
        self._ld_buttons: Dict[str, tk.Button] = {}
        tools = [
            ("vol_up", "🔊", "Tăng âm lượng", lambda: self.trigger_android_nav("vol_up")),
            ("vol_down", "🔉", "Giảm âm lượng", lambda: self.trigger_android_nav("vol_down")),
            ("vol_mute", "🔇", "Tắt tiếng", lambda: self.trigger_android_nav("vol_mute")),
            ("rotate", "🔄", "Xoay màn hình Dọc/Ngang", lambda: self.trigger_ld_action("rotate")),
            ("screenshot", "📷", "Chụp ảnh màn hình (lưu screenshots/)", lambda: self.trigger_ld_action("screenshot")),
            ("paste", "📋", "Dán văn bản từ Clipboard PC vào máy", lambda: self.trigger_ld_action("paste")),
            ("install_apk", "📦", "Cài đặt file .apk vào máy", lambda: self.trigger_ld_action("install_apk")),
            ("notif", "🔔", "Mở thanh thông báo", lambda: self.trigger_android_nav("notif")),
            ("power", "⏻", "Nút nguồn / Bật tắt màn hình", lambda: self.trigger_android_nav("power")),
        ]
        for key, icon, tip, cmd in tools:
            b = tk.Button(
                self._ld_sidebar,
                text=icon,
                bg="#222938",
                fg="#f1f5f9",
                bd=0,
                width=3,
                pady=4,
                font=("Segoe UI", 9),
                cursor="hand2",
                command=cmd,
            )
            b.pack(pady=2, padx=3)
            _ScrcpyTooltip(b, tip)
            self._ld_buttons[key] = b

        self.video_frame = tk.Frame(body, bg="#0d0f14")
        self.video_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.video_frame.bind("<Configure>", self._on_viewport_configure)

        self._center_msg_var = tk.StringVar(value="Đang khởi tạo kết nối scrcpy...")
        self._lbl_center = tk.Label(
            self.video_frame,
            textvariable=self._center_msg_var,
            fg="#cbd5e1",
            bg="#0d0f14",
            font=("Segoe UI", 9),
            wraplength=240,
            justify=tk.CENTER,
        )
        self._lbl_center.place(relx=0.5, rely=0.5, anchor=tk.CENTER)

        # Bottom Android Nav bar
        self._android_nav_bar = tk.Frame(self.win, bg="#181c24", pady=4)
        self._android_nav_bar.pack(side=tk.BOTTOM, fill=tk.X)
        self._btn_sys_back = tk.Button(
            self._android_nav_bar, text="◁ Back", bg="#222938", fg="#f1f5f9", bd=0, padx=12, pady=3,
            font=("Segoe UI", 9), cursor="hand2", command=lambda: self.trigger_android_nav("back")
        )
        self._btn_sys_home = tk.Button(
            self._android_nav_bar, text="○ Home", bg="#222938", fg="#f1f5f9", bd=0, padx=12, pady=3,
            font=("Segoe UI", 9), cursor="hand2", command=lambda: self.trigger_android_nav("home")
        )
        self._btn_sys_task = tk.Button(
            self._android_nav_bar, text="▢ Task", bg="#222938", fg="#f1f5f9", bd=0, padx=12, pady=3,
            font=("Segoe UI", 9), cursor="hand2", command=lambda: self.trigger_android_nav("task")
        )
        for b in (self._btn_sys_back, self._btn_sys_home, self._btn_sys_task):
            b.pack(side=tk.LEFT, expand=True, padx=4)

        self.win.update_idletasks()
        self._sync_viewport_metrics()

    def _sync_viewport_metrics(self) -> None:
        try:
            self._vp_hwnd = int(self.video_frame.winfo_id())
            self._vp_width = max(1, int(self.video_frame.winfo_width()))
            self._vp_height = max(1, int(self.video_frame.winfo_height()))
        except tk.TclError:
            pass

    def _on_viewport_configure(self, event: tk.Event) -> None:
        self._sync_viewport_metrics()
        try:
            self._lbl_center.configure(wraplength=max(180, int(event.width) - 24))
        except tk.TclError:
            pass
        if self._embedded_hwnd:
            _resize_embedded_hwnd_win32(self._embedded_hwnd, self._vp_width, self._vp_height)

    def _schedule_ui(self, fn: Callable[[], None], delay_ms: int = 0) -> None:
        if self._closed:
            return
        try:
            self.win.after(delay_ms, fn)
        except Exception:
            pass

    def _set_ui_state(self, dot_color: str, center_text: str) -> None:
        def _apply():
            if self._closed:
                return
            try:
                self._status_dot.configure(fg=dot_color)
                self._center_msg_var.set(center_text)
                if center_text:
                    self._lbl_center.place(relx=0.5, rely=0.5, anchor=tk.CENTER)
                else:
                    self._lbl_center.place_forget()
            except tk.TclError:
                pass

        self._schedule_ui(_apply)

    def _on_copy_ip_click(self, _event: Optional[tk.Event] = None) -> None:
        ip = self._last_ip_value.strip()
        if not ip or self._closed:
            return
        try:
            self.win.clipboard_clear()
            self.win.clipboard_append(ip)
            self._ip_var.set(f"📋 Đã copy: {ip}")
            self._lbl_ip.configure(fg="#34d399")
            self._schedule_ui(
                lambda: (
                    not self._closed
                    and (
                        self._ip_var.set(f"🌐 IP: {ip}"),
                        self._lbl_ip.configure(fg="#93c5fd"),
                    )
                ),
                delay_ms=1100,
            )
        except tk.TclError:
            pass

    def _on_copy_location_click(self, _event: Optional[tk.Event] = None) -> None:
        loc = self._last_location_value.strip()
        if not loc or self._closed:
            return
        txt = f"{loc} | {self._last_ip_value}" if self._last_ip_value else loc
        try:
            self.win.clipboard_clear()
            self.win.clipboard_append(txt)
            self._loc_var.set(f"📋 Đã copy: {loc}")
            self._lbl_loc.configure(fg="#34d399")
            self._schedule_ui(
                lambda: (
                    not self._closed
                    and (
                        self._loc_var.set(f"📍 {loc}"),
                        self._lbl_loc.configure(fg="#fcd34d"),
                    )
                ),
                delay_ms=1100,
            )
        except tk.TclError:
            pass

    def toggle_control_bars(self) -> None:
        if self._closed:
            return
        self._controls_visible = not self._controls_visible
        if self._controls_visible:
            self._android_nav_bar.pack(side=tk.BOTTOM, fill=tk.X)
            self._ld_sidebar.pack(side=tk.RIGHT, fill=tk.Y, before=self.video_frame)
            self._btn_toggle_controls.configure(text="⊟ Ẩn nút", bg="#1f2636", fg="#93c5fd")
        else:
            self._android_nav_bar.pack_forget()
            self._ld_sidebar.pack_forget()
            self._btn_toggle_controls.configure(text="⊞ Hiện nút", bg="#1d4ed8", fg="#ffffff")
        self.win.update_idletasks()
        self._sync_viewport_metrics()
        if self._embedded_hwnd:
            _resize_embedded_hwnd_win32(self._embedded_hwnd, self._vp_width, self._vp_height)

    def trigger_android_nav(self, key_action: str) -> None:
        if self._closed:
            return
        if not self._device_ready:
            self._on_log(f"[{self.display_name}][Android] Thiết bị chưa sẵn sàng để bấm '{key_action}'.")
            return
        try:
            self._sys_key_queue.put_nowait(key_action)
        except queue.Full:
            pass

    def _sys_key_worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                act = self._sys_key_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if self._device_ready:
                try:
                    send_android_nav_key(self.serial, act, adb_exe=self._current_adb_exe)
                except Exception as exc:
                    self._on_log(f"[{self.display_name}][Android] Lỗi phím {act}: {exc}")

    def trigger_ld_action(self, action: str) -> None:
        if self._closed:
            return
        if not self._device_ready:
            self._on_log(f"[{self.display_name}][Công cụ] Thiết bị chưa sẵn sàng để thực hiện '{action}'.")
            return
        act = action.strip().lower()
        apk_path = ""
        clip_text = ""
        if act == "paste":
            try:
                clip_text = self.win.clipboard_get()
            except tk.TclError:
                clip_text = ""
            if not clip_text:
                self._on_log(f"[{self.display_name}][Paste] Clipboard trên PC đang trống.")
                return
        elif act == "install_apk":
            apk_path = filedialog.askopenfilename(
                parent=self.win,
                title=f"Chọn file APK để cài vào {self.display_name}",
                filetypes=[("Android APK", "*.apk"), ("Tất cả tệp", "*.*")],
            )
            if not apk_path:
                return

        with self._ld_lock:
            if act in self._ld_busy_actions:
                return
            self._ld_busy_actions.add(act)

        def _bg():
            try:
                adb_exe = self._current_adb_exe
                if act == "rotate":
                    ok, msg = rotate_device_screen(self.serial, adb_exe=adb_exe)
                    self._on_log(f"[{self.display_name}][Xoay màn hình] {msg}")
                elif act == "screenshot":
                    ok, msg = capture_device_screenshot(self.serial, adb_exe=adb_exe)
                    self._on_log(f"[{self.display_name}][Chụp ảnh] {'Đã lưu: ' + msg if ok else 'Lỗi: ' + msg}")
                elif act == "paste":
                    ok, msg = paste_text_to_device(self.serial, clip_text, adb_exe=adb_exe)
                    self._on_log(f"[{self.display_name}][Paste] {msg}")
                elif act == "install_apk":
                    ok, msg = install_apk_to_device(self.serial, apk_path, adb_exe=adb_exe)
                    self._on_log(f"[{self.display_name}][APK] {'Cài thành công: ' + msg if ok else 'Thất bại: ' + msg}")
            finally:
                with self._ld_lock:
                    self._ld_busy_actions.discard(act)

        threading.Thread(target=_bg, daemon=True).start()

    def trigger_manual_reconnect(self) -> None:
        if self._closed:
            return
        self._on_log(f"[{self.display_name}][scrcpy] Đang làm mới kết nối & thông số mạng...")
        self._force_geo_refresh.set()
        self._reconnect_interrupt.set()
        self._telemetry_wake.set()
        self._terminate_current_proc()

    def _terminate_current_proc(self) -> None:
        with self._proc_lock:
            proc = self._current_proc
            self._current_proc = None
            self._embedded_hwnd = 0
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
            except Exception:
                pass

    def _refresh_telemetry_once(self) -> None:
        if self._stop_event.is_set() or not self._device_ready:
            return
        adb_exe = self._current_adb_exe
        local_ip = get_device_ip(self.serial, adb_exe=adb_exe)
        bat_info = get_device_battery_info(self.serial, adb_exe=adb_exe)
        bat_text, bat_color = format_battery_telemetry(bat_info)

        now = time.monotonic()
        need_geo = (
            self._force_geo_refresh.is_set()
            or not self._cached_geo_info
            or local_ip != self._cached_local_ip
            or (now - self._last_geo_ts) >= GEOIP_REFRESH_SECONDS
        )
        if need_geo:
            self._force_geo_refresh.clear()
            self._cached_local_ip = local_ip
            geo = get_device_public_ip_location(self.serial, adb_exe=adb_exe, timeout=6.0)
            self._cached_geo_info = geo
            self._last_geo_ts = now

        ip_text, ip_color, loc_text, loc_color = format_ip_and_location_telemetry(self._cached_geo_info, local_ip)
        self._last_ip_value = (self._cached_geo_info.get("public_ip") or local_ip or "").strip()
        self._last_location_value = (self._cached_geo_info.get("location") or "").strip()

        def _apply():
            if self._closed:
                return
            try:
                self._ip_var.set(ip_text)
                self._lbl_ip.configure(fg=ip_color)
                self._bat_var.set(bat_text)
                self._lbl_bat.configure(fg=bat_color)
                self._loc_var.set(loc_text)
                self._lbl_loc.configure(fg=loc_color)
            except tk.TclError:
                pass

        self._schedule_ui(_apply)

    def _telemetry_loop(self) -> None:
        while not self._stop_event.is_set():
            self._telemetry_wake.clear()
            if self._device_ready:
                now = time.monotonic()
                if now - self._last_stay_awake_pulse_ts >= STAY_AWAKE_PULSE_SECONDS:
                    self._last_stay_awake_pulse_ts = now
                    try:
                        pulse_device_stay_awake(self.serial, adb_exe=self._current_adb_exe)
                    except Exception:
                        pass
                try:
                    self._refresh_telemetry_once()
                except Exception:
                    pass
            self._telemetry_wake.wait(timeout=TELEMETRY_POLL_SECONDS)

    def _scrcpy_loop(self) -> None:
        while not self._stop_event.is_set():
            self._reconnect_interrupt.clear()
            adb_exe = find_adb_executable() or "adb"
            self._current_adb_exe = adb_exe

            state, detail = check_device_ready_for_scrcpy(adb_exe, self.serial)
            if state != "ready":
                self._device_ready = False
                self._set_ui_state("#f59e0b", f"Đang chờ thiết bị ({detail})...")
                time.sleep(2.0)
                continue

            self._device_ready = True
            self._telemetry_wake.set()
            if not self._stay_awake_applied:
                try:
                    self._prev_stay_on = keep_device_awake(self.serial, enable=True, adb_exe=adb_exe)
                    unlock_device_screen(self.serial, adb_exe=adb_exe)
                    self._stay_awake_applied = True
                except Exception:
                    pass

            scrcpy_exe = self._get_scrcpy_path()
            if not scrcpy_exe or not Path(scrcpy_exe).is_file():
                self._set_ui_state(
                    "#ef4444",
                    "Chưa tìm thấy scrcpy.exe!\n\nBấm '📂 Chọn scrcpy.exe' trên thanh công cụ "
                    "hoặc đặt scrcpy vào thư mục Resources/ để xem màn hình trực tiếp.",
                )
                self._reconnect_interrupt.wait(timeout=5.0)
                continue

            max_size, fps, no_control = self._get_scrcpy_settings()
            args = [
                scrcpy_exe,
                "-s",
                self.serial,
                "--window-title",
                self._expected_title,
                f"--max-size={max(320, int(max_size))}",
                f"--max-fps={max(10, int(fps))}",
                "--stay-awake",
            ]
            if no_control:
                args.append("--no-control")

            env = os.environ.copy()
            env["ADB"] = adb_exe
            server_cand = Path(scrcpy_exe).parent / "scrcpy-server"
            if server_cand.is_file():
                env.setdefault("SCRCPY_SERVER_PATH", str(server_cand))

            self._set_ui_state("#3b82f6", "Đang kết nối luồng hình ảnh scrcpy...")
            flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)) if os.name == "nt" else 0
            try:
                proc = subprocess.Popen(
                    args,
                    cwd=str(Path(scrcpy_exe).parent),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    creationflags=flags,
                )
            except Exception as exc:
                self._set_ui_state("#ef4444", f"Lỗi khởi chạy scrcpy: {exc}")
                self._reconnect_interrupt.wait(timeout=4.0)
                continue

            with self._proc_lock:
                self._current_proc = proc

            # Tìm HWND của cửa sổ scrcpy SDL_app và nhúng vào video_frame
            hwnd = 0
            deadline_t = time.monotonic() + 8.0
            while time.monotonic() < deadline_t and not self._stop_event.is_set():
                if proc.poll() is not None:
                    break
                hwnd = _find_scrcpy_hwnd_win32(proc.pid, self._expected_title)
                if hwnd:
                    break
                time.sleep(0.15)

            if hwnd and self._vp_hwnd:
                self._sync_viewport_metrics()
                if _attach_hwnd_to_parent_win32(hwnd, self._vp_hwnd, self._vp_width, self._vp_height):
                    with self._proc_lock:
                        self._embedded_hwnd = hwnd
                    self._set_ui_state("#10b981", "")
                else:
                    self._set_ui_state("#10b981", "Đã mở cửa sổ scrcpy rời.")
            elif proc.poll() is None:
                self._set_ui_state("#10b981", "scrcpy đang chạy...")

            while proc.poll() is None and not self._stop_event.is_set() and not self._reconnect_interrupt.is_set():
                time.sleep(0.35)

            self._terminate_current_proc()
            if not self._stop_event.is_set():
                self._set_ui_state("#f59e0b", "Mất kết nối scrcpy, đang tự động kết nối lại...")
                self._reconnect_interrupt.wait(timeout=1.5)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._device_ready = False
        self._stop_event.set()
        self._reconnect_interrupt.set()
        self._telemetry_wake.set()
        self._terminate_current_proc()
        if self._stay_awake_applied:
            threading.Thread(
                target=lambda: keep_device_awake(
                    self.serial, enable=False, prev_stay_on=self._prev_stay_on, adb_exe=self._current_adb_exe
                ),
                daemon=True,
            ).start()
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        if self._on_closed is not None:
            try:
                self._on_closed(self.serial)
            except Exception:
                pass
