"""
Module phát hiện và xử lý Captcha / Security Checkpoints.
Tự động tạm dừng hoạt động và hiển thị popup trên PC để người dùng giải tay trên điện thoại.
Hỗ trợ cả chế độ CLI (tự mở cửa sổ Tk) lẫn chế độ Desktop GUI (điều phối về luồng chính an toàn).
"""

import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, Optional
from config import CAPMONSTER_CONFIG, CAPTCHA_KEYWORDS

_GUI_HANDLER_LOCK = threading.Lock()
_GUI_CAPTCHA_HANDLER: Optional[Callable[[str], str]] = None


def set_gui_captcha_handler(handler: Optional[Callable[[str], str]]) -> None:
    """Đăng ký callback hiển thị cảnh báo Captcha từ luồng chính của Desktop GUI."""
    global _GUI_CAPTCHA_HANDLER
    with _GUI_HANDLER_LOCK:
        _GUI_CAPTCHA_HANDLER = handler


def is_captcha_present(device) -> bool:
    """
    Kiểm tra xem trên màn hình thiết bị có xuất hiện Captcha hay xác thực bảo mật không.
    """
    try:
        nodes = device.ui_nodes()
        if not isinstance(nodes, list):
            return False

        for node in nodes:
            if not hasattr(node, "get"):
                continue
            text = (
                str(node.get("text", ""))
                + " "
                + str(node.get("content-desc", ""))
                + " "
                + str(node.get("resource-id", ""))
            ).lower()
            if any(keyword in text for keyword in CAPTCHA_KEYWORDS):
                return True
    except Exception:
        pass
    return False


def show_captcha_dialog(device_id: str) -> str:
    """
    Hiển thị popup cảnh báo trên PC và tạm dừng worker cho đến khi người dùng giải xong.
    """
    with _GUI_HANDLER_LOCK:
        gui_handler = _GUI_CAPTCHA_HANDLER
    if gui_handler is not None:
        return gui_handler(device_id)

    root = tk.Tk()
    root.title(f"⚠️ CẢNH BÁO CAPTCHA: Thiết bị [{device_id}]")
    root.geometry("520x240")
    root.resizable(False, False)
    root.attributes("-topmost", True)

    result = {"action": "continue"}

    frame = ttk.Frame(root, padding=20)
    frame.pack(fill="both", expand=True)

    title_label = ttk.Label(
        frame,
        text=f"⚠️ PHÁT HIỆN CAPTCHA TRÊN MÁY [{device_id}]",
        font=("Segoe UI", 12, "bold"),
        foreground="#d9534f",
    )
    title_label.pack(anchor="w", pady=(0, 10))

    desc_label = ttk.Label(
        frame,
        text="Tool đã TẠM DỪNG mọi thao tác vuốt/chạm để bảo vệ tài khoản.\n\n"
        "👉 Vui lòng nhìn màn hình điện thoại và hoàn thành xác nhận Captcha.\n"
        "👉 Sau khi giải xong, bấm nút bên dưới để tool tiếp tục chạy.",
        wraplength=480,
        font=("Segoe UI", 10),
    )
    desc_label.pack(anchor="w", pady=(0, 15))

    def on_resume():
        result["action"] = "continue"
        root.destroy()

    def on_skip():
        result["action"] = "skip"
        root.destroy()

    btn_frame = ttk.Frame(frame)
    btn_frame.pack(fill="x", pady=5)

    resume_btn = tk.Button(
        btn_frame,
        text="✅ ĐÃ GIẢI XONG — TIẾP TỤC",
        bg="#28a745",
        fg="white",
        font=("Segoe UI", 10, "bold"),
        padx=12,
        pady=6,
        relief="flat",
        cursor="hand2",
        command=on_resume,
    )
    resume_btn.pack(side="left")

    skip_btn = tk.Button(
        btn_frame,
        text="Bỏ qua thiết bị này",
        font=("Segoe UI", 9),
        padx=8,
        pady=6,
        command=on_skip,
    )
    skip_btn.pack(side="right")

    root.bell()
    root.mainloop()
    return result["action"]


def handle_captcha_if_needed(device) -> bool:
    """
    Kiểm tra và xử lý nếu gặp Captcha.
    Khi bật CapMonster: tự động giải qua API, thất bại hoặc thiếu API Key thì bỏ qua thiết bị luôn (không dừng popup).
    """
    if is_captcha_present(device):
        if CAPMONSTER_CONFIG.get("enabled", True):
            from core.capmonster import solve_captcha_on_device

            print(f"\n[⚠️ {device.device_id}] PHÁT HIỆN CAPTCHA! Đang tự giải bằng CapMonster...", flush=True)
            solved = solve_captcha_on_device(
                device,
                api_key=str(CAPMONSTER_CONFIG.get("api_key", "") or ""),
                api_url=str(CAPMONSTER_CONFIG.get("api_url", "https://api.capmonster.cloud") or ""),
                timeout=float(CAPMONSTER_CONFIG.get("timeout", 60.0) or 60.0),
            )
            if solved:
                print(f"[{device.device_id}] [CapMonster] Đã giải Captcha thành công! Tiếp tục phiên...", flush=True)
                time.sleep(1.5)
                return True
            print(f"[{device.device_id}] [CapMonster] Giải Captcha thất bại -> bỏ qua thiết bị.", flush=True)
            return False

        print(f"\n[⚠️ {device.device_id}] PHÁT HIỆN CAPTCHA! Tạm dừng để bạn xử lý trên điện thoại...", flush=True)
        action = show_captcha_dialog(device.device_id)
        if action == "skip":
            print(f"[{device.device_id}] Người dùng đã chọn bỏ qua thiết bị này.", flush=True)
            return False
        print(f"[{device.device_id}] Đã xác nhận giải Captcha xong. Tiếp tục phiên...", flush=True)
        time.sleep(2)
    return True
