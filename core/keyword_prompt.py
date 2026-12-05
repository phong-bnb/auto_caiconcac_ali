"""Keyword dialog displayed on the PC before a session starts."""
import re
import tkinter as tk
from tkinter import ttk


def valid_keyword(value):
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .,'&()+/_-]{0,119}", value.strip()))


def parse_keywords(text):
    keywords = []
    seen = set()
    for line in text.splitlines():
        value = line.strip()
        if not value:
            continue
        if not valid_keyword(value):
            raise ValueError("Mỗi dòng: 1–120 ký tự tiếng Anh/số, không dùng emoji.")
        if value.casefold() not in seen:
            keywords.append(value)
            seen.add(value.casefold())
    if not keywords:
        raise ValueError("Nhập ít nhất một từ khóa.")
    return keywords


def ask_keyword(minutes, timeout_seconds=300):
    root = tk.Tk()
    root.title("AliExpress — Nhập từ khóa View trước khi Reg Acc")
    root.geometry("610x390")
    root.resizable(False, False)
    root.attributes("-topmost", True)
    result = None
    engage = tk.BooleanVar(value=True)
    message = tk.StringVar(value="Duyệt AliExpress trên Firefox theo từ khóa, Thích/Add Cart rồi tự động Reg Acc.")
    frame = ttk.Frame(root, padding=20)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=f"Phiên View AliExpress {minutes:g} phút + Reg Acc", font=("Segoe UI", 14)).pack(anchor="w")
    ttk.Label(frame, text="Mỗi dòng một từ khóa tiếng Anh; dòng đầu tìm trước, các dòng sau chọn ngẫu nhiên:").pack(anchor="w", pady=(10, 5))
    entry = tk.Text(frame, height=7, width=65)
    entry.insert("1.0", "wireless earbuds bluetooth\nphone case silicone\n")
    entry.pack(fill="x")
    ttk.Label(frame, textvariable=message).pack(anchor="w", pady=8)
    ttk.Checkbutton(frame, text="Thực hiện Thích (Wishlist) / Thêm vào giỏ hàng khi xem sản phẩm", variable=engage).pack(anchor="w", pady=8)

    def submit(event=None):
        nonlocal result
        try:
            keywords = parse_keywords(entry.get("1.0", "end"))
        except ValueError as exc:
            message.set(str(exc))
            return
        result = {"keywords": keywords, "watchlist": engage.get()}
        root.destroy()

    buttons = ttk.Frame(frame)
    buttons.pack(fill="x")
    ttk.Button(buttons, text="Bắt đầu", command=submit).pack(side="left")
    ttk.Button(buttons, text="Bỏ qua phiên", command=root.destroy).pack(side="right")
    root.bind("<Control-Return>", submit)
    root.bind("<Escape>", lambda event: root.destroy())
    root.after(max(1, int(timeout_seconds * 1000)), root.destroy)
    root.after(100, entry.focus_force)
    root.bell()
    root.mainloop()
    return result
