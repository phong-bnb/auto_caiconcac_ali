"""
Widget bảng Database SQLite dùng chung cho Tab 3:
- Sub-tab 1: Hồ sơ 20 Acc eBay theo từng máy (`ebay_accounts`)
- Sub-tab 2: Lịch sử phiên chạy & hàng đợi (`session_history`)
Hỗ trợ tìm kiếm, lọc theo trạng thái, sắp xếp cột, sửa đơn/hàng loạt, xóa trùng, copy và xuất CSV.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple


class DbTablePanel(ttk.Frame):
    """Bảng hiển thị & quản trị một `_BaseTableStore` với đầy đủ thao tác CRUD."""

    def __init__(
        self,
        parent: tk.Widget,
        title: str,
        store: Any,
        status_col: str,
        status_choices: Tuple[str, ...],
        col_widths: Dict[str, int],
        on_log: Callable[[str], None],
        extra_buttons: Optional[List[Tuple[str, Callable[[], None]]]] = None,
    ):
        super().__init__(parent, padding=(6, 6))
        self.title_text = title
        self.store = store
        self.status_col = status_col
        self.status_choices = status_choices
        self.col_widths = col_widths
        self.on_log = on_log
        self.extra_buttons = extra_buttons or []

        self.sort_col = store.default_sort_col
        self.sort_desc = True
        self._build_ui()
        self.refresh_view()

    def _build_ui(self) -> None:
        # 1. Thanh tìm kiếm & lọc
        top = ttk.Frame(self)
        top.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(top, text="Tìm:").pack(side=tk.LEFT, padx=(0, 4))
        self.search_var = tk.StringVar()
        ent_search = ttk.Entry(top, textvariable=self.search_var, width=28)
        ent_search.pack(side=tk.LEFT, padx=(0, 6))
        ent_search.bind("<Return>", lambda _e: self.refresh_view())

        ttk.Button(top, text="Tìm", command=self.refresh_view).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(
            top,
            text="Hiện tất cả",
            command=lambda: (self.search_var.set(""), self.status_filter_var.set("Tất cả"), self.refresh_view()),
        ).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(top, text="Trạng thái:").pack(side=tk.LEFT, padx=(0, 4))
        self.status_filter_var = tk.StringVar(value="Tất cả")
        cmb_st = ttk.Combobox(
            top,
            textvariable=self.status_filter_var,
            values=("Tất cả",) + self.status_choices,
            state="readonly",
            width=14,
        )
        cmb_st.pack(side=tk.LEFT, padx=(0, 10))
        cmb_st.bind("<<ComboboxSelected>>", lambda _e: self.refresh_view())

        ttk.Button(top, text="🔄 Làm mới", command=self.refresh_view).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(top, text="📤 Xuất CSV", command=self.export_csv).pack(side=tk.RIGHT, padx=(4, 0))
        ttk.Button(top, text="🗑 Xóa toàn bộ", command=self.clear_records).pack(side=tk.RIGHT)

        # 2. Thanh nút thao tác nhanh
        bar = ttk.Frame(self)
        bar.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(bar, text="➕ Thêm dòng", command=self.add_record_dialog).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(bar, text="✏ Sửa / Xóa chọn", command=self.edit_selected).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(bar, text="📋 Copy chọn", command=self.copy_selected).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(bar, text="📧 Copy Email", command=lambda: self.copy_column("email", "Email")).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(bar, text="📱 Copy SĐT", command=lambda: self.copy_column("phone", "SĐT")).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(bar, text="🧹 Xóa trùng", command=self.delete_duplicates).pack(side=tk.LEFT, padx=(0, 4))
        for btn_lbl, btn_cmd in self.extra_buttons:
            ttk.Button(bar, text=btn_lbl, command=btn_cmd).pack(side=tk.LEFT, padx=(0, 4))

        # 3. Treeview
        tree_wrap = ttk.Frame(self)
        tree_wrap.pack(fill=tk.BOTH, expand=True)

        self.tree = ttk.Treeview(tree_wrap, columns=self.store.col_keys, show="headings", selectmode="extended")
        vsb = ttk.Scrollbar(tree_wrap, orient=tk.VERTICAL, command=self.tree.yview)
        hsb = ttk.Scrollbar(tree_wrap, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        tree_wrap.rowconfigure(0, weight=1)
        tree_wrap.columnconfigure(0, weight=1)

        for key in self.store.col_keys:
            label = self.store.col_labels[key]
            width = self.col_widths.get(key, 120)
            anchor = tk.CENTER if self.store.col_types.get(key) in ("bool", "int", "status") else tk.W
            self.tree.heading(key, text=label, command=lambda c=key: self.sort_by_column(c))
            self.tree.column(key, width=width, minwidth=60, anchor=anchor)

        self.tree.tag_configure("row_fail", background="#fde8e8")
        self.tree.tag_configure("row_captcha", background="#fef3c7")
        self.tree.tag_configure("row_success", background="#ecfdf5")

        self.tree.bind("<Double-1>", lambda _e: self.edit_selected())
        self.tree.bind("<Control-c>", lambda _e: self.copy_selected())

        self.lbl_count = ttk.Label(self, text="Tổng: 0 bản ghi", font=("Segoe UI", 9))
        self.lbl_count.pack(anchor=tk.W, pady=(4, 0))
        self._update_headings()

    def _update_headings(self) -> None:
        arrow = " ▼" if self.sort_desc else " ▲"
        for key in self.store.col_keys:
            base = self.store.col_labels[key]
            self.tree.heading(key, text=base + (arrow if key == self.sort_col else ""))

    def sort_by_column(self, col_id: str) -> None:
        if self.sort_col == col_id:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_col = col_id
            self.sort_desc = col_id in ("created_at", "updated_at", "last_run_at")
        self._update_headings()
        self.refresh_view()

    def refresh_view(self) -> None:
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        rows = self.store.fetch_records_with_rowid(
            keyword=self.search_var.get(),
            sort_by=self.sort_col,
            sort_desc=self.sort_desc,
            status_filter=self.status_filter_var.get(),
            status_col=self.status_col,
        )
        st_idx = self.store.col_keys.index(self.status_col) if self.status_col in self.store.col_keys else -1
        for r in rows:
            rowid = r[0]
            vals = r[1:]
            tag = ""
            if st_idx >= 0:
                st_val = str(vals[st_idx]).strip().lower()
                if st_val in ("fail", "suspended", "checkpoint"):
                    tag = "row_fail"
                elif st_val in ("captcha", "warmup"):
                    tag = "row_captcha"
                elif st_val in ("success", "active"):
                    tag = "row_success"
            self.tree.insert("", tk.END, iid=str(rowid), values=vals, tags=(tag,) if tag else ())
        self.lbl_count.configure(
            text=f"[{self.title_text}] Tổng: {len(rows)} bản ghi | Nháy đúp dòng để sửa | Bấm tiêu đề cột để sắp xếp"
        )

    def _selected_rowids_and_vals(self) -> List[Tuple[int, Tuple[Any, ...]]]:
        out: List[Tuple[int, Tuple[Any, ...]]] = []
        for iid in self.tree.selection():
            try:
                out.append((int(iid), tuple(self.tree.item(iid, "values"))))
            except Exception:
                pass
        return out

    def copy_selected(self) -> None:
        items = self._selected_rowids_and_vals()
        if not items:
            messagebox.showinfo("Copy", "Hãy chọn ít nhất 1 dòng trong bảng.", parent=self)
            return
        lines = ["\t".join(str(v) for v in vals) for _, vals in items]
        self.clipboard_clear()
        self.clipboard_append("\n".join(lines))
        self.update()
        self.on_log(f"[{self.title_text}] Đã copy {len(items)} dòng vào Clipboard.")

    def copy_column(self, col_key: str, label: str) -> None:
        if col_key not in self.store.col_keys:
            messagebox.showinfo("Copy", f"Bảng hiện tại không có cột {label}.", parent=self)
            return
        idx = self.store.col_keys.index(col_key)
        items = self._selected_rowids_and_vals()
        if not items:
            items = [(int(iid), tuple(self.tree.item(iid, "values"))) for iid in self.tree.get_children()]
        vals: List[str] = []
        seen = set()
        for _, row_vals in items:
            v = str(row_vals[idx]).strip() if idx < len(row_vals) else ""
            if v and v.casefold() not in seen:
                seen.add(v.casefold())
                vals.append(v)
        if not vals:
            messagebox.showinfo("Copy", f"Không có giá trị {label} nào để copy.", parent=self)
            return
        self.clipboard_clear()
        self.clipboard_append("\n".join(vals))
        self.update()
        self.on_log(f"[{self.title_text}] Đã copy {len(vals)} {label} vào Clipboard.")

    def add_record_dialog(self) -> None:
        self._open_single_dialog(rowid=None, vals=tuple("" for _ in self.store.col_keys))

    def edit_selected(self) -> None:
        items = self._selected_rowids_and_vals()
        if not items:
            messagebox.showinfo("Sửa bản ghi", "Hãy chọn ít nhất 1 dòng để sửa / xóa.", parent=self)
            return
        if len(items) == 1:
            self._open_single_dialog(items[0][0], items[0][1])
        else:
            self._open_batch_dialog([rid for rid, _ in items])

    def _open_single_dialog(self, rowid: Optional[int], vals: Tuple[Any, ...]) -> None:
        dlg = tk.Toplevel(self)
        dlg.title(f"{'Thêm mới' if rowid is None else f'Sửa #{rowid}'} — {self.title_text}")
        dlg.transient(self.winfo_toplevel())
        dlg.resizable(False, False)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        vars_map: Dict[str, tk.StringVar] = {}
        for idx, key in enumerate(self.store.col_keys):
            lbl = self.store.col_labels[key]
            ctype = self.store.col_types[key]
            cur_val = str(vals[idx]) if idx < len(vals) else ""
            ttk.Label(frm, text=f"{lbl}:").grid(row=idx, column=0, sticky=tk.W, padx=(0, 8), pady=3)
            var = tk.StringVar(value=cur_val)
            vars_map[key] = var
            if ctype == "bool":
                ttk.Combobox(frm, textvariable=var, values=("true", "false"), state="readonly", width=34).grid(
                    row=idx, column=1, sticky=tk.EW, pady=3
                )
            elif key == self.status_col:
                ttk.Combobox(frm, textvariable=var, values=self.status_choices, state="readonly", width=34).grid(
                    row=idx, column=1, sticky=tk.EW, pady=3
                )
            else:
                ttk.Entry(frm, textvariable=var, width=37).grid(row=idx, column=1, sticky=tk.EW, pady=3)

        btn_row = ttk.Frame(frm)
        btn_row.grid(row=len(self.store.col_keys), column=0, columnspan=2, sticky=tk.EW, pady=(10, 0))

        def _save():
            payload = {k: v.get().strip() for k, v in vars_map.items()}
            if rowid is None:
                self.store.insert_record(payload)
                self.on_log(f"[{self.title_text}] Đã thêm bản ghi mới.")
            else:
                self.store.update_record(rowid=rowid, **payload)
                self.on_log(f"[{self.title_text}] Đã cập nhật bản ghi #{rowid}.")
            dlg.destroy()
            self.refresh_view()

        def _delete():
            if rowid is None:
                return
            if messagebox.askyesno("Xác nhận", f"Xóa bản ghi #{rowid}?", parent=dlg):
                self.store.delete_records_by_rowids([rowid])
                self.on_log(f"[{self.title_text}] Đã xóa bản ghi #{rowid}.")
                dlg.destroy()
                self.refresh_view()

        ttk.Button(btn_row, text="💾 Lưu", command=_save).pack(side=tk.LEFT)
        if rowid is not None:
            tk.Button(btn_row, text="🗑 Xóa", bg="#c62828", fg="white", bd=0, padx=10, pady=4, command=_delete).pack(
                side=tk.LEFT, padx=8
            )
        ttk.Button(btn_row, text="Đóng", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def _open_batch_dialog(self, rowids: List[int]) -> None:
        dlg = tk.Toplevel(self)
        dlg.title(f"Sửa hàng loạt ({len(rowids)} dòng) — {self.title_text}")
        dlg.transient(self.winfo_toplevel())
        dlg.resizable(False, False)
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frm, text="Chỉ những trường được tích 'Ghi đè' mới cập nhật:", font=("Segoe UI", 9, "bold")).grid(
            row=0, column=0, columnspan=3, sticky=tk.W, pady=(0, 8)
        )
        checks: Dict[str, tk.BooleanVar] = {}
        vars_map: Dict[str, tk.StringVar] = {}
        row_idx = 1
        for key in self.store.col_keys:
            if key in ("created_at", "updated_at", "last_run_at"):
                continue
            chk = tk.BooleanVar(value=False)
            var = tk.StringVar(value="")
            checks[key] = chk
            vars_map[key] = var
            ttk.Checkbutton(frm, text=self.store.col_labels[key], variable=chk).grid(
                row=row_idx, column=0, sticky=tk.W, padx=(0, 8), pady=2
            )
            if self.store.col_types[key] == "bool":
                ttk.Combobox(frm, textvariable=var, values=("true", "false"), state="readonly", width=28).grid(
                    row=row_idx, column=1, sticky=tk.EW, pady=2
                )
            elif key == self.status_col:
                ttk.Combobox(frm, textvariable=var, values=self.status_choices, state="readonly", width=28).grid(
                    row=row_idx, column=1, sticky=tk.EW, pady=2
                )
            else:
                ttk.Entry(frm, textvariable=var, width=31).grid(row=row_idx, column=1, sticky=tk.EW, pady=2)
            row_idx += 1

        btn_row = ttk.Frame(frm)
        btn_row.grid(row=row_idx, column=0, columnspan=2, sticky=tk.EW, pady=(10, 0))

        def _save_batch():
            updates = {k: vars_map[k].get().strip() for k, c in checks.items() if c.get()}
            if not updates:
                messagebox.showinfo("Thông báo", "Chưa chọn trường nào để ghi đè.", parent=dlg)
                return
            self.store.update_records_by_rowids(rowids, **updates)
            self.on_log(f"[{self.title_text}] Đã cập nhật hàng loạt {len(rowids)} bản ghi.")
            dlg.destroy()
            self.refresh_view()

        def _del_batch():
            if messagebox.askyesno("Xác nhận", f"Xóa vĩnh viễn {len(rowids)} dòng đang chọn?", parent=dlg):
                self.store.delete_records_by_rowids(rowids)
                self.on_log(f"[{self.title_text}] Đã xóa {len(rowids)} bản ghi.")
                dlg.destroy()
                self.refresh_view()

        ttk.Button(btn_row, text="💾 Lưu hàng loạt", command=_save_batch).pack(side=tk.LEFT)
        tk.Button(btn_row, text="🗑 Xóa các dòng chọn", bg="#c62828", fg="white", bd=0, padx=10, pady=4, command=_del_batch).pack(
            side=tk.LEFT, padx=8
        )
        ttk.Button(btn_row, text="Đóng", command=dlg.destroy).pack(side=tk.RIGHT)

    def delete_duplicates(self) -> None:
        cnt, groups = self.store.count_duplicate_records()
        if cnt == 0:
            messagebox.showinfo("Xóa trùng", "Không có bản ghi trùng nào.", parent=self)
            return
        if messagebox.askyesno("Xác nhận xóa trùng", f"Tìm thấy {cnt} bản ghi dư thừa ({groups} nhóm). Xóa?", parent=self):
            deleted = self.store.delete_duplicate_records()
            self.refresh_view()
            self.on_log(f"[{self.title_text}] Đã xóa {deleted} bản ghi trùng.")

    def clear_records(self) -> None:
        if messagebox.askyesno("Xác nhận", f"Xóa toàn bộ dữ liệu trong bảng '{self.title_text}'?", parent=self):
            self.store.clear_all()
            self.refresh_view()
            self.on_log(f"[{self.title_text}] Đã xóa toàn bộ dữ liệu.")

    def export_csv(self) -> None:
        path = filedialog.asksaveasfilename(
            parent=self,
            title=f"Xuất CSV — {self.title_text}",
            defaultextension=".csv",
            filetypes=[("CSV Files", "*.csv")],
        )
        if not path:
            return
        cnt = self.store.export_csv(
            file_path=path,
            keyword=self.search_var.get(),
            sort_by=self.sort_col,
            sort_desc=self.sort_desc,
            status_filter=self.status_filter_var.get(),
            status_col=self.status_col,
        )
        messagebox.showinfo("Thành công", f"Đã xuất {cnt} bản ghi ra:\n{path}", parent=self)
