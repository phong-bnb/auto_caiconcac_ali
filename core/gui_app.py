"""
Giao diện Desktop 3 Tab (Tkinter) cho hệ thống eBay Phone Automation:
- Tab 1: Quản lý 20 điện thoại (Changer, Browser, Proxy, Change IP Link, scrcpy nhúng, IP/GeoIP, Soi UI, Log real-time)
- Tab 2: Cấu hình kịch bản (Nuôi acc Category+Từ khóa / View theo danh sách Link + Add to Cart / Lịch tự động) & 4 Hàng đợi (Từ khóa, Link, Email, SĐT)
- Tab 3: Database SQLite gồm Hồ sơ 20 Acc eBay theo máy + Lịch sử phiên chạy (tìm kiếm, lọc, sửa đơn/hàng loạt, xuất CSV, đẩy Fail vào hàng đợi)
"""

from __future__ import annotations

import json
import os
import queue
import random
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Callable, Dict, List, Optional, Tuple

from config import (
    ACCOUNTS_CSV_FILE,
    APP_VERSION,
    BROWSE_CATEGORIES,
    CAPMONSTER_CONFIG,
    DEVICES_CONFIG_FILE,
    MAIL_POOL_FILE,
    PHONE_POOL_FILE,
    RESET_CONFIG,
    SCHEDULE,
    SEARCH_KEYWORDS,
    UPDATE_CONFIG,
    VIEW_BEFORE_REG_MINUTES,
)
from core.account_pool import (
    AccountResultStore,
    DeviceResetSpec,
    ensure_data_files_exist,
    normalize_mail_line,
    parse_mail_line,
    parse_phone_line,
)
from core.capmonster import CapMonsterClient
from core.captcha_handler import set_gui_captcha_handler
from core.database import EbayDatabase
from core.db_panel import DbTablePanel
from core.input_pool import MultiQueuePool, clean_unique_lines
from core.runtime_paths import (
    find_app_icon_paths,
    find_scrcpy_executable,
    get_app_dir,
    resolve_log_caller_tag,
    setup_bundled_environment,
)
from core.scenarios import run_device_session, run_view_links_session
from core.scheduler import run_scheduler
from core.scrcpy_monitor import PersistentScrcpyWindow
from core.session_timer import stop_signal
from core.updater import UpdateInfo, check_for_update, download_and_launch_updater
from core.u2_driver import (
    BROWSER_UI_LABELS,
    U2DeviceWrapper,
    format_browser_for_ui,
    get_device_public_ip_location,
    inspect_device_ui,
    list_adb_devices_fast,
    normalize_browser_package,
    trigger_change_ip_link,
    unlock_device_screen,
)

APP_TITLE = "AliExpress Phone Automation"

_FILE_LOG_LOCK = threading.Lock()


class _GuiStdoutRedirector:
    """Chuyển hướng print() sang log GUI an toàn (tránh sys.stdout=None khi chạy .exe --windowed)."""

    def __init__(self, log_fn: Callable[[str], None], original: Any = None) -> None:
        self._log_fn = log_fn
        self._original = original
        self._buf = ""
        self._lock = threading.Lock()

    def write(self, text: str) -> int:
        if not text:
            return 0
        if self._original is not None:
            try:
                self._original.write(text)
            except Exception:
                pass
        with self._lock:
            self._buf += text
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                if line.strip():
                    self._log_fn(line)
        return len(text)

    def flush(self) -> None:
        with self._lock:
            if self._buf.strip():
                self._log_fn(self._buf.strip())
            self._buf = ""
        if self._original is not None:
            try:
                self._original.flush()
            except Exception:
                pass


class _QueuePoolAdapter:
    """Bộ chuyển đổi MultiQueuePool sang interface acquire/restore/remaining cho Reg AliExpress."""

    def __init__(self, pool: MultiQueuePool, queue_key: str, parser: Callable[[str], Any]):
        self._pool = pool
        self._key = queue_key
        self._parser = parser

    def acquire(self):
        while True:
            raw = self._pool.acquire(self._key)
            if raw is None:
                return None
            parsed = self._parser(raw)
            if parsed is not None:
                return parsed

    def restore(self, item) -> None:
        if item is not None and hasattr(item, "raw_line"):
            self._pool.restore(self._key, item.raw_line)

    def remaining(self) -> int:
        cnt = 0
        for raw in self._pool.get_list(self._key):
            if self._parser(raw) is not None:
                cnt += 1
        return cnt


def write_log_to_file(msg: str, log_dir: Path, caller_tag: str = "") -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.") + f"{datetime.now().microsecond // 1000:03d}"
    fname = f"app_{datetime.now().strftime('%Y-%m-%d')}.log"
    tag = caller_tag or resolve_log_caller_tag()
    lines = [f"[{ts}] {tag} {line}" for line in str(msg).rstrip().splitlines() or [""]]
    text = "\n".join(lines) + "\n"
    try:
        with _FILE_LOG_LOCK:
            log_dir.mkdir(parents=True, exist_ok=True)
            with open(log_dir / fname, mode="a", encoding="utf-8") as f:
                f.write(text)
                f.flush()
    except Exception:
        pass


class QueueBoxWidget(ttk.LabelFrame):
    """Khung nhập danh sách đầu vào dùng chung (Từ khóa, Link, Email, SĐT) có tự lọc trùng & đếm mục."""

    def __init__(
        self,
        parent: tk.Widget,
        key: str,
        title: str,
        on_log: Callable[[str], None],
        on_save_quietly: Callable[[], None],
        get_active_pool: Callable[[], Optional[MultiQueuePool]],
        default_lines: Optional[List[str]] = None,
        line_normalizer: Optional[Callable[[str], str]] = None,
    ):
        super().__init__(parent, text=f"{title} (0 mục)", padding=(6, 6))
        self.key = key
        self.base_title = title
        self.on_log = on_log
        self.on_save_quietly = on_save_quietly
        self.get_active_pool = get_active_pool
        self.line_normalizer = line_normalizer
        self._last_saved_text: str = ""

        bar = ttk.Frame(self)
        bar.pack(fill=tk.X, pady=(0, 4))
        ttk.Button(bar, text="📄 Nạp mới .txt", command=lambda: self.load_txt(append=False)).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(bar, text="➕ Nạp chồng .txt", command=lambda: self.load_txt(append=True)).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(bar, text="📋 Dán Clipboard", command=self.append_clipboard).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(bar, text="🧹 Làm sạch", command=lambda: self.sanitize(log_changes=True)).pack(side=tk.RIGHT)

        txt_wrap = ttk.Frame(self)
        txt_wrap.pack(fill=tk.BOTH, expand=True)
        self.text = tk.Text(txt_wrap, height=7, font=("Consolas", 9), wrap=tk.NONE)
        vsb = ttk.Scrollbar(txt_wrap, orient=tk.VERTICAL, command=self.text.yview)
        self.text.configure(yscrollcommand=vsb.set)
        self.text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        if default_lines:
            self.set_lines(default_lines)

        self.text.bind("<KeyRelease>", lambda _e: self.refresh_count())
        self.text.bind("<<Paste>>", lambda _e: self.after(25, lambda: self.sanitize(log_changes=True)))
        self.text.bind("<FocusOut>", lambda _e: self.sanitize(log_changes=False))

    def _clean_items(self, raw_data: Any) -> Tuple[List[str], int, int]:
        cleaned, dup_cnt, empty_cnt = clean_unique_lines(raw_data)
        if self.line_normalizer is not None and cleaned:
            normalized = [self.line_normalizer(line) for line in cleaned]
            cleaned, dup2, empty2 = clean_unique_lines(normalized)
            dup_cnt += dup2
            empty_cnt += empty2
        return cleaned, dup_cnt, empty_cnt

    def get_lines(self) -> List[str]:
        cleaned, _, _ = self._clean_items(self.text.get("1.0", "end-1c"))
        return cleaned

    def set_lines(self, lines: List[str]) -> None:
        was_disabled = str(self.text.cget("state")) == str(tk.DISABLED)
        if was_disabled:
            self.text.configure(state=tk.NORMAL)
        self.text.delete("1.0", tk.END)
        if lines:
            self.text.insert("1.0", "\n".join(lines))
        if was_disabled:
            self.text.configure(state=tk.DISABLED)
        self._last_saved_text = "\n".join(lines) if lines else ""
        self.refresh_count()

    def refresh_count(self) -> None:
        cnt = len(self.get_lines())
        self.configure(text=f"{self.base_title} ({cnt} mục)")

    def sanitize(self, log_changes: bool = False) -> List[str]:
        raw = self.text.get("1.0", "end-1c")
        cleaned, dup_cnt, empty_cnt = self._clean_items(raw)
        new_text = "\n".join(cleaned)
        if new_text != raw.strip():
            self.set_lines(cleaned)
            self._last_saved_text = new_text
            self.on_save_quietly()
        else:
            if new_text != self._last_saved_text:
                self._last_saved_text = new_text
                self.on_save_quietly()
            self.refresh_count()
        if log_changes and (dup_cnt > 0 or empty_cnt > 0):
            self.on_log(f"[{self.base_title}] Đã làm sạch: bỏ {dup_cnt} trùng, {empty_cnt} rỗng (còn {len(cleaned)} mục).")
        return cleaned

    def _apply_incoming(self, raw_text: str, append: bool, source_label: str) -> None:
        pool = self.get_active_pool()
        if pool is not None:
            if not append:
                messagebox.showwarning(
                    "Đang chạy Auto",
                    "Tool đang chạy. Hãy dùng '➕ Nạp chồng .txt' hoặc '📋 Dán Clipboard' để nối thêm dữ liệu!",
                    parent=self,
                )
                return
            if self.line_normalizer is not None:
                norm_lines, _, _ = self._clean_items(raw_text)
                raw_for_pool: Any = norm_lines
            else:
                raw_for_pool = raw_text
            added, dup_c, empty_c = pool.append_items(self.key, raw_for_pool)
            rem = pool.remaining_counts().get(self.key, 0)
            self.on_log(
                f"[{self.base_title}] Nạp chồng trực tiếp từ {source_label}: +{added} mới "
                f"(bỏ {dup_c} trùng, {empty_c} rỗng) -> còn {rem} mục."
            )
            return

        cleaned_new, dup_in, empty_in = self._clean_items(raw_text)
        if append:
            cur = self.get_lines()
            merged, dup_merge, _ = clean_unique_lines(cur + cleaned_new)
            self.set_lines(merged)
            self.on_log(
                f"[{self.base_title}] Nạp chồng từ {source_label}: +{len(merged) - len(cur)} mục "
                f"(bỏ {dup_in + dup_merge} trùng, {empty_in} rỗng)."
            )
        else:
            self.set_lines(cleaned_new)
            self.on_log(
                f"[{self.base_title}] Nạp mới từ {source_label}: {len(cleaned_new)} mục "
                f"(bỏ {dup_in} trùng, {empty_in} rỗng)."
            )
        self.on_save_quietly()

    def load_txt(self, append: bool) -> None:
        paths = filedialog.askopenfilenames(
            parent=self,
            title=f"Chọn tệp .txt {'NẠP CHỒNG' if append else 'NẠP MỚI'} vào {self.base_title}",
            filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")],
        )
        if not paths:
            return
        chunks: List[str] = []
        names: List[str] = []
        for p in paths:
            names.append(Path(p).name)
            try:
                chunks.append(Path(p).read_text(encoding="utf-8-sig"))
            except UnicodeDecodeError:
                chunks.append(Path(p).read_text(encoding="utf-8", errors="replace"))
        label = ", ".join(names[:3]) + (f" (+{len(names) - 3} tệp)" if len(names) > 3 else "")
        self._apply_incoming("\n".join(chunks), append=append, source_label=label)

    def append_clipboard(self) -> None:
        try:
            txt = self.clipboard_get()
        except tk.TclError:
            txt = ""
        if not txt.strip():
            messagebox.showinfo("Clipboard trống", "Clipboard hiện chưa có nội dung.", parent=self)
            return
        self._apply_incoming(txt, append=True, source_label="Clipboard")


class DeviceRowUI:
    """Widget 1 dòng thiết bị trên Tab 1."""

    def __init__(
        self,
        serial: str,
        frame: ttk.Frame,
        selected_var: tk.BooleanVar,
        name_var: tk.StringVar,
        state_var: tk.StringVar,
        changer_var: tk.StringVar,
        browser_var: tk.StringVar,
        proxy_var: tk.StringVar,
        change_ip_var: tk.StringVar,
    ):
        self.serial = serial
        self.frame = frame
        self.selected_var = selected_var
        self.name_var = name_var
        self.state_var = state_var
        self.changer_var = changer_var
        self.browser_var = browser_var
        self.proxy_var = proxy_var
        self.change_ip_var = change_ip_var


class EbayAutomationApp(tk.Tk):
    """Cửa sổ chính quản lý 20 điện thoại eBay + scrcpy + Mail/SĐT + SQLite DB."""

    def __init__(self):
        super().__init__()
        setup_bundled_environment()
        ensure_data_files_exist()
        self.app_dir = get_app_dir()
        self.config_file = self.app_dir / "config.json"
        self.db_file = self.app_dir / "aliexpress_automation.db"
        self.log_dir = self.app_dir / "logs"

        self.title(f"{APP_TITLE} - v{APP_VERSION}")
        self.geometry("1280x800")
        self.minsize(1040, 680)
        self._apply_window_icon()

        self.db = EbayDatabase(self.db_file)
        self.result_store = AccountResultStore(csv_path=ACCOUNTS_CSV_FILE, db_path=self.app_dir / "results" / "accounts.db")
        self.ui_queue: "queue.Queue[tuple]" = queue.Queue()
        self._orig_stdout = sys.stdout
        self._orig_stderr = sys.stderr
        self._stdout_redirector = _GuiStdoutRedirector(self.append_log, self._orig_stdout)
        sys.stdout = self._stdout_redirector  # type: ignore[assignment]
        sys.stderr = self._stdout_redirector  # type: ignore[assignment]
        self.stop_event = threading.Event()
        self.workers: List[threading.Thread] = []
        self.active_pool: Optional[MultiQueuePool] = None
        self.scrcpy_monitors: Dict[str, PersistentScrcpyWindow] = {}

        self.device_rows: Dict[str, DeviceRowUI] = {}
        self.saved_device_configs: Dict[str, Dict[str, Any]] = {}
        self.device_names: Dict[str, str] = {}
        self._cached_scrcpy_path: str = find_scrcpy_executable() or ""
        self._app_icon_photo = None
        self._pending_update: Optional[UpdateInfo] = None
        self._config_loaded: bool = False

        self._build_styles()
        self._build_ui()
        self._load_config()
        self._config_loaded = True
        self._cached_scrcpy_path = self.scrcpy_path_var.get().strip()
        set_gui_captcha_handler(self._handle_captcha_from_worker)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._process_ui_events)
        self.after(300, self.scan_devices)
        self.after(1500, self._check_update_in_background)

    def _apply_window_icon(self) -> None:
        ico, png = find_app_icon_paths()
        if ico and os.name == "nt":
            try:
                self.iconbitmap(default=str(ico))
            except Exception:
                pass
        if png:
            try:
                self._app_icon_photo = tk.PhotoImage(file=str(png))
                self.iconphoto(True, self._app_icon_photo)
            except Exception:
                pass

    def _build_styles(self) -> None:
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Treeview", rowheight=24, font=("Segoe UI", 9))
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))
        style.configure("TButton", padding=(8, 4), font=("Segoe UI", 9))
        style.configure("Small.TButton", padding=(5, 2), font=("Segoe UI", 8))

    def _build_ui(self) -> None:
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        self.tab_control = ttk.Frame(self.notebook, padding=6)
        self.tab_config = ttk.Frame(self.notebook, padding=6)
        self.tab_db = ttk.Frame(self.notebook, padding=6)

        self.notebook.add(self.tab_control, text="  1. Điều Khiển Thiết Bị (20 Máy)  ")
        self.notebook.add(self.tab_config, text="  2. Cấu Hình Kịch Bản & Hàng Đợi  ")
        self.notebook.add(self.tab_db, text="  3. Quản Lý 20 Acc & Database  ")

        self._build_control_tab()
        self._build_config_tab()
        self._build_db_tab()

    # ------------------------------------------------------------------ TAB 1
    def _build_control_tab(self) -> None:
        top = ttk.Frame(self.tab_control)
        top.pack(fill=tk.X, pady=(0, 6))

        ttk.Button(top, text="🔄 Quét Thiết Bị ADB", command=self.scan_devices).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(top, text="☑ Chọn Tất Cả", command=lambda: self._select_all_devices(True)).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(top, text="☐ Bỏ Chọn", command=lambda: self._select_all_devices(False)).pack(side=tk.LEFT, padx=(0, 8))

        self.show_device_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            top,
            text="📺 Show device (Bật scrcpy khi chạy)",
            variable=self.show_device_var,
            command=self._on_toggle_show_device,
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.scrcpy_path_var = tk.StringVar(value=find_scrcpy_executable() or "")
        ttk.Button(top, text="📂 Chọn scrcpy.exe", style="Small.TButton", command=self.browse_scrcpy_path).pack(
            side=tk.LEFT, padx=(0, 8)
        )

        self.dry_run_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="Chế độ Dry-Run (mô phỏng)", variable=self.dry_run_var).pack(side=tk.LEFT, padx=(0, 8))

        ttk.Label(top, text="Port OneChanger:").pack(side=tk.LEFT, padx=(4, 2))
        self.changer_port_var = tk.StringVar(value="60000")
        ttk.Entry(top, textvariable=self.changer_port_var, width=6).pack(side=tk.LEFT, padx=(0, 8))

        self.update_manifest_url_var = tk.StringVar(value=str(UPDATE_CONFIG.get("manifest_url") or ""))
        ttk.Button(top, text="💾 Lưu Cấu Hình", command=self.save_config).pack(side=tk.RIGHT)
        self.btn_update = ttk.Button(top, text="🔄 Cập nhật", command=self._on_click_update)
        self.btn_update.pack(side=tk.RIGHT, padx=(0, 6))

        # Banner thông báo khi có bản cập nhật mới (ẩn mặc định)
        self.update_banner = tk.Frame(self.tab_control, bg="#1e3a5f", padx=8, pady=4)
        self.update_banner_lbl = tk.Label(
            self.update_banner, text="", bg="#1e3a5f", fg="#fde047", font=("Segoe UI", 9, "bold")
        )
        self.update_banner_lbl.pack(side=tk.LEFT)
        ttk.Button(self.update_banner, text="⬇ Cập nhật ngay", command=self._on_click_update).pack(side=tk.RIGHT)

        # Bảng thiết bị
        tbl_box = ttk.LabelFrame(
            self.tab_control,
            text="Danh sách điện thoại & Cấu hình Proxy / Changer / Browser riêng từng máy",
            padding=6,
        )
        tbl_box.pack(fill=tk.BOTH, expand=True, pady=(0, 6))

        hdr = ttk.Frame(tbl_box)
        hdr.pack(fill=tk.X)
        self._configure_dev_grid(hdr)

        headers = [
            ("Chọn", tk.CENTER),
            ("Serial Thiết Bị", tk.W),
            ("Tên Máy / Acc", tk.W),
            ("Trạng Thái", tk.W),
            ("Changer", tk.CENTER),
            ("Browser", tk.CENTER),
            ("Proxy (host:port:user:pass)", tk.W),
            ("Change IP Link", tk.W),
            ("Công Cụ", tk.CENTER),
        ]
        for col_i, (text, anchor) in enumerate(headers):
            ttk.Label(hdr, text=text, anchor=anchor, font=("Segoe UI", 9, "bold")).grid(
                row=0, column=col_i, padx=4, sticky=tk.EW
            )
        ttk.Separator(tbl_box, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=4)

        canvas_wrap = ttk.Frame(tbl_box)
        canvas_wrap.pack(fill=tk.BOTH, expand=True)
        self.dev_canvas = tk.Canvas(canvas_wrap, height=220, highlightthickness=0)
        dev_vsb = ttk.Scrollbar(canvas_wrap, orient=tk.VERTICAL, command=self.dev_canvas.yview)
        self.dev_rows_inner = ttk.Frame(self.dev_canvas)
        self.dev_canvas_win = self.dev_canvas.create_window((0, 0), window=self.dev_rows_inner, anchor="nw")
        self.dev_canvas.configure(yscrollcommand=dev_vsb.set)
        self.dev_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        dev_vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self.dev_rows_inner.bind("<Configure>", lambda _e: self.dev_canvas.configure(scrollregion=self.dev_canvas.bbox("all")))
        self.dev_canvas.bind("<Configure>", lambda e: self.dev_canvas.itemconfigure(self.dev_canvas_win, width=e.width))

        # Thanh chạy Action
        act_bar = ttk.Frame(self.tab_control)
        act_bar.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(act_bar, text="Chế độ chạy:", font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=(0, 6))
        self.run_mode_var = tk.StringVar(value="AliExpress: View 2p + Reg Acc (Email trước)")
        self.cmb_run_mode = ttk.Combobox(
            act_bar,
            textvariable=self.run_mode_var,
            values=(
                "AliExpress: View 2p + Reg Acc (Email trước)",
                "AliExpress: Chỉ View 2p + Thích / Add Cart",
                "View theo danh sách Link + Add to Cart",
                "Chạy theo Lịch tự động (Scheduler)",
            ),
            state="readonly",
            width=40,
        )
        self.cmb_run_mode.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_start = ttk.Button(act_bar, text="▶ Bắt Đầu Chạy", command=self.start_workers)
        self.btn_start.pack(side=tk.LEFT, padx=(0, 6))

        self.btn_stop = ttk.Button(act_bar, text="■ Dừng Tất Cả", command=self.stop_workers, state=tk.DISABLED)
        self.btn_stop.pack(side=tk.LEFT, padx=(0, 10))

        ttk.Button(act_bar, text="📺 Mở scrcpy chọn", command=self.open_scrcpy_for_selected).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(act_bar, text="✖ Đóng tất cả scrcpy", command=self.close_all_scrcpy).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(act_bar, text="🔓 Mở khóa chọn", command=self.unlock_selected_devices).pack(side=tk.LEFT, padx=(0, 4))

        ttk.Button(act_bar, text="📂 Mở Thư Mục Log", command=self.open_log_folder).pack(side=tk.RIGHT)
        ttk.Button(act_bar, text="Xóa Log", command=self.clear_logs).pack(side=tk.RIGHT, padx=(0, 4))

        # Log Console
        log_box = ttk.LabelFrame(self.tab_control, text="Nhật ký hoạt động (Real-time Logs)", padding=6)
        log_box.pack(fill=tk.BOTH, expand=False)
        log_wrap = ttk.Frame(log_box)
        log_wrap.pack(fill=tk.BOTH, expand=True)
        self.log_text = tk.Text(
            log_wrap, height=11, font=("Consolas", 9), bg="#1e1e1e", fg="#d4d4d4", state=tk.DISABLED
        )
        log_vsb = ttk.Scrollbar(log_wrap, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_vsb.set)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_vsb.pack(side=tk.RIGHT, fill=tk.Y)

    def _configure_dev_grid(self, frame: ttk.Frame) -> None:
        specs = [
            (0, 44),   # Chọn
            (1, 130),  # Serial
            (1, 115),  # Tên
            (1, 120),  # Trạng thái
            (0, 100),  # Changer
            (0, 95),   # Browser
            (2, 180),  # Proxy
            (2, 160),  # Change IP Link
            (0, 160),  # Công cụ
        ]
        for idx, (w, m) in enumerate(specs):
            frame.columnconfigure(idx, weight=w, minsize=m)

    # ------------------------------------------------------------------ TAB 2
    def _build_config_tab(self) -> None:
        top = ttk.Frame(self.tab_config)
        top.pack(fill=tk.X, pady=(0, 6))

        # Khung 1: Cấu hình View 2 phút + Reg Acc AliExpress & Lịch chạy
        frm_org = ttk.LabelFrame(top, text="Cấu hình AliExpress (Firefox + View 2p + Reg Acc) & Lịch Tự Động", padding=8)
        frm_org.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 6))

        self.session_minutes_var = tk.IntVar(value=int(VIEW_BEFORE_REG_MINUTES))
        self.category_var = tk.StringVar(value=BROWSE_CATEGORIES[0] if BROWSE_CATEGORIES else "Women's Clothing")
        self.add_watchlist_var = tk.BooleanVar(value=True)
        self.typing_min_ms_var = tk.IntVar(value=80)
        self.typing_max_ms_var = tk.IntVar(value=240)
        self.use_change_ip_before_run_var = tk.BooleanVar(value=False)
        self.use_reset_changer_var = tk.BooleanVar(value=True)
        self.capmonster_enabled_var = tk.BooleanVar(value=bool(CAPMONSTER_CONFIG.get("enabled", True)))
        self.capmonster_key_var = tk.StringVar(value=str(CAPMONSTER_CONFIG.get("api_key", "") or ""))
        self.loop_reg_until_empty_var = tk.BooleanVar(value=True)
        self.default_password_var = tk.StringVar(value="")
        self.sched_start_hour_var = tk.IntVar(value=int(SCHEDULE.get("start_hour", 8)))
        self.sched_end_hour_var = tk.IntVar(value=int(SCHEDULE.get("end_hour", 22)))
        self.sched_sessions_var = tk.IntVar(value=int(SCHEDULE.get("sessions_per_day", 3)))

        r = 0
        ttk.Label(frm_org, text="Thời gian View (phút):").grid(row=r, column=0, sticky=tk.W, pady=2)
        ttk.Spinbox(frm_org, from_=1, to=240, textvariable=self.session_minutes_var, width=8).grid(row=r, column=1, sticky=tk.W, padx=6)
        ttk.Label(frm_org, text="Danh mục:").grid(row=r, column=2, sticky=tk.W, pady=2)
        ttk.Combobox(frm_org, textvariable=self.category_var, values=tuple(BROWSE_CATEGORIES), state="readonly", width=18).grid(row=r, column=3, sticky=tk.W, padx=6)

        r += 1
        ttk.Label(frm_org, text="Tốc độ gõ phím (ms):").grid(row=r, column=0, sticky=tk.W, pady=2)
        f_tp = ttk.Frame(frm_org)
        f_tp.grid(row=r, column=1, sticky=tk.W, padx=6)
        ttk.Spinbox(f_tp, from_=10, to=2000, textvariable=self.typing_min_ms_var, width=5).pack(side=tk.LEFT)
        ttk.Label(f_tp, text="~").pack(side=tk.LEFT, padx=2)
        ttk.Spinbox(f_tp, from_=20, to=3000, textvariable=self.typing_max_ms_var, width=5).pack(side=tk.LEFT)

        ttk.Checkbutton(frm_org, text="Thích / Add Cart khi View", variable=self.add_watchlist_var).grid(
            row=r, column=2, columnspan=2, sticky=tk.W
        )

        r += 1
        ttk.Label(frm_org, text="Pass Reg (trống=ngẫu nhiên):").grid(row=r, column=0, sticky=tk.W, pady=2)
        ttk.Entry(frm_org, textvariable=self.default_password_var, width=16).grid(row=r, column=1, sticky=tk.EW, padx=6)
        ttk.Checkbutton(frm_org, text="Lặp Reg tới khi hết Mail", variable=self.loop_reg_until_empty_var).grid(
            row=r, column=2, columnspan=2, sticky=tk.W
        )

        r += 1
        ttk.Label(frm_org, text="Lịch ngày (Giờ / Số phiên):").grid(row=r, column=0, sticky=tk.W, pady=2)
        f_sc = ttk.Frame(frm_org)
        f_sc.grid(row=r, column=1, columnspan=3, sticky=tk.W, padx=6)
        ttk.Spinbox(f_sc, from_=0, to=23, textvariable=self.sched_start_hour_var, width=4).pack(side=tk.LEFT)
        ttk.Label(f_sc, text="h -").pack(side=tk.LEFT, padx=2)
        ttk.Spinbox(f_sc, from_=1, to=24, textvariable=self.sched_end_hour_var, width=4).pack(side=tk.LEFT)
        ttk.Label(f_sc, text="h | Phiên/ngày:").pack(side=tk.LEFT, padx=4)
        ttk.Spinbox(f_sc, from_=1, to=24, textvariable=self.sched_sessions_var, width=4).pack(side=tk.LEFT)

        r += 1
        ttk.Checkbutton(
            frm_org,
            text="Reset Changer (OneChanger/MiChanger) & Clear Firefox trước mỗi máy",
            variable=self.use_reset_changer_var,
        ).grid(row=r, column=0, columnspan=4, sticky=tk.W, pady=(4, 0))

        r += 1
        ttk.Checkbutton(
            frm_org,
            text="Tự gọi Change IP Link (nếu có) trước khi chạy mỗi máy",
            variable=self.use_change_ip_before_run_var,
        ).grid(row=r, column=0, columnspan=4, sticky=tk.W, pady=(2, 0))

        r += 1
        f_cm = ttk.Frame(frm_org)
        f_cm.grid(row=r, column=0, columnspan=4, sticky=tk.W, pady=(4, 0))
        ttk.Checkbutton(
            f_cm,
            text="CapMonster API (lỗi -> bỏ qua máy):",
            variable=self.capmonster_enabled_var,
        ).pack(side=tk.LEFT)
        ttk.Entry(f_cm, textvariable=self.capmonster_key_var, width=26).pack(side=tk.LEFT, padx=(4, 4))
        ttk.Button(f_cm, text="💰 Check Balance", command=self._check_capmonster_balance).pack(side=tk.LEFT)

        # Khung 2: Cấu hình View Link + Add to Cart
        frm_lnk = ttk.LabelFrame(top, text="Cấu hình Chế độ View theo Link + Add to Cart (giống ViewEbay)", padding=8)
        frm_lnk.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.reset_browser_var = tk.BooleanVar(value=False)
        self.shuffle_links_var = tk.BooleanVar(value=True)
        self.loop_forever_var = tk.BooleanVar(value=False)
        self.image_swipes_var = tk.IntVar(value=3)
        self.scroll_steps_var = tk.IntVar(value=3)
        self.dwell_seconds_var = tk.IntVar(value=12)
        self.add_cart_rate_var = tk.IntVar(value=20)
        self.add_watchlist_rate_var = tk.IntVar(value=25)
        self.cart_labels_var = tk.StringVar(value="Add to cart, Add to basket, Thêm vào giỏ")

        r = 0
        ttk.Checkbutton(frm_lnk, text="Reset dữ liệu trình duyệt trước/mỗi vòng", variable=self.reset_browser_var).grid(row=r, column=0, columnspan=2, sticky=tk.W)
        ttk.Checkbutton(frm_lnk, text="Xáo trộn thứ tự link", variable=self.shuffle_links_var).grid(row=r, column=2, sticky=tk.W)
        ttk.Checkbutton(frm_lnk, text="Lặp tới khi bấm Dừng", variable=self.loop_forever_var).grid(row=r, column=3, sticky=tk.W)

        r += 1
        ttk.Label(frm_lnk, text="Vuốt ảnh:").grid(row=r, column=0, sticky=tk.W, pady=2)
        ttk.Spinbox(frm_lnk, from_=0, to=20, textvariable=self.image_swipes_var, width=6).grid(row=r, column=1, sticky=tk.W)
        ttk.Label(frm_lnk, text="Cuộn xem:").grid(row=r, column=2, sticky=tk.W)
        ttk.Spinbox(frm_lnk, from_=0, to=20, textvariable=self.scroll_steps_var, width=6).grid(row=r, column=3, sticky=tk.W)

        r += 1
        ttk.Label(frm_lnk, text="Dừng xem SP (s):").grid(row=r, column=0, sticky=tk.W, pady=2)
        ttk.Spinbox(frm_lnk, from_=1, to=300, textvariable=self.dwell_seconds_var, width=6).grid(row=r, column=1, sticky=tk.W)
        ttk.Label(frm_lnk, text="Tỉ lệ Add Cart (%):").grid(row=r, column=2, sticky=tk.W)
        ttk.Spinbox(frm_lnk, from_=0, to=100, textvariable=self.add_cart_rate_var, width=6).grid(row=r, column=3, sticky=tk.W)

        r += 1
        ttk.Label(frm_lnk, text="Tỉ lệ Watchlist (%):").grid(row=r, column=0, sticky=tk.W, pady=2)
        ttk.Spinbox(frm_lnk, from_=0, to=100, textvariable=self.add_watchlist_rate_var, width=6).grid(row=r, column=1, sticky=tk.W)
        ttk.Label(frm_lnk, text="Nhãn nút Cart:").grid(row=r, column=2, sticky=tk.W)
        ttk.Entry(frm_lnk, textvariable=self.cart_labels_var, width=24).grid(row=r, column=3, sticky=tk.EW)

        # Hàng đợi 4 danh sách (2x2)
        q_grid = ttk.Frame(self.tab_config)
        q_grid.pack(fill=tk.BOTH, expand=True)
        q_grid.rowconfigure(0, weight=1)
        q_grid.rowconfigure(1, weight=1)
        q_grid.columnconfigure(0, weight=1)
        q_grid.columnconfigure(1, weight=1)

        get_pool = lambda: self.active_pool
        self.q_keywords = QueueBoxWidget(
            q_grid, "keywords", "Từ khóa tìm kiếm AliExpress", self.append_log, self._write_config_quietly, get_pool, SEARCH_KEYWORDS
        )
        self.q_links = QueueBoxWidget(
            q_grid, "links", "Danh sách Link sản phẩm (View Link)", self.append_log, self._write_config_quietly, get_pool
        )
        self.q_emails = QueueBoxWidget(
            q_grid,
            "emails",
            "Kho Mail DongvanFB (email|pass|refresh_token|client_id)",
            self.append_log,
            self._write_config_quietly,
            get_pool,
            line_normalizer=normalize_mail_line,
        )
        self.q_phones = QueueBoxWidget(
            q_grid, "phones", "Kho Phone SMS222 dự phòng (sdt|https://sms222.us?token=...)", self.append_log, self._write_config_quietly, get_pool
        )

        self.q_keywords.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=(0, 6))
        self.q_links.grid(row=0, column=1, sticky="nsew", pady=(0, 6))
        self.q_emails.grid(row=1, column=0, sticky="nsew", padx=(0, 6))
        self.q_phones.grid(row=1, column=1, sticky="nsew")

    # ------------------------------------------------------------------ TAB 3
    def _build_db_tab(self) -> None:
        self.db_sub_nb = ttk.Notebook(self.tab_db)
        self.db_sub_nb.pack(fill=tk.BOTH, expand=True)

        self.acc_panel = DbTablePanel(
            self.db_sub_nb,
            title="Hồ Sơ 20 Acc eBay",
            store=self.db.accounts,
            status_col="account_status",
            status_choices=("active", "warmup", "new", "checkpoint", "suspended"),
            col_widths={
                "serial": 120,
                "device_name": 100,
                "ebay_username": 110,
                "email": 260,
                "phone": 200,
                "password": 100,
                "changer_tool": 90,
                "browser_package": 110,
                "proxy": 150,
                "change_ip_link": 140,
                "account_status": 95,
                "total_sessions": 75,
                "last_run_at": 135,
                "notes": 150,
                "updated_at": 135,
            },
            on_log=self.append_log,
            extra_buttons=[
                ("🔄 Đồng bộ từ Danh sách Máy", self.sync_devices_to_accounts_db),
                ("📥 Nhập Acc (.txt)", self.import_accounts_from_txt),
            ],
        )

        self.hist_panel = DbTablePanel(
            self.db_sub_nb,
            title="Lịch Sử Phiên Chạy",
            store=self.db.history,
            status_col="status",
            status_choices=("success", "fail", "captcha", "stopped"),
            col_widths={
                "serial": 120,
                "device_name": 100,
                "mode": 110,
                "email": 240,
                "phone": 190,
                "keyword_or_link": 180,
                "products_viewed": 80,
                "watchlist_added": 75,
                "cart_added": 75,
                "captcha_hit": 70,
                "public_ip": 115,
                "country": 100,
                "status": 85,
                "notes": 160,
                "created_at": 135,
            },
            on_log=self.append_log,
            extra_buttons=[
                ("🔁 Đẩy mục Fail vào Hàng đợi", self.push_failed_history_to_queues),
            ],
        )

        self.reg_panel = DbTablePanel(
            self.db_sub_nb,
            title="Tài Khoản AliExpress Đã Reg",
            store=self.db.registrations,
            status_col="status",
            status_choices=("success", "fail"),
            col_widths={
                "sdt": 220,
                "email": 300,
                "password": 120,
                "link": 210,
                "isMailAdded": 90,
                "accountCreated": 100,
                "status": 80,
                "created_at": 140,
            },
            on_log=self.append_log,
        )

        self.db_sub_nb.add(self.reg_panel, text="  🔐 Acc AliExpress Đã Reg  ")
        self.db_sub_nb.add(self.acc_panel, text="  👤 Hồ Sơ Máy & Acc  ")
        self.db_sub_nb.add(self.hist_panel, text="  📜 Lịch Sử Phiên Chạy  ")

    # ------------------------------------------------------------------ DEVICES & SCRCPY
    def _select_all_devices(self, selected: bool) -> None:
        for row in self.device_rows.values():
            row.selected_var.set(selected)

    def _sync_rows_to_memory(self) -> None:
        for serial, row in self.device_rows.items():
            name = row.name_var.get().strip()
            if name:
                self.device_names[serial] = name
            else:
                self.device_names.pop(serial, None)
            self.saved_device_configs[serial] = {
                "device_name": name,
                "changer_tool": row.changer_var.get().strip() or "OneChanger",
                "browser_package": normalize_browser_package(row.browser_var.get()),
                "proxy": row.proxy_var.get().strip(),
                "change_ip_link": row.change_ip_var.get().strip(),
            }

    def _add_or_update_device_row(self, serial: str, initial_state: str = "Sẵn sàng") -> None:
        if serial in self.device_rows:
            self.device_rows[serial].state_var.set(initial_state)
            return

        saved = self.saved_device_configs.get(serial, {})
        custom_name = saved.get("device_name") or self.device_names.get(serial, "")
        changer_default = saved.get("changer_tool") or "OneChanger"
        browser_default = format_browser_for_ui(saved.get("browser_package") or "Firefox")
        proxy_default = saved.get("proxy", "")
        cip_default = saved.get("change_ip_link", "")

        row_frm = ttk.Frame(self.dev_rows_inner)
        row_frm.pack(fill=tk.X, pady=2)
        self._configure_dev_grid(row_frm)

        sel_var = tk.BooleanVar(value=True)
        name_var = tk.StringVar(value=custom_name)
        state_var = tk.StringVar(value=initial_state)
        changer_var = tk.StringVar(value=changer_default)
        browser_var = tk.StringVar(value=browser_default)
        proxy_var = tk.StringVar(value=proxy_default)
        cip_var = tk.StringVar(value=cip_default)

        ttk.Checkbutton(row_frm, variable=sel_var).grid(row=0, column=0, padx=4)
        ttk.Label(row_frm, text=serial, font=("Consolas", 9)).grid(row=0, column=1, padx=4, sticky=tk.W)

        ent_name = ttk.Entry(row_frm, textvariable=name_var, width=14)
        ent_name.grid(row=0, column=2, padx=4, sticky=tk.EW)
        ent_name.bind("<FocusOut>", lambda _e, s=serial: self._on_device_name_edited(s))
        ent_name.bind("<Return>", lambda _e, s=serial: self._on_device_name_edited(s))

        ttk.Label(row_frm, textvariable=state_var).grid(row=0, column=3, padx=4, sticky=tk.W)

        cmb_chg = ttk.Combobox(row_frm, textvariable=changer_var, values=("OneChanger", "MiChanger", "none"), state="readonly", width=11)
        cmb_chg.grid(row=0, column=4, padx=4)
        cmb_chg.bind("<<ComboboxSelected>>", lambda _e: self._write_config_quietly())

        cmb_brw = ttk.Combobox(
            row_frm, textvariable=browser_var, values=tuple(BROWSER_UI_LABELS.values()), state="readonly", width=10
        )
        cmb_brw.grid(row=0, column=5, padx=4)
        cmb_brw.bind("<<ComboboxSelected>>", lambda _e: self._write_config_quietly())

        ent_px = ttk.Entry(row_frm, textvariable=proxy_var, width=20)
        ent_px.grid(row=0, column=6, padx=4, sticky=tk.EW)
        ent_px.bind("<FocusOut>", lambda _e: self._write_config_quietly())

        ent_cip = ttk.Entry(row_frm, textvariable=cip_var, width=18)
        ent_cip.grid(row=0, column=7, padx=4, sticky=tk.EW)
        ent_cip.bind("<FocusOut>", lambda _e: self._write_config_quietly())

        tools_frm = ttk.Frame(row_frm)
        tools_frm.grid(row=0, column=8, padx=4)
        ttk.Button(tools_frm, text="📺", style="Small.TButton", width=3, command=lambda s=serial: self.launch_scrcpy_for_device(s)).pack(side=tk.LEFT, padx=1)
        ttk.Button(tools_frm, text="🌐", style="Small.TButton", width=3, command=lambda s=serial: self.check_ip_for_device(s)).pack(side=tk.LEFT, padx=1)
        ttk.Button(tools_frm, text="🔍", style="Small.TButton", width=3, command=lambda s=serial: self.inspect_ui_for_device(s)).pack(side=tk.LEFT, padx=1)

        self.device_rows[serial] = DeviceRowUI(
            serial=serial,
            frame=row_frm,
            selected_var=sel_var,
            name_var=name_var,
            state_var=state_var,
            changer_var=changer_var,
            browser_var=browser_var,
            proxy_var=proxy_var,
            change_ip_var=cip_var,
        )

    def _on_device_name_edited(self, serial: str) -> None:
        row = self.device_rows.get(serial)
        if not row:
            return
        new_name = row.name_var.get().strip()
        if new_name:
            self.device_names[serial] = new_name
        else:
            self.device_names.pop(serial, None)
        mon = self.scrcpy_monitors.get(serial)
        if mon and not mon.is_closed:
            mon.set_device_name(new_name)
        self._write_config_quietly()

    def scan_devices(self) -> None:
        self._sync_rows_to_memory()
        for row in self.device_rows.values():
            row.frame.destroy()
        self.device_rows.clear()

        devices = list_adb_devices_fast()
        if not devices:
            self.append_log("[Hệ thống] Không tìm thấy thiết bị ADB nào ở trạng thái 'device'. Kiểm tra cáp USB / USB Debugging.")
            return
        for dev in devices:
            self._add_or_update_device_row(dev, "Sẵn sàng")
        self.append_log(f"[Hệ thống] Đã tìm thấy {len(devices)} thiết bị ADB: {', '.join(devices)}")

    def browse_scrcpy_path(self) -> None:
        p = filedialog.askopenfilename(
            parent=self,
            title="Chọn tệp scrcpy.exe",
            filetypes=[("scrcpy.exe", "scrcpy.exe"), ("Executable", "*.exe"), ("All Files", "*.*")],
        )
        if p:
            self.scrcpy_path_var.set(p)
            self._cached_scrcpy_path = p.strip()
            self._write_config_quietly()
            self.append_log(f"[scrcpy] Đã lưu đường dẫn: {p}")

    def launch_scrcpy_for_device(self, serial: str, slot_index: Optional[int] = None) -> None:
        mon = self.scrcpy_monitors.get(serial)
        if mon and not mon.is_closed:
            mon.set_device_name(self.device_names.get(serial, ""))
            mon.focus_window()
            return
        idx = slot_index if slot_index is not None else len(self.scrcpy_monitors)
        self.scrcpy_monitors[serial] = PersistentScrcpyWindow(
            master=self,
            serial=serial,
            slot_index=idx,
            scrcpy_path_getter=lambda: find_scrcpy_executable(self._cached_scrcpy_path) or "",
            scrcpy_settings_getter=lambda: (800, 30, False),
            on_log=self.append_log,
            on_closed=lambda s: self.scrcpy_monitors.pop(s, None),
            device_name=self.device_names.get(serial, ""),
        )

    def open_scrcpy_for_selected(self) -> None:
        selected = [s for s, r in self.device_rows.items() if r.selected_var.get()]
        if not selected:
            messagebox.showinfo("scrcpy", "Hãy tích chọn ít nhất 1 thiết bị.", parent=self)
            return
        for idx, serial in enumerate(selected):
            self.launch_scrcpy_for_device(serial, slot_index=idx)

    def close_all_scrcpy(self) -> None:
        items = list(self.scrcpy_monitors.items())
        for _, mon in items:
            if not mon.is_closed:
                mon.close()
        self.scrcpy_monitors.clear()
        self.append_log(f"[Hệ thống] Đã đóng {len(items)} cửa sổ scrcpy.")

    def _on_toggle_show_device(self) -> None:
        if self.show_device_var.get() and any(t.is_alive() for t in self.workers):
            self.open_scrcpy_for_selected()

    def unlock_selected_devices(self) -> None:
        selected = [s for s, r in self.device_rows.items() if r.selected_var.get()]
        if not selected:
            messagebox.showinfo("Mở khóa", "Hãy tích chọn ít nhất 1 thiết bị.", parent=self)
            return
        self.append_log(f"[Hệ thống] Đang mở khóa màn hình cho {len(selected)} thiết bị...")
        for s in selected:
            threading.Thread(
                target=lambda dev=s: self.append_log(
                    f"[{dev}] {'Đã đánh thức & mở khóa màn hình.' if unlock_device_screen(dev) else 'Đã bật sáng màn hình (kiểm tra PIN nếu có).'}"
                ),
                daemon=True,
            ).start()

    def check_ip_for_device(self, serial: str) -> None:
        self.append_log(f"[{serial}] Đang kiểm tra IP Public & Quốc gia...")

        def _job():
            geo = get_device_public_ip_location(serial)
            ip = geo.get("public_ip") or "(không lấy được IP)"
            loc = geo.get("location") or "(chưa rõ quốc gia)"
            self.append_log(f"[{serial}] IP Public: {ip} | Quốc gia: {loc}")

        threading.Thread(target=_job, daemon=True).start()

    def inspect_ui_for_device(self, serial: str) -> None:
        self.append_log(f"[{serial}] Đang soi cấu trúc UI (Dump XML)...")

        def _job():
            try:
                xml_path, items = inspect_device_ui(serial)
                self.append_log(f"[{serial}] Đã lưu XML tại: {xml_path} ({len(items)} phần tử tương tác)")
                for line in items[:25]:
                    self.append_log(f"    • {line}")
            except Exception as exc:
                self.append_log(f"[{serial}] Lỗi soi UI: {exc}")

        threading.Thread(target=_job, daemon=True).start()

    # ------------------------------------------------------------------ DB ACTIONS
    def sync_devices_to_accounts_db(self) -> None:
        self._sync_rows_to_memory()
        if not self.device_rows:
            messagebox.showinfo("Đồng bộ", "Chưa có thiết bị nào trên Tab 1. Hãy bấm 'Quét Thiết Bị ADB' trước.", parent=self)
            return
        cnt = 0
        for serial, row in self.device_rows.items():
            self.db.upsert_account_for_device(
                serial,
                device_name=row.name_var.get().strip(),
                changer_tool=row.changer_var.get().strip() or "MiChanger",
                browser_package=normalize_browser_package(row.browser_var.get()),
                proxy=row.proxy_var.get().strip(),
                change_ip_link=row.change_ip_var.get().strip(),
            )
            cnt += 1
        self.acc_panel.refresh_view()
        self.append_log(f"[Database] Đã đồng bộ {cnt} thiết bị vào bảng Hồ Sơ 20 Acc eBay.")

    def import_accounts_from_txt(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="Chọn file .txt danh sách Acc (mỗi dòng: email|password|phone|ebay_user hoặc serial|email|password|phone)",
            filetypes=[("Text/CSV", "*.txt *.csv"), ("All Files", "*.*")],
        )
        if not path:
            return
        lines = [ln.strip() for ln in Path(path).read_text(encoding="utf-8-sig", errors="replace").splitlines() if ln.strip()]
        if not lines:
            return
        serials = list(self.device_rows.keys())
        imported = 0
        for idx, line in enumerate(lines):
            parts = [p.strip() for p in line.split("|")]
            if len(parts) >= 4 and parts[0] in serials:
                serial, email, pwd, phone = parts[0], parts[1], parts[2], parts[3]
                user = parts[4] if len(parts) > 4 else ""
            else:
                serial = serials[idx] if idx < len(serials) else f"acc_{idx + 1:02d}"
                email = parts[0] if len(parts) > 0 else ""
                pwd = parts[1] if len(parts) > 1 else ""
                phone = parts[2] if len(parts) > 2 else ""
                user = parts[3] if len(parts) > 3 else ""
            self.db.upsert_account_for_device(
                serial,
                email=email,
                password=pwd,
                phone=phone,
                ebay_username=user,
                account_status="warmup",
            )
            imported += 1
        self.acc_panel.refresh_view()
        self.append_log(f"[Database] Đã nhập {imported} tài khoản eBay từ {Path(path).name}.")

    def push_failed_history_to_queues(self) -> None:
        failed = self.db.fetch_failed_history_items()
        if not failed:
            messagebox.showinfo("Thông báo", "Không có bản ghi 'fail' nào trong Lịch sử.", parent=self)
            return
        kws, lnks, ems, phs = [], [], [], []
        for item in failed:
            kl = item.get("keyword_or_link", "").strip()
            if kl.startswith("http"):
                lnks.append(kl)
            elif kl:
                kws.extend([x.strip() for x in kl.split(",") if x.strip()])
            if item.get("email", "").strip():
                ems.append(item["email"].strip())
            if item.get("phone", "").strip():
                phs.append(item["phone"].strip())
        if kws:
            self.q_keywords._apply_incoming("\n".join(kws), append=True, source_label="Lịch sử Fail")
        if lnks:
            self.q_links._apply_incoming("\n".join(lnks), append=True, source_label="Lịch sử Fail")
        if ems:
            self.q_emails._apply_incoming("\n".join(ems), append=True, source_label="Lịch sử Fail")
        if phs:
            self.q_phones._apply_incoming("\n".join(phs), append=True, source_label="Lịch sử Fail")
        self.append_log(f"[Re-run Fail] Đã đẩy dữ liệu từ {len(failed)} bản ghi fail quay lại Hàng đợi Tab 2.")

    # ------------------------------------------------------------------ RUN WORKERS
    def _sync_capmonster_config(self) -> None:
        CAPMONSTER_CONFIG["enabled"] = bool(self.capmonster_enabled_var.get())
        CAPMONSTER_CONFIG["api_key"] = str(self.capmonster_key_var.get() or "").strip()

    def _check_capmonster_balance(self) -> None:
        key = str(self.capmonster_key_var.get() or "").strip()
        if not key:
            messagebox.showwarning("CapMonster", "Vui lòng nhập CapMonster API Key trước.", parent=self)
            return
        self._sync_capmonster_config()
        self.append_log("[CapMonster] Đang kiểm tra số dư tài khoản...")

        def worker():
            try:
                bal = CapMonsterClient(key).get_balance()
                self.ui_queue.put(("log", f"[CapMonster] Kết nối OK! Số dư hiện tại: ${bal:.4f}"))
            except Exception as exc:
                self.ui_queue.put(("log", f"[CapMonster] Kiểm tra thất bại: {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _collect_run_config(self) -> Dict[str, Any]:
        self._sync_capmonster_config()
        """Đọc toàn bộ biến cấu hình UI sang dict Python thuần trên Main Thread."""
        return {
            "dry_run": bool(self.dry_run_var.get()),
            "session_minutes": max(1, int(self.session_minutes_var.get())),
            "category": str(self.category_var.get()),
            "add_watchlist": bool(self.add_watchlist_var.get()),
            "typing_delay_min_ms": max(0, int(self.typing_min_ms_var.get())),
            "typing_delay_max_ms": max(0, int(self.typing_max_ms_var.get())),
            "use_change_ip_before_run": bool(self.use_change_ip_before_run_var.get()),
            "use_reset_changer": bool(self.use_reset_changer_var.get()),
            "capmonster_enabled": bool(self.capmonster_enabled_var.get()),
            "capmonster_api_key": str(self.capmonster_key_var.get() or "").strip(),
            "loop_reg_until_empty": bool(self.loop_reg_until_empty_var.get()),
            "default_password": str(self.default_password_var.get() or "").strip(),
            "sched_start_hour": int(self.sched_start_hour_var.get()),
            "sched_end_hour": int(self.sched_end_hour_var.get()),
            "sched_sessions_per_day": int(self.sched_sessions_var.get()),
            "reset_browser": bool(self.reset_browser_var.get()),
            "shuffle_links": bool(self.shuffle_links_var.get()),
            "loop_forever": bool(self.loop_forever_var.get()),
            "image_swipes": int(self.image_swipes_var.get()),
            "scroll_steps": int(self.scroll_steps_var.get()),
            "dwell_seconds": int(self.dwell_seconds_var.get()),
            "add_cart_rate": int(self.add_cart_rate_var.get()),
            "add_watchlist_rate": int(self.add_watchlist_rate_var.get()),
            "cart_labels": [x.strip() for x in self.cart_labels_var.get().split(",") if x.strip()],
        }

    def start_workers(self) -> None:
        if any(t.is_alive() for t in self.workers):
            return
        self._sync_rows_to_memory()
        selected_serials = [s for s, r in self.device_rows.items() if r.selected_var.get()]
        if not selected_serials:
            messagebox.showwarning("Chưa chọn thiết bị", "Vui lòng quét thiết bị ADB và tích chọn ít nhất 1 máy.", parent=self)
            return

        keywords = self.q_keywords.sanitize(log_changes=False)
        links = self.q_links.sanitize(log_changes=False)
        emails = self.q_emails.sanitize(log_changes=False)
        phones = self.q_phones.sanitize(log_changes=False)

        mode_label = self.run_mode_var.get()
        if "Link" in mode_label:
            mode = "view_links"
            if not links:
                messagebox.showwarning("Thiếu Link", "Chế độ View Link cần ít nhất 1 đường link trong 'Danh sách Link sản phẩm' (Tab 2).", parent=self)
                return
        elif "Lịch" in mode_label:
            mode = "scheduler"
        elif "Reg Acc" in mode_label:
            mode = "ali_view_reg"
            if not any(parse_mail_line(x) for x in emails) and not self.dry_run_var.get():
                messagebox.showwarning(
                    "Thiếu Kho Mail",
                    "Chế độ Reg Acc cần ít nhất 1 dòng Mail hợp lệ (email|pass|refresh_token|client_id) trong Tab 2.",
                    parent=self,
                )
                return
        else:
            mode = "ali_view_only"
            if not keywords:
                keywords = list(SEARCH_KEYWORDS)

        self._write_config_quietly()
        run_cfg = self._collect_run_config()
        self.stop_event.clear()
        self.active_pool = MultiQueuePool(
            queues={"keywords": keywords, "links": links, "emails": emails, "phones": phones},
            on_pool_changed=lambda snap: self.ui_queue.put(("pool_sync", snap)),
        )

        if self.show_device_var.get():
            for idx, s in enumerate(selected_serials):
                self.launch_scrcpy_for_device(s, slot_index=idx)

        self.btn_start.configure(state=tk.DISABLED)
        self.btn_stop.configure(state=tk.NORMAL)
        self.append_log(f"=== BẮT ĐẦU CHẠY [{mode}] TRÊN {len(selected_serials)} THIẾT BỊ ===")

        self.workers = []

        if mode == "scheduler":
            t = threading.Thread(
                target=self._run_scheduler_loop,
                args=(selected_serials, run_cfg),
                daemon=True,
                name="SchedulerMaster",
            )
            t.start()
            self.workers.append(t)
        else:
            for serial in selected_serials:
                t = threading.Thread(
                    target=self._run_single_device_worker,
                    args=(serial, mode, run_cfg),
                    daemon=True,
                    name=f"Worker-{serial}",
                )
                t.start()
                self.workers.append(t)

    def _run_scheduler_loop(self, selected_serials: List[str], run_cfg: Dict[str, Any]) -> None:
        settings = {
            "start_hour": run_cfg["sched_start_hour"],
            "end_hour": run_cfg["sched_end_hour"],
            "sessions_per_day": run_cfg["sched_sessions_per_day"],
            "session_minutes": run_cfg["session_minutes"],
            "prompt_timeout_seconds": 60,
        }
        self.append_log(
            f"[Scheduler] Đang chờ lịch chạy {settings['sessions_per_day']} phiên/ngày "
            f"({settings['start_hour']}h - {settings['end_hour']}h)..."
        )

        def _trigger_batch(_timeout_left: float) -> str:
            if self.stop_event.is_set():
                return "stopped"
            threads = []
            for s in selected_serials:
                if self.stop_event.is_set():
                    break
                th = threading.Thread(target=self._run_single_device_worker, args=(s, "organic_keyword", run_cfg), daemon=True)
                th.start()
                threads.append(th)
            for th in threads:
                th.join()
            return "completed"

        try:
            run_scheduler(settings, _trigger_batch, path=self.app_dir / "schedule_state.json")
        except Exception as exc:
            self.append_log(f"[Scheduler] Dừng/Lỗi: {exc}")

    def _run_single_device_worker(self, serial: str, mode: str, run_cfg: Dict[str, Any]) -> None:
        dry_run = bool(run_cfg.get("dry_run", False))
        cfg = self.saved_device_configs.get(serial, {})
        dev_name = cfg.get("device_name") or serial
        browser_pkg = normalize_browser_package(cfg.get("browser_package") or "Firefox")
        change_ip_link = (cfg.get("change_ip_link") or "").strip()

        # Lấy thông tin acc gắn với máy (hoặc rút từ hàng đợi Email/SĐT nếu chưa có)
        acc = self.db.get_account_by_serial(serial) or {}
        email = acc.get("email", "")
        phone = acc.get("phone", "")
        if not email and self.active_pool is not None and mode not in ("ali_view_reg", "ali_view_only"):
            email = self.active_pool.acquire("emails") or ""
        if not phone and self.active_pool is not None and mode not in ("ali_view_reg", "ali_view_only"):
            phone = self.active_pool.acquire("phones") or ""

        self.notify_status(serial, "Đang khởi tạo")
        if run_cfg.get("use_change_ip_before_run") and change_ip_link and mode not in ("ali_view_reg", "ali_view_only"):
            self.append_log(f"[{dev_name}] Đang gọi Change IP Link...")
            ok_ip, msg_ip = trigger_change_ip_link(change_ip_link)
            self.append_log(f"[{dev_name}] Change IP: {'OK' if ok_ip else 'Lỗi'} ({msg_ip})")
            time.sleep(2.0)

        geo = {"public_ip": "", "country": ""} if dry_run else get_device_public_ip_location(serial)
        pub_ip = geo.get("public_ip", "")
        country = geo.get("location") or geo.get("country") or ""
        if pub_ip:
            self.append_log(f"[{dev_name}] Mạng hiện tại: {pub_ip} ({country})")

        if dry_run:
            self.notify_status(serial, "Dry-Run...")
            time.sleep(random.uniform(0.3, 0.8))
            self.db.log_session(
                serial=serial,
                device_name=dev_name,
                mode=mode,
                email=email,
                phone=phone,
                keyword_or_link="(Dry-Run)",
                products_viewed=3,
                public_ip=pub_ip,
                country=country,
                status="success",
                notes="Chạy thử Dry-Run",
            )
            self.db.bump_account_session(serial)
            self.ui_queue.put(("db_refresh", None))
            self.notify_status(serial, "Hoàn thành (Dry-Run)")
            return

        stop_tok = stop_signal.set(self.stop_event)
        try:
            self.notify_status(serial, "Đang chạy")
            device = U2DeviceWrapper(
                serial,
                browser=browser_pkg,
                prefer_u2=True,
                on_log=self.append_log,
                typing_delay_min_ms=run_cfg["typing_delay_min_ms"],
                typing_delay_max_ms=run_cfg["typing_delay_max_ms"],
            )
            duration_sec = max(60, run_cfg["session_minutes"] * 60)

            if mode == "view_links":
                links = self.active_pool.get_list("links") if self.active_pool else []
                stats = run_view_links_session(
                    device,
                    links,
                    duration_seconds=duration_sec,
                    reset_browser=run_cfg["reset_browser"],
                    shuffle_links=run_cfg["shuffle_links"],
                    image_swipes=run_cfg["image_swipes"],
                    scroll_steps=run_cfg["scroll_steps"],
                    dwell_seconds=run_cfg["dwell_seconds"],
                    add_cart_rate=run_cfg["add_cart_rate"],
                    add_watchlist_rate=run_cfg["add_watchlist_rate"],
                    cart_button_labels=run_cfg["cart_labels"],
                    loop_forever=run_cfg["loop_forever"],
                    stop_event=self.stop_event,
                    log_fn=self.append_log,
                )
                self.db.log_session(
                    serial=serial,
                    device_name=dev_name,
                    mode=mode,
                    email=email,
                    phone=phone,
                    keyword_or_link=links[0] if links else "",
                    products_viewed=stats.get("viewed", 0),
                    watchlist_added=stats.get("watchlist_added", 0),
                    cart_added=stats.get("cart_added", 0),
                    captcha_hit=bool(stats.get("captcha_hit", False)),
                    public_ip=pub_ip,
                    country=country,
                    status=stats.get("status", "success"),
                    notes=stats.get("notes", ""),
                )
                final_state = "Hoàn thành" if stats.get("status") == "success" else stats.get("status", "Xong")
            else:
                do_reg = mode == "ali_view_reg"
                loop_reg = bool(run_cfg.get("loop_reg_until_empty", True)) and do_reg
                mail_adapter = _QueuePoolAdapter(self.active_pool, "emails", parse_mail_line) if (do_reg and self.active_pool) else None
                phone_adapter = _QueuePoolAdapter(self.active_pool, "phones", parse_phone_line) if (do_reg and self.active_pool) else None
                reset_spec = DeviceResetSpec(
                    serial=serial,
                    changer_tool=str(cfg.get("changer_tool") or RESET_CONFIG["changer_tool"]),
                    sock=str(cfg.get("proxy") or "").strip(),
                    change_ip_link=change_ip_link,
                )
                changer_base_url = self._get_changer_base_url()
                round_idx = 0
                ok = True
                while not self.stop_event.is_set():
                    if do_reg and mail_adapter is not None and mail_adapter.remaining() == 0:
                        self.append_log(f"[{dev_name}] Đã hết kho Mail -> Dừng vòng lặp.")
                        break
                    round_idx += 1
                    self.notify_status(serial, f"Lượt {round_idx}: View & {'Reg' if do_reg else 'Thích/Cart'}")
                    kw_pool = self.active_pool.get_list("keywords") if self.active_pool else []
                    links_pool = self.active_pool.get_list("links") if self.active_pool else []
                    chosen_kws = random.sample(kw_pool, min(2, len(kw_pool))) if kw_pool else list(SEARCH_KEYWORDS[:2])
                    reg_rec: Dict[str, Any] = {}
                    ok = run_device_session(
                        device,
                        keyword=chosen_kws,
                        duration_seconds=duration_sec,
                        add_watchlist=run_cfg["add_watchlist"],
                        category=run_cfg["category"],
                        links=links_pool,
                        shuffle_links=run_cfg["shuffle_links"],
                        image_swipes=run_cfg["image_swipes"],
                        scroll_steps=run_cfg["scroll_steps"],
                        dwell_seconds=run_cfg["dwell_seconds"],
                        mail_pool=mail_adapter,
                        phone_pool=phone_adapter,
                        result_store=self.result_store,
                        reset_spec=reset_spec,
                        changer_base_url=changer_base_url,
                        do_reset=bool(run_cfg.get("use_reset_changer", True)),
                        do_reg=do_reg,
                        password=str(run_cfg.get("default_password") or ""),
                        reg_record_out=reg_rec,
                        log_fn=self.append_log,
                    )
                    if do_reg and reg_rec:
                        self.db.log_registration(
                            sdt=reg_rec.get("sdt", ""),
                            email=reg_rec.get("email", ""),
                            password=reg_rec.get("password", ""),
                            link=reg_rec.get("link", ""),
                            is_mail_added=bool(reg_rec.get("is_mail_added", False)),
                            account_created=bool(reg_rec.get("account_created", False)),
                            status=reg_rec.get("status", "fail"),
                        )
                        if reg_rec.get("status") == "success":
                            self.db.upsert_account_for_device(
                                serial,
                                device_name=dev_name,
                                email=reg_rec.get("email", ""),
                                phone=reg_rec.get("sdt", ""),
                                password=reg_rec.get("password", ""),
                                changer_tool=reset_spec.changer_tool,
                                browser_package=browser_pkg,
                                proxy=reset_spec.sock,
                                change_ip_link=reset_spec.change_ip_link,
                                account_status="active",
                            )
                    self.db.log_session(
                        serial=serial,
                        device_name=dev_name,
                        mode=mode,
                        email=reg_rec.get("email", email) if reg_rec else email,
                        phone=reg_rec.get("sdt", phone) if reg_rec else phone,
                        keyword_or_link=", ".join(chosen_kws),
                        products_viewed=0,
                        watchlist_added=1 if (ok and run_cfg["add_watchlist"]) else 0,
                        public_ip=pub_ip,
                        country=country,
                        status="success" if ok else "fail",
                        notes=reg_rec.get("note", f"Lượt {round_idx}") if reg_rec else f"Danh mục: {run_cfg['category']}",
                    )
                    self.ui_queue.put(("db_refresh", None))
                    if not loop_reg:
                        break
                final_state = "Hoàn thành" if ok else "Có lỗi"

            self.db.bump_account_session(serial)
            self.ui_queue.put(("db_refresh", None))
            self.notify_status(serial, final_state)

        except Exception as exc:
            self.append_log(f"[{dev_name}] Lỗi phiên chạy: {exc}")
            self.db.log_session(
                serial=serial,
                device_name=dev_name,
                mode=mode,
                email=email,
                phone=phone,
                public_ip=pub_ip,
                country=country,
                status="fail",
                notes=str(exc),
            )
            self.ui_queue.put(("db_refresh", None))
            self.notify_status(serial, "Lỗi")
        finally:
            stop_signal.reset(stop_tok)

    def stop_workers(self) -> None:
        self.stop_event.set()
        self.append_log("[Hệ thống] Đã gửi tín hiệu DỪNG tới tất cả các thiết bị...")

    def _handle_captcha_from_worker(self, device_id: str) -> str:
        done_ev = threading.Event()
        holder = {"action": "continue"}
        self.ui_queue.put(("captcha_prompt", (device_id, done_ev, holder)))
        done_ev.wait()
        return holder["action"]

    # ------------------------------------------------------------------ LOGS & UI QUEUE
    def append_log(self, msg: str) -> None:
        caller_tag = resolve_log_caller_tag()
        ts = datetime.now().strftime("%H:%M:%S")
        write_log_to_file(msg, log_dir=self.log_dir, caller_tag=caller_tag)
        self.ui_queue.put(("log", f"[{ts}] {msg}"))

    def notify_status(self, serial: str, state: str) -> None:
        self.ui_queue.put(("status", (serial, state)))

    def clear_logs(self) -> None:
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def open_log_folder(self) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(self.log_dir))
        else:
            opener = shutil.which("xdg-open")
            if opener:
                subprocess.Popen([opener, str(self.log_dir)])

    def _process_ui_events(self) -> None:
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "log":
                    self.log_text.configure(state=tk.NORMAL)
                    self.log_text.insert(tk.END, str(payload) + "\n")
                    self.log_text.see(tk.END)
                    self.log_text.configure(state=tk.DISABLED)
                elif kind == "status":
                    serial, state = payload
                    if serial in self.device_rows:
                        self.device_rows[serial].state_var.set(state)
                elif kind == "db_refresh":
                    self.reg_panel.refresh_view()
                    self.acc_panel.refresh_view()
                    self.hist_panel.refresh_view()
                elif kind == "pool_sync":
                    snap = payload
                    if "emails" in snap:
                        self.q_emails.set_lines(snap["emails"])
                    if "phones" in snap:
                        self.q_phones.set_lines(snap["phones"])
                    self._write_config_quietly()
                elif kind == "captcha_prompt":
                    dev_id, done_ev, holder = payload
                    res = messagebox.askyesno(
                        f"⚠️ CAPTCHA trên máy [{dev_id}]",
                        f"Phát hiện Captcha / Xác minh bảo mật trên thiết bị [{dev_id}]!\n\n"
                        f"Vui lòng giải Captcha trên màn hình điện thoại (hoặc cửa sổ scrcpy).\n"
                        f"• Bấm YES để TIẾP TỤC sau khi đã giải xong.\n"
                        f"• Bấm NO để BỎ QUA thiết bị này.",
                        parent=self,
                    )
                    holder["action"] = "continue" if res else "skip"
                    done_ev.set()
        except queue.Empty:
            pass

        if self.workers and not any(t.is_alive() for t in self.workers):
            self.workers.clear()
            self.active_pool = None
            self.btn_start.configure(state=tk.NORMAL)
            self.btn_stop.configure(state=tk.DISABLED)
            self.append_log("=== ĐÃ HOÀN TẤT PHIÊN CHẠY ===")

        self.after(120, self._process_ui_events)

    # ------------------------------------------------------------------ CONFIG PERSISTENCE
    def _get_changer_base_url(self) -> str:
        raw = str(self.changer_port_var.get() or "").strip()
        port = 60000
        if raw.isdigit():
            val = int(raw)
            if 1 <= val <= 65535:
                port = val
        url = f"http://localhost:{port}"
        RESET_CONFIG["changer_base_url"] = url
        return url

    def _show_update_available(self, info: UpdateInfo) -> None:
        self._pending_update = info
        self.btn_update.configure(text=f"🔔 Cập nhật v{info.version}")
        note_part = f" — {info.notes[:80]}" if info.notes else ""
        self.update_banner_lbl.configure(
            text=f"🔔 Đã có bản cập nhật mới v{info.version} (bản hiện tại: v{APP_VERSION}){note_part}"
        )
        first_packed = next(
            (w for w in self.tab_control.winfo_children() if w is not self.update_banner and w.winfo_manager() == "pack"),
            None,
        )
        if first_packed is not None:
            self.update_banner.pack(fill=tk.X, pady=(0, 4), before=first_packed)
        else:
            self.update_banner.pack(fill=tk.X, pady=(0, 4))
        self.append_log(f"[Update] 🔔 Có bản cập nhật mới v{info.version}! Bấm 'Cập nhật' để nâng cấp.")

    def _check_update_in_background(self, *, notify_if_latest: bool = False) -> None:
        url = str(self.update_manifest_url_var.get() or "").strip()
        if not url:
            return

        def _worker() -> None:
            try:
                info = check_for_update(url, current_version=APP_VERSION)
                if info is not None:
                    self.after(0, lambda i=info: self._show_update_available(i))
                elif notify_if_latest:
                    self.after(
                        0,
                        lambda: messagebox.showinfo(
                            "Kiểm tra cập nhật",
                            f"Bạn đang dùng phiên bản mới nhất (v{APP_VERSION}).",
                            parent=self,
                        ),
                    )
            except Exception as exc:
                self.append_log(f"[Update] Kiểm tra cập nhật thất bại: {exc}")
                if notify_if_latest:
                    self.after(
                        0,
                        lambda e=exc: messagebox.showerror(
                            "Lỗi kiểm tra cập nhật", f"Không kiểm tra được bản mới:\n{e}", parent=self
                        ),
                    )

        threading.Thread(target=_worker, daemon=True, name="UpdateChecker").start()

    def _apply_update_async(self, info: UpdateInfo) -> None:
        if not getattr(sys, "frozen", False):
            messagebox.showinfo(
                "Cập nhật",
                f"Có bản mới v{info.version}.\nLink tải:\n{info.download_url}\n\n"
                "(Tính năng tự thay thế file .exe chỉ chạy khi mở từ bản đóng gói .exe.)",
                parent=self,
            )
            return

        self.append_log(f"[Update] Đang tải bản v{info.version} từ {info.download_url}...")
        self.btn_update.configure(state=tk.DISABLED, text="⏳ Đang tải...")

        def _dl_worker() -> None:
            try:
                last_pct = [-1]

                def _prog(done: int, total: int) -> None:
                    if total > 0:
                        pct = int(done * 100 / total)
                        if pct >= last_pct[0] + 20:
                            last_pct[0] = pct
                            self.append_log(f"[Update] Đã tải {pct}% ({done // 1024} KB)...")

                download_and_launch_updater(info.download_url, Path(sys.executable), progress_cb=_prog)
                self.append_log("[Update] Tải xong! Đang khởi động lại ứng dụng bản mới...")
                self.after(0, self._on_close)
            except Exception as exc:
                self.append_log(f"[Update] Lỗi tải bản cập nhật: {exc}")
                self.after(0, lambda: self.btn_update.configure(state=tk.NORMAL, text="🔄 Cập nhật"))
                self.after(
                    0,
                    lambda e=exc: messagebox.showerror("Lỗi cập nhật", f"Không tải được bản mới:\n{e}", parent=self),
                )

        threading.Thread(target=_dl_worker, daemon=True, name="UpdateDownloader").start()

    def _on_click_update(self) -> None:
        if self._pending_update is not None:
            info = self._pending_update
            msg = f"Đã có bản mới v{info.version} (hiện tại: v{APP_VERSION})."
            if info.notes:
                msg += f"\n\nThay đổi:\n{info.notes}"
            msg += "\n\nBạn có muốn tải và cập nhật ngay không?"
            if messagebox.askyesno("Cập nhật phần mềm", msg, parent=self):
                self._apply_update_async(info)
            return

        cur_url = str(self.update_manifest_url_var.get() or "").strip()
        new_url = simpledialog.askstring(
            "Cập nhật phần mềm",
            "Nhập link file version.json (ví dụ GitHub Releases raw JSON):\n"
            'Định dạng JSON: {"version": "2.1.2", "download_url": "https://.../AliExpressPhoneAutomation.exe"}',
            initialvalue=cur_url,
            parent=self,
        )
        if new_url is None:
            return
        new_url = new_url.strip()
        self.update_manifest_url_var.set(new_url)
        self._write_config_quietly()
        if not new_url:
            return
        self._check_update_in_background(notify_if_latest=True)

    def _write_config_quietly(self) -> None:
        if not getattr(self, "_config_loaded", False):
            return
        self._sync_rows_to_memory()
        self._get_changer_base_url()
        self._sync_capmonster_config()
        data = {
            "scrcpy_path": self.scrcpy_path_var.get().strip(),
            "changer_port": str(self.changer_port_var.get() or "60000").strip(),
            "update_manifest_url": str(self.update_manifest_url_var.get() or "").strip(),
            "show_device": bool(self.show_device_var.get()),
            "dry_run": bool(self.dry_run_var.get()),
            "run_mode": self.run_mode_var.get(),
            "session_minutes": int(self.session_minutes_var.get()),
            "category": self.category_var.get(),
            "add_watchlist": bool(self.add_watchlist_var.get()),
            "typing_delay_min_ms": int(self.typing_min_ms_var.get()),
            "typing_delay_max_ms": int(self.typing_max_ms_var.get()),
            "use_change_ip_before_run": bool(self.use_change_ip_before_run_var.get()),
            "use_reset_changer": bool(self.use_reset_changer_var.get()),
            "capmonster_enabled": bool(self.capmonster_enabled_var.get()),
            "capmonster_api_key": str(self.capmonster_key_var.get() or "").strip(),
            "loop_reg_until_empty": bool(self.loop_reg_until_empty_var.get()),
            "default_password": str(self.default_password_var.get() or "").strip(),
            "sched_start_hour": int(self.sched_start_hour_var.get()),
            "sched_end_hour": int(self.sched_end_hour_var.get()),
            "sched_sessions_per_day": int(self.sched_sessions_var.get()),
            "reset_browser": bool(self.reset_browser_var.get()),
            "shuffle_links": bool(self.shuffle_links_var.get()),
            "loop_forever": bool(self.loop_forever_var.get()),
            "image_swipes": int(self.image_swipes_var.get()),
            "scroll_steps": int(self.scroll_steps_var.get()),
            "dwell_seconds": int(self.dwell_seconds_var.get()),
            "add_cart_rate": int(self.add_cart_rate_var.get()),
            "add_watchlist_rate": int(self.add_watchlist_rate_var.get()),
            "cart_button_labels": self.cart_labels_var.get().strip(),
            "keywords": self.q_keywords.get_lines(),
            "links": self.q_links.get_lines(),
            "emails": self.q_emails.get_lines(),
            "phones": self.q_phones.get_lines(),
            "device_names": self.device_names,
            "device_configs": self.saved_device_configs,
        }
        try:
            self.config_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            MAIL_POOL_FILE.parent.mkdir(parents=True, exist_ok=True)
            MAIL_POOL_FILE.write_text(("\n".join(data["emails"]) + "\n") if data["emails"] else "", encoding="utf-8")
            PHONE_POOL_FILE.write_text(("\n".join(data["phones"]) + "\n") if data["phones"] else "", encoding="utf-8")
        except Exception:
            pass

    def save_config(self) -> None:
        self._write_config_quietly()
        self.append_log(f"[Cấu hình] Đã lưu cấu hình tại {self.config_file}")

    def _load_config(self) -> None:
        if not self.config_file.is_file():
            if MAIL_POOL_FILE.is_file():
                m_lines, _, _ = clean_unique_lines(MAIL_POOL_FILE.read_text(encoding="utf-8-sig", errors="replace"))
                if m_lines:
                    self.q_emails.set_lines(m_lines)
            if PHONE_POOL_FILE.is_file():
                p_lines, _, _ = clean_unique_lines(PHONE_POOL_FILE.read_text(encoding="utf-8-sig", errors="replace"))
                if p_lines:
                    self.q_phones.set_lines(p_lines)
            return
        try:
            data = json.loads(self.config_file.read_text(encoding="utf-8"))
        except Exception as exc:
            self.append_log(f"[Cảnh báo] Không đọc được config.json: {exc}")
            return
        if not isinstance(data, dict):
            return
        if data.get("scrcpy_path"):
            self.scrcpy_path_var.set(str(data["scrcpy_path"]))
        if data.get("changer_port"):
            self.changer_port_var.set(str(data["changer_port"]).strip())
            self._get_changer_base_url()
        if data.get("update_manifest_url"):
            self.update_manifest_url_var.set(str(data["update_manifest_url"]).strip())
        self.show_device_var.set(bool(data.get("show_device", False)))
        self.dry_run_var.set(bool(data.get("dry_run", False)))
        if data.get("run_mode"):
            self.run_mode_var.set(str(data["run_mode"]))
        self.session_minutes_var.set(int(data.get("session_minutes", int(VIEW_BEFORE_REG_MINUTES))))
        if data.get("category") in BROWSE_CATEGORIES:
            self.category_var.set(data["category"])
        self.add_watchlist_var.set(bool(data.get("add_watchlist", True)))
        self.typing_min_ms_var.set(int(data.get("typing_delay_min_ms", 80)))
        self.typing_max_ms_var.set(int(data.get("typing_delay_max_ms", 240)))
        self.use_change_ip_before_run_var.set(bool(data.get("use_change_ip_before_run", False)))
        self.use_reset_changer_var.set(bool(data.get("use_reset_changer", True)))
        self.capmonster_enabled_var.set(bool(data.get("capmonster_enabled", True)))
        self.capmonster_key_var.set(str(data.get("capmonster_api_key", "") or ""))
        self._sync_capmonster_config()
        self.loop_reg_until_empty_var.set(bool(data.get("loop_reg_until_empty", True)))
        self.default_password_var.set(str(data.get("default_password", "") or ""))
        self.sched_start_hour_var.set(int(data.get("sched_start_hour", 8)))
        self.sched_end_hour_var.set(int(data.get("sched_end_hour", 22)))
        self.sched_sessions_var.set(int(data.get("sched_sessions_per_day", 3)))
        self.reset_browser_var.set(bool(data.get("reset_browser", False)))
        self.shuffle_links_var.set(bool(data.get("shuffle_links", True)))
        self.loop_forever_var.set(bool(data.get("loop_forever", False)))
        self.image_swipes_var.set(int(data.get("image_swipes", 3)))
        self.scroll_steps_var.set(int(data.get("scroll_steps", 3)))
        self.dwell_seconds_var.set(int(data.get("dwell_seconds", 12)))
        self.add_cart_rate_var.set(int(data.get("add_cart_rate", 20)))
        self.add_watchlist_rate_var.set(int(data.get("add_watchlist_rate", 25)))
        if data.get("cart_button_labels"):
            self.cart_labels_var.set(str(data["cart_button_labels"]))

        if isinstance(data.get("keywords"), list) and data["keywords"]:
            self.q_keywords.set_lines(data["keywords"])
        if isinstance(data.get("links"), list):
            self.q_links.set_lines(data["links"])
        if isinstance(data.get("emails"), list) and data["emails"]:
            self.q_emails.set_lines(data["emails"])
        elif MAIL_POOL_FILE.is_file():
            m_lines, _, _ = clean_unique_lines(MAIL_POOL_FILE.read_text(encoding="utf-8-sig", errors="replace"))
            if m_lines:
                self.q_emails.set_lines(m_lines)
        if isinstance(data.get("phones"), list) and data["phones"]:
            self.q_phones.set_lines(data["phones"])
        elif PHONE_POOL_FILE.is_file():
            p_lines, _, _ = clean_unique_lines(PHONE_POOL_FILE.read_text(encoding="utf-8-sig", errors="replace"))
            if p_lines:
                self.q_phones.set_lines(p_lines)
        if isinstance(data.get("device_names"), dict):
            self.device_names = dict(data["device_names"])
        if isinstance(data.get("device_configs"), dict):
            self.saved_device_configs = dict(data["device_configs"])

    def _on_close(self) -> None:
        self._write_config_quietly()
        self.stop_event.set()
        self.close_all_scrcpy()
        set_gui_captcha_handler(None)
        sys.stdout = self._orig_stdout
        sys.stderr = self._orig_stderr
        self.destroy()


def launch_gui() -> int:
    app = EbayAutomationApp()
    app.mainloop()
    return 0
